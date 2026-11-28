// 3D map for the journey replay (F2.e), in the detector's visual language: graded satellite
// imagery and OSM roads draped on terrain, the same HTML pins / flags / distance labels, and
// deck.gl (interleaved MapboxOverlay) for the border / hand-off pulses.
//
// Transport is shown on the routes themselves: every leg starts as a white road line and
// fills with yellow, from its origin, between that truck's departure and arrival.
//
// Performance: replay time comes from a Clock (no React render per frame); geometry that
// does not depend on time is computed once per terrain update; the frame loop skips work
// when nothing changed.
import { MapboxOverlay } from '@deck.gl/mapbox'
import { ScatterplotLayer } from '@deck.gl/layers'
import {
  Map as MlMap,
  Marker,
  NavigationControl,
  AttributionControl,
  setWorkerUrl,
  type GeoJSONSource,
  type IControl,
  type StyleSpecification,
} from 'maplibre-gl'
import 'maplibre-gl/dist/maplibre-gl.css'
import maplibreWorkerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url'
import { useEffect, useRef, useState } from 'react'
import type { CaseSummary, Feature, Journey } from '../api/types'
import { el, flagElement, lineLength, midpoint, pinElement } from '../detector/markers'
import { CLASS_COLOR, MARAMURES_CENTER, fc } from '../map/layers'
import { opsStyle } from '../map/styles'
import type { Clock } from './clock'
import { activeLeg, positionAt, type ReplayLeg, type ReplayModel } from './model'

setWorkerUrl(maplibreWorkerUrl)

const EXAGGERATION = 1.4
// Lift markers a little so the coarse terrain mesh does not swallow them.
const LIFT = 14
// Follow camera. It sits high enough that the road does not rush past, and it ignores
// bends: its target is averaged and its heading taken over fractions of the whole drive.
const FOLLOW_ZOOM = 13
const FOLLOW_PITCH = 52
const FOLLOW_SMOOTH = 0.08
const FOLLOW_LOOK = 0.25
// Easing rates per real second: lower is steadier but trails further behind.
const PAN_RATE = 2
const TURN_RATE = 0.7
const RISE_RATE = 0.8
const OVERVIEW_PITCH = 58
const OVERVIEW_BEARING = -18

type Rgb = [number, number, number]
type Pos3 = [number, number, number]

const BORDER_COLOR: Rgb = [255, 176, 32]
const HANDOFF_COLOR: Rgb = [34, 211, 238]
const ROUTE_PENDING = '#ffffff'
const ROUTE_DONE = '#ffc21a'

/** The detector's dark ops style, draped on terrain under a night sky. */
function replayStyle(): StyleSpecification {
  const base = opsStyle('dark')
  return {
    ...base,
    layers: base.layers.map((l) => {
      if (l.type === 'hillshade') return { ...l, paint: { ...l.paint, 'hillshade-exaggeration': 0.25 } }
      if (l.type === 'raster')
        return { ...l, paint: { ...l.paint, 'raster-brightness-max': 0.85, 'raster-saturation': -0.55 } }
      return l
    }),
    terrain: { source: 'dem', exaggeration: EXAGGERATION },
    sky: {
      'sky-color': '#0b1013',
      'horizon-color': '#1d2622',
      'fog-color': '#0e1311',
      'sky-horizon-blend': 0.7,
      'horizon-fog-blend': 0.55,
      'fog-ground-blend': 0.75,
    },
  }
}

export interface CameraRequest {
  kind: 'overview' | 'follow'
  seq: number
}

export interface JourneyMapProps {
  model: ReplayModel
  journey: Journey
  zone: Feature | null
  summary: CaseSummary | null
  clock: Clock
  follow: boolean
  camera: CameraRequest
  /** Right-hand space taken by floating panels, so framing keeps the journey visible. */
  panelRight?: number
}

interface Static {
  others: { pos: Pos3 }[]
  borders: { pos: Pos3; name: string; t: number }[]
  handoffs: { pos: Pos3; t: number }[]
}

const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches

