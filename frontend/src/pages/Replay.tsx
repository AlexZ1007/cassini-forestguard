import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import type { CaseDetail, Journey } from '../api/types'
import { useCase, useJourney } from '../api/hooks'
import { ErrorBox, Loading } from '../components/Status'
import { createClock, useClockValue, type Clock } from '../replay/clock'
import JourneyMap, { type CameraRequest } from '../replay/JourneyMap'
import { activeLeg, buildModel, formatClock, type ReplayModel } from '../replay/model'

// Simulated hours per real second.
const SPEEDS = [0.5, 1, 2, 4, 8]

export default function Replay() {
  const { caseId = '' } = useParams()
  const caseQ = useCase(caseId)
  const journeyQ = useJourney(caseId)
  const model = useMemo(() => (journeyQ.data ? buildModel(journeyQ.data) : null), [journeyQ.data])

  const header = (
    <p className="replay-back">
      <Link to="/">&larr; Dashboard</Link> · <Link to={`/cases/${caseId}`}>Case detail</Link>
    </p>
  )
  let body
  if (journeyQ.isPending) body = <Loading what="journey" />
  else if (journeyQ.isError)
    body = <ErrorBox error={journeyQ.error} onRetry={() => void journeyQ.refetch()} />
  else if (!model) body = <p className="status">This case has no recorded transport legs.</p>
  else if (caseQ.isPending) body = <Loading what="case" />
  else
    body = (
      <ReplayView
        key={caseId}
        caseId={caseId}
        detail={caseQ.data ?? null}
        journey={journeyQ.data}
        model={model}
      />
    )
  return (
    <>
      {header}
      {body}
    </>
  )
}

function ReplayView({
  caseId,
  detail,
  journey,
  model,
}: {
  caseId: string
  detail: CaseDetail | null
  journey: Journey
  model: ReplayModel
}) {
  const clock = useMemo<Clock>(() => createClock(model.duration), [model.duration])
  const time = useClockValue(clock)
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState(2)
  const [follow, setFollow] = useState(false)
  const [showTrees, setShowTrees] = useState(true)
  const [treeCount, setTreeCount] = useState<number | null>(null)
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
      clock.set(clock.get() + dt * speed * 3600)
      if (clock.get() >= clock.duration) setPlaying(false)
      else raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [playing, speed, clock])

  const leg = activeLeg(model.legs, time)
  const pastEvents = model.events.filter((e) => e.t <= time)
  const current = pastEvents[pastEvents.length - 1]

  const stepEvent = (dir: 1 | -1) => {
    const t = clock.get()
    const e =
      dir > 0
        ? model.events.find((ev) => ev.t > t + 1)
        : [...model.events].reverse().find((ev) => ev.t < t - 1)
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

  return (
    <section className="replay">
      <div className="replay-stage">
        <JourneyMap
          model={model}
          journey={journey}
          zone={zone}
          clock={clock}
          follow={follow}
          camera={camera}
          showTrees={showTrees}
          onTreesLoaded={setTreeCount}
        />
        <div className="replay-hud">
          <div className="replay-title">
            <span className={`cls ${detail?.classification ?? 'illegal'}`}>
              {detail?.classification ?? 'case'}
            </span>
            <strong>{detail?.title ?? caseId}</strong>
          </div>
          <div className="replay-clock">{formatClock(model.t0, time)}</div>
          {current && (
            <div className={`replay-event ev-${current.kind}`}>
              <strong>{current.label}</strong> <small>{current.detail}</small>
            </div>
          )}
        </div>
        <div className="replay-controls" role="toolbar" aria-label="Replay controls">
          <button type="button" onClick={() => stepEvent(-1)} title="Previous event">
            ⏮
          </button>
          <button type="button" className="primary" onClick={togglePlay}>
            {playing ? '❚❚ Pause' : '▶ Play'}
          </button>
          <button type="button" onClick={() => stepEvent(1)} title="Next event">
            ⏭
          </button>
          <input
            type="range"
            min={0}
            max={model.duration}
            step={60}
            value={time}
            onChange={(e) => clock.set(Number(e.target.value))}
            aria-label="Replay time"
          />
          <select
            value={speed}
            onChange={(e) => setSpeed(Number(e.target.value))}
            aria-label="Playback speed"
          >
            {SPEEDS.map((s) => (
              <option key={s} value={s}>
                {s} h/s
              </option>
            ))}
          </select>
          <label className="follow">
            <input type="checkbox" checked={follow} onChange={toggleFollow} /> Follow truck
          </label>
          <label className="follow">
            <input
              type="checkbox"
              checked={showTrees}
              onChange={() => setShowTrees(!showTrees)}
            />{' '}
            Trees
          </label>
          <button
            type="button"
            onClick={() => {
              setFollow(false)
              setCam('overview')
            }}
          >
            Overview
          </button>
        </div>
      </div>

      <aside className="replay-side">
        <h2>Vehicles</h2>
        <ul className="replay-legs">
          {model.legs.map((l) => (
            <li key={l.index} className={l === leg ? 'active' : ''}>
              <span className="swatch" style={{ background: `rgb(${l.color.join(',')})` }} />
              <Link to={`/vehicles/${encodeURIComponent(l.vehicleId)}`}>{l.vehicleId}</Link>
              <small>
                {nodeLabel(l.from)} → {nodeLabel(l.to)} · conf {(l.confidence * 100).toFixed(0)}%
              </small>
            </li>
          ))}
        </ul>
        <p className="muted">
          Journey confidence {(journey.confidence * 100).toFixed(0)}% · {journey.handoffs.length}{' '}
          hand-off(s) · {journey.border_events.length ? 'border crossed' : 'no border crossing'}
        </p>

        <h2>Timeline</h2>
        <ol className="replay-events">
          {model.events.map((e, i) => (
            <li
              key={i}
              className={`ev-${e.kind}${e.t <= time ? ' past' : ''}${e === current ? ' current' : ''}`}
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
            <i className="dot" style={{ background: '#ff3b30' }} />
            Risk zone (cut)
          </span>
        </div>
        <p className="muted replay-note">
          Imagery © Esri. Trees are placed where the imagery looks like forest canopy
          {treeCount !== null ? ` (${treeCount.toLocaleString()} drawn)` : ''}; they are a
          visual aid, not analysis output.
        </p>
      </aside>
    </section>
  )
}

const nodeLabel = (n: string) => {
  const [kind, ...rest] = n.split(':')
  const name = rest.join(':')
  return kind === 'zone' ? 'risk zone' : name || n
}
