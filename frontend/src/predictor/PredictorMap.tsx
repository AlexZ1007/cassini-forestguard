// Predictor map: pick a point, the area around it is scored in 500 m cells. The area is
// marked up like a survey plate (orange boundary, everything outside dimmed) and the best
// zones are ranked on the map.
import { Marker, Popup, type GeoJSONSource, type Map as MlMap, type MapMouseEvent } from 'maplibre-gl'
import { useEffect, useRef } from 'react'
import { fc } from '../map/layers'
import { useMap } from '../map/useMap'
import { circleRing, type LngLat } from './engine'
import type { PredictorState } from './usePredictor'

const TOP_N = 5

const scoreColor = [
  'interpolate',
  ['linear'],
  ['get', 'score'],
  0,
  '#26302b',
  40,
  '#6e7d3a',
  75,
  '#d9b43d',
  100,
  '#ff9f1c',
] as const

function ensureLayers(map: MlMap) {
  if (map.getSource('sel')) return
  // Zone markup look: imagery in colour, everything outside the area dimmed by the mask.
  if (map.getLayer('imagery')) {
    map.setPaintProperty('imagery', 'raster-saturation', -0.15)
    map.setPaintProperty('imagery', 'raster-brightness-max', 0.9)
  }
  if (map.getLayer('hillshade')) map.setPaintProperty('hillshade', 'hillshade-exaggeration', 0.25)
  for (const id of ['mask', 'sel', 'cells', 'haul']) map.addSource(id, { type: 'geojson', data: fc([]) })
  map.addLayer({ id: 'mask', type: 'fill', source: 'mask', paint: { 'fill-color': '#0a0c0b', 'fill-opacity': 0.68 } })
  map.addLayer({
    id: 'cells-fill',
    type: 'fill',
    source: 'cells',
    filter: ['==', ['get', 'status'], 'scored'],
    paint: { 'fill-color': scoreColor as never, 'fill-opacity': ['case', ['get', 'top'], 0.7, 0.45] },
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
}: {
  state: PredictorState
  embedded?: boolean
  className?: string
  initialZoom?: number
}) {
  const container = useRef<HTMLDivElement>(null)
  const map = useMap(container, {
    tone: 'dark',
    embedded,
    center: state.center ?? undefined,
    zoom: initialZoom ?? (state.center ? 11 : 8.5),
  })
  const stateRef = useRef(state)
  useEffect(() => {
    stateRef.current = state
  })

  // Click: select a scored cell inside the area, otherwise analyse a new area there.
  useEffect(() => {
    if (!map) return
    ensureLayers(map)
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
    ensureLayers(map)
    const ring = circleRing(state.center, state.radiusKm)
    ;(map.getSource('sel') as GeoJSONSource).setData(
      fc([{ type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: ring } }]),
    )
    ;(map.getSource('mask') as GeoJSONSource).setData(
      fc([{ type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [WORLD, [...ring].reverse()] } }]),
    )
    const lons = ring.map((p) => p[0])
    const lats = ring.map((p) => p[1])
    const w = map.getContainer().clientWidth
    map.fitBounds(
      [
        [Math.min(...lons), Math.min(...lats)],
        [Math.max(...lons), Math.max(...lats)],
      ],
      {
        padding: embedded || w < 760 ? 32 : { top: 110, bottom: 60, left: 60, right: 460 },
        duration: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 1200,
      },
    )
  }, [map, state.center, state.radiusKm, embedded])

  // Cells, ranks, haul route.
  const { analysis, selected, haul } = state
  useEffect(() => {
    if (!map) return
    ensureLayers(map)
    const top = new Map((analysis?.ranked ?? []).slice(0, TOP_N).map((c, i) => [c.id, i + 1]))
    ;(map.getSource('cells') as GeoJSONSource).setData(
      fc(
        (analysis?.cells ?? [])
          .filter((c) => c.status !== 'not-forest')
          .map((c) => ({
            type: 'Feature',
            properties: {
              id: c.id,
              score: c.score,
              status: c.status,
              forest: c.forest,
              slope: c.slopeDeg,
              protectedArea: c.protectedArea,
              top: top.has(c.id),
              selected: c.id === selected?.id,
            },
            geometry: { type: 'Polygon', coordinates: [c.ring] },
          })),
      ),
    )
    ;(map.getSource('haul') as GeoJSONSource).setData(
      fc(haul ? [{ type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: haul.road.coords } }] : []),
    )
    const markers: Marker[] = []
    for (const c of analysis?.ranked.slice(0, TOP_N) ?? [])
      markers.push(new Marker({ element: rankMarker(top.get(c.id)!) }).setLngLat(c.center).addTo(map))
    if (haul)
      markers.push(
        new Marker({ element: sawmillMarker(haul.sawmill.name), anchor: 'bottom', offset: [0, 7] })
          .setLngLat(haul.sawmill.pos)
          .addTo(map),
      )
    return () => markers.forEach((m) => m.remove())
  }, [map, analysis, selected, haul])

  return <div ref={container} className={className} />
}
