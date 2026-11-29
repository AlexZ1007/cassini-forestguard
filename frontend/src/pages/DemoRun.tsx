// Guided "view run" demo: replays a detection run as a short, narrated sequence on one map.
//   1. before/after sweep reveals every forest-loss area, all drawn yellow (not yet checked)
//   2. the permit register (APV) is matched one area at a time: green permitted, amber partial, red illegal
//   3. permitted cuts are hidden
//   4. the most severe traced case is investigated step by step (tachograph, warehouse, border)
//   5. the top 3 cases appear in a side panel and the investigated one opens its PDF report
import { useQueryClient } from '@tanstack/react-query'
import { Marker, type GeoJSONSource, type Map as MlMap } from 'maplibre-gl'
import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, reportPdfUrl } from '../api/client'
import { roadJourneyQuery } from '../api/hooks'
import type { CaseSummary, Feature, Journey } from '../api/types'
import { Wordmark } from '../components/Brand'
import { fmtDate } from '../detector/format'
import { el, pinElement } from '../detector/markers'
import { CLASS_COLOR, boundsOf, fc } from '../map/layers'
import { useMap } from '../map/useMap'
import './demo.css'

const STEPS = [
  'Comparing satellite imagery',
  'Checking the permit register',
  'Hiding permitted cuts',
  'Opening the most severe case',
  'Searching tachograph records',
  'Identifying the warehouse',
  'Checking border crossings',
  'Preparing the evidence',
] as const

interface Caption {
  step: number
  detail: string
  counts?: { legal: number; partial: number; illegal: number }
}

type Bounds = [[number, number], [number, number]]

interface EvidenceState {
  cases: CaseSummary[]
  shown: number
  pressed: string | null
  picked: string | null
  /** undefined: viewer closed, 'loading': report still rendering, null: unavailable, string: blob URL */
  pdf: string | null | 'loading' | undefined
}

const UNCHECKED = '#f5c542'

// ---------------------------------------------------------------- timing helpers

const aborted = () => new DOMException('Demo stopped', 'AbortError')
const easeInOut = (t: number) => (t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2)
const easeSine = (t: number) => -(Math.cos(Math.PI * t) - 1) / 2

function wait(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal.aborted) return reject(aborted())
    const id = window.setTimeout(resolve, ms)
    signal.addEventListener('abort', () => (window.clearTimeout(id), reject(aborted())), { once: true })
  })
}

function tween(ms: number, signal: AbortSignal, fn: (t: number) => void, ease = easeInOut) {
  return new Promise<void>((resolve, reject) => {
    if (signal.aborted) return reject(aborted())
    const t0 = performance.now()
    let raf = 0
    const tick = (now: number) => {
      const p = Math.min(1, (now - t0) / ms)
      fn(ease(p))
      if (p < 1) raf = requestAnimationFrame(tick)
      else resolve()
    }
    raf = requestAnimationFrame(tick)
    signal.addEventListener('abort', () => (cancelAnimationFrame(raf), reject(aborted())), { once: true })
  })
}

const reduceMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches

function padding(map: MlMap) {
  const box = map.getContainer()
  const narrow = box.clientWidth < 760
  return {
    top: narrow ? 80 : 110,
    bottom: Math.min(260, box.clientHeight * 0.34),
    left: narrow ? 30 : 90,
    right: narrow ? 30 : 90,
  }
}

interface FlyOpts {
  maxZoom?: number
  duration?: number
  /** Extra ms to wait after the move ends (negative: resolve before it ends so the next beat overlaps it). */
  settle?: number
  bearing?: number
  pitch?: number
}

async function fly(map: MlMap, b: Bounds, signal: AbortSignal, o: FlyOpts = {}) {
  const d = reduceMotion() ? 0 : (o.duration ?? 2400)
  map.fitBounds(b, { padding: padding(map), maxZoom: o.maxZoom ?? 12.5, duration: d, bearing: o.bearing ?? 0, pitch: o.pitch ?? 0 })
  await wait(Math.max(0, d + (o.settle ?? 200)), signal)
}

