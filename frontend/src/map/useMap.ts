import {
  AttributionControl,
  Map as MlMap,
  NavigationControl,
  setWorkerUrl,
  type MapOptions,
} from 'maplibre-gl'
import 'maplibre-gl/dist/maplibre-gl.css'
// MapLibre resolves its worker relative to its own module URL, which breaks once Vite
// pre-bundles or bundles it. Point it at the worker file explicitly.
import maplibreWorkerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url'
import { useEffect, useRef, useState, type RefObject } from 'react'
import { MARAMURES_CENTER } from './layers'
import { opsStyle } from './styles'

setWorkerUrl(maplibreWorkerUrl)

export interface UseMapOptions {
  tone?: 'dark' | 'light'
  center?: [number, number]
  zoom?: number
  /** Embedded maps (landing page) leave the wheel to page scrolling; ctrl/cmd + wheel zooms. */
  embedded?: boolean
  navigation?: boolean
  extra?: Partial<MapOptions>
}

/** Creates a MapLibre map in `container`; returns it once its style has loaded. */
export function useMap(container: RefObject<HTMLDivElement | null>, opts: UseMapOptions = {}) {
  const [map, setMap] = useState<MlMap | null>(null)
  const optsRef = useRef(opts)

  useEffect(() => {
    if (!container.current) return
    const o = optsRef.current
    const m = new MlMap({
      container: container.current,
      style: opsStyle(o.tone ?? 'dark'),
      center: o.center ?? MARAMURES_CENTER,
      zoom: o.zoom ?? 8,
      attributionControl: false,
      cooperativeGestures: o.embedded ?? false,
      ...o.extra,
    })
    m.addControl(new AttributionControl({ compact: true }), 'bottom-right')
    if (o.navigation !== false)
      m.addControl(new NavigationControl({ showCompass: false }), 'top-right')
    m.on('load', () => setMap(m))
    return () => {
      setMap(null)
      m.remove()
    }
  }, [container])

  return map
}