export default function JourneyMap(props: JourneyMapProps) {
  const { model, journey, zone, summary, clock } = props
  const container = useRef<HTMLDivElement>(null)
  const mapRef = useRef<MlMap | null>(null)
  const overlayRef = useRef<MapboxOverlay | null>(null)
  const propsRef = useRef(props)
  const [ready, setReady] = useState(false)
  // Bumped when new terrain tiles arrive, so elevations are re-sampled.
  const [terrainRev, setTerrainRev] = useState(0)

  useEffect(() => {
    propsRef.current = props
  })

  const overview = (map: MlMap, duration: number) => {
    const w = map.getContainer().clientWidth
    const right = w > 900 ? (propsRef.current.panelRight ?? 0) + 40 : 40
    map.fitBounds(propsRef.current.model.bounds, {
      padding: { top: 150, bottom: 140, left: 60, right },
      pitch: OVERVIEW_PITCH,
      bearing: OVERVIEW_BEARING,
      duration,
      essential: false,
    })
  }

  // Map + overlay lifecycle.
  useEffect(() => {
    if (!container.current) return
    const map = new MlMap({
      container: container.current,
      style: replayStyle(),
      center: MARAMURES_CENTER,
      zoom: 7.2,
      pitch: 20,
      maxPitch: 80,
      attributionControl: false,
    })
    map.addControl(new AttributionControl({ compact: true }), 'bottom-right')
    map.addControl(new NavigationControl({ visualizePitch: true }), 'top-right')
    shimTransform(map)
    const overlay = new MapboxOverlay({ interleaved: true, layers: [] })
    overlayRef.current = overlay
    mapRef.current = map

    map.on('load', () => {
      map.addControl(overlay as unknown as IControl)
      setReady(true)
      // Intro: a slow descent from the region onto the journey.
      overview(map, reducedMotion() ? 0 : 3200)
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

  // Draped context: cut zone + full routes as white road lines, filled yellow over time.
  useEffect(() => {
    const map = mapRef.current
    if (!map || !ready) return
    const zoneData = fc(zone ? [zone] : [])
    const routeData = fc(
      model.legs.map((l) => ({
        type: 'Feature',
        properties: {},
        geometry: { type: 'LineString', coordinates: l.coords },
      })),
    )
    const doneData = doneRoutes(model.legs, clock.get())
    for (const [id, data] of [['zone', zoneData], ['routes', routeData], ['routes-done', doneData]] as const) {
      const src = map.getSource(id) as GeoJSONSource | undefined
      if (src) src.setData(data)
      else map.addSource(id, { type: 'geojson', data })
    }
    if (!map.getLayer('zone-fill')) {
      map.addLayer({
        id: 'zone-fill',
        type: 'fill',
        source: 'zone',
        paint: { 'fill-color': CLASS_COLOR as never, 'fill-opacity': 0.35 },
      })
      map.addLayer({
        id: 'zone-line',
        type: 'line',
        source: 'zone',
        paint: { 'line-color': CLASS_COLOR as never, 'line-width': 2.5 },
      })
      map.addLayer({
        id: 'routes-line',
        type: 'line',
        source: 'routes',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': ROUTE_PENDING, 'line-width': 3.5, 'line-opacity': 0.9 },
      })
      map.addLayer({
        id: 'routes-done-glow',
        type: 'line',
        source: 'routes-done',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': ROUTE_DONE, 'line-width': 14, 'line-blur': 10, 'line-opacity': 0.45 },
      })
      map.addLayer({
        id: 'routes-done-line',
        type: 'line',
        source: 'routes-done',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': ROUTE_DONE, 'line-width': 4.5 },
      })
    }
  }, [ready, zone, model, clock])

  // HTML markers shared with the detector: case flag, deposit/border pins, road distances.
  useEffect(() => {
    const map = mapRef.current
    if (!map || !ready) return
    const markers: Marker[] = []
    if (summary) {
      const node = flagElement(summary, () => overview(map, reducedMotion() ? 0 : 1600))
      node.dataset.active = 'true'
      markers.push(new Marker({ element: node, anchor: 'bottom-left', offset: [0, 4] }).setLngLat(summary.centroid).addTo(map))
    }
    const seen = new Set<string>()
    for (const s of journey.stops) {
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
    for (const l of model.legs) {
      markers.push(
        new Marker({ element: el('div', 'km-label', `${lineLength(l.coords).toFixed(1)} km by road`) })
          .setLngLat(midpoint(l.coords))
          .addTo(map),
      )
    }
    return () => markers.forEach((m) => m.remove())
  }, [ready, summary, journey, model])

  // Everything that does not depend on time, lifted onto the terrain.
  const [statics, setStatics] = useState<Static | null>(null)
  useEffect(() => {
    const map = mapRef.current
    if (map && ready) setStatics(computeStatics(map, model, journey))
    // terrainRev: re-sample elevations once new DEM tiles are in.
  }, [ready, model, journey, terrainRev])

  // Camera requests: overview of the journey, or a chase view behind the head of the active fill.
  useEffect(() => {
    const map = mapRef.current
    if (!map || !ready || props.camera.seq === 0) return
    if (props.camera.kind === 'overview') {
      overview(map, reducedMotion() ? 0 : 2400)
      return
    }
    const { center, bearing } = followView(model.legs, clock.get())
    map.flyTo({
      center,
      zoom: FOLLOW_ZOOM,
      pitch: FOLLOW_PITCH,
      bearing,
      duration: reducedMotion() ? 0 : 2200,
      curve: 1.6,
    })
  }, [ready, props.camera, model, clock])

  // Frame loop. Grows the yellow fill as time changes and rebuilds the deck layers when
  // time or static data changed, or while a pulse is animating (throttled to ~30 fps).
  useEffect(() => {
    if (!ready || !statics) return
    let raf = 0
    let lastT = -1
    let lastPulse = 0
    let filledT = -1
    let lastFill = 0
    let lastFrame = performance.now()
    const frame = (now: number) => {
      raf = requestAnimationFrame(frame)
      const dtReal = Math.min(0.1, (now - lastFrame) / 1000)
      lastFrame = now
      const map = mapRef.current
      const overlay = overlayRef.current
      if (!map || !overlay) return
      const p = propsRef.current
      const t = p.clock.get()
      // Source updates go through the map's worker, so cap them at ~30 fps.
      if (t !== filledT && now - lastFill > 33) {
        const done = map.getSource('routes-done') as GeoJSONSource | undefined
        if (done) {
          filledT = t
          lastFill = now
          done.setData(doneRoutes(p.model.legs, t))
        }
      }
      if (t !== lastT || now - lastPulse > 33) {
        lastT = t
        lastPulse = now
        overlay.setProps({ layers: buildLayers(statics, t, now) })
      }
      // Chase camera: eases toward the head of the fill, also after the drive ends, so it
      // settles on the destination. Its height is eased too: left clamped to the ground it
      // would jump with every ridge and every terrain tile that loads.
      if (!p.follow) {
        if (!map.getCenterClampedToGround()) map.setCenterClampedToGround(true)
      } else if (!map.isMoving()) {
        map.setCenterClampedToGround(false)
        const { center, bearing } = followView(p.model.legs, t)
        const ease = (rate: number) => 1 - Math.exp(-dtReal * rate)
        const c = map.getCenter()
        const turn = ((bearing - map.getBearing() + 540) % 360) - 180
        const height = map.getCenterElevation()
        const ground = map.queryTerrainElevation(center) ?? height
        map.jumpTo({
          center: [c.lng + (center[0] - c.lng) * ease(PAN_RATE), c.lat + (center[1] - c.lat) * ease(PAN_RATE)],
          bearing: map.getBearing() + turn * ease(TURN_RATE),
          elevation: height + (ground - height) * ease(RISE_RATE),
        })
      }
    }
    raf = requestAnimationFrame(frame)
    return () => cancelAnimationFrame(raf)
  }, [ready, statics])

  return <div ref={container} className="stage-map replay-map" />
}

function computeStatics(map: MlMap, model: ReplayModel, journey: Journey): Static {
  const elev = (lon: number, lat: number) => map.queryTerrainElevation([lon, lat]) ?? 0
  const lift = (lon: number, lat: number, extra = LIFT): Pos3 => [lon, lat, elev(lon, lat) + extra]
  const others = journey.stops.filter((s) => s.kind === 'other').map((s) => ({ pos: lift(s.lon, s.lat) }))
  const borders = journey.border_events.map((b) => ({
    pos: lift(b.lon, b.lat, 0),
    name: b.name,
    t: (new Date(b.ts).getTime() - model.t0) / 1000,
  }))
  const handoffs = model.events
    .filter((e) => e.kind === 'handoff')
    .map((e) => ({ pos: lift(e.lon, e.lat, 0), t: e.t }))
  return { others, borders, handoffs }
}

/**
 * @deck.gl/mapbox (9.x) reads the undocumented `map.transform` to place the camera on the
 * terrain surface and to size the depth range. MapLibre 6 no longer exposes it, so the
 * overlay crashes as soon as terrain is on. Provide the few fields it reads, backed by
 * public MapLibre API.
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

/** The part of each leg already driven at time t: its origin up to the truck's position. */
function doneRoutes(legs: ReplayLeg[], t: number) {
  return fc(
    legs
      .filter((l) => t > l.dep)
      .map((l) => {
        let coords = l.coords
        if (t < l.arr) {
          const { pos, seg } = positionAt(l, t)
          coords = [...l.coords.slice(0, seg), pos]
        }
        return { type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: coords } }
      }),
  )
}

/** Where the follow camera wants to be at time t. */
function followView(legs: ReplayLeg[], t: number): { center: [number, number]; bearing: number } {
  const leg = activeLeg(legs, t)
  const span = leg.arr - leg.dep
  const now = clamp(t, leg.dep, leg.arr)
  // Average the road around the head of the fill, so zigzags do not move the camera.
  let lon = 0
  let lat = 0
  const samples = 9
  for (let i = 0; i < samples; i++) {
    const { pos } = positionAt(leg, now + span * FOLLOW_SMOOTH * ((2 * i) / (samples - 1) - 1))
    lon += pos[0] / samples
    lat += pos[1] / samples
  }
  const a = positionAt(leg, Math.min(now, leg.arr - span * FOLLOW_LOOK) - span * FOLLOW_LOOK * 0.5).pos
  const b = positionAt(leg, Math.max(now, leg.dep) + span * FOLLOW_LOOK).pos
  const dx = (b[0] - a[0]) * Math.cos((a[1] * Math.PI) / 180)
  const dy = b[1] - a[1]
  return { center: [lon, lat], bearing: (Math.atan2(dx, dy) * 180) / Math.PI }
}

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v))

function buildLayers(statics: Static, t: number, now: number) {
  const pulse = (now % 1800) / 1800

  return [
    new ScatterplotLayer({
      id: 'other-stops',
      data: statics.others,
      getPosition: (d) => d.pos,
      getRadius: 5,
      radiusUnits: 'pixels',
      getFillColor: [30, 32, 31, 230],
      getLineColor: [230, 232, 231],
      lineWidthMinPixels: 1.5,
      stroked: true,
      parameters: { depthCompare: 'always' },
    }),
    new ScatterplotLayer({
      id: 'border-pulse',
      data: statics.borders.filter((b) => t >= b.t),
      getPosition: (d) => [d.pos[0], d.pos[1], d.pos[2] + LIFT],
      getRadius: 18 + 70 * pulse,
      radiusUnits: 'pixels',
      getFillColor: [...BORDER_COLOR, Math.round(90 * (1 - pulse))],
      getLineColor: [...BORDER_COLOR, Math.round(255 * (1 - pulse))],
      stroked: true,
      lineWidthMinPixels: 2,
      updateTriggers: { getRadius: pulse, getFillColor: pulse, getLineColor: pulse },
      parameters: { depthCompare: 'always' },
    }),
    new ScatterplotLayer({
      id: 'handoffs',
      data: statics.handoffs.filter((h) => t >= h.t),
      getPosition: (d) => [d.pos[0], d.pos[1], d.pos[2] + LIFT],
      getRadius: (d) => (t - d.t < 3 * 3600 ? 14 + 46 * pulse : 12),
      radiusUnits: 'pixels',
      getFillColor: (d) => [...HANDOFF_COLOR, t - d.t < 3 * 3600 ? Math.round(80 * (1 - pulse)) : 50],
      getLineColor: HANDOFF_COLOR,
      stroked: true,
      lineWidthMinPixels: 2,
      updateTriggers: { getRadius: [t, pulse], getFillColor: [t, pulse] },
      parameters: { depthCompare: 'always' },
    }),
  ] as never[]
}
