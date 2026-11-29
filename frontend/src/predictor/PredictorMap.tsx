// Predictor map: pick a point, the area around it is scored in 500 m cells. The area is
// marked up like a survey plate (orange boundary, everything outside dimmed) and the best
// zones are ranked on the map.
import { Marker, Popup, type GeoJSONSource, type Map as MlMap, type MapMouseEvent, type StyleSpecification } from 'maplibre-gl'
import { useEffect, useRef, useState } from 'react'
import { fc } from '../map/layers'
import { opsStyle } from '../map/styles'
import { useMap } from '../map/useMap'
import { circleRing, type LngLat } from './engine'
import type { Analysis } from './engine'
import type { PredictorState } from './usePredictor'

const TOP_N = 5
/** Demo only: how long the scanned cells take to appear, centre outwards. */
export const REVEAL_MS = 2800

/** Base filters of the cell layers; the reveal ANDs an `order <= progress` test onto each. */
const CELL_FILTERS: Record<string, unknown> = {
  'cells-fill': ['==', ['get', 'status'], 'scored'],
  'cells-protected': ['==', ['get', 'status'], 'protected'],
  'cells-protected-line': ['==', ['get', 'status'], 'protected'],
  'cells-grid': ['==', ['get', 'status'], 'scored'],
  'cells-top': ['get', 'top'],
  'cells-selected': ['get', 'selected'],
}

/** Shows only cells whose `order` is <= p (0..1); null shows them all. */
function applyReveal(map: MlMap, p: number | null) {
  for (const [id, base] of Object.entries(CELL_FILTERS))
    if (map.getLayer(id)) map.setFilter(id, (p == null ? base : ['all', base, ['<=', ['get', 'order'], p]]) as never)
}

/** Demo opening view: Sentinel-2 land cover (trees, crops, rangeland as greens; everything else transparent). */
const VEG_RULE = JSON.stringify({
  rasterFunction: 'Colormap',
  rasterFunctionArguments: {
    Colormap: [
      [2, 40, 160, 70],
      [4, 90, 190, 120],
      [5, 170, 200, 70],
      [11, 140, 190, 90],
    ],
  },
  variableName: 'Raster',
})
const VEG_TILES =
  'https://ic.imagery1.arcgis.com/arcgis/rest/services/Sentinel2_10m_LandCover/ImageServer/exportImage' +
  `?bbox={bbox-epsg-3857}&bboxSR=3857&imageSR=3857&size=256,256&format=png32&transparent=true&f=image&renderingRule=${encodeURIComponent(VEG_RULE)}`
/** Faint vegetation tint under the dimmed map, constant through the demo (no fade, no switch). */
const VEG_OPACITY = 0.1
const DIM = { 'fill-color': '#0a0c0b', 'fill-opacity': 0.68 } as const

/**
 * The ops style with the predictor's look baked in (colour imagery, soft relief and, in the demo,
 * the vegetation layer), so the map's first frame is already the final one instead of switching
 * after load.
 */
function predictorStyle(demo: boolean): StyleSpecification {
  const base = opsStyle('dark')
  const layers = base.layers.map((l) => {
    if (l.id === 'imagery' && l.type === 'raster')
      return { ...l, paint: { ...l.paint, 'raster-saturation': -0.15, 'raster-brightness-max': 0.9 } }
    if (l.id === 'hillshade' && l.type === 'hillshade') return { ...l, paint: { ...l.paint, 'hillshade-exaggeration': 0.25 } }
    return l
  })
  if (!demo) return { ...base, layers }
  const at = layers.findIndex((l) => l.id === 'hillshade') + 1
  layers.splice(at, 0, {
    id: 'veg',
    type: 'raster',
    source: 'veg',
    paint: { 'raster-opacity': VEG_OPACITY, 'raster-fade-duration': 0 },
  })
  // The whole map starts dimmed like the area mask, so selecting the area only lifts the circle.
  layers.push({ id: 'dim', type: 'fill', source: 'dim', paint: DIM })
  return {
    ...base,
    sources: {
      ...base.sources,
      dim: { type: 'geojson', data: { type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [WORLD] } } },
      veg: { type: 'raster', tiles: [VEG_TILES], tileSize: 256, maxzoom: 14, attribution: 'Land cover © Esri, Impact Observatory' },
    },
    layers,
  }
}

/** Stable 0..1 jitter from a cell id. */
function jitter(id: string) {
  let h = 2166136261
  for (let i = 0; i < id.length; i++) h = Math.imul(h ^ id.charCodeAt(i), 16777619)
  return ((h >>> 0) % 1000) / 1000
}

const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches

