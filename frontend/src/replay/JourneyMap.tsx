// 3D map for the journey step of the replay (F2.e): satellite imagery draped on MapLibre
// terrain, with deck.gl (interleaved MapboxOverlay) drawing the low-poly trucks, trees,
// trails, deposits and border.
//
// Performance notes: replay time comes from a Clock (no React render per frame); all
// geometry that does not depend on time is computed once per terrain update and kept as
// stable arrays, so deck.gl only re-uploads the handful of moving objects each frame; and
// the frame loop skips work entirely when nothing changed.
import { MapboxOverlay } from '@deck.gl/mapbox'
import { ColumnLayer, PathLayer, ScatterplotLayer, TextLayer } from '@deck.gl/layers'
import { SimpleMeshLayer } from '@deck.gl/mesh-layers'
import {
  Map as MlMap,
  NavigationControl,
  setWorkerUrl,
  type GeoJSONSourceSpecification,
  type IControl,
  type StyleSpecification,
} from 'maplibre-gl'
import 'maplibre-gl/dist/maplibre-gl.css'
import maplibreWorkerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { Feature, Journey } from '../api/types'
import { MARAMURES_CENTER } from '../map/layers'
import type { Clock } from './clock'
import { logTruckMesh, treeMesh, type MeshData } from './meshes'
import { vehiclePoses, type ReplayLeg, type ReplayModel } from './model'
import { IMAGERY_TILES, loadTrees, type Tree } from './vegetation'

setWorkerUrl(maplibreWorkerUrl)

// Public AWS terrain tiles (Terrarium encoding), no key needed.
const TERRAIN_TILES = 'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png'
const EXAGGERATION = 1.5
// Lift lines/markers a little so the coarse terrain mesh does not swallow them.
const LIFT = 20
const TRAIL_SECONDS = 4 * 3600
const TRAIL_CHUNKS = 8
const TREES_MIN_ZOOM = 11
const OVERVIEW_CAMERA = { padding: 90, pitch: 62, bearing: -20, duration: 0 }

type Rgb = [number, number, number]
type Pos3 = [number, number, number]

const DEPOSIT_COLOR: Rgb = [167, 105, 255]
const BORDER_COLOR: Rgb = [255, 176, 32]
const HANDOFF_COLOR: Rgb = [34, 211, 238]

const SATELLITE_STYLE: StyleSpecification = {
  version: 8,
  sources: {
    satellite: {
      type: 'raster',
      tiles: [IMAGERY_TILES],
      tileSize: 256,
      maxzoom: 18,
      attribution: 'Imagery © Esri, Maxar, Earthstar Geographics',
    },
    dem: {
      type: 'raster-dem',
      tiles: [TERRAIN_TILES],
      encoding: 'terrarium',
      tileSize: 256,
      maxzoom: 13,
      attribution: 'Terrain: Mapzen / AWS Open Data',
    },
  },
  layers: [
    {
      id: 'satellite',
      type: 'raster',
      source: 'satellite',
      paint: { 'raster-saturation': 0.15, 'raster-contrast': 0.08, 'raster-fade-duration': 150 },
    },
  ],
  terrain: { source: 'dem', exaggeration: EXAGGERATION },
  sky: {
    'sky-color': '#7fb2e5',
    'horizon-color': '#d6e6f2',
    'fog-color': '#dce7ee',
    'sky-horizon-blend': 0.6,
    'horizon-fog-blend': 0.6,
    'fog-ground-blend': 0.85,
  },
}

export interface CameraRequest {
  kind: 'overview' | 'follow'
  seq: number
}

export interface JourneyMapProps {
  model: ReplayModel
  journey: Journey
  zone: Feature | null
  clock: Clock
  follow: boolean
  camera: CameraRequest
  showTrees: boolean
  onTreesLoaded?: (count: number) => void
}

interface Static {
  legs: (ReplayLeg & { path: Pos3[]; z: number[] })[]
  deposits: { pos: Pos3; name: string }[]
  others: { pos: Pos3 }[]
  borders: { pos: Pos3; name: string; t: number }[]
  handoffs: { pos: Pos3; t: number }[]
  trees: { pos: Pos3; color: Rgb; scale: Pos3; yaw: number }[]
  labels: { pos: Pos3; text: string; color: Rgb }[]
  charset: string
}

