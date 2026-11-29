import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { CaseSummary } from '../api/types'
import { ErrorBox } from '../components/Status'
import DetectorMap, { type CaseRoutes } from '../detector/DetectorMap'
import { fmtDate } from '../detector/format'
import { useDetectorData } from '../detector/useDetectorData'

const nodeName = (n: string) => {
  const [kind, ...rest] = n.split(':')
  if (kind === 'zone') return 'the cut'
  return `${kind} ${rest.join(':')}`.trim()
}

function Chevron() {
  return (
    <svg className="chev" viewBox="0 0 16 16" aria-hidden="true">
      <path d="M3.5 6 8 10.5 12.5 6" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  )
}

function AlertIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M8 1.8 15 14H1z" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" />
      <path d="M8 6.2v3.6M8 11.6v.4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  )
}

function CaseAlert({
  c,
  route,
  open,
  onToggle,
}: {
  c: CaseSummary
  route: CaseRoutes | undefined
  open: boolean
  onToggle: () => void
}) {
  const bodyId = `alert-${c.id}`
  return (
    <li className={`alert ${c.classification}`} data-open={open}>
      <button type="button" className="alert-toggle" aria-expanded={open} aria-controls={bodyId} onClick={onToggle}>
        <span className="sev-badge" title="Severity (0–100)">
          {c.severity}
        </span>
        <span className="alert-title">
          {c.classification === 'illegal' ? 'Illegal cut' : 'Partial permit'} · {c.area_ha.toFixed(1)} ha
          {c.tamper_flag && <span className="tag">tamper</span>}
          {c.border_crossed && <span className="tag">border</span>}
        </span>
        <Chevron />
        <span className="alert-sub">
          {c.id} · detected {fmtDate(c.detected_at)}
        </span>
      </button>
      {open && (
        <div className="alert-body" id={bodyId}>
          <h3>{c.vehicles ? 'Traced transport' : 'No truck traced to this cut yet'}</h3>
          {route && (
            <ul className="legs">
              {route.journey.legs.map((l) => (
                <li key={l.vehicle_id + l.dep_ts}>
                  {l.vehicle_id}: {nodeName(l.from_node)} → {nodeName(l.to_node)}
                  <small>
                    {new Date(l.dep_ts).toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })}
                    {' · '}confidence {(l.confidence * 100).toFixed(0)}%
                  </small>
                </li>
              ))}
            </ul>
          )}
          <div className="alert-actions">
            <Link className="btn btn-ghost btn-sm" to={`/cases/${c.id}`}>
              Case file
            </Link>
            {c.vehicles > 0 && (
              <Link className="btn btn-ghost btn-sm" to={`/replay/${c.id}`}>
                3D replay
              </Link>
            )}
          </div>
        </div>
      )}
    </li>
  )
}

function SplitNumber({ value, digits = 2, unit }: { value: number; digits?: number; unit?: string }) {
  const [int, frac] = value.toFixed(digits).split('.')
  return (
    <div className="metric-value">
      {Number(int).toLocaleString('en-GB')}
      {frac && <span className="dim">.{frac}</span>}
      {unit && <small>{unit}</small>}
    </div>
  )
}

export default function Dashboard() {
  const { dashboard, loss, routes, roadKm, routing } = useDetectorData()
  const [selected, setSelected] = useState<string | null>(null)
  const cases = dashboard.data?.cases ?? []
  const flagged = cases.filter((c) => c.classification !== 'legal')
  const select = (id: string) => setSelected((s) => (s === id ? null : id))
  const k = dashboard.data?.kpis

  return (
    <section className="stage" aria-label="Illegal timber detector">
      <h1 className="visually-hidden">Illegal timber detector</h1>
      <DetectorMap cases={cases} loss={loss.data} routes={routes} selected={selected} onSelect={select} />

      <div className="map-legend panel" aria-label="Legend">
        <span>
          <i className="dot" style={{ background: 'var(--illegal)' }} />
          Illegal
        </span>
        <span>
          <i className="dot" style={{ background: 'var(--partial)' }} />
          Partial permit
        </span>
        <span>
          <i className="route-swatch" />
          Truck route on roads{routing ? ' (routing…)' : ''}
        </span>
      </div>

      <Link to="/demo" className="btn btn-mint btn-sm view-run">
        <svg viewBox="0 0 16 16" aria-hidden="true">
          <path d="M5 3v10l8-5z" fill="currentColor" />
        </svg>
        View run
      </Link>

      <aside className="dock" aria-label="Alerts">
        <div className="panel dock-scroll">
          <div className="panel-head">
            <h2>Alerts</h2>
            {dashboard.data && <span className="count">run {dashboard.data.run_id}</span>}
          </div>
          {dashboard.isError && (
            <div style={{ padding: '0 12px 12px' }}>
              <ErrorBox error={dashboard.error} onRetry={() => void dashboard.refetch()} />
            </div>
          )}
          {dashboard.isPending && <p className="panel-note">Loading the latest detection run…</p>}
          {dashboard.data && (
            <>
              <div className="alert-group">
                <AlertIcon />
                Cuts without a valid permit <span className="count">({flagged.length})</span>
              </div>
              {flagged.length === 0 ? (
                <p className="panel-note">No illegal or partial cuts in the latest run.</p>
              ) : (
                <ul className="alerts">
                  {flagged.map((c) => (
                    <CaseAlert
                      key={c.id}
                      c={c}
                      route={routes.find((r) => r.caseId === c.id)}
                      open={selected === c.id}
                      onToggle={() => select(c.id)}
                    />
                  ))}
                </ul>
              )}
              <p className="panel-note">
                Routes are drawn on the OpenStreetMap road network between the recorded stops.
              </p>
            </>
          )}
        </div>
      </aside>

      {k && (
        <div className="metrics">
          <div className="panel metric" style={{ flex: '1.25 1 0' }}>
            <div className="metric-label">
              <span>Forest cut without a permit</span>
            </div>
            <SplitNumber value={k.illegal_ha} unit="ha" />
            <div className="metric-strip">
              {flagged.slice(0, 5).map((c) => (
                <div key={c.id} className={c.classification === 'partial' ? 'hot' : ''}>
                  <b>{c.area_ha.toFixed(1)}</b>
                  {c.id.replace('CASE-', '')}
                </div>
              ))}
            </div>
          </div>
          <div className="panel metric" style={{ flex: '1 1 0' }}>
            <div className="metric-label">
              <span>Investigation load</span>
            </div>
            <div className="metric-grid">
              <div>
                <b>{k.open_cases}</b>
                <span>open cases</span>
              </div>
              <div>
                <b>{k.vehicles_involved}</b>
                <span>trucks involved</span>
              </div>
              <div>
                <b>{k.border_crossings}</b>
                <span>border crossings</span>
              </div>
              <div>
                <b>{roadKm ? roadKm.toFixed(0) : '–'}</b>
                <span>km traced by road</span>
              </div>
            </div>
          </div>
        </div>
      )}
    </section>
  )
}
