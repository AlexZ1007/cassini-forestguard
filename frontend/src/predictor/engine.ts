// Client-side economic-potential preview for the predictor (Module B, SPECS §1B).
//
// Until the trained Module B model is served by the API, the predictor scores 500 m cells
// with a transparent heuristic built only from real, open inputs:
//   - forest cover   : share of tree pixels in Sentinel-2 10 m land cover (Esri / Impact Observatory)
//   - slope          : Terrarium DEM (AWS Open Data), z12
//   - skidding       : distance to the nearest OSM road or forest track
//   - haulage        : straight-line distance to the nearest OSM sawmill (or public road)
//   - protection     : OSM protected areas exclude cells outright
//   - illegal risk   : ForestGuard loss detections within 2 km
// The score is a 0–100 rank within the selected area, as in SPECS E3.1.
import type { ScanAssumptions, ScanItem } from '../api/types'
import { haversine } from '../map/roads'
import { TERRAIN_TILES } from '../map/styles'

export const CELL_M = 500

export type LngLat = [number, number]

export interface Driver {
  key: 'forest' | 'slope' | 'skid' | 'haul' | 'risk'
  label: string
  /** Signed contribution in score points relative to the area average. */
  impact: number
}

export interface Cell {
  id: string
  center: LngLat
  ring: LngLat[]
  forest: number // 0..1
  slopeDeg: number
  elevationM: number
  skidM: number
  haulKm: number
  riskHa: number
  protectedArea: string | null
  status: 'scored' | 'protected' | 'not-forest'
  net: number
  score: number // 0..100 within the area, 0 when not scored
  drivers: Driver[]
  /** Cost-model result for this cell, when the scan endpoint answered. */
  model?: ScanItem
}

export interface Sawmill {
  name: string
  pos: LngLat
}

export interface Analysis {
  center: LngLat
  radiusKm: number
  cells: Cell[]
  ranked: Cell[]
  sawmills: Sawmill[]
  protectedCount: number
  sources: { roads: number; protectedAreas: number; demTiles: number; landCover: boolean }
  warnings: string[]
  /** Set once the cells were scored by the cost model; null while only the heuristic applies. */
  scan?: { modelIds: Record<string, string | null>; assumptions: ScanAssumptions; scanned: number } | null
}

export interface LossZone {
  centroid: LngLat
  areaHa: number
  classification: string
}

// ---------------------------------------------------------------- geometry helpers

type Bbox = [number, number, number, number]

const M_PER_DEG_LAT = 111_320
const mPerDegLon = (lat: number) => M_PER_DEG_LAT * Math.cos((lat * Math.PI) / 180)

const lonToX = (lon: number, z: number) => ((lon + 180) / 360) * 2 ** z
const latToY = (lat: number, z: number) => {
  const r = (lat * Math.PI) / 180
  return ((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * 2 ** z
}

export function circleRing(center: LngLat, radiusKm: number, n = 96): LngLat[] {
  const out: LngLat[] = []
  const r = radiusKm * 1000
  for (let i = 0; i <= n; i++) {
    const a = (i / n) * Math.PI * 2
    out.push([
      center[0] + (Math.cos(a) * r) / mPerDegLon(center[1]),
      center[1] + (Math.sin(a) * r) / M_PER_DEG_LAT,
    ])
  }
  return out
}

function pointInRing(p: LngLat, ring: LngLat[]): boolean {
  let inside = false
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i]
    const [xj, yj] = ring[j]
    if (yi > p[1] !== yj > p[1] && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi)
      inside = !inside
  }
  return inside
}

/** Distance in metres from p to segment ab, in a local flat projection. */
function segDist(p: LngLat, a: LngLat, b: LngLat, kx: number): number {
  const ax = (a[0] - p[0]) * kx
  const ay = (a[1] - p[1]) * M_PER_DEG_LAT
  const bx = (b[0] - p[0]) * kx
  const by = (b[1] - p[1]) * M_PER_DEG_LAT
  const dx = bx - ax
  const dy = by - ay
  const l2 = dx * dx + dy * dy
  const t = l2 ? Math.max(0, Math.min(1, -(ax * dx + ay * dy) / l2)) : 0
  return Math.hypot(ax + t * dx, ay + t * dy)
}

// ---------------------------------------------------------------- tiles

