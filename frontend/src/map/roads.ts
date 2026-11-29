// Road routing on OpenStreetMap data through the public OSRM server.
// Used to draw truck legs along the real road network instead of straight GPS chords.
// Results are cached per endpoint pair (memory + sessionStorage); on any failure callers
// get null and keep the original path.
import type { Journey, Leg } from '../api/types'

const OSRM = 'https://router.project-osrm.org/route/v1/driving'

export interface RoadRoute {
  coords: [number, number][]
  distanceM: number
  durationS: number
}

const memory = new Map<string, Promise<RoadRoute | null>>()

const keyOf = (pts: [number, number][]) =>
  'osrm:' + pts.map(([x, y]) => `${x.toFixed(4)},${y.toFixed(4)}`).join(';')

function readCache(key: string): RoadRoute | null {
  try {
    const raw = sessionStorage.getItem(key)
    return raw ? (JSON.parse(raw) as RoadRoute) : null
  } catch {
    return null
  }
}

function writeCache(key: string, r: RoadRoute) {
  try {
    sessionStorage.setItem(key, JSON.stringify(r))
  } catch {
    // storage full or blocked: memory cache still works
  }
}

/** Seeds the route cache with a known answer (pre-computed demo data). */
export function primeRoute(points: [number, number][], road: RoadRoute) {
  memory.set(keyOf(points), Promise.resolve(road))
}

/** Fastest driving route through the given [lon, lat] waypoints, or null. */
export function routeOnRoads(points: [number, number][]): Promise<RoadRoute | null> {
  const key = keyOf(points)
  const hit = memory.get(key)
  if (hit) return hit
  const cached = readCache(key)
  if (cached) {
    const p = Promise.resolve(cached)
    memory.set(key, p)
    return p
  }
  const url = `${OSRM}/${points.map(([x, y]) => `${x},${y}`).join(';')}?overview=full&geometries=geojson`
  const p = fetch(url, { signal: AbortSignal.timeout(10_000) })
    .then((r) => (r.ok ? r.json() : null))
    .then((body: { code?: string; routes?: { geometry: { coordinates: [number, number][] }; distance: number; duration: number }[] } | null) => {
      const route = body?.code === 'Ok' ? body.routes?.[0] : undefined
      if (!route || route.geometry.coordinates.length < 2) return null
      const out: RoadRoute = {
        coords: route.geometry.coordinates,
        distanceM: route.distance,
        durationS: route.duration,
      }
      writeCache(key, out)
      return out
    })
    .catch(() => null)
  memory.set(key, p)
  // Let a failed request be retried later.
  void p.then((r) => {
    if (!r) memory.delete(key)
  })
  return p
}

const toRad = (d: number) => (d * Math.PI) / 180

/** Great-circle distance in metres. */
export function haversine(a: [number, number], b: [number, number]): number {
  const dLat = toRad(b[1] - a[1])
  const dLon = toRad(b[0] - a[0])
  const h =
    Math.sin(dLat / 2) ** 2 + Math.cos(toRad(a[1])) * Math.cos(toRad(b[1])) * Math.sin(dLon / 2) ** 2
  return 2 * 6371000 * Math.asin(Math.sqrt(h))
}

/** Douglas-Peucker: drops positions within `tolM` of the line joining their neighbours. */
function simplify(points: [number, number][], tolM: number): [number, number][] {
  if (points.length < 3) return points
  const a = points[0]
  const b = points[points.length - 1]
  // Local flat projection in metres around the segment start.
  const kx = 111_320 * Math.cos(toRad(a[1]))
  const xy = (p: [number, number]) => [(p[0] - a[0]) * kx, (p[1] - a[1]) * 110_540]
  const [bx, by] = xy(b)
  const len2 = bx * bx + by * by
  let far = 0
  let max = 0
  for (let i = 1; i < points.length - 1; i++) {
    const [x, y] = xy(points[i])
    const u = len2 ? Math.max(0, Math.min(1, (x * bx + y * by) / len2)) : 0
    const d = Math.hypot(x - u * bx, y - u * by)
    if (d > max) {
      max = d
      far = i
    }
  }
  if (max <= tolM) return [a, b]
  return [
    ...simplify(points.slice(0, far + 1), tolM).slice(0, -1),
    ...simplify(points.slice(far), tolM),
  ]
}

const TOLERANCE_M = 300
const MAX_WAYPOINTS = 25 // per request, to keep the URL within what the public server accepts

/**
 * A recorded trace re-drawn on the road network. Only positions where the trace changes
 * direction are routed through: parked jitter and points interpolated along a straight line
 * would otherwise force detours. Stretches that cannot be routed stay straight and clear
 * `complete`.
 */
export async function snapPath(
  points: [number, number][],
): Promise<{ coords: [number, number][]; complete: boolean }> {
  const way = simplify(points, TOLERANCE_M)
  const coords: [number, number][] = []
  let complete = true
  // One request at a time (public server). Chunks share an endpoint so the line stays joined.
  for (let i = 0; i < way.length - 1; i += MAX_WAYPOINTS - 1) {
    const chunk = way.slice(i, i + MAX_WAYPOINTS)
    const road = await routeOnRoads(chunk)
    if (!road) complete = false
    coords.push(...(road?.coords ?? chunk))
  }
  return { coords, complete }
}

/**
 * The same leg re-drawn on the road network. Timestamps keep the original departure and
 * arrival and are spread along the road geometry by distance travelled.
 */
export async function snapLeg(leg: Leg): Promise<{ leg: Leg; road: RoadRoute | null }> {
  if (leg.path.length < 2) return { leg, road: null }
  const a = leg.path[0]
  const b = leg.path[leg.path.length - 1]
  const road = await routeOnRoads([
    [a.lon, a.lat],
    [b.lon, b.lat],
  ])
  if (!road) return { leg, road: null }
  // Anchor the ends on the recorded positions so stops line up with the route.
  const coords: [number, number][] = [[a.lon, a.lat], ...road.coords, [b.lon, b.lat]]
  const cum = [0]
  for (let i = 1; i < coords.length; i++) cum.push(cum[i - 1] + haversine(coords[i - 1], coords[i]))
  const total = cum[cum.length - 1] || 1
  const t0 = new Date(a.ts).getTime()
  const t1 = new Date(b.ts).getTime()
  const path = coords.map(([lon, lat], i) => ({
    lon,
    lat,
    // Keep the trailing Z: without it the UTC time would be re-read as local time.
    ts: new Date(t0 + ((t1 - t0) * cum[i]) / total).toISOString(),
  }))
  return { leg: { ...leg, path }, road }
}

/** A journey with every leg routed on roads (legs that cannot be routed are kept as-is). */
export async function snapJourney(j: Journey): Promise<{ journey: Journey; roadKm: number }> {
  const snapped = await Promise.all(j.legs.map(snapLeg))
  const roadKm = snapped.reduce((s, x) => s + (x.road?.distanceM ?? 0), 0) / 1000
  return { journey: { ...j, legs: snapped.map((x) => x.leg) }, roadKm }
}