export default function JourneyMap(props: JourneyMapProps) {
  const { model, journey, zone, clock, showTrees } = props
  const container = useRef<HTMLDivElement>(null)
  const mapRef = useRef<MlMap | null>(null)
  const overlayRef = useRef<MapboxOverlay | null>(null)
  const propsRef = useRef(props)
  const [ready, setReady] = useState(false)
  // Bumped when new terrain tiles arrive, so elevations are re-sampled.
  const [terrainRev, setTerrainRev] = useState(0)
  const [trees, setTrees] = useState<Tree[]>([])

  useEffect(() => {
    propsRef.current = props
  })

  // Map + overlay lifecycle.
  useEffect(() => {
    if (!container.current) return
    const map = new MlMap({
      container: container.current,
      style: SATELLITE_STYLE,
      center: MARAMURES_CENTER,
      zoom: 9,
      pitch: 60,
      maxPitch: 80,
      attributionControl: { compact: true },
    })
    map.addControl(new NavigationControl({ visualizePitch: true }), 'top-right')
    shimTransform(map)
    const overlay = new MapboxOverlay({ interleaved: true, layers: [] })
    overlayRef.current = overlay
    mapRef.current = map

    map.on('load', () => {
      // Instant first framing: an animated one gets cancelled while terrain settles.
      map.fitBounds(propsRef.current.model.bounds, OVERVIEW_CAMERA)
      map.addControl(overlay as unknown as IControl)
      setReady(true)
    })
    let pending = 0
    map.on('sourcedata', (e) => {
      if (e.sourceId !== 'dem' || !e.tile) return
      window.clearTimeout(pending)
      pending = window.setTimeout(() => setTerrainRev((r) => r + 1), 400)
    })
    return () => {
      window.clearTimeout(pending)
      setReady(false)
      overlayRef.current = null
      mapRef.current = null
      map.remove()
    }
  }, [])

  // Trees from imagery along the corridor (best effort; the replay works without them).
  useEffect(() => {
    const ctrl = new AbortController()
    loadTrees(model, zone, ctrl.signal)
      .then((t) => {
        setTrees(t)
        propsRef.current.onTreesLoaded?.(t.length)
      })
      .catch(() => {
        if (!ctrl.signal.aborted) propsRef.current.onTreesLoaded?.(0)
      })
    return () => ctrl.abort()
  }, [model, zone])

  // Draped context on the imagery: risk zone + full routes.
  useEffect(() => {
    const map = mapRef.current
    if (!map || !ready) return
    const zoneData = {
      type: 'FeatureCollection',
      features: zone ? [zone] : [],
    } as unknown as GeoJSONSourceSpecification['data']
    const routeData = {
      type: 'FeatureCollection',
      features: model.legs.map((l) => ({
        type: 'Feature',
        properties: { color: `rgb(${l.color.join(',')})` },
        geometry: { type: 'LineString', coordinates: l.coords },
      })),
    } as unknown as GeoJSONSourceSpecification['data']
    for (const [id, data] of [['zone', zoneData], ['routes', routeData]] as const) {
      const src = map.getSource(id) as { setData?: (d: unknown) => void } | undefined
      if (src?.setData) src.setData(data)
      else map.addSource(id, { type: 'geojson', data })
    }
    if (!map.getLayer('zone-fill')) {
      map.addLayer({
        id: 'zone-fill',
        type: 'fill',
        source: 'zone',
        paint: { 'fill-color': '#ff3b30', 'fill-opacity': 0.3 },
      })
      map.addLayer({
        id: 'zone-line',
        type: 'line',
        source: 'zone',
        paint: { 'line-color': '#ff6b5e', 'line-width': 2.5 },
      })
      map.addLayer({
        id: 'routes-casing',
        type: 'line',
        source: 'routes',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': '#0b0f0d', 'line-width': 5, 'line-opacity': 0.45 },
      })
      map.addLayer({
        id: 'routes-line',
        type: 'line',
        source: 'routes',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': ['get', 'color'], 'line-width': 2.5, 'line-opacity': 0.8 },
      })
    }
  }, [ready, zone, model])

  // Everything that does not depend on time, lifted onto the terrain.
  const [statics, setStatics] = useState<Static | null>(null)
  useEffect(() => {
    const map = mapRef.current
    if (map && ready) setStatics(computeStatics(map, model, journey, trees))
    // terrainRev: re-sample elevations once new DEM tiles are in.
  }, [ready, model, journey, trees, terrainRev])

  const truckMeshes = useMemo(
    () => new Map(model.legs.map((l) => [l.index, logTruckMesh(l.color)])),
    [model],
  )
  const treeGeometry = useMemo(() => treeMesh(), [])

  // Camera requests: overview of the journey, or a chase view behind the active truck.
  useEffect(() => {
    const map = mapRef.current
    if (!map || !ready || props.camera.seq === 0) return
    if (props.camera.kind === 'overview') {
      map.fitBounds(model.bounds, { ...OVERVIEW_CAMERA, duration: 2500 })
      return
    }
    const v = vehiclePoses(model.legs, clock.get()).at(-1)
    if (v)
      map.flyTo({
        center: v.pose.pos,
        zoom: 14.2,
        pitch: 70,
        bearing: v.pose.heading,
        duration: 1800,
      })
  }, [ready, props.camera, model, clock])

  // Frame loop. Rebuilds layers only when time, zoom or static data changed, or while a
  // pulse is animating (throttled to ~30 fps).
  useEffect(() => {
    if (!ready || !statics) return
    let raf = 0
    let lastKey = ''
    let lastPulse = 0
    const frame = (now: number) => {
      raf = requestAnimationFrame(frame)
      const map = mapRef.current
      const overlay = overlayRef.current
      if (!map || !overlay) return
      const p = propsRef.current
      const t = p.clock.get()
      const zoom = Math.round(map.getZoom() * 20) / 20
      const pulsing =
        statics.borders.some((b) => t >= b.t) || statics.handoffs.some((h) => t >= h.t && t - h.t < 3 * 3600)
      const key = `${t}|${zoom}|${p.showTrees}`
      if (key === lastKey && !(pulsing && now - lastPulse > 33)) return
      lastKey = key
      lastPulse = now
      overlay.setProps({
        layers: buildLayers({ statics, t, zoom, now, truckMeshes, treeGeometry,
          showTrees: p.showTrees }),
      })
      if (p.follow && !map.isMoving()) {
        const v = vehiclePoses(p.model.legs, t).find((x) => x.pose.moving)
        if (v) {
          const db = ((v.pose.heading - map.getBearing() + 540) % 360) - 180
          map.jumpTo({ center: v.pose.pos, bearing: map.getBearing() + db * 0.04 })
        }
      }
    }
    raf = requestAnimationFrame(frame)
    return () => cancelAnimationFrame(raf)
  }, [ready, statics, truckMeshes, treeGeometry, showTrees])

  return <div ref={container} className="replay-map" />
}