/** Slow, non-blocking camera drift used during holds. */
function drift(map: MlMap, o: { dz?: number; bearing?: number; pitch?: number; ms: number; center?: [number, number] }) {
  if (reduceMotion()) return
  map.easeTo({
    zoom: map.getZoom() + (o.dz ?? 0),
    bearing: o.bearing ?? map.getBearing(),
    pitch: o.pitch ?? map.getPitch(),
    ...(o.center ? { center: o.center } : {}),
    duration: o.ms,
    easing: easeInOut,
  })
}

// ---------------------------------------------------------------- geometry helpers

function centroidOf(f: Feature): [number, number] {
  const pts: [number, number][] = []
  const walk = (v: unknown) => {
    if (!Array.isArray(v)) return
    if (typeof v[0] === 'number') pts.push([v[0], v[1] as number])
    else v.forEach(walk)
  }
  walk(f.geometry.coordinates)
  const n = pts.length || 1
  return [pts.reduce((s, p) => s + p[0], 0) / n, pts.reduce((s, p) => s + p[1], 0) / n]
}

const line = (coords: [number, number][], truck = 0) => ({
  type: 'Feature',
  properties: { truck },
  geometry: { type: 'LineString', coordinates: coords },
})

const unique = <T,>(xs: T[]) => [...new Set(xs)]
const list = (xs: string[]) => (xs.length <= 1 ? xs.join('') : `${xs.slice(0, -1).join(', ')} and ${xs[xs.length - 1]}`)
const shortTime = (iso: string) =>
  new Date(iso).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })

// ---------------------------------------------------------------- map layers

function addLayers(map: MlMap) {
  const legalOpacity = (base: number) => legalExpr(base, 1)
  // `idx` is promoted to the feature id so each area can flip from yellow to its verdict via feature-state.
  map.addSource('loss', { type: 'geojson', data: fc([]), promoteId: 'idx' })
  map.addSource('dots', { type: 'geojson', data: fc([]), promoteId: 'idx' })
  map.addSource('focus', { type: 'geojson', data: fc([]) })
  map.addSource('route', { type: 'geojson', data: fc([]) })
  map.addLayer({
    id: 'z-fill',
    type: 'fill',
    source: 'loss',
    filter: ['<', ['get', 'cx'], -999],
    paint: { 'fill-color': verdictColor, 'fill-opacity': legalOpacity(0.42) as never },
  })
  map.addLayer({
    id: 'z-line',
    type: 'line',
    source: 'loss',
    filter: ['<', ['get', 'cx'], -999],
    paint: { 'line-color': verdictColor, 'line-width': 1.6, 'line-opacity': legalOpacity(1) as never },
  })
  map.addLayer({
    id: 'z-dot',
    type: 'circle',
    source: 'dots',
    filter: ['<', ['get', 'cx'], -999],
    paint: {
      'circle-color': verdictColor,
      'circle-radius': ['interpolate', ['linear'], ['sqrt', ['get', 'area_ha']], 1.7, 3, 12, 10],
      'circle-opacity': ['interpolate', ['linear'], ['zoom'], 10, legalOpacity(0.9), 12, 0] as never,
      'circle-stroke-color': '#0c0e0d',
      'circle-stroke-width': 1,
      'circle-stroke-opacity': ['interpolate', ['linear'], ['zoom'], 10, legalOpacity(0.9), 12, 0] as never,
    },
  })
  map.addLayer({
    id: 'f-glow',
    type: 'line',
    source: 'focus',
    paint: { 'line-color': '#ff5a4f', 'line-width': 14, 'line-blur': 10, 'line-opacity': 0.55 },
  })
  map.addLayer({
    id: 'f-line',
    type: 'line',
    source: 'focus',
    paint: { 'line-color': '#ffb3ad', 'line-width': 2.4 },
  })
  map.addLayer({
    id: 'r-glow',
    type: 'line',
    source: 'route',
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': truckColor('#ff9d2e', '#2fa8ff'), 'line-width': 16, 'line-blur': 12, 'line-opacity': 0.45 },
  })
  map.addLayer({
    id: 'r-core',
    type: 'line',
    source: 'route',
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': truckColor('#ffc35a', '#7fd4ff'), 'line-width': 4, 'line-blur': 1 },
  })
}