async function loadTilePixels(url: string, signal: AbortSignal): Promise<ImageData | null> {
  try {
    const res = await fetch(url, { signal })
    if (!res.ok) return null
    const bmp = await createImageBitmap(await res.blob())
    const canvas = new OffscreenCanvas(bmp.width, bmp.height)
    const ctx = canvas.getContext('2d', { willReadFrequently: true })
    if (!ctx) return null
    ctx.drawImage(bmp, 0, 0)
    bmp.close()
    return ctx.getImageData(0, 0, canvas.width, canvas.height)
  } catch {
    if (signal.aborted) throw new DOMException('aborted', 'AbortError')
    return null
  }
}

type TileGrid = Map<string, ImageData | null>

async function loadTiles(
  template: string,
  z: number,
  bbox: [number, number, number, number],
  signal: AbortSignal,
): Promise<TileGrid> {
  const [w, s, e, n] = bbox
  const x0 = Math.floor(lonToX(w, z))
  const x1 = Math.floor(lonToX(e, z))
  const y0 = Math.floor(latToY(n, z))
  const y1 = Math.floor(latToY(s, z))
  const jobs: Promise<void>[] = []
  const grid: TileGrid = new Map()
  for (let x = x0; x <= x1; x++)
    for (let y = y0; y <= y1; y++) {
      const url = template.replace('{z}', String(z)).replace('{x}', String(x)).replace('{y}', String(y))
      jobs.push(loadTilePixels(url, signal).then((img) => void grid.set(`${x}/${y}`, img)))
    }
  await Promise.all(jobs)
  return grid
}

function pixelAt(grid: TileGrid, z: number, lon: number, lat: number) {
  const fx = lonToX(lon, z)
  const fy = latToY(lat, z)
  const tx = Math.floor(fx)
  const ty = Math.floor(fy)
  const img = grid.get(`${tx}/${ty}`)
  if (!img) return null
  const px = Math.min(img.width - 1, Math.floor((fx - tx) * img.width))
  const py = Math.min(img.height - 1, Math.floor((fy - ty) * img.height))
  return { img, px, py }
}

function elevationAt(grid: TileGrid, z: number, lon: number, lat: number): number | null {
  const hit = pixelAt(grid, z, lon, lat)
  if (!hit) return null
  const i = (hit.py * hit.img.width + hit.px) * 4
  const d = hit.img.data
  return d[i] * 256 + d[i + 1] + d[i + 2] / 256 - 32768
}

// ---------------------------------------------------------------- land cover

// Sentinel-2 10 m land use / land cover (Esri, Impact Observatory). Raw class values:
// 1 water, 2 trees, 4 flooded vegetation, 5 crops, 7 built area, 8 bare, 9 snow, 10 clouds,
// 11 rangeland.
const LANDCOVER =
  'https://ic.imagery1.arcgis.com/arcgis/rest/services/Sentinel2_10m_LandCover/ImageServer/exportImage'
const TREES = 2

interface LandCover {
  img: ImageData
  bbox: Bbox
}

async function loadLandCover(bbox: Bbox, signal: AbortSignal): Promise<LandCover | null> {
  const [w, s, e, n] = bbox
  const widthM = (e - w) * mPerDegLon((s + n) / 2)
  const heightM = (n - s) * M_PER_DEG_LAT
  const px = (m: number) => Math.min(1200, Math.max(64, Math.round(m / 15)))
  const params = new URLSearchParams({
    bbox: `${w},${s},${e},${n}`,
    bboxSR: '4326',
    imageSR: '4326',
    size: `${px(widthM)},${px(heightM)}`,
    format: 'png',
    f: 'image',
    renderingRule: JSON.stringify({ rasterFunction: 'None' }),
  })
  const img = await loadTilePixels(`${LANDCOVER}?${params}`, signal)
  return img ? { img, bbox } : null
}

/** Share of tree pixels in a lon/lat box. */
function treeShare(lc: LandCover, w: number, s: number, e: number, n: number): number | null {
  const { img, bbox } = lc
  const fx = (lon: number) => ((lon - bbox[0]) / (bbox[2] - bbox[0])) * img.width
  const fy = (lat: number) => ((bbox[3] - lat) / (bbox[3] - bbox[1])) * img.height
  const x0 = Math.max(0, Math.floor(fx(w)))
  const x1 = Math.min(img.width - 1, Math.ceil(fx(e)))
  const y0 = Math.max(0, Math.floor(fy(n)))
  const y1 = Math.min(img.height - 1, Math.ceil(fy(s)))
  let trees = 0
  let seen = 0
  for (let y = y0; y <= y1; y++)
    for (let x = x0; x <= x1; x++) {
      const i = (y * img.width + x) * 4
      if (img.data[i + 3] === 0) continue
      seen++
      if (img.data[i] === TREES) trees++
    }
  return seen ? trees / seen : null
}

