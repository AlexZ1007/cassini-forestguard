// Illegal-timber detector map: loss zones with annotation flags, and every traced truck leg
// drawn along the real road network (OSRM / OpenStreetMap) as a glowing route.
import { Marker, type GeoJSONSource, type Map as MlMap } from 'maplibre-gl'
import { useEffect, useMemo, useRef } from 'react'
import type { CaseSummary, Feature, FeatureCollection, Journey } from '../api/types'
import { CLASS_COLOR, boundsOf, fc } from '../map/layers'
import { useMap } from '../map/useMap'
import { DASHES, el, flagElement, lineLength, midpoint, pinElement } from './markers'

export interface CaseRoutes {
  caseId: string
  journey: Journey
}

/**
 * Fit padding that keeps zones, flags and routes clear of the floating panels: the alert dock
 * on the right and the metric panels along the bottom (measured, since their height varies).
 */
function fitPadding(map: MlMap, embedded: boolean) {
  const box = map.getContainer()
  const w = box.clientWidth
  // Case page: no panels, only room for the centred pin labels and the flag tab.
  if (box.classList.contains('map')) return { top: 90, bottom: 50, left: 100, right: 110 }
  if (embedded || w < 760) return { top: 150, bottom: 40, left: 40, right: 40 }
  const metrics = box.parentElement?.querySelector<HTMLElement>('.metrics')
  const bottom = metrics && metrics.offsetHeight ? metrics.offsetHeight + 72 : 60
  // Flags rise ~150 px above their zone.
  return { top: 84 + 170, bottom, left: 60, right: 440 }
}

function ensureLayers(map: MlMap) {
  if (map.getSource('loss')) return
  map.addSource('loss', { type: 'geojson', data: fc([]) })
  map.addSource('routes', { type: 'geojson', data: fc([]) })
  map.addSource('zones', { type: 'geojson', data: fc([]) })
  // Centroid dots keep small zones visible when zoomed out (a 3 ha cut is sub-pixel at z7).
  map.addLayer({
    id: 'zone-dot',
    type: 'circle',
    source: 'zones',
    maxzoom: 12,
    paint: {
      'circle-color': CLASS_COLOR as never,
      'circle-radius': ['interpolate', ['linear'], ['sqrt', ['get', 'area_ha']], 1.7, 3, 12, 11],
      'circle-opacity': ['interpolate', ['linear'], ['zoom'], 10, 0.85, 12, 0],
      'circle-stroke-color': '#0c0e0d',
      'circle-stroke-width': 1,
      'circle-stroke-opacity': ['interpolate', ['linear'], ['zoom'], 10, 0.9, 12, 0],
    },
  })
  map.addLayer({
    id: 'loss-fill',
    type: 'fill',
    source: 'loss',
    paint: { 'fill-color': CLASS_COLOR as never, 'fill-opacity': 0.4 },
  })
  map.addLayer({
    id: 'loss-line',
    type: 'line',
    source: 'loss',
    paint: { 'line-color': CLASS_COLOR as never, 'line-width': 2 },
  })
  map.addLayer({
    id: 'route-glow',
    type: 'line',
    source: 'routes',
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': '#ff9d2e', 'line-width': 16, 'line-blur': 12, 'line-opacity': 0.45 },
  })
  map.addLayer({
    id: 'route-core',
    type: 'line',
    source: 'routes',
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': '#ffc35a', 'line-width': 4, 'line-blur': 1 },
  })
  map.addLayer({
    id: 'route-flow',
    type: 'line',
    source: 'routes',
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': '#fff6e0', 'line-width': 1.6, 'line-dasharray': DASHES[0] },
  })
  map.addLayer({
    id: 'route-dim',
    type: 'line',
    source: 'routes',
    filter: ['==', ['get', 'dim'], true],
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': '#0c0e0d', 'line-width': 18, 'line-opacity': 0.55 },
  })
}

/** Above this many cases only flagged ones (trucks traced, or selected) get a flag card. */
const MAX_FLAGS = 12

