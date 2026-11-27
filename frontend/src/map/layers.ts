import type { GeoJSONSourceSpecification } from 'maplibre-gl'

export const BASE_STYLE = 'https://tiles.openfreemap.org/styles/liberty'
export const MARAMURES_CENTER: [number, number] = [23.95, 47.75]

export type GeoData = Exclude<GeoJSONSourceSpecification['data'], string>

export interface GeoLayer {
  id: string
  data: GeoData
  type: 'fill' | 'line' | 'circle'
  paint: Record<string, unknown>
  layout?: Record<string, unknown>
}

export const CLASS_COLOR = ['match', ['get', 'classification'], 'illegal', '#d62828', 'partial',
  '#f4a300', 'legal', '#2e9e4f', '#888888'] as const