// ---------------------------------------------------------------- OSM (Overpass)

// Public Overpass instances, tried in order: the main one answers 502/429 at once when it is
// at capacity, so falling through is fast.
const OVERPASS = [
  'https://overpass-api.de/api/interpreter',
  'https://maps.mail.ru/osm/tools/overpass/api/interpreter',
  'https://overpass.private.coffee/api/interpreter',
]

interface OsmElement {
  type: 'node' | 'way' | 'relation'
  tags?: Record<string, string>
  lat?: number
  lon?: number
  center?: { lat: number; lon: number }
  geometry?: { lat: number; lon: number }[]
  members?: { type: string; role: string; geometry?: { lat: number; lon: number }[] }[]
}

interface OsmContext {
  roads: { coords: LngLat[]; track: boolean }[]
  protectedAreas: { name: string; rings: LngLat[][] }[]
  sawmills: Sawmill[]
}

/** How long a server that was rate limiting or overloaded is moved to the back of the line. */
const COOLDOWN_MS = 60_000
const RETRY_DELAY_MS = 5_000
const CACHE_SIZE = 40

const coolUntil = new Map<string, number>()
const answers = new Map<string, OsmElement[]>()
let queue: Promise<unknown> = Promise.resolve()

const wait = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve) => {
    const done = () => {
      window.clearTimeout(timer)
      signal.removeEventListener('abort', done)
      resolve()
    }
    const timer = window.setTimeout(done, ms)
    signal.addEventListener('abort', done)
  })

async function askOverpass(query: string, signal: AbortSignal, timeoutMs: number): Promise<OsmElement[]> {
  let last = 'no Overpass server answered'
  // Healthy servers first; cooling ones stay as a last resort.
  const cooling = (url: string) => Math.max(0, (coolUntil.get(url) ?? 0) - Date.now())
  const urls = [...OVERPASS].sort((a, b) => cooling(a) - cooling(b))
  let limited: string | null = null
  // One attempt per server, then one delayed retry on a server that answered 429.
  for (let i = 0; i <= urls.length; i++) {
    let url = urls[i]
    if (i === urls.length) {
      if (!limited) break
      await wait(RETRY_DELAY_MS, signal)
      url = limited
    }
    if (signal.aborted) break
    const ac = new AbortController()
    const stop = () => ac.abort()
    signal.addEventListener('abort', stop)
    const timer = window.setTimeout(stop, timeoutMs)
    try {
      const res = await fetch(url, { method: 'POST', body: new URLSearchParams({ data: query }), signal: ac.signal })
      if (!res.ok) {
        last = `HTTP ${res.status}`
        if (res.status === 429) limited ??= url
        if (res.status === 429 || res.status >= 500) coolUntil.set(url, Date.now() + COOLDOWN_MS)
        continue
      }
      const body = (await res.json()) as { elements?: OsmElement[]; remark?: string }
      // A query that runs out of time or memory still answers 200, with partial data and a remark.
      if (!body.elements || body.remark?.includes('runtime error')) {
        last = body.remark ?? 'empty answer'
        continue
      }
      coolUntil.delete(url)
      return body.elements
    } catch {
      if (signal.aborted) break
      last = ac.signal.aborted ? 'timed out' : 'network error'
      coolUntil.set(url, Date.now() + COOLDOWN_MS)
    } finally {
      window.clearTimeout(timer)
      signal.removeEventListener('abort', stop)
    }
  }
  if (signal.aborted) throw new DOMException('aborted', 'AbortError')
  throw new Error(`OpenStreetMap query failed (${last})`)
}

/**
 * Cached, one-at-a-time access to Overpass: the public servers give each IP very few slots
 * and answer 429 to parallel queries. A run aborted while waiting never sends its request.
 */