/** First truck in orange; any truck the timber is reloaded onto in cyan. */
const truckColor = (first: string, next: string): never => ['case', ['==', ['get', 'truck'], 0], first, next] as never

const verdictColor = ['case', ['boolean', ['feature-state', 'checked'], false], CLASS_COLOR, UNCHECKED] as never

/** Fades permitted (legal) areas to `o` by rewriting the opacity expressions. */
const legalExpr = (base: number, o: number): never => ['case', ['==', ['get', 'classification'], 'legal'], base * o, base] as never

function setLegalOpacity(map: MlMap, o: number) {
  const expr = (base: number) => legalExpr(base, o)
  map.setPaintProperty('z-fill', 'fill-opacity', expr(0.42))
  map.setPaintProperty('z-line', 'line-opacity', expr(1))
  map.setPaintProperty('z-dot', 'circle-opacity', ['interpolate', ['linear'], ['zoom'], 10, expr(0.9), 12, 0] as never)
  map.setPaintProperty('z-dot', 'circle-stroke-opacity', ['interpolate', ['linear'], ['zoom'], 10, expr(0.9), 12, 0] as never)
}

function setFilter(map: MlMap, filter: unknown[]) {
  for (const id of ['z-fill', 'z-line', 'z-dot']) map.setFilter(id, filter as never)
}

// ---------------------------------------------------------------- the run

interface RunUi {
  caption: (c: Caption) => void
  sweep: (x: number | null) => void
  evidence: (e: EvidenceState | null) => void
  done: () => void
}