export default function DetectorMap({
  cases,
  loss,
  routes,
  selected,
  onSelect,
  embedded = false,
  className = 'stage-map',
}: {
  cases: CaseSummary[]
  loss: FeatureCollection | undefined
  routes: CaseRoutes[]
  selected: string | null
  onSelect: (id: string) => void
  embedded?: boolean
  className?: string
}) {
  const container = useRef<HTMLDivElement>(null)
  const map = useMap(container, { tone: 'dark', embedded, zoom: 8.3 })
  const selectRef = useRef(onSelect)
  const fitted = useRef(false)
  useEffect(() => {
    selectRef.current = onSelect
  })

  const routeFeatures = useMemo(
    () =>
      routes.flatMap((r) =>
        r.journey.legs
          .filter((l) => l.path.length > 1)
          .map((l) => ({
            type: 'Feature',
            properties: { case_id: r.caseId, vehicle: l.vehicle_id, dim: selected != null && selected !== r.caseId },
            geometry: { type: 'LineString', coordinates: l.path.map((p) => [p.lon, p.lat]) },
          })),
      ),
    [routes, selected],
  )

  const zoneFeatures = useMemo(
    () =>
      cases.map((c) => ({
        type: 'Feature',
        properties: { case_id: c.id, classification: c.classification, area_ha: c.area_ha },
        geometry: { type: 'Point', coordinates: c.centroid },
      })),
    [cases],
  )
  // Cases that get a flag card (the selected case is added in the marker effect).
  const flagCases = useMemo(
    () => (cases.length > MAX_FLAGS ? cases.filter((c) => c.vehicles > 0) : cases),
    [cases],
  )
  // Routes load after the cases; when no case has trucks there are none to wait for.
  const routesSettled = routes.length > 0 || (cases.length > 0 && cases.every((c) => c.vehicles === 0))

  // Data layers.
  useEffect(() => {
    if (!map) return
    ensureLayers(map)
    ;(map.getSource('loss') as GeoJSONSource).setData((loss ?? fc([])) as never)
    ;(map.getSource('routes') as GeoJSONSource).setData(fc(routeFeatures))
    ;(map.getSource('zones') as GeoJSONSource).setData(fc(zoneFeatures))
    const b = boundsOf([loss ?? fc([]), fc(routeFeatures)])
    if (b && !fitted.current && routesSettled && loss) {
      fitted.current = true
      map.fitBounds(b, { padding: fitPadding(map, embedded), maxZoom: 11, duration: 0 })
      // When the panels leave too little room for the padding to be honoured, pull back
      // until no flagged zone sits under the metric panels.
      const metrics = map.getContainer().parentElement?.querySelector<HTMLElement>('.metrics')
      const box = map.getContainer().getBoundingClientRect()
      const r = metrics?.offsetHeight ? metrics.getBoundingClientRect() : null
      for (let i = 0; r && i < 4; i++) {
        const hidden = flagCases.some((c) => {
          const p = map.project(c.centroid)
          return p.x + box.left > r.left - 20 && p.x + box.left < r.right && p.y + box.top > r.top - 150
        })
        if (!hidden) break
        map.jumpTo({ zoom: map.getZoom() - 0.5, center: map.unproject([map.getCanvas().clientWidth / 2 - 180, map.getCanvas().clientHeight / 2 + 120]) })
      }
    }
  }, [map, loss, routeFeatures, zoneFeatures, routesSettled, embedded, flagCases])

  // Click a zone polygon to select its case.
  useEffect(() => {
    if (!map) return
    const click = (e: { features?: { properties: Record<string, unknown> }[] }) => {
      const id = e.features?.[0]?.properties.case_id
      if (typeof id === 'string') selectRef.current(id)
    }
    const enter = () => (map.getCanvas().style.cursor = 'pointer')
    const leave = () => (map.getCanvas().style.cursor = '')
    for (const layer of ['loss-fill', 'zone-dot']) {
      map.on('click', layer, click)
      map.on('mouseenter', layer, enter)
      map.on('mouseleave', layer, leave)
    }
    return () => {
      for (const layer of ['loss-fill', 'zone-dot']) {
        map.off('click', layer, click)
        map.off('mouseenter', layer, enter)
        map.off('mouseleave', layer, leave)
      }
    }
  }, [map])

  // Flowing dashes along the routes.
  useEffect(() => {
    if (!map) return
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    let step = -1
    const id = window.setInterval(() => {
      const next = Math.floor(performance.now() / 70) % DASHES.length
      if (next === step || !map.getLayer('route-flow')) return
      step = next
      map.setPaintProperty('route-flow', 'line-dasharray', DASHES[step])
    }, 70)
    return () => window.clearInterval(id)
  }, [map])

  // HTML markers: case flags, deposit/border pins and route distance labels.
  useEffect(() => {
    if (!map) return
    const markers: Marker[] = []
    const shown = new Set(flagCases.map((c) => c.id))
    for (const c of cases) {
      if (!shown.has(c.id) && c.id !== selected) continue
      const node = flagElement(c, (id) => selectRef.current(id))
      node.dataset.active = String(selected === c.id)
      markers.push(new Marker({ element: node, anchor: 'bottom-left', offset: [0, 4] }).setLngLat(c.centroid).addTo(map))
    }
    const seen = new Set<string>()
    for (const r of routes) {
      for (const s of r.journey.stops) {
        if (s.kind === 'other') continue
        const key = `${s.lon.toFixed(3)},${s.lat.toFixed(3)}`
        if (seen.has(key)) continue
        seen.add(key)
        markers.push(
          new Marker({ element: pinElement(s.name ?? s.kind, s.kind), anchor: 'bottom', offset: [0, 7] })
            .setLngLat([s.lon, s.lat])
            .addTo(map),
        )
      }
      for (const l of r.journey.legs) {
        if (l.path.length < 2) continue
        const coords = l.path.map((p) => [p.lon, p.lat] as [number, number])
        markers.push(
          new Marker({ element: el('div', 'km-label', `${lineLength(coords).toFixed(1)} km by road`) })
            .setLngLat(midpoint(coords))
            .addTo(map),
        )
      }
    }
    return () => markers.forEach((m) => m.remove())
  }, [map, cases, flagCases, routes, selected])

  // Fly to the selected case.
  useEffect(() => {
    if (!map || !selected) return
    const c = cases.find((x) => x.id === selected)
    const r = routes.find((x) => x.caseId === selected)
    const feats: Feature[] = []
    if (r)
      for (const l of r.journey.legs)
        feats.push({ type: 'Feature', id: null, properties: {}, geometry: { type: 'LineString', coordinates: l.path.map((p) => [p.lon, p.lat]) } })
    if (c) feats.push({ type: 'Feature', id: null, properties: {}, geometry: { type: 'Point', coordinates: c.centroid } })
    const b = boundsOf([fc(feats)])
    if (!b) return
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    map.fitBounds(b, {
      padding: fitPadding(map, embedded),
      maxZoom: 12.5,
      duration: reduce ? 0 : 1600,
    })
  }, [map, selected, cases, routes, embedded])

  return <div ref={container} className={className} />
}