function computeStatics(map: MlMap, model: ReplayModel, journey: Journey, trees: Tree[]): Static {
  const elev = (lon: number, lat: number) => map.queryTerrainElevation([lon, lat]) ?? 0
  const lift = (lon: number, lat: number, extra = LIFT): Pos3 => [lon, lat, elev(lon, lat) + extra]
  const legs = model.legs.map((l) => {
    const z = l.coords.map(([lon, lat]) => elev(lon, lat))
    return { ...l, z, path: l.coords.map(([lon, lat], i) => [lon, lat, z[i] + LIFT] as Pos3) }
  })
  const seen = new Set<string>()
  const deposits = journey.stops
    .filter((s) => s.kind === 'deposit' && !seen.has(`${s.lon},${s.lat}`) &&
      seen.add(`${s.lon},${s.lat}`))
    .map((s) => ({ pos: lift(s.lon, s.lat, 0), name: s.name ?? 'Deposit' }))
  const others = journey.stops
    .filter((s) => s.kind === 'other')
    .map((s) => ({ pos: lift(s.lon, s.lat) }))
  const borders = journey.border_events.map((b) => ({
    pos: lift(b.lon, b.lat, 0),
    name: b.name,
    t: (new Date(b.ts).getTime() - model.t0) / 1000,
  }))
  const handoffs = model.events
    .filter((e) => e.kind === 'handoff')
    .map((e) => ({ pos: lift(e.lon, e.lat, 0), t: e.t }))
  const treeData = trees.map((t) => {
    const s = 1.1 + 0.6 * t.v
    return {
      pos: [t.lon, t.lat, elev(t.lon, t.lat)] as Pos3,
      color: [46 + 40 * t.v, 112 + 55 * t.v, 40 + 22 * t.v].map(Math.round) as Rgb,
      scale: [s, s, s * (0.85 + 0.3 * t.v)] as Pos3,
      yaw: t.v * 360,
    }
  })
  const labels = [
    ...deposits.map((d) => ({ pos: [d.pos[0], d.pos[1], d.pos[2] + 1300] as Pos3,
      text: d.name, color: DEPOSIT_COLOR })),
    ...borders.map((b) => ({ pos: [b.pos[0], b.pos[1], b.pos[2] + 2300] as Pos3,
      text: b.name, color: BORDER_COLOR })),
  ]
  const text = labels.map((l) => l.text).join('') + model.legs.map((l) => l.vehicleId).join('')
  return {
    legs,
    deposits,
    others,
    borders,
    handoffs,
    trees: treeData,
    labels,
    charset: [...new Set(text)].join(''),
  }
}