const sq = (a: [number, number], b: [number, number]) => (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2

/** Fetch the case reports as blobs up front so the viewer opens instantly later. */
function prefetchPdfs(ids: string[], urls: string[], signal: AbortSignal) {
  const out = new Map<string, Promise<string | null>>()
  for (const id of ids)
    out.set(
      id,
      fetch(reportPdfUrl(id), { signal })
        .then((r) => (r.ok ? r.blob() : null))
        .then((b) => {
          if (!b || signal.aborted) return null
          const u = URL.createObjectURL(b)
          urls.push(u)
          return u
        })
        .catch(() => null),
    )
  return out
}

async function runDemo(
  map: MlMap,
  qc: ReturnType<typeof useQueryClient>,
  ui: RunUi,
  markers: Marker[],
  pdfUrls: string[],
  signal: AbortSignal,
) {
  ui.caption({ step: 0, detail: 'Loading the latest detection run…' })
  const [dashboard, loss] = await Promise.all([
    qc.fetchQuery({ queryKey: ['dashboard'], queryFn: api.dashboard }),
    qc.fetchQuery({ queryKey: ['layers', 'loss'], queryFn: api.lossLayer }),
  ])
  if (signal.aborted) throw aborted()

  // The first traced case (cases arrive sorted by severity) is the one investigated.
  const target: CaseSummary | undefined = dashboard.cases.find((c) => c.vehicles > 0)
  const journeyP = target ? qc.fetchQuery(roadJourneyQuery(target.id)) : null
  journeyP?.catch(() => undefined)

  // The three most severe cases fill the evidence panel; start rendering their reports now.
  const top = [...dashboard.cases].sort((a, b) => b.severity - a.severity).slice(0, 3)
  if (target && !top.some((c) => c.id === target.id) && top.length) top[top.length - 1] = target
  const pdfs = prefetchPdfs(
    top.map((c) => c.id),
    pdfUrls,
    signal,
  )

  const zones = loss.features.map((f, i) => {
    const c = centroidOf(f)
    return { f, c, i, cls: String(f.properties.classification ?? 'legal'), area: Number(f.properties.area_ha ?? 1) }
  })
  ;(map.getSource('loss') as GeoJSONSource).setData(
    fc(zones.map((z) => ({ ...z.f, properties: { ...z.f.properties, cx: z.c[0], idx: z.i } }))),
  )
  ;(map.getSource('dots') as GeoJSONSource).setData(
    fc(
      zones.map((z) => ({
        type: 'Feature',
        properties: { classification: z.cls, area_ha: z.area, cx: z.c[0], idx: z.i },
        geometry: { type: 'Point', coordinates: z.c },
      })),
    ),
  )
  const all = boundsOf([loss])
  if (all) map.fitBounds(all, { padding: padding(map), duration: 0 })

  const tBefore = String(loss.features[0]?.properties.t_before ?? '')
  const tAfter = String(loss.features[0]?.properties.t_after ?? '')
  const period = tBefore && tAfter ? `${fmtDate(tBefore)} → ${fmtDate(tAfter)}` : 'two dates'

  // 1. Before / after sweep: everything found is yellow, "not checked yet".
  ui.caption({ step: 0, detail: `Sentinel-2 imagery, ${period}. Every place where the canopy disappeared is outlined.` })
  await wait(650, signal)
  const w = map.getContainer().clientWidth
  let shown = -1
  let reach = -Infinity
  drift(map, { dz: 0.16, ms: 6200 })
  await tween(
    reduceMotion() ? 10 : 5600,
    signal,
    (t) => {
      const x = t * w
      ui.sweep(x)
      // The camera drifts slightly while sweeping; never let an area un-reveal.
      reach = Math.max(reach, t >= 1 ? 999 : map.unproject([x, 0]).lng)
      setFilter(map, ['<', ['get', 'cx'], reach])
      const n = zones.reduce((s, z) => s + (z.c[0] < reach ? 1 : 0), 0)
      if (n !== shown) {
        shown = n
        ui.caption({ step: 0, detail: `Sentinel-2 imagery, ${period}. ${n} areas of forest loss found so far.` })
      }
    },
    easeSine,
  )
  ui.sweep(null)
  setFilter(map, ['<', ['get', 'cx'], 999])
  ui.caption({ step: 0, detail: `${zones.length} areas of forest loss found. None has been checked against a permit yet.` })
  await wait(900, signal)

  const counts = { legal: 0, partial: 0, illegal: 0 }
  for (const z of zones) counts[z.cls as keyof typeof counts]++
  const flagged = counts.partial + counts.illegal

  // 2. Permit register (APV) lookup: verdicts land one at a time, starting inside the densest cluster.
  const near = (a: (typeof zones)[number]) => zones.reduce((s, z) => s + (sq(a.c, z.c) < 0.04 ? 1 : 0), 0)
  const hub = zones.reduce((best, z) => (near(z) > near(best) ? z : best), zones[0])
  const byHub = [...zones].sort((a, b) => sq(a.c, hub.c) - sq(b.c, hub.c))
  const cluster = byHub.slice(0, Math.min(36, Math.max(8, Math.round(zones.length * 0.12))))
  const inCluster = new Set(cluster.map((z) => z.i))
  const rest = zones
    .filter((z) => !inCluster.has(z.i))
    .map((z) => ({ z, k: z.c[0] + (Math.random() - 0.5) * 0.35 }))
    .sort((a, b) => a.k - b.k)
    .map((r) => r.z)
  const order = [...cluster, ...rest]
  const clusterBounds = boundsOf([fc(cluster.map((z) => z.f))])
  const landed = { legal: 0, partial: 0, illegal: 0 }
  let done = 0
  const land = (upTo: number) => {
    for (; done < upTo; done++) {
      const z = order[done]
      map.setFeatureState({ source: 'loss', id: z.i }, { checked: true })
      map.setFeatureState({ source: 'dots', id: z.i }, { checked: true })
      landed[z.cls as keyof typeof landed]++
    }
    ui.caption({
      step: 1,
      detail: `Matching ${zones.length} areas against the APV permit register: ${done} checked. Green has a valid permit, amber went beyond its permit, red has none.`,
      counts: { ...landed },
    })
  }
  ui.caption({
    step: 1,
    detail: `Matching ${zones.length} areas against the APV permit register. Green has a valid permit, amber went beyond its permit, red has none.`,
    counts: { ...landed },
  })
  if (clusterBounds) await fly(map, clusterBounds, signal, { maxZoom: 10.8, duration: 1500, settle: -700 })
  let zoomedOut = false
  const kShare = cluster.length / order.length
  await tween(
    reduceMotion() ? 10 : 5000,
    signal,
    (t) => {
      // Slow, one-by-one verdicts inside the cluster, then an accelerating wave across the rest.
      const f = t < 0.55 ? (t / 0.55) * kShare : kShare + ((t - 0.55) / 0.45) ** 1.6 * (1 - kShare)
      const n = Math.min(order.length, Math.floor(f * order.length + (t >= 1 ? 1 : 0)))
      if (n > done) land(n)
      if (t >= 0.55 && !zoomedOut) {
        zoomedOut = true
        if (all) map.fitBounds(all, { padding: padding(map), duration: reduceMotion() ? 0 : 2200, bearing: 0 })
      }
    },
    (t) => t,
  )
  land(order.length)
  ui.caption({
    step: 1,
    detail: `All ${zones.length} areas checked against the permit register: ${counts.legal} have a valid permit, ${flagged} do not fully.`,
    counts,
  })
  await wait(1500, signal)

  // 3. Hide the legal ones, and pull the camera in on what is left.
  ui.caption({ step: 2, detail: `${counts.legal} permitted cuts set aside. ${flagged} cuts left to investigate.`, counts })
  const flaggedBounds = boundsOf([fc(zones.filter((z) => z.cls !== 'legal').map((z) => z.f))])
  if (flaggedBounds) void fly(map, flaggedBounds, signal, { maxZoom: 9.5, duration: 2200, settle: 0 }).catch(() => undefined)
  await tween(1100, signal, (t) => setLegalOpacity(map, 1 - t))
  setFilter(map, ['!=', ['get', 'classification'], 'legal'])
  await wait(1300, signal)

  if (!target || !journeyP) {
    ui.caption({ step: 2, detail: 'None of the flagged cuts has a truck traced to it yet.', counts })
    ui.done()
    return
  }

  // 4. Focus the most severe traced case.
  const zone = zones.find((z) => z.f.properties.case_id === target.id || `CASE-${z.f.id}` === target.id)
  const zoneFc = fc(zone ? [zone.f] : [])
  ;(map.getSource('focus') as GeoJSONSource).setData(zoneFc)
  ui.caption({
    step: 3,
    detail: `${target.id.replace('CASE-', 'Case ')} · ${target.area_ha.toFixed(1)} ha cut with no permit · severity ${target.severity} of 100.`,
  })
  const focusBounds: Bounds =
    (zone && boundsOf([zoneFc])) || [
      [target.centroid[0] - 0.01, target.centroid[1] - 0.01],
      [target.centroid[0] + 0.01, target.centroid[1] + 0.01],
    ]
  await fly(map, focusBounds, signal, { maxZoom: 13.5, duration: 3000, settle: -500, bearing: 6 })
  const pulse = el('div', 'demo-pulse')
  markers.push(new Marker({ element: pulse }).setLngLat(zone?.c ?? target.centroid).addTo(map))
  drift(map, { dz: 0.45, bearing: -4, ms: 3600 })
  await wait(1700, signal)

  // 5. Tachograph: find the trucks and draw their trail (the caption lands while the camera is still easing).
  ui.caption({ step: 4, detail: 'Scanning tachograph logs for trucks that stopped at the cut…' })
  const [{ journey, roadKm }] = await Promise.all([journeyP, wait(1500, signal)])
  if (signal.aborted) throw aborted()
  const trucks = unique(journey.legs.map((l) => l.vehicle_id))
  ui.caption({
    step: 4,
    detail: `${trucks.length} truck${trucks.length === 1 ? '' : 's'} found: ${list(trucks)}. Following the recorded trail on the road network…`,
  })
  const legs = journey.legs
    .map((l) => ({ coords: l.path.map((p) => [p.lon, p.lat] as [number, number]), truck: trucks.indexOf(l.vehicle_id) }))
    .filter((l) => l.coords.length > 1)
  const routeAll = fc(legs.map((l) => line(l.coords, l.truck)))
  const wide = boundsOf([routeAll, zoneFc])
  if (wide) await fly(map, wide, signal, { maxZoom: 12, duration: 2400, settle: -300, bearing: -8, pitch: 14 })
  const head = el('div', 'demo-truck')
  const headMarker = new Marker({ element: head }).setLngLat(legs[0]?.coords[0] ?? target.centroid).addTo(map)
  markers.push(headMarker)
  const total = legs.reduce((s, l) => s + l.coords.length, 0)
  drift(map, { dz: 0.2, bearing: 6, pitch: 24, ms: 5200 })
  await tween(
    reduceMotion() ? 10 : 4600,
    signal,
    (t) => {
      let left = Math.max(2, Math.round(t * total))
      const parts: { coords: [number, number][]; truck: number }[] = []
      for (const l of legs) {
        if (left <= 1) break
        parts.push({ coords: l.coords.slice(0, Math.min(l.coords.length, left)), truck: l.truck })
        left -= l.coords.length
      }
      ;(map.getSource('route') as GeoJSONSource).setData(fc(parts.map((p) => line(p.coords, p.truck))))
      const last = parts[parts.length - 1]
      if (last?.coords.length) {
        headMarker.setLngLat(last.coords[last.coords.length - 1])
        head.classList.toggle('next', last.truck > 0)
      }
    },
    easeSine,
  )
  ui.caption({
    step: 4,
    detail: `${roadKm.toFixed(0)} km of transport reconstructed by road · journey confidence ${(journey.confidence * 100).toFixed(0)}%.`,
  })
  await wait(1900, signal)

  // 6. Warehouse (deposits) and hand-offs.
  const deposits = depositStops(journey)
  for (const d of deposits)
    markers.push(new Marker({ element: pinElement(d.label, 'deposit'), anchor: 'bottom', offset: [0, 7] }).setLngLat(d.at).addTo(map))
  const h = journey.handoffs[0]
  ui.caption({
    step: 5,
    detail: deposits.length
      ? `Timber unloaded at ${list(unique(deposits.map((d) => d.label)))}.` +
        (h ? ` Reloaded from ${h.from_vehicle} onto ${h.to_vehicle} on ${shortTime(h.ts)}.` : '')
      : 'No deposit stop recorded: the timber went straight onward.',
  })
  if (deposits.length) drift(map, { center: deposits[0].at, dz: Math.max(0, 11.6 - map.getZoom()), bearing: 0, pitch: 0, ms: 2600 })
  await wait(3500, signal)

  // 7. Border.
  const borders = journey.border_events
  for (const b of borders) {
    markers.push(new Marker({ element: pinElement(b.name, 'border'), anchor: 'bottom', offset: [0, 7] }).setLngLat([b.lon, b.lat]).addTo(map))
    // Where the timber left the country: a pulse on the crossing and a tag below it.
    const exit = el('div', 'demo-exit')
    exit.append(el('span', 'demo-exit-ring'), el('span', 'demo-exit-tag', `Left the country · ${shortTime(b.ts)}`))
    markers.push(new Marker({ element: exit, anchor: 'top', offset: [0, -9] }).setLngLat([b.lon, b.lat]).addTo(map))
  }
  ui.caption({
    step: 6,
    detail: borders.length
      ? `${borders[0].vehicle_id} crossed the border at ${borders[0].name} on ${shortTime(borders[0].ts)}. This is where the timber left the country.`
      : 'No border crossing: the timber stayed inside the country.',
  })
  if (borders[0]) drift(map, { center: [borders[0].lon, borders[0].lat], dz: Math.max(0, 11.2 - map.getZoom()), bearing: 8, pitch: 20, ms: 2800 })
  await wait(borders.length ? 3600 : 2000, signal)

  // 8. Evidence: top cases appear one by one, the investigated one is "clicked" and opens its report.
  ui.caption({ step: 7, detail: 'Collecting the most severe cases into evidence reports…' })
  const ev: EvidenceState = { cases: top, shown: 0, pressed: null, picked: null, pdf: undefined }
  const push = () => ui.evidence({ ...ev })
  if (map.getContainer().clientWidth >= 1000 && !reduceMotion())
    map.easeTo({ padding: { ...padding(map), right: 500 }, bearing: 0, pitch: 0, duration: 1600, easing: easeInOut })
  push()
  for (let i = 1; i <= top.length; i++) {
    await wait(i === 1 ? 700 : 520 + Math.random() * 240, signal)
    ev.shown = i
    push()
  }
  await wait(1100, signal)
  ev.pressed = target.id
  push()
  await wait(380, signal)
  ev.pressed = null
  ev.picked = target.id
  push()
  ui.caption({ step: 7, detail: `${target.id.replace('CASE-', 'Case ')} selected. Opening its evidence report…` })
  await wait(650, signal)
  ev.pdf = 'loading'
  push()
  const url = (await pdfs.get(target.id)) ?? null
  if (signal.aborted) throw aborted()
  ev.pdf = url
  push()
  ui.caption({
    step: 7,
    detail: url
      ? `The report bundles the permit check, satellite evidence, tachograph trail and border crossing for ${target.id.replace('CASE-', 'Case ')}.`
      : 'The report could not be loaded right now. The evidence pack can still be downloaded from the detector.',
  })
  ui.done()
}

/** Deposit stops with their deposit id, read from the legs that arrive at or leave them. */
function depositStops(j: Journey) {
  const out: { label: string; at: [number, number] }[] = []
  const seen = new Set<string>()
  for (const s of j.stops) {
    if (s.kind !== 'deposit') continue
    const key = `${s.lon.toFixed(3)},${s.lat.toFixed(3)}`
    if (seen.has(key)) continue
    seen.add(key)
    const node = j.legs
      .filter((l) => l.vehicle_id === s.vehicle_id)
      .flatMap((l) => [l.to_node, l.from_node])
      .find((n) => n.startsWith('deposit:'))
    out.push({ label: node ? `Deposit ${node.split(':')[1]}` : (s.name ?? 'Deposit'), at: [s.lon, s.lat] })
  }
  return out
}

// ---------------------------------------------------------------- page

const VERDICT: Record<string, string> = { illegal: 'No permit', partial: 'Beyond permit', legal: 'Permitted' }

function EvidencePanel({ ev }: { ev: EvidenceState }) {
  const open = ev.pdf !== undefined
  return (
    <aside className="demo-evidence panel" aria-label="Evidence for the most severe cases">
      <header>
        <span className="demo-kicker">Evidence</span>
        <h3>Top {ev.cases.length} cases by severity</h3>
      </header>
      <ol className={`demo-cases${open ? ' compact' : ''}`}>
        {ev.cases.slice(0, ev.shown).map((c, i) => (
          <li
            key={c.id}
            className={[
              'demo-case',
              ev.pressed === c.id ? 'pressed' : '',
              ev.picked === c.id ? 'picked' : ev.picked ? 'dim' : '',
            ].join(' ')}
            style={{ '--c': `var(--${c.classification})` } as React.CSSProperties}
          >
            <span className="demo-case-rank">{i + 1}</span>
            <span className="demo-case-main">
              <b>{c.id.replace('CASE-', '')}</b>
              <small>
                {c.area_ha.toFixed(1)} ha · {c.vehicles} truck{c.vehicles === 1 ? '' : 's'}
                {c.border_crossed ? ' · border' : ''}
              </small>
            </span>
            <span className="demo-case-side">
              <span className="demo-case-sev">{c.severity}</span>
              <small>
                <i /> {VERDICT[c.classification] ?? c.classification}
              </small>
            </span>
          </li>
        ))}
      </ol>
      <div className={`demo-pdf${open ? ' open' : ''}`}>
        {ev.pdf === 'loading' && <p className="demo-pdf-note">Rendering the report…</p>}
        {ev.pdf === null && <p className="demo-pdf-note">Report unavailable.</p>}
        {typeof ev.pdf === 'string' && ev.pdf !== 'loading' && (
          <iframe title="Case evidence report (PDF)" src={`${ev.pdf}#toolbar=0&navpanes=0&view=FitH`} />
        )}
      </div>
    </aside>
  )
}

function DemoStage({ onRestart }: { onRestart: () => void }) {
  const container = useRef<HTMLDivElement>(null)
  const map = useMap(container, { tone: 'dark', navigation: false, zoom: 6.2, center: [25, 45.9] })
  const qc = useQueryClient()
  const sweepRef = useRef<HTMLDivElement>(null)
  const [caption, setCaption] = useState<Caption>({ step: 0, detail: 'Loading the latest detection run…' })
  const [error, setError] = useState<string | null>(null)
  const [finished, setFinished] = useState(false)
  const [evidence, setEvidence] = useState<EvidenceState | null>(null)

  useEffect(() => {
    if (!map) return
    addLayers(map)
    const ctrl = new AbortController()
    const markers: Marker[] = []
    const pdfUrls: string[] = []
    const ui: RunUi = {
      caption: setCaption,
      sweep: (x) => {
        const s = sweepRef.current
        if (!s) return
        s.hidden = x == null
        if (x != null) s.style.transform = `translateX(${x}px)`
      },
      evidence: setEvidence,
      done: () => setFinished(true),
    }
    runDemo(map, qc, ui, markers, pdfUrls, ctrl.signal).catch((e: unknown) => {
      if (e instanceof DOMException && e.name === 'AbortError') return
      setError(e instanceof Error ? e.message : 'The demo could not load the run.')
    })
    return () => {
      ctrl.abort()
      markers.forEach((m) => m.remove())
      pdfUrls.forEach((u) => URL.revokeObjectURL(u))
    }
  }, [map, qc])

  return (
    <section className={`stage demo-stage${evidence ? ' has-evidence' : ''}`} aria-label="Detection run demo">
      <h1 className="visually-hidden">Detection run demo</h1>
      <div ref={container} className="stage-map" />

      <div className="demo-sweep" ref={sweepRef} hidden aria-hidden="true">
        <span className="demo-sweep-tag after">After</span>
        <span className="demo-sweep-tag before">Before</span>
      </div>

      <header className="demo-top">
        <Link to="/" className="demo-brand" aria-label="ForestGuard home">
          <Wordmark />
        </Link>
        <div className="demo-actions">
          <button type="button" className="btn btn-ghost btn-sm" onClick={onRestart}>
            Restart
          </button>
          <Link to="/detector" className="btn btn-ghost btn-sm">
            Exit
          </Link>
        </div>
      </header>

      {evidence && <EvidencePanel ev={evidence} />}

      <div className="demo-caption panel" aria-live="polite">
        <ol className="demo-progress" aria-label={`Step ${caption.step + 1} of ${STEPS.length}`}>
          {STEPS.map((s, i) => (
            <li key={s} className={i < caption.step ? 'done' : i === caption.step ? 'active' : ''} />
          ))}
        </ol>
        <span className="demo-kicker">
          Step {caption.step + 1} of {STEPS.length}
        </span>
        <h2 key={caption.step}>{STEPS[caption.step]}</h2>
        <p>{error ?? caption.detail}</p>
        {caption.counts && (
          <div className="demo-counts">
            <span className="legal">
              <i /> {caption.counts.legal} permitted
            </span>
            <span className="partial">
              <i /> {caption.counts.partial} partial
            </span>
            <span className="illegal">
              <i /> {caption.counts.illegal} illegal
            </span>
          </div>
        )}
        {(error || finished) && (
          <div className="demo-end">
            <button type="button" className="btn btn-mint btn-sm" onClick={onRestart}>
              Run again
            </button>
            <Link to="/detector" className="btn btn-ghost btn-sm">
              Open the detector
            </Link>
          </div>
        )}
      </div>
    </section>
  )
}

export default function DemoRun() {
  const [run, setRun] = useState(0)
  const navigate = useNavigate()
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && navigate('/detector')
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [navigate])
  return <DemoStage key={run} onRestart={() => setRun((r) => r + 1)} />
}
