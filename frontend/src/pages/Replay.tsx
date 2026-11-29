import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import type { CaseDetail, Journey } from '../api/types'
import { useCase, useRoadJourney } from '../api/hooks'
import { ErrorBox } from '../components/Status'
import { createClock, useClockValue, type Clock } from '../replay/clock'
import JourneyMap, { type CameraRequest } from '../replay/JourneyMap'
import { activeLeg, buildModel, formatClock, type ReplayEvent, type ReplayModel } from '../replay/model'
import './demo.css'

const SPEEDS = [0.5, 1, 2, 4]
const DOCK_WIDTH = 392
// Playback is paced in real seconds, not simulated time: a drive lasts minutes while a
// truck can stay parked for a day, so at one fixed rate each route would fill in a blink.
const LEG_SECONDS = 10
const PARKED_SECONDS = 1.5

/** The next simulated time after t, advancing dt real seconds at 1x speed. */
function advance(model: ReplayModel, t: number, dt: number) {
  const edges = [0, ...model.legs.flatMap((l) => [l.dep, l.arr]), model.duration]
  // The stretch between the departures / arrivals around t.
  const from = Math.max(...edges.filter((e) => e <= t))
  const to = Math.min(model.duration, ...edges.filter((e) => e > t))
  const driving = model.legs.some((l) => l.dep <= from && l.arr >= to)
  // Never step past the end of the stretch, so a drive is not skipped into.
  return Math.min(to, t + (dt * (to - from)) / (driving ? LEG_SECONDS : PARKED_SECONDS))
}

/** How far t has advanced from a to b, from 0 to 1. */
function fraction(t: number, a: number, b: number) {
  if (b <= a) return t >= b ? 1 : 0
  return Math.min(1, Math.max(0, (t - a) / (b - a)))
}

function Shell({ caseId, demo = false, children }: { caseId: string; demo?: boolean; children: React.ReactNode }) {
  return (
    <section className={`stage replay-stage${demo ? ' demo' : ''}`} aria-label="3D journey replay">
      <h1 className="visually-hidden">3D journey replay for {caseId}</h1>
      {children}
    </section>
  )
}

export default function Replay() {
  const { caseId = '' } = useParams()
  const demo = useSearchParams()[0].get('demo') === '1'
  const caseQ = useCase(caseId)
  const journeyQ = useRoadJourney(caseId)
  const model = useMemo(() => (journeyQ.data ? buildModel(journeyQ.data.journey) : null), [journeyQ.data])

  let message: React.ReactNode = null
  if (journeyQ.isPending) message = <p className="status">Routing the journey on the road network…</p>
  else if (journeyQ.isError) message = <ErrorBox error={journeyQ.error} onRetry={() => void journeyQ.refetch()} />
  else if (!model) message = <p className="status">This case has no recorded transport legs.</p>
  else if (caseQ.isPending) message = <p className="status">Loading the case…</p>

  if (message || !model || !journeyQ.data)
    return (
      <Shell caseId={caseId} demo={demo}>
        <div className="replay-wait panel">
          {message}
          <Link to="/detector" className="btn btn-ghost btn-sm">
            Back to the detector
          </Link>
        </div>
      </Shell>
    )

  return (
    <Shell caseId={caseId} demo={demo}>
      <ReplayView
        key={caseId}
        caseId={caseId}
        detail={caseQ.data ?? null}
        journey={journeyQ.data.journey}
        roadKm={journeyQ.data.roadKm}
        model={model}
        demo={demo}
      />
    </Shell>
  )
}

const nodeLabel = (n: string) => {
  const [kind, ...rest] = n.split(':')
  return kind === 'zone' ? 'the cut' : `${kind} ${rest.join(':')}`.trim()
}

