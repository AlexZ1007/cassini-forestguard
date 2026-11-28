// Places 3D trees where the satellite imagery shows forest canopy, along the journey
// corridor. This is a visual aid only: forest is estimated from pixel colour, not from
// the loss analysis. Trees are never placed inside the risk zone, so the cut stays bare.
import type { Feature } from '../api/types'
import type { ReplayModel } from './model'

export const IMAGERY_TILES =
  'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'

const ZOOM = 14
const MAX_TILES = 60
const STEP_PX = 5 // ≈ 32 m between candidate trees at this latitude
const MAX_TREES = 24000

export interface Tree {
  lon: number
  lat: number
  /** 0..1, varies size and colour. */
  v: number
}

const lonToX = (lon: number, z: number) => ((lon + 180) / 360) * 2 ** z
const latToY = (lat: number, z: number) => {
  const r = (lat * Math.PI) / 180
  return ((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * 2 ** z
}
const xToLon = (x: number, z: number) => (x / 2 ** z) * 360 - 180
const yToLat = (y: number, z: number) => {
  const n = Math.PI - (2 * Math.PI * y) / 2 ** z
  return (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)))
}

function hash(a: number, b: number): number {
  let h = (a * 374761393 + b * 668265263) | 0
  h = Math.imul(h ^ (h >>> 13), 1274126177)
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296
}

/** Tiles touching the journey: every route vertex, stop and the zone, plus a 1-tile margin. */
function corridorTiles(model: ReplayModel, zone: Feature | null): [number, number][] {
  const pts: [number, number][] = model.legs.flatMap((l) => l.coords)
  if (zone) collect(zone.geometry.coordinates, pts)
  const set = new Map<string, [number, number]>()
  const add = (x: number, y: number) => set.set(`${x}/${y}`, [x, y])
  for (const [lon, lat] of pts) {
    const x = Math.floor(lonToX(lon, ZOOM))
    const y = Math.floor(latToY(lat, ZOOM))
    for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) add(x + dx, y + dy)
  }
  // Fill gaps between sparse route vertices.
  for (const l of model.legs)
    for (let i = 1; i < l.coords.length; i++) {
      const [a, b] = [l.coords[i - 1], l.coords[i]]
      const steps = Math.ceil(
        Math.hypot(lonToX(b[0], ZOOM) - lonToX(a[0], ZOOM), latToY(b[1], ZOOM) - latToY(a[1], ZOOM)),
      )
      for (let s = 1; s < steps; s++) {
        const f = s / steps
        add(
          Math.floor(lonToX(a[0] + (b[0] - a[0]) * f, ZOOM)),
          Math.floor(latToY(a[1] + (b[1] - a[1]) * f, ZOOM)),
        )
      }
    }
  return [...set.values()].slice(0, MAX_TILES)
}

function collect(v: unknown, out: [number, number][]) {
  if (!Array.isArray(v)) return
  if (typeof v[0] === 'number') out.push([v[0], v[1] as number])
  else for (const c of v) collect(c, out)
}

function rings(zone: Feature | null): [number, number][][] {
  if (!zone) return []
  const g = zone.geometry
  const c = g.coordinates as [number, number][][] | [number, number][][][]
  if (g.type === 'Polygon') return [(c as [number, number][][])[0]]
  if (g.type === 'MultiPolygon') return (c as [number, number][][][]).map((p) => p[0])
  return []
}

function inRing(lon: number, lat: number, ring: [number, number][]): boolean {
  let inside = false
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i]
    const [xj, yj] = ring[j]
    if (yi > lat !== yj > lat && lon < ((xj - xi) * (lat - yi)) / (yj - yi) + xi) inside = !inside
  }
  return inside
}

/**
 * Forest canopy in summer imagery is dark, green-dominant and textured (crowns + shadows).
 * Meadows in shadow can be as dark but are smooth, so local contrast separates them.
 */
function isCanopy(data: Uint8ClampedArray, width: number, height: number, x: number,
  y: number): boolean {
  const R = 3
  let n = 0
  let sum = 0
  let sum2 = 0
  let sr = 0
  let sg = 0
  let sb = 0
  for (let dy = -R; dy <= R; dy++) {
    const yy = y + dy
    if (yy < 0 || yy >= height) continue
    for (let dx = -R; dx <= R; dx++) {
      const xx = x + dx
      if (xx < 0 || xx >= width) continue
      const i = (yy * width + xx) * 4
      const l = (data[i] + data[i + 1] + data[i + 2]) / 3
      sum += l
      sum2 += l * l
      sr += data[i]
      sg += data[i + 1]
      sb += data[i + 2]
      n++
    }
  }
  const mean = sum / n
  const std = Math.sqrt(Math.max(0, sum2 / n - mean * mean))
  const [r, g, b] = [sr / n, sg / n, sb / n]
  return mean > 14 && mean < 80 && std > 7 && g >= r * 1.02 && g >= b * 0.95
}

async function treesForTile(x: number, y: number, cut: [number, number][][],
  signal: AbortSignal): Promise<Tree[]> {
  const url = IMAGERY_TILES.replace('{z}', String(ZOOM)).replace('{x}', String(x)).replace('{y}', String(y))
  const res = await fetch(url, { signal })
  if (!res.ok) return []
  const bmp = await createImageBitmap(await res.blob())
  const canvas = new OffscreenCanvas(bmp.width, bmp.height)
  const ctx = canvas.getContext('2d', { willReadFrequently: true })
  if (!ctx) return []
  ctx.drawImage(bmp, 0, 0)
  bmp.close()
  const { data, width, height } = ctx.getImageData(0, 0, canvas.width, canvas.height)
  const out: Tree[] = []
  for (let py = 0; py < height; py += STEP_PX)
    for (let px = 0; px < width; px += STEP_PX) {
      const h = hash(x * 4096 + px, y * 4096 + py)
      const sx = Math.min(width - 1, px + Math.floor(h * STEP_PX))
      const sy = Math.min(height - 1, py + Math.floor(hash(sx, py) * STEP_PX))
      if (!isCanopy(data, width, height, sx, sy)) continue
      const lon = xToLon(x + sx / width, ZOOM)
      const lat = yToLat(y + sy / height, ZOOM)
      if (cut.some((r) => inRing(lon, lat, r))) continue
      out.push({ lon, lat, v: h })
    }
  return out
}

export async function loadTrees(model: ReplayModel, zone: Feature | null,
  signal: AbortSignal): Promise<Tree[]> {
  const cut = rings(zone)
  const tiles = corridorTiles(model, zone)
  const results = await Promise.allSettled(tiles.map(([x, y]) => treesForTile(x, y, cut, signal)))
  const trees = results.flatMap((r) => (r.status === 'fulfilled' ? r.value : []))
  if (trees.length <= MAX_TREES) return trees
  // Thin evenly rather than truncating one end of the corridor.
  const keep = MAX_TREES / trees.length
  return trees.filter((t) => t.v < keep)
}
