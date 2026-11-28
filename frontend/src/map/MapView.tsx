import { type GeoJSONSource, type LayerSpecification } from 'maplibre-gl'
import { useEffect, useRef } from 'react'
import { boundsOf, type GeoLayer } from './layers'
import { useMap } from './useMap'

export default function MapView({
  layers,
  onFeatureClick,
  className = 'map',
  tone = 'dark',
}: {
  layers: GeoLayer[]
  onFeatureClick?: (layerId: string, properties: Record<string, unknown>) => void
  className?: string
  tone?: 'dark' | 'light'
}) {
  const container = useRef<HTMLDivElement>(null)
  const map = useMap(container, { tone })
  const clickRef = useRef(onFeatureClick)
  const fitted = useRef(false)

  useEffect(() => {
    clickRef.current = onFeatureClick
  }, [onFeatureClick])

  useEffect(() => {
    if (!map) return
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
    const b = boundsOf(layers.map((l) => l.data))
    if (b && !fitted.current) {
      fitted.current = true
      map.fitBounds(b, { padding: 64, maxZoom: 13, duration: 0 })
    }
  }, [layers, map])

  return <div ref={container} className={className} />
}