function ReplayView({
  caseId,
  detail,
  journey,
  model,
  roadKm,
  demo,
}: {
  demo: boolean
  caseId: string
  detail: CaseDetail | null
  journey: Journey
  model: ReplayModel
  roadKm: number
}) {
  const clock = useMemo<Clock>(() => createClock(model.duration), [model.duration])
  const time = useClockValue(clock)
  const [playing, setPlaying] = useState(false)
  // Demo mode starts playing on its own once the scene has had a moment to load.
  useEffect(() => {
    if (!demo) return
    const id = window.setTimeout(() => setPlaying(true), 1800)
    return () => window.clearTimeout(id)
  }, [demo])
  const [speed, setSpeed] = useState(1)
  const [follow, setFollow] = useState(false)
  const [camera, setCamera] = useState<CameraRequest>({ kind: 'overview', seq: 0 })
  const zone = detail?.zone ?? null

  // Playback: advances the clock directly; React only sees throttled updates.
  useEffect(() => {
    if (!playing) return
    let raf = 0
    let last = performance.now()
    const tick = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000)
      last = now
      clock.set(advance(model, clock.get(), dt * speed))
      if (clock.get() >= clock.duration) setPlaying(false)
      else raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [playing, speed, clock, model])

  const leg = activeLeg(model.legs, time)
  const pastEvents = model.events.filter((e) => e.t <= time)
  const current: ReplayEvent | undefined = pastEvents[pastEvents.length - 1]
  const progress = model.duration ? time / model.duration : 0

  // Road distance covered so far, summed over legs.
  const legKm = (l: (typeof model.legs)[number]) => {
    let d = 0
    for (let i = 1; i < l.coords.length; i++) {
      const [a, b] = [l.coords[i - 1], l.coords[i]]
      d += Math.hypot((b[0] - a[0]) * Math.cos((a[1] * Math.PI) / 180), b[1] - a[1]) * 111.32
    }
    return d
  }
  const totalKm = model.legs.reduce((s, l) => s + legKm(l), 0)
  const doneKm = model.legs.reduce((s, l) => {
    if (time <= l.dep) return s
    if (time >= l.arr) return s + legKm(l)
    return s + legKm(l) * ((time - l.dep) / (l.arr - l.dep || 1))
  }, 0)

  const stepEvent = (dir: 1 | -1) => {
    const t = clock.get()
    const e =
      dir > 0 ? model.events.find((ev) => ev.t > t + 1) : [...model.events].reverse().find((ev) => ev.t < t - 1)
    clock.set(e ? e.t : dir > 0 ? model.duration : 0)
  }
  const togglePlay = () => {
    if (!playing && clock.get() >= clock.duration) clock.set(0)
    setPlaying((p) => !p)
  }
  const setCam = (kind: CameraRequest['kind']) => setCamera((c) => ({ kind, seq: c.seq + 1 }))
  const toggleFollow = () => {
    setCam(follow ? 'overview' : 'follow')
    setFollow(!follow)
  }

  // Keep the current event in view as the timeline advances.
  const dockRef = useRef<HTMLDivElement>(null)
  const eventsRef = useRef<HTMLOListElement>(null)
  const currentIndex = pastEvents.length - 1
  useEffect(() => {
    const dock = dockRef.current
    const item = eventsRef.current?.children[currentIndex]
    if (!dock || !item) return
    const box = dock.getBoundingClientRect()
    const row = item.getBoundingClientRect()
    const centred = dock.scrollTop + row.top - box.top - (box.height - row.height) / 2
    dock.scrollTo({
      top: currentIndex === 0 ? 0 : centred,
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
    })
  }, [currentIndex])

  // Keyboard: space plays/pauses, arrows step between events.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement).tagName
      if (tag === 'INPUT' || tag === 'SELECT' || tag === 'BUTTON' || tag === 'TEXTAREA') return
      if (e.key === ' ') {
        e.preventDefault()
        togglePlay()
      } else if (e.key === 'ArrowRight') stepEvent(1)
      else if (e.key === 'ArrowLeft') stepEvent(-1)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  const summary = detail
    ? {
        id: detail.id,
        title: detail.title,
        classification: detail.classification,
        severity: detail.severity,
        area_ha: detail.area_ha,
        detected_at: detail.detected_at,
        vehicles: detail.vehicles,
        border_crossed: detail.border_crossed,
        tamper_flag: detail.tamper_flag,
        centroid: detail.centroid,
      }
    : null

  return (
    <>
      <JourneyMap
        model={model}
        journey={journey}
        zone={zone}
        summary={summary}
        clock={clock}
        follow={follow}
        camera={camera}
        panelRight={demo ? 0 : DOCK_WIDTH}
      />

      <div className="replay-hud">
        <nav className="crumbs" aria-label="Breadcrumb">
          <Link to="/detector">&larr; {demo ? 'Exit demo' : 'Detector'}</Link>
          {demo ? <Link to="/demo">Run again</Link> : <Link to={`/cases/${caseId}`}>Case file</Link>}
        </nav>
        <div className="replay-clock" aria-live="off">
          {formatClock(model.t0, time)}
        </div>
        {current && (
          <div key={current.t + current.label} className={`replay-event ev-${current.kind}`}>
            <strong>{current.label}</strong>
            <small>{current.detail}</small>
          </div>
        )}
      </div>

      <aside className="dock" aria-label="Journey" hidden={demo}>
        <div className="panel dock-scroll" ref={dockRef}>
          <div className="panel-head">
            <h2>{detail?.title ?? caseId}</h2>
          </div>
          <p className="panel-note">
            <span className={`cls ${detail?.classification ?? 'illegal'}`}>{detail?.classification ?? 'case'}</span>
            {' · '}journey confidence {(journey.confidence * 100).toFixed(0)}% · {journey.handoffs.length} hand-off
            {journey.handoffs.length === 1 ? '' : 's'} · {journey.border_events.length ? 'border crossed' : 'no border crossing'}
          </p>

          <div className="alert-group">Trucks</div>
          <ul className="replay-legs">
            {model.legs.map((l) => (
              <li key={l.index} className={l === leg ? 'active' : ''}>
                <span
                  className="swatch swatch-progress"
                  style={{ ['--fill' as string]: fraction(time, l.dep, l.arr) }}
                />
                <Link to={`/vehicles/${encodeURIComponent(l.vehicleId)}`}>{l.vehicleId}</Link>
                <small>
                  {nodeLabel(l.from)} → {nodeLabel(l.to)} · {legKm(l).toFixed(1)} km · confidence{' '}
                  {(l.confidence * 100).toFixed(0)}%
                </small>
              </li>
            ))}
          </ul>

          <div className="alert-group">Timeline</div>
          <ol className="replay-events" ref={eventsRef}>
            {model.events.map((e, i) => (
              <li
                key={i}
                className={`ev-${e.kind}${e.t <= time ? ' past' : ''}${e === current ? ' current' : ''}`}
                // The rail below each event fills as time runs toward the next one.
                style={{ ['--fill' as string]: fraction(time, e.t, model.events[i + 1]?.t ?? model.duration) }}
              >
                <button type="button" onClick={() => clock.set(e.t)}>
                  <time>{formatClock(model.t0, e.t)}</time>
                  <strong>{e.label}</strong>
                  <small>{e.detail}</small>
                </button>
              </li>
            ))}
          </ol>
          <div className="replay-legend">
            <span>
              <i className="dot" style={{ background: '#a769ff' }} />
              Deposit
            </span>
            <span>
              <i className="dot" style={{ background: '#22d3ee' }} />
              Change of vehicle
            </span>
            <span>
              <i className="dot" style={{ background: '#ffb020' }} />
              Border
            </span>
            <span>
              <i className="dot" style={{ background: 'var(--illegal)' }} />
              Cut zone
            </span>
          </div>
          <p className="panel-note replay-note">
            Routes follow the OpenStreetMap road network (OSRM)
            {roadKm > 0 ? `, ${roadKm.toFixed(1)} km by road in total` : ''}. Imagery © Esri, terrain Mapzen / AWS.
          </p>
        </div>
      </aside>

      <div className="replay-bar panel" role="toolbar" aria-label="Replay controls">
        <div className="replay-bar-row">
          <button type="button" className="icon-btn" onClick={() => stepEvent(-1)} aria-label="Previous event">
            <svg viewBox="0 0 16 16" aria-hidden="true">
              <path d="M4 3v10M13 3 6 8l7 5z" fill="currentColor" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round" />
            </svg>
          </button>
          <button type="button" className="play-btn" onClick={togglePlay} aria-label={playing ? 'Pause' : 'Play'}>
            {playing ? (
              <svg viewBox="0 0 16 16" aria-hidden="true">
                <path d="M4.5 3h2.5v10H4.5zM9 3h2.5v10H9z" fill="currentColor" />
              </svg>
            ) : (
              <svg viewBox="0 0 16 16" aria-hidden="true">
                <path d="M5 3v10l8-5z" fill="currentColor" />
              </svg>
            )}
          </button>
          <button type="button" className="icon-btn" onClick={() => stepEvent(1)} aria-label="Next event">
            <svg viewBox="0 0 16 16" aria-hidden="true">
              <path d="M12 3v10M3 3l7 5-7 5z" fill="currentColor" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round" />
            </svg>
          </button>
          <div className="scrub" style={{ ['--p' as string]: progress }}>
            <input
              type="range"
              min={0}
              max={model.duration}
              step={60}
              value={time}
              onChange={(e) => clock.set(Number(e.target.value))}
              aria-label="Replay time"
              aria-valuetext={formatClock(model.t0, time)}
            />
            <div className="scrub-ticks" aria-hidden="true">
              {model.events.map((e, i) => (
                <i key={i} className={`ev-${e.kind}`} style={{ left: `${(e.t / model.duration) * 100}%` }} />
              ))}
            </div>
          </div>
          <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))} aria-label="Playback speed">
            {SPEEDS.map((s) => (
              <option key={s} value={s}>
                {s}×
              </option>
            ))}
          </select>
        </div>
        <div className="replay-bar-row replay-bar-sub">
          <span className="replay-km">
            <b>{doneKm.toFixed(1)}</b> of {totalKm.toFixed(1)} km driven
          </span>
          <label className="toggle">
            <input type="checkbox" checked={follow} onChange={toggleFollow} /> Follow transport
          </label>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => {
              setFollow(false)
              setCam('overview')
            }}
          >
            Overview
          </button>
        </div>
      </div>
    </>
  )
}