function overpass(query: string, signal: AbortSignal, timeoutMs: number): Promise<OsmElement[]> {
  const job = queue.then(async () => {
    if (signal.aborted) throw new DOMException('aborted', 'AbortError')
    const hit = answers.get(query)
    if (hit) return hit
    const els = await askOverpass(query, signal, timeoutMs)
    answers.set(query, els)
    if (answers.size > CACHE_SIZE) answers.delete(answers.keys().next().value!)
    return els
  })
  queue = job.catch(() => {})
  return job
}

/** Joins open member ways of a multipolygon into closed rings. */
function stitchRings(parts: LngLat[][]): LngLat[][] {
  const rings: LngLat[][] = []
  const open = parts.filter((p) => p.length > 1).map((p) => [...p])
  const same = (a: LngLat, b: LngLat) => Math.abs(a[0] - b[0]) < 1e-7 && Math.abs(a[1] - b[1]) < 1e-7
  while (open.length) {
    let ring = open.shift()!
    let grew = true
    while (!same(ring[0], ring[ring.length - 1]) && grew) {
      grew = false
      for (let i = 0; i < open.length; i++) {
        const p = open[i]
        const end = ring[ring.length - 1]
        if (same(end, p[0])) ring = ring.concat(p.slice(1))
        else if (same(end, p[p.length - 1])) ring = ring.concat([...p].reverse().slice(1))
        else continue
        open.splice(i, 1)
        grew = true
        break
      }
    }
    if (ring.length >= 4) rings.push(ring)
  }
  return rings
}

const ob = (x: Bbox) => `${x[1]},${x[0]},${x[3]},${x[2]}`
const ll = (g: { lat: number; lon: number }): LngLat => [g.lon, g.lat]

/** Roads and tracks inside the area, plus sawmills within a wider margin. */
async function loadAccess(bbox: Bbox, wide: Bbox, signal: AbortSignal) {
  const els = await overpass(
    `[out:json][timeout:25];
way["highway"~"^(motorway|trunk|primary|secondary|tertiary|unclassified|residential|track|service)$"](${ob(bbox)});
out geom(${ob(bbox)}) qt;
(nwr["craft"="sawmill"](${ob(wide)});nwr["industrial"="sawmill"](${ob(wide)}););
out center tags qt;`,
    signal,
    12_000,
  )
  const roads: OsmContext['roads'] = []
  const sawmills: Sawmill[] = []
  for (const e of els) {
    const t = e.tags ?? {}
    if (t.craft === 'sawmill' || t.industrial === 'sawmill') {
      const p = e.lat != null ? { lat: e.lat, lon: e.lon! } : e.center
      if (p) sawmills.push({ name: t.name ?? 'Sawmill', pos: ll(p) })
    } else if (t.highway && e.geometry) {
      const coords = e.geometry.filter(Boolean).map(ll)
      if (coords.length > 1) roads.push({ coords, track: t.highway === 'track' || t.highway === 'service' })
    }
  }
  return { roads, sawmills }
}

/** Protected areas (national/natural parks, Natura 2000, reserves) touching the area. */
async function loadProtected(bbox: Bbox, signal: AbortSignal) {
  const els = await overpass(
    `[out:json][timeout:30];
(way["boundary"="protected_area"](${ob(bbox)});relation["boundary"="protected_area"](${ob(bbox)});
way["leisure"="nature_reserve"](${ob(bbox)});relation["leisure"="nature_reserve"](${ob(bbox)}););
out tags geom qt;`,
    signal,
    14_000,
  )
  const out: OsmContext['protectedAreas'] = []
  for (const e of els) {
    const name = e.tags?.name ?? 'Protected area'
    if (e.type === 'way' && e.geometry) out.push({ name, rings: [e.geometry.map(ll)] })
    if (e.type === 'relation' && e.members) {
      const outer = e.members.filter((m) => m.role !== 'inner' && m.geometry).map((m) => m.geometry!.map(ll))
      const rings = stitchRings(outer)
      if (rings.length) out.push({ name, rings })
    }
  }
  return out
}

// ---------------------------------------------------------------- scoring

/** Relative harvesting cost from slope (ground-based below ~30°, cable systems above). */
function slopeCost(s: number): number {
  if (s < 10) return 0
  if (s < 20) return 0.25
  if (s < 30) return 0.6
  if (s < 35) return 1
  return 1.6
}

const WEIGHTS = { forest: 100, slope: 28, skid: 18, haul: 0.9, risk: 6 }