/**
 * @deck.gl/mapbox (9.x) reads the undocumented `map.transform` to place the camera on the
 * terrain surface and to size the depth range. MapLibre 6 no longer exposes it, so the
 * overlay crashes as soon as terrain is on. Provide the few fields it reads, backed by
 * public MapLibre API. (`_nearZ`/`_farZ` are only a fallback: MapLibre passes them to
 * custom layers as render parameters.)
 */
function shimTransform(map: MlMap) {
  if ('transform' in map) return
  Object.defineProperty(map, 'transform', {
    configurable: true,
    value: {
      get elevation() {
        return map.getCenterElevation()
      },
      get height() {
        return map.getCanvas().clientHeight
      },
    },
  })
}

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v))

/** Fading trail behind each truck: the last TRAIL_SECONDS of path, split into chunks. */
function trails(statics: Static, t: number) {
  const out: { path: Pos3[]; color: [number, number, number, number] }[] = []
  for (const leg of statics.legs) {
    const from = Math.max(leg.dep, t - TRAIL_SECONDS)
    const to = Math.min(leg.arr, t)
    if (to <= from) continue
    for (let c = 0; c < TRAIL_CHUNKS; c++) {
      const a = from + ((to - from) * c) / TRAIL_CHUNKS
      const b = from + ((to - from) * (c + 1)) / TRAIL_CHUNKS
      const path: Pos3[] = [pointAt(leg, a)]
      for (let i = 0; i < leg.times.length; i++)
        if (leg.times[i] > a && leg.times[i] < b) path.push(leg.path[i])
      path.push(pointAt(leg, b))
      out.push({ path, color: [...leg.color, Math.round(40 + 215 * ((c + 1) / TRAIL_CHUNKS))] })
    }
  }
  return out
}

function pointAt(leg: Static['legs'][number], t: number): Pos3 {
  const { times, path } = leg
  let i = 1
  while (i < times.length - 1 && times[i] < t) i++
  const span = times[i] - times[i - 1]
  const f = span > 0 ? clamp((t - times[i - 1]) / span, 0, 1) : 1
  const [a, b] = [path[i - 1], path[i]]
  return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f]
}

