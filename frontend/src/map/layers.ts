import type { GeoJSONSourceSpecification } from 'maplibre-gl'

export const MARAMURES_CENTER: [number, number] = [23.95, 47.75]

export type GeoData = Exclude<GeoJSONSourceSpecification['data'], string>

export interface GeoLayer {
  id: string
  data: GeoData
  type: 'fill' | 'line' | 'circle'
  paint: Record<string, unknown>
  layout?: Record<string, unknown>
}

/** Classification palette, shared by maps and CSS (see --illegal / --partial / --legal). */
export const CLASS_HEX = { illegal: '#ff5a4f', partial: '#f5a524', legal: '#2fd07a' } as const

export const CLASS_COLOR = ['match', ['get', 'classification'], 'illegal', CLASS_HEX.illegal,
  'partial', CLASS_HEX.partial, 'legal', CLASS_HEX.legal, '#8a948f'] as const

export const fc = (features: unknown[]) =>
  ({ type: 'FeatureCollection', features }) as unknown as GeoData

function collectCoords(value: unknown, out: [number, number][]): void {
  if (!Array.isArray(value)) return
  if (value.length >= 2 && typeof value[0] === 'number' && typeof value[1] === 'number') {
    out.push([value[0], value[1]])
    return
  }
  for (const v of value) collectCoords(v, out)
}

export function boundsOf(datas: unknown[]): [[number, number], [number, number]] | null {
  const pts: [number, number][] = []
  for (const d of datas) {
    const data = d as { features?: { geometry: { coordinates: unknown } }[] }
    for (const f of data.features ?? []) collectCoords(f.geometry.coordinates, pts)
  }
  if (pts.length === 0) return null
  const lons = pts.map((p) => p[0])
  const lats = pts.map((p) => p[1])
  return [
    [Math.min(...lons), Math.min(...lats)],
    [Math.max(...lons), Math.max(...lats)],
  ]
}
