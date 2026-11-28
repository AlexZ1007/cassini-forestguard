// Base map styles. Everything here is keyless open data:
//  - imagery: Esri World Imagery
//  - roads, water, places: OpenStreetMap via OpenFreeMap vector tiles
//  - relief: Mapzen / AWS Terrarium elevation tiles
import type { StyleSpecification } from 'maplibre-gl'

export const IMAGERY_TILES =
  'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'
export const TERRAIN_TILES =
  'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png'
const OSM_VECTOR = 'https://tiles.openfreemap.org/planet'
const GLYPHS = 'https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf'

const ATTRIBUTION =
  'Imagery © Esri, Maxar · Roads © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> · OpenFreeMap'

type Tone = 'dark' | 'light'

/**
 * Satellite imagery graded for an operations screen, with hillshade relief and the OSM road
 * network drawn on top so routes can be read against real roads.
 */
export function opsStyle(tone: Tone = 'dark'): StyleSpecification {
  const dark = tone === 'dark'
  return {
    version: 8,
    glyphs: GLYPHS,
    sources: {
      imagery: {
        type: 'raster',
        tiles: [IMAGERY_TILES],
        tileSize: 256,
        maxzoom: 18,
        attribution: ATTRIBUTION,
      },
      dem: {
        type: 'raster-dem',
        tiles: [TERRAIN_TILES],
        encoding: 'terrarium',
        tileSize: 256,
        maxzoom: 12,
      },
      osm: { type: 'vector', url: OSM_VECTOR },
    },
    layers: [
      { id: 'bg', type: 'background', paint: { 'background-color': dark ? '#0d0f0e' : '#e8ece8' } },
      {
        id: 'imagery',
        type: 'raster',
        source: 'imagery',
        paint: dark
          ? {
              'raster-saturation': -0.82,
              'raster-brightness-max': 0.62,
              'raster-contrast': 0.18,
              'raster-fade-duration': 120,
            }
          : {
              'raster-saturation': 0.12,
              'raster-contrast': 0.08,
              'raster-fade-duration': 120,
            },
      },
      {
        id: 'hillshade',
        type: 'hillshade',
        source: 'dem',
        paint: {
          'hillshade-exaggeration': dark ? 0.55 : 0.3,
          'hillshade-shadow-color': dark ? '#000000' : '#3b4a3f',
          'hillshade-highlight-color': dark ? '#ffffff' : '#ffffff',
          'hillshade-accent-color': '#000000',
        },
      },
      {
        id: 'water',
        type: 'fill',
        source: 'osm',
        'source-layer': 'water',
        paint: { 'fill-color': dark ? '#0f1c24' : '#9cb9c6', 'fill-opacity': 0.65 },
      },
      {
        id: 'roads-minor',
        type: 'line',
        source: 'osm',
        'source-layer': 'transportation',
        minzoom: 10,
        filter: ['in', ['get', 'class'], ['literal', ['minor', 'service', 'track']]],
        layout: { 'line-join': 'round', 'line-cap': 'round' },
        paint: {
          'line-color': dark ? '#d8dcd9' : '#ffffff',
          'line-opacity': dark ? 0.22 : 0.55,
          'line-width': ['interpolate', ['linear'], ['zoom'], 10, 0.4, 15, 1.4],
          'line-dasharray': [2, 2],
        },
      },
      {
        id: 'roads-major',
        type: 'line',
        source: 'osm',
        'source-layer': 'transportation',
        filter: [
          'in',
          ['get', 'class'],
          ['literal', ['motorway', 'trunk', 'primary', 'secondary', 'tertiary']],
        ],
        layout: { 'line-join': 'round', 'line-cap': 'round' },
        paint: {
          'line-color': dark ? '#e9ece9' : '#ffffff',
          'line-opacity': dark ? 0.42 : 0.8,
          'line-width': ['interpolate', ['linear'], ['zoom'], 7, 0.5, 12, 1.6, 16, 4],
        },
      },
      {
        id: 'places',
        type: 'symbol',
        source: 'osm',
        'source-layer': 'place',
        filter: ['in', ['get', 'class'], ['literal', ['city', 'town', 'village']]],
        minzoom: 8,
        layout: {
          'text-field': ['get', 'name'],
          'text-font': ['Noto Sans Regular'],
          'text-size': ['match', ['get', 'class'], 'city', 13, 'town', 12, 10.5],
          'text-letter-spacing': 0.04,
        },
        paint: {
          'text-color': dark ? '#c9cfcb' : '#1d2620',
          'text-halo-color': dark ? '#0d0f0e' : '#ffffff',
          'text-halo-width': 1.2,
        },
      },
    ],
  }
}