/** Colour ramp over the cell `value` property: heuristic score (0..100) or profit RON/m³ (P50). */
const colorRamp = (lo: number, hi: number) => {
  const span = hi > lo ? hi - lo : 1
  return [
    'interpolate',
    ['linear'],
    ['get', 'value'],
    lo,
    '#26302b',
    lo + span * 0.4,
    '#6e7d3a',
    lo + span * 0.75,
    '#d9b43d',
    lo + span,
    '#ff9f1c',
  ] as const
}

function ensureLayers(map: MlMap, demo = false) {
  if (map.getSource('sel')) return
  // Zone markup look: imagery in colour, everything outside the area dimmed by the mask.
  if (map.getLayer('imagery')) {
    map.setPaintProperty('imagery', 'raster-saturation', -0.15)
    map.setPaintProperty('imagery', 'raster-brightness-max', 0.9)
  }
  if (map.getLayer('hillshade')) map.setPaintProperty('hillshade', 'hillshade-exaggeration', 0.25)
  for (const id of ['mask', 'sel', 'cells', 'haul']) map.addSource(id, { type: 'geojson', data: fc([]) })
  if (demo && !map.getSource('veg')) {
    map.addSource('veg', { type: 'raster', tiles: [VEG_TILES], tileSize: 256, maxzoom: 14, attribution: 'Land cover © Esri, Impact Observatory' })
    map.addLayer({
      id: 'veg',
      type: 'raster',
      source: 'veg',
      paint: { 'raster-opacity': VEG_OPACITY, 'raster-fade-duration': 200 },
    })
  }
  map.addLayer({ id: 'mask', type: 'fill', source: 'mask', paint: DIM })
  map.addLayer({
    id: 'cells-fill',
    type: 'fill',
    source: 'cells',
    filter: ['==', ['get', 'status'], 'scored'],
    paint: { 'fill-color': colorRamp(0, 100) as never, 'fill-opacity': ['case', ['get', 'top'], 0.7, 0.45] },
  })
  map.addLayer({
    id: 'cells-protected',
    type: 'fill',
    source: 'cells',
    filter: ['==', ['get', 'status'], 'protected'],
    paint: { 'fill-color': '#5aa9ff', 'fill-opacity': 0.16 },
  })
  map.addLayer({
    id: 'cells-protected-line',
    type: 'line',
    source: 'cells',
    filter: ['==', ['get', 'status'], 'protected'],
    paint: { 'line-color': '#5aa9ff', 'line-opacity': 0.45, 'line-width': 0.8, 'line-dasharray': [2, 2] },
  })
  map.addLayer({
    id: 'cells-grid',
    type: 'line',
    source: 'cells',
    filter: ['==', ['get', 'status'], 'scored'],
    paint: { 'line-color': '#000', 'line-opacity': 0.35, 'line-width': 0.6 },
  })
  map.addLayer({
    id: 'cells-top',
    type: 'line',
    source: 'cells',
    filter: ['get', 'top'],
    paint: { 'line-color': '#ffb347', 'line-width': 2 },
  })
  map.addLayer({
    id: 'cells-selected',
    type: 'line',
    source: 'cells',
    filter: ['get', 'selected'],
    paint: { 'line-color': '#ffffff', 'line-width': 3 },
  })
  map.addLayer({
    id: 'haul-glow',
    type: 'line',
    source: 'haul',
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': '#ff9d2e', 'line-width': 14, 'line-blur': 10, 'line-opacity': 0.45 },
  })
  map.addLayer({
    id: 'haul-core',
    type: 'line',
    source: 'haul',
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': '#ffc35a', 'line-width': 3.5 },
  })
  map.addLayer({
    id: 'sel-glow',
    type: 'line',
    source: 'sel',
    paint: { 'line-color': '#ff9f1c', 'line-width': 12, 'line-blur': 10, 'line-opacity': 0.4 },
  })
  map.addLayer({ id: 'sel-line', type: 'line', source: 'sel', paint: { 'line-color': '#ff9f1c', 'line-width': 2.5 } })
}

const WORLD: LngLat[] = [
  [-180, -85],
  [180, -85],
  [180, 85],
  [-180, 85],
  [-180, -85],
]

function rankMarker(rank: number) {
  const e = document.createElement('div')
  e.className = 'zone-rank'
  e.style.pointerEvents = 'none'
  e.style.width = '24px'
  e.style.height = '24px'
  e.style.fontSize = '0.9rem'
  e.textContent = String(rank)
  return e
}

function sawmillMarker(name: string) {
  const e = document.createElement('div')
  e.className = 'pin'
  const label = document.createElement('div')
  label.className = 'pin-label'
  label.textContent = name
  const dot = document.createElement('div')
  dot.className = 'pin-dot'
  e.append(label, dot)
  return e
}

