import {
  GeoJSONSource,
  Map as MlMap,
  NavigationControl,
  setWorkerUrl,
  type LayerSpecification,
} from 'maplibre-gl'
import 'maplibre-gl/dist/maplibre-gl.css'
// MapLibre resolves its worker relative to its own module URL, which breaks once
// Vite pre-bundles or bundles it. Point it at the worker file explicitly.
import maplibreWorkerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url'
import { useEffect, useRef, useState } from 'react'
import { BASE_STYLE, MARAMURES_CENTER, type GeoLayer } from './layers'

setWorkerUrl(maplibreWorkerUrl)

function collectCoords(value: unknown, out: [number, number][]): void {
  if (!Array.isArray(value)) return
  if (value.length >= 2 && typeof value[0] === 'number' && typeof value[1] === 'number') {
    out.push([value[0], value[1]])
    return
  }
  for (const v of value) collectCoords(v, out)
}

function boundsOf(layers: GeoLayer[]): [[number, number], [number, number]] | null {
  const pts: [number, number][] = []
  for (const l of layers) {
    const data = l.data as { features?: { geometry: { coordinates: unknown } }[] }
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

export default function MapView({
  layers,
  onFeatureClick,
  className = 'map',
}: {
  layers: GeoLayer[]
  onFeatureClick?: (layerId: string, properties: Record<string, unknown>) => void
  className?: string
}) {
  const container = useRef<HTMLDivElement>(null)
  const mapRef = useRef<MlMap | null>(null)
  const clickRef = useRef(onFeatureClick)
  const fitted = useRef(false)
  const [ready, setReady] = useState(false)

  useEffect(() => {
    clickRef.current = onFeatureClick
  }, [onFeatureClick])

  useEffect(() => {
    if (!container.current) return
    const map = new MlMap({
      container: container.current,
      style: BASE_STYLE,
      center: MARAMURES_CENTER,
      zoom: 8,
    })
    map.addControl(new NavigationControl({ showCompass: false }), 'top-right')
    map.on('load', () => setReady(true))
    mapRef.current = map
    return () => {
      setReady(false)
      fitted.current = false
      map.remove()
      mapRef.current = null
    }
  }, [])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !ready) return
    for (const l of layers) {
      const src = map.getSource(l.id) as GeoJSONSource | undefined
      if (src) {
        src.setData(l.data)
        continue
      }
      map.addSource(l.id, { type: 'geojson', data: l.data })
      map.addLayer({
        id: l.id,
        source: l.id,
        type: l.type,
        paint: l.paint,
        layout: l.layout ?? {},
      } as LayerSpecification)
      map.on('click', l.id, (e) => {
        const props = e.features?.[0]?.properties
        if (props) clickRef.current?.(l.id, props)
      })
      map.on('mouseenter', l.id, () => {
        if (clickRef.current) map.getCanvas().style.cursor = 'pointer'
      })
      map.on('mouseleave', l.id, () => {
        map.getCanvas().style.cursor = ''
      })
    }
    const b = boundsOf(layers)
    if (b && !fitted.current) {
      fitted.current = true
      map.fitBounds(b, { padding: 48, maxZoom: 13, duration: 0 })
    }
  }, [layers, ready])

  return <div ref={container} className={className} />
}