function netValue(c: Pick<Cell, 'forest' | 'slopeDeg' | 'skidM' | 'haulKm' | 'riskHa'>) {
  const parts = {
    forest: c.forest * WEIGHTS.forest,
    slope: -slopeCost(c.slopeDeg) * WEIGHTS.slope,
    skid: -Math.min(c.skidM, 3000) / 1000 * WEIGHTS.skid,
    haul: -Math.min(c.haulKm, 80) * WEIGHTS.haul,
    risk: -Math.min(c.riskHa, 20) * WEIGHTS.risk,
  }
  return { parts, net: Object.values(parts).reduce((a, b) => a + b, 0) }
}

const DRIVER_LABEL: Record<Driver['key'], string> = {
  forest: 'Forest cover',
  slope: 'Slope',
  skid: 'Distance to road',
  haul: 'Haul to sawmill',
  risk: 'Illegal-logging risk nearby',
}

export interface AnalyzeOptions {
  center: LngLat
  radiusKm: number
  loss: LossZone[]
  signal: AbortSignal
  onProgress?: (step: string) => void
}

export async function analyzeArea(opts: AnalyzeOptions): Promise<Analysis> {
  const { center, radiusKm, loss, signal, onProgress } = opts
  const warnings: string[] = []
  const kx = mPerDegLon(center[1])
  const r = radiusKm * 1000
  const bbox: Bbox = [
    center[0] - r / kx,
    center[1] - r / M_PER_DEG_LAT,
    center[0] + r / kx,
    center[1] + r / M_PER_DEG_LAT,
  ]
  const W = 30_000 // sawmill search margin
  const wide: Bbox = [
    bbox[0] - W / kx,
    bbox[1] - W / M_PER_DEG_LAT,
    bbox[2] + W / kx,
    bbox[3] + W / M_PER_DEG_LAT,
  ]

  onProgress?.('Reading terrain, land cover and OpenStreetMap')
  let protectedChecked = true
  const [dem, landcover, access, protectedAreas] = await Promise.all([
    loadTiles(TERRAIN_TILES, 12, bbox, signal),
    loadLandCover(bbox, signal).catch((e: unknown) => {
      if (signal.aborted) throw e
      return null
    }),
    loadAccess(bbox, wide, signal).catch((e: unknown) => {
      if (signal.aborted) throw e
      warnings.push('OpenStreetMap did not answer, so road access and sawmill distance are estimated, not measured.')
      return { roads: [], sawmills: [] as Sawmill[] }
    }),
    loadProtected(bbox, signal).catch((e: unknown) => {
      if (signal.aborted) throw e
      protectedChecked = false
      return [] as OsmContext['protectedAreas']
    }),
  ])
  const osm: OsmContext = { ...access, protectedAreas }
  if (!protectedChecked)
    warnings.push('Protected areas could not be checked (OpenStreetMap busy). Verify protection status before planning any harvest here.')
  if (signal.aborted) throw new DOMException('aborted', 'AbortError')
  onProgress?.('Scoring cells')

  const publicRoads = osm.roads.filter((x) => !x.track)
  const nearestOnRoads = (p: LngLat, roads: OsmContext['roads']) => {
    let best = Infinity
    for (const road of roads)
      for (let i = 1; i < road.coords.length; i++) {
        const d = segDist(p, road.coords[i - 1], road.coords[i], kx)
        if (d < best) best = d
      }
    return best
  }

  // Grid aligned on the circle centre.
  const n = Math.ceil(r / CELL_M)
  const dLon = CELL_M / kx
  const dLat = CELL_M / M_PER_DEG_LAT
  const cells: Cell[] = []
  for (let i = -n; i < n; i++)
    for (let j = -n; j < n; j++) {
      const cx = center[0] + (i + 0.5) * dLon
      const cy = center[1] + (j + 0.5) * dLat
      if (haversine(center, [cx, cy]) > r - CELL_M * 0.35) continue
      const w = cx - dLon / 2
      const e = cx + dLon / 2
      const s = cy - dLat / 2
      const nn = cy + dLat / 2

      const forest = landcover ? treeShare(landcover, w, s, e, nn) ?? 0 : 0

      // Slope: central differences on a 4×4 lattice, 120 m baseline.
      const h = 60
      const slopes: number[] = []
      const elevs: number[] = []
      for (let a = 0; a < 4; a++)
        for (let b = 0; b < 4; b++) {
          const px = w + ((a + 0.5) / 4) * dLon
          const py = s + ((b + 0.5) / 4) * dLat
          const zE = elevationAt(dem, 12, px + h / kx, py)
          const zW = elevationAt(dem, 12, px - h / kx, py)
          const zN = elevationAt(dem, 12, px, py + h / M_PER_DEG_LAT)
          const zS = elevationAt(dem, 12, px, py - h / M_PER_DEG_LAT)
          const z0 = elevationAt(dem, 12, px, py)
          if (z0 != null) elevs.push(z0)
          if (zE == null || zW == null || zN == null || zS == null) continue
          const g = Math.hypot((zE - zW) / (2 * h), (zN - zS) / (2 * h))
          slopes.push((Math.atan(g) * 180) / Math.PI)
        }
      const slopeDeg = slopes.length ? slopes.reduce((x, y) => x + y, 0) / slopes.length : 0
      const elevationM = elevs.length ? elevs.reduce((x, y) => x + y, 0) / elevs.length : 0

      const c: LngLat = [cx, cy]
      const skidM = osm.roads.length ? nearestOnRoads(c, osm.roads) : 1500
      const haulKm = osm.sawmills.length
        ? Math.min(...osm.sawmills.map((m) => haversine(c, m.pos))) / 1000
        : (publicRoads.length ? nearestOnRoads(c, publicRoads) : 5000) / 1000 + 25
      const riskHa = loss
        .filter((z) => z.classification !== 'legal' && haversine(c, z.centroid) < 2000)
        .reduce((sum, z) => sum + z.areaHa, 0)
      const pa = osm.protectedAreas.find((p) => p.rings.some((ring) => pointInRing(c, ring)))

      cells.push({
        id: `${i}:${j}`,
        center: c,
        ring: [[w, s], [e, s], [e, nn], [w, nn], [w, s]],
        forest,
        slopeDeg,
        elevationM,
        skidM,
        haulKm,
        riskHa,
        protectedArea: pa?.name ?? null,
        status: pa ? 'protected' : forest < 0.25 ? 'not-forest' : 'scored',
        net: 0,
        score: 0,
        drivers: [],
      })
    }

  const scored = cells.filter((c) => c.status === 'scored')
  const values = scored.map((c) => netValue(c))
  const mean = { forest: 0, slope: 0, skid: 0, haul: 0, risk: 0 }
  for (const v of values) for (const k of Object.keys(mean) as Driver['key'][]) mean[k] += v.parts[k] / values.length
  const nets = values.map((v) => v.net)
  const lo = Math.min(...nets)
  const hi = Math.max(...nets)
  // Score = percentile rank of net value within the area (ties share a rank).
  const sorted = [...nets].sort((a, b) => a - b)
  const rankOf = (v: number) => {
    let i = 0
    while (i < sorted.length && sorted[i] < v) i++
    return sorted.length > 1 ? i / (sorted.length - 1) : 1
  }
  scored.forEach((c, idx) => {
    const v = values[idx]
    c.net = v.net
    c.score = Math.round(rankOf(v.net) * 100)
    c.drivers = (Object.keys(mean) as Driver['key'][])
      .map((k) => ({ key: k, label: DRIVER_LABEL[k], impact: ((v.parts[k] - mean[k]) / (hi - lo || 1)) * 100 }))
      .sort((a, b) => Math.abs(b.impact) - Math.abs(a.impact))
  })
  if (!landcover) warnings.push('The land-cover service did not answer, so forest cover is unknown and no cell could be scored.')
  if (!scored.length) warnings.push('No forested, unprotected cells were found in this area.')
  if (!osm.sawmills.length && osm.roads.length)
    warnings.push('No sawmill is mapped in OpenStreetMap within 30 km; haulage uses distance to a public road plus 25 km.')

  return {
    center,
    radiusKm,
    cells,
    ranked: [...scored].sort((a, b) => b.net - a.net),
    sawmills: osm.sawmills,
    protectedCount: cells.filter((c) => c.status === 'protected').length,
    sources: {
      roads: osm.roads.length,
      protectedAreas: osm.protectedAreas.length,
      demTiles: [...dem.values()].filter(Boolean).length,
      landCover: landcover != null,
    },
    warnings,
  }
}