function buildLayers(args: {
  statics: Static
  t: number
  zoom: number
  now: number
  truckMeshes: Map<number, MeshData>
  treeGeometry: MeshData
  showTrees: boolean
}) {
  const { statics, t, zoom, now, truckMeshes, treeGeometry, showTrees } = args
  const pulse = (now % 1600) / 1600
  // Real-size models vanish when zoomed out; grow them as the camera pulls back.
  const truckScale = clamp(2 ** (16.3 - zoom), 1, 40)
  const treeScale = clamp(2 ** (15 - zoom), 1, 4)

  const vehicles = vehiclePoses(statics.legs, t).map(({ leg, pose }) => {
    const za = leg.z[pose.seg - 1]
    const zb = leg.z[pose.seg]
    return { leg, pose, pos: [pose.pos[0], pose.pos[1], za + (zb - za) * pose.f + 1] as Pos3 }
  })

  const layers: unknown[] = [
    new PathLayer({
      id: 'trail',
      data: trails(statics, t),
      getPath: (d) => d.path,
      getColor: (d) => d.color,
      getWidth: 6,
      widthUnits: 'pixels',
      capRounded: true,
      jointRounded: true,
      parameters: { depthCompare: 'always' },
    }),
  ]
  if (showTrees && zoom >= TREES_MIN_ZOOM)
    layers.push(
      new SimpleMeshLayer({
        id: 'trees',
        data: statics.trees,
        mesh: treeGeometry,
        getPosition: (d) => d.pos,
        getColor: (d) => d.color,
        getScale: (d) => d.scale,
        getOrientation: (d) => [0, d.yaw, 0],
        sizeScale: treeScale,
        material: { ambient: 0.55, diffuse: 0.55, shininess: 4 },
      }),
    )
  layers.push(
    new ColumnLayer({
      id: 'deposits',
      data: statics.deposits,
      getPosition: (d) => d.pos,
      diskResolution: 6,
      radius: 200,
      extruded: true,
      getElevation: 1200,
      getFillColor: [...DEPOSIT_COLOR, 190],
      material: { ambient: 0.6, diffuse: 0.6 },
    }),
    new ScatterplotLayer({
      id: 'other-stops',
      data: statics.others,
      getPosition: (d) => d.pos,
      getRadius: 6,
      radiusUnits: 'pixels',
      getFillColor: [60, 60, 60, 230],
      getLineColor: [255, 255, 255],
      lineWidthMinPixels: 2,
      stroked: true,
      parameters: { depthCompare: 'always' },
    }),
    new ColumnLayer({
      id: 'border-column',
      data: statics.borders,
      getPosition: (d) => d.pos,
      diskResolution: 4,
      radius: 160,
      extruded: true,
      getElevation: (d) => (t >= d.t ? 2200 : 700),
      getFillColor: (d) => [...BORDER_COLOR, t >= d.t ? 230 : 120],
      updateTriggers: { getElevation: t >= statics.borders[0]?.t, getFillColor: t >= statics.borders[0]?.t },
    }),
    new ScatterplotLayer({
      id: 'border-pulse',
      data: statics.borders.filter((b) => t >= b.t),
      getPosition: (d) => [d.pos[0], d.pos[1], d.pos[2] + LIFT],
      getRadius: 400 + 1600 * pulse,
      getFillColor: [...BORDER_COLOR, Math.round(120 * (1 - pulse))],
      getLineColor: [...BORDER_COLOR, Math.round(255 * (1 - pulse))],
      stroked: true,
      lineWidthMinPixels: 2,
      updateTriggers: { getRadius: pulse, getFillColor: pulse, getLineColor: pulse },
      parameters: { depthCompare: 'always' },
    }),
    new ScatterplotLayer({
      id: 'handoffs',
      data: statics.handoffs.filter((h) => t >= h.t),
      getPosition: (d) => [d.pos[0], d.pos[1], d.pos[2] + 1250],
      getRadius: (d) => (t - d.t < 3 * 3600 ? 14 + 10 * pulse : 14),
      radiusUnits: 'pixels',
      getFillColor: [...HANDOFF_COLOR, 60],
      getLineColor: HANDOFF_COLOR,
      stroked: true,
      lineWidthMinPixels: 3,
      updateTriggers: { getRadius: [t, pulse] },
      parameters: { depthCompare: 'always' },
    }),
    ...vehicles.map(
      (v) =>
        new SimpleMeshLayer({
          id: `truck-${v.leg.index}`,
          data: [v],
          mesh: truckMeshes.get(v.leg.index)!,
          getPosition: (d) => d.pos,
          getOrientation: (d) => [0, -d.pose.heading, 0],
          getColor: [255, 255, 255],
          sizeScale: truckScale,
          material: { ambient: 0.6, diffuse: 0.7, shininess: 24 },
          updateTriggers: { getPosition: t, getOrientation: t },
        }),
    ),
    new TextLayer({
      id: 'labels-static',
      data: statics.labels,
      getPosition: (d) => d.pos,
      getText: (d) => d.text,
      getColor: [20, 24, 22],
      getSize: 13,
      fontWeight: 600,
      getPixelOffset: [0, -14],
      background: true,
      getBackgroundColor: [255, 255, 255, 230],
      getBorderColor: (d) => d.color,
      getBorderWidth: 1.5,
      backgroundPadding: [5, 3],
      characterSet: statics.charset,
      parameters: { depthCompare: 'always' },
    }),
    new TextLayer({
      id: 'labels-trucks',
      data: vehicles,
      getPosition: (d) => [d.pos[0], d.pos[1], d.pos[2] + 4.5 * truckScale],
      getText: (d) => d.leg.vehicleId,
      getColor: [20, 24, 22],
      getSize: 13,
      fontWeight: 600,
      getPixelOffset: [0, -16],
      background: true,
      getBackgroundColor: [255, 255, 255, 230],
      getBorderColor: (d) => d.leg.color,
      getBorderWidth: 1.5,
      backgroundPadding: [5, 3],
      characterSet: statics.charset,
      updateTriggers: { getPosition: [t, truckScale] },
      parameters: { depthCompare: 'always' },
    }),
  )
  return layers as never[]
}