export default function PredictorMap({
  state,
  embedded = false,
  className = 'stage-map',
  initialZoom,
  initialView,
  framePadding,
  demo = false,
  showRanks = true,
  onMap,
}: {
  state: PredictorState
  embedded?: boolean
  className?: string
  initialZoom?: number
  /** Start view when no area is selected yet. */
  initialView?: { center: LngLat; zoom: number }
  /** Padding used to frame the area on wide screens (default leaves room for the dock). */
  framePadding?: { top: number; bottom: number; left: number; right: number }
  /** Demo mode: cells are revealed in a wave, no sawmill-style pins; rank markers appear after the reveal. */
  demo?: boolean
  /** Demo: rank markers 1–5 stay hidden until the script reaches the best-zone step. */
  showRanks?: boolean
  /** Hands the MapLibre map to the caller (the demo script moves the camera). */
  onMap?: (map: MlMap) => void
}) {
  const container = useRef<HTMLDivElement>(null)
  const map = useMap(container, {
    tone: 'dark',
    embedded,
    center: state.center ?? initialView?.center,
    zoom: initialZoom ?? (state.center ? 11 : (initialView?.zoom ?? 8.5)),
    extra: { style: predictorStyle(demo) },
  })
  // Demo: keep the map hidden until its first frame is fully drawn (all tiles in), then fade it
  // in, so the opening never shows half-loaded tiles. Capped so a slow tile server can't stall it.
  const [ready, setReady] = useState(!demo)
  useEffect(() => {
    if (!map || ready) return
    if (map.loaded() && map.areTilesLoaded()) return setReady(true)
    const done = () => setReady(true)
    map.once('idle', done)
    const id = window.setTimeout(done, 6000)
    return () => {
      map.off('idle', done)
      window.clearTimeout(id)
    }
  }, [map, ready])
  const stateRef = useRef(state)
  useEffect(() => {
    stateRef.current = state
  })

  useEffect(() => {
    if (map && ready) onMap?.(map)
  }, [map, ready, onMap])

  // Click: select a scored cell inside the area, otherwise analyse a new area there.
  useEffect(() => {
    if (!map) return
    ensureLayers(map, demo)
    map.getCanvas().style.cursor = 'crosshair'
    const onClick = (e: MapMouseEvent) => {
      const s = stateRef.current
      const hit = map.queryRenderedFeatures(e.point, { layers: ['cells-fill'] })[0]
      if (hit && s.status.kind !== 'running') {
        s.select(String(hit.properties.id))
        return
      }
      s.run([e.lngLat.lng, e.lngLat.lat], s.radiusKm)
    }
    const popup = new Popup({ closeButton: false, closeOnClick: false, offset: 10, className: 'cell-tip' })
    const onMove = (e: MapMouseEvent) => {
      const hit = map.queryRenderedFeatures(e.point, { layers: ['cells-fill', 'cells-protected'] })[0]
      if (!hit) {
        popup.remove()
        map.getCanvas().style.cursor = 'crosshair'
        return
      }
      map.getCanvas().style.cursor = 'pointer'
      const p = hit.properties
      const text =
        p.status === 'protected'
          ? `Protected: ${p.protectedArea}`
          : p.modelled
            ? `${Math.round(Number(p.profit))} RON/m³ profit (P50) · forest ${Math.round(Number(p.forest) * 100)}% · slope ${Number(p.slope).toFixed(0)}°`
            : p.scanned
              ? `Not scored by the cost model · forest ${Math.round(Number(p.forest) * 100)}%`
              : `Score ${p.score} · forest ${Math.round(Number(p.forest) * 100)}% · slope ${Number(p.slope).toFixed(0)}°`
      popup.setLngLat(e.lngLat).setText(text).addTo(map)
    }
    const onLeave = () => popup.remove()
    map.on('click', onClick)
    map.on('mousemove', onMove)
    map.getCanvas().addEventListener('mouseleave', onLeave)
    return () => {
      map.off('click', onClick)
      map.off('mousemove', onMove)
      map.getCanvas().removeEventListener('mouseleave', onLeave)
      popup.remove()
    }
  }, [map])

  // Selection boundary + mask; frame the area.
  useEffect(() => {
    if (!map || !state.center) return
    ensureLayers(map, demo)
    const ring = circleRing(state.center, state.radiusKm)
    ;(map.getSource('sel') as GeoJSONSource).setData(
      fc([{ type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: ring } }]),
    )
    ;(map.getSource('mask') as GeoJSONSource).setData(
      fc([{ type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [WORLD, [...ring].reverse()] } }]),
    )
    // Demo: the full-map dim hands over to the area mask in the same frame.
    if (map.getLayer('dim')) map.setLayoutProperty('dim', 'visibility', 'none')
    const lons = ring.map((p) => p[0])
    const lats = ring.map((p) => p[1])
    const w = map.getContainer().clientWidth
    map.fitBounds(
      [
        [Math.min(...lons), Math.min(...lats)],
        [Math.max(...lons), Math.max(...lats)],
      ],
      {
        padding: embedded || w < 760 ? 32 : (framePadding ?? { top: 110, bottom: 60, left: 60, right: 460 }),
        duration: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 1200,
      },
    )
  }, [map, state.center, state.radiusKm, embedded, framePadding])

  // Searched locality marker.
  const { place } = state
  useEffect(() => {
    if (!map || !place || demo) return
    const m = new Marker({ element: sawmillMarker(place.label), anchor: 'bottom', offset: [0, 7] }).setLngLat(place.pos).addTo(map)
    return () => {
      m.remove()
    }
  }, [map, place, demo])

  // Cells, ranks, haul route.
  const { analysis, selected, haul } = state
  useEffect(() => {
    if (!map) return
    ensureLayers(map, demo)
    const top = new Map((analysis?.ranked ?? []).slice(0, TOP_N).map((c, i) => [c.id, i + 1]))
    // Colour by modelled profit per m³ (P50) when the cost model answered, else by heuristic score.
    const profits = (analysis?.ranked ?? []).map((c) => c.model?.profit_ron_m3?.p50).filter((v): v is number => v != null)
    const modelled = !!analysis?.scan && profits.length > 0
    const lo = modelled ? Math.min(...profits) : 0
    const hi = modelled ? Math.max(...profits) : 100
    map.setPaintProperty('cells-fill', 'fill-color', colorRamp(lo, hi) as never)
    // Reveal order: distance from the area centre (0..~0.88) plus a little jitter.
    const dist = (c: { center: LngLat }) => Math.hypot(c.center[0] - cx, (c.center[1] - cy) * 1.4)
    const cx = state.center?.[0] ?? 0
    const cy = state.center?.[1] ?? 0
    const maxD = Math.max(1e-9, ...(analysis?.cells ?? []).map(dist))
    const order = (c: { id: string; center: LngLat }) => Math.min(1, (dist(c) / maxD) * 0.86 + jitter(c.id) * 0.14)
    ;(map.getSource('cells') as GeoJSONSource).setData(
      fc(
        (analysis?.cells ?? [])
          .filter((c) => c.status !== 'not-forest')
          .map((c) => ({
            type: 'Feature',
            properties: {
              id: c.id,
              score: c.score,
              value: modelled ? (c.model?.profit_ron_m3?.p50 ?? lo) : c.score,
              modelled: !!c.model,
              profit: c.model?.profit_ron_m3?.p50 ?? null,
              scanned: modelled,
              status: c.status,
              forest: c.forest,
              slope: c.slopeDeg,
              protectedArea: c.protectedArea,
              order: order(c),
              top: top.has(c.id),
              selected: c.id === selected?.id,
            },
            geometry: { type: 'Polygon', coordinates: [c.ring] },
          })),
      ),
    )
    ;(map.getSource('haul') as GeoJSONSource).setData(
      fc(haul && !demo ? [{ type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: haul.road.coords } }] : []),
    )
  }, [map, analysis, selected, haul, state.center])

  // Demo: reveal the cells as a wave from the centre outwards (one rAF counter, filters only).
  const [revealedFor, setRevealedFor] = useState<Analysis | null>(null)
  useEffect(() => {
    if (!map) return
    ensureLayers(map, demo)
    if (!demo || !analysis || reduced()) {
      applyReveal(map, null)
      setRevealedFor(analysis)
      return
    }
    applyReveal(map, 0)
    const t0 = performance.now()
    let raf = 0
    const tick = (now: number) => {
      const t = Math.min(1, (now - t0) / REVEAL_MS)
      if (t >= 1) {
        applyReveal(map, null)
        setRevealedFor(analysis)
        return
      }
      const e = t * t * (3 - 2 * t) // ease in-out
      applyReveal(map, e * 1.02)
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [map, analysis, demo])

  // Rank markers (after the reveal in demo mode) and the haul sawmill pin (not in demo mode).
  useEffect(() => {
    if (!map || !analysis || (demo && (revealedFor !== analysis || !showRanks))) return
    const markers: Marker[] = []
    for (const [i, c] of analysis.ranked.slice(0, TOP_N).entries()) {
      const el = rankMarker(i + 1)
      if (demo) {
        el.classList.add('pop')
        el.style.animationDelay = `${i * 140}ms`
      }
      markers.push(new Marker({ element: el }).setLngLat(c.center).addTo(map))
    }
    if (haul && !demo)
      markers.push(
        new Marker({ element: sawmillMarker(haul.sawmill.name), anchor: 'bottom', offset: [0, 7] })
          .setLngLat(haul.sawmill.pos)
          .addTo(map),
      )
    return () => markers.forEach((m) => m.remove())
  }, [map, analysis, haul, demo, revealedFor, showRanks])

  return <div ref={container} className={demo ? `${className} pred-map-fade${ready ? ' ready' : ''}` : className} />
}
