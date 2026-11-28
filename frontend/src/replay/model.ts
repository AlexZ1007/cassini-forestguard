// Pure timeline maths for the 3D journey replay (F2.e). Times are seconds since the
// first leg departs, so they fit TripsLayer's float32 timestamps without precision loss.
import type { Journey, Leg, StopKind } from '../api/types'

export const VEHICLE_COLORS: [number, number, number][] = [
  [239, 68, 68],
  [14, 165, 233],
  [168, 85, 247],
  [234, 179, 8],
]

export interface ReplayLeg {
  index: number
  vehicleId: string
  from: string
  to: string
  color: [number, number, number]
  /** [lon, lat] per vertex. */
  coords: [number, number][]
  /** Seconds since t0 per vertex. */
  times: number[]
  dep: number
  arr: number
  confidence: number
}

export type EventKind = 'depart' | 'arrive' | StopKind | 'handoff' | 'border-crossing'

export interface ReplayEvent {
  t: number
  kind: EventKind
  label: string
  detail: string
  lon: number
  lat: number
}

export interface ReplayModel {
  t0: number
  duration: number
  legs: ReplayLeg[]
  events: ReplayEvent[]
  bounds: [[number, number], [number, number]]
}

const ms = (iso: string) => new Date(iso).getTime()

function toLeg(leg: Leg, index: number, t0: number): ReplayLeg {
  return {
    index,
    vehicleId: leg.vehicle_id,
    from: leg.from_node,
    to: leg.to_node,
    color: VEHICLE_COLORS[index % VEHICLE_COLORS.length],
    coords: leg.path.map((p) => [p.lon, p.lat]),
    times: leg.path.map((p) => (ms(p.ts) - t0) / 1000),
    dep: (ms(leg.dep_ts) - t0) / 1000,
    arr: (ms(leg.arr_ts) - t0) / 1000,
    confidence: leg.confidence,
  }
}

const nodeName = (node: string) => node.split(':').slice(1).join(':') || node

export function buildModel(j: Journey): ReplayModel | null {
  const withPath = j.legs.filter((l) => l.path.length >= 2)
  if (withPath.length === 0) return null
  const t0 = Math.min(...withPath.map((l) => ms(l.path[0].ts)))
  const legs = withPath.map((l, i) => toLeg(l, i, t0))
  const rel = (iso: string) => (ms(iso) - t0) / 1000

  const events: ReplayEvent[] = []
  for (const leg of legs) {
    const [slon, slat] = leg.coords[0]
    const [elon, elat] = leg.coords[leg.coords.length - 1]
    events.push({
      t: leg.dep,
      kind: 'depart',
      label: `${leg.vehicleId} departs`,
      detail: `from ${nodeName(leg.from)}`,
      lon: slon,
      lat: slat,
    })
    events.push({
      t: leg.arr,
      kind: 'arrive',
      label: `${leg.vehicleId} arrives`,
      detail: `at ${nodeName(leg.to)}`,
      lon: elon,
      lat: elat,
    })
  }
  for (const s of j.stops) {
    if (s.kind === 'other') continue
    events.push({
      t: rel(s.arrival),
      kind: s.kind,
      label: s.kind === 'deposit' ? 'Stop at deposit' : 'Stop at border',
      detail: `${s.vehicle_id} · ${s.name ?? s.id}`,
      lon: s.lon,
      lat: s.lat,
    })
  }
  for (const h of j.handoffs) {
    const dep = j.stops.find((s) => s.kind === 'deposit' && (s.id === h.deposit_id ||
      s.name === h.deposit_id)) ?? j.stops.find((s) => s.kind === 'deposit')
    events.push({
      t: rel(h.ts),
      kind: 'handoff',
      label: 'Change of vehicle',
      detail: `${h.from_vehicle} → ${h.to_vehicle} (score ${h.score.toFixed(2)})`,
      lon: dep?.lon ?? legs[0].coords[0][0],
      lat: dep?.lat ?? legs[0].coords[0][1],
    })
  }
  for (const b of j.border_events) {
    events.push({
      t: rel(b.ts),
      kind: 'border-crossing',
      label: 'Border crossing',
      detail: `${b.vehicle_id} · ${b.name}`,
      lon: b.lon,
      lat: b.lat,
    })
  }
  events.sort((a, b) => a.t - b.t)

  const pts = [
    ...legs.flatMap((l) => l.coords),
    ...j.stops.map((s) => [s.lon, s.lat] as [number, number]),
    ...j.border_events.map((b) => [b.lon, b.lat] as [number, number]),
  ]
  const lons = pts.map((p) => p[0])
  const lats = pts.map((p) => p[1])
  const end = Math.max(...legs.map((l) => l.arr), ...events.map((e) => e.t))
  return {
    t0,
    duration: Math.max(end, 1),
    legs,
    events,
    bounds: [
      [Math.min(...lons), Math.min(...lats)],
      [Math.max(...lons), Math.max(...lats)],
    ],
  }
}

export interface Pose {
  pos: [number, number]
  /** Degrees clockwise from north. */
  heading: number
  /** Segment end index and fraction along it, for interpolating other per-vertex data. */
  seg: number
  f: number
  moving: boolean
}

/** Position and heading of a leg's vehicle at time t, clamped to the ends of its path. */
export function positionAt(leg: ReplayLeg, t: number): Pose {
  const { times, coords } = leg
  let i = 1
  while (i < times.length - 1 && times[i] < t) i++
  const span = times[i] - times[i - 1]
  const f = span > 0 ? Math.min(1, Math.max(0, (t - times[i - 1]) / span)) : 1
  const [ax, ay] = coords[i - 1]
  const [bx, by] = coords[i]
  const heading =
    (Math.atan2((bx - ax) * Math.cos((ay * Math.PI) / 180), by - ay) * 180) / Math.PI
  return {
    pos: [ax + (bx - ax) * f, ay + (by - ay) * f],
    heading,
    seg: i,
    f,
    moving: t >= times[0] && t <= times[times.length - 1],
  }
}

/**
 * Pose of each leg's vehicle at t, if it should be on screen: the first truck waits at the
 * cut before departing, and each truck stays parked at its destination until the next leg
 * departs (the last one stays at the end).
 */
export function vehiclePoses<L extends ReplayLeg>(legs: L[], t: number): { leg: L; pose: Pose }[] {
  const out: { leg: L; pose: Pose }[] = []
  legs.forEach((leg, i) => {
    const next = legs[i + 1]
    if (i > 0 && t < leg.dep) return
    if (next && t >= next.dep && t > leg.arr) return
    out.push({ leg, pose: positionAt(leg, t) })
  })
  return out
}

/** The leg whose vehicle is most relevant at time t: moving now, else the last one that left. */
export function activeLeg(legs: ReplayLeg[], t: number): ReplayLeg {
  const moving = legs.find((l) => t >= l.dep && t <= l.arr)
  if (moving) return moving
  const started = legs.filter((l) => l.dep <= t)
  return started.length ? started[started.length - 1] : legs[0]
}

export function formatClock(t0: number, t: number): string {
  return new Date(t0 + t * 1000).toLocaleString('en-GB', {
    timeZone: 'Europe/Bucharest',
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  })
}
