import type { Map as MlMap } from 'maplibre-gl'
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import type { Quantiles } from '../api/types'
import type { Cell, LngLat } from '../predictor/engine'
import type { Locality } from '../predictor/localities'
import LocalitySearch from '../predictor/LocalitySearch'
import PredictorDemo from '../predictor/PredictorDemo'
import PredictorMap from '../predictor/PredictorMap'
import '../predictor/predictor-demo.css'
import { DEFAULT_CENTER, DEFAULT_RADIUS, usePredictor, type PredictorState } from '../predictor/usePredictor'

const NBSP = ' '
const pct = (v: number) => `${Math.round(v * 100)}%`
const km = (m: number) => (m < 1000 ? `${Math.round(m)} m` : `${(m / 1000).toFixed(1)} km`)
const group = (n: number) => Math.round(Math.abs(n)).toString().replace(/\B(?=(\d{3})+(?!\d))/g, NBSP)
/** Total in RON with thousands separators, e.g. "241 080 RON". */
const ron = (v: number) => `${v < -0.5 ? '−' : ''}${group(v)}${NBSP}RON`
/** RON/m³ as a whole number. */
const ronM3 = (v: number) => `${v < -0.5 ? '−' : ''}${group(v)}`
const range = (q: Quantiles) => `${ronM3(q.p10)} to ${ronM3(q.p90)}`

function ZoneDetail({ cell, state }: { cell: Cell; state: PredictorState }) {
  const m = cell.model
  // Model drivers are RON/m³ effects on the cost (positive = costlier); heuristic ones are score points.
  const drivers = m
    ? m.drivers.map((d) => ({ key: d.feature, label: d.label, impact: d.impact, good: d.impact <= 0 }))
    : cell.drivers.map((d) => ({ key: d.key, label: d.label, impact: d.impact, good: d.impact >= 0 }))
  const max = Math.max(m ? 0.01 : 1, ...drivers.map((d) => Math.abs(d.impact)))
  const a = state.analysis?.scan?.assumptions
  return (
    <div className="detail">
      <dl>
        <div>
          <dt>Forest cover</dt>
          <dd>{pct(cell.forest)}</dd>
        </div>
        <div>
          <dt>Mean slope</dt>
          <dd>{cell.slopeDeg.toFixed(0)}°</dd>
        </div>
        <div>
          <dt>To nearest road or track</dt>
          <dd>{km(cell.skidM)}</dd>
        </div>
        <div>
          <dt>Elevation</dt>
          <dd>{Math.round(cell.elevationM)} m</dd>
        </div>
        {m?.volume_m3 != null && (
          <div>
            <dt>Harvestable volume (estimate)</dt>
            <dd>
              {group(m.volume_m3)}
              {NBSP}m³
            </dd>
          </div>
        )}
        {state.haul && (
          <div style={{ gridColumn: '1 / -1' }}>
            <dt>Haul by road to {state.haul.sawmill.name}</dt>
            <dd>
              {(state.haul.road.distanceM / 1000).toFixed(1)} km · {Math.round(state.haul.road.durationS / 60)} min
            </dd>
          </div>
        )}
      </dl>
      <h3 className="alert-group" style={{ margin: '0 0 10px' }}>
        {m ? 'What drives the cost (RON/m³)' : `Why it scores ${cell.score}`}
      </h3>
      <ul className="drivers">
        {drivers.map((d) => {
          const w = (Math.abs(d.impact) / max) * 50
          return (
            <li key={d.key}>
              <span>{d.label}</span>
              <span className="driver-bar" aria-hidden="true">
                <i className={d.good ? 'pos' : 'neg'} style={{ width: `${w}%` }} />
              </span>
              <output>
                {d.impact >= 0 ? '+' : '−'}
                {Math.abs(d.impact).toFixed(m ? 1 : 0)}
              </output>
            </li>
          )
        })}
      </ul>
      {m && (
        <p className="detail-note">
          Positive values raise the cost, negative values lower it.
          {a &&
            ` Assumed: timber ${a.timber_price_ron_m3} RON/m³, standing volume ${a.standing_volume_m3_ha} m³/ha, ${Math.round(a.harvest_share * 100)}% harvested.`}
        </p>
      )}
      {m && m.flags.length > 0 && (
        <ul className="warnings detail-flags">
          {m.flags.map((f) => (
            <li key={f}>{f.replace(/_/g, ' ')}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

/** Demo start view: the Carpathian bend around Brașov, before a locality is picked. */
const DEMO_VIEW = { center: [25.58, 45.53] as LngLat, zoom: 10 }
/** Demo framing: the area sits between the caption (top left) and the dock (right). */
const DEMO_FRAME = { top: 90, bottom: 50, left: 500, right: 440 }

/** The predictor page. With `demo`, it starts empty and a script drives the search (see PredictorDemo). */
export default function Predictor({ demo }: { demo?: { onRestart: () => void } } = {}) {
  const state = usePredictor(demo ? { center: null, radiusKm: DEFAULT_RADIUS } : { center: DEFAULT_CENTER, radiusKm: DEFAULT_RADIUS })
  const { analysis, status, selected, run, center, radiusKm, setRadiusKm } = state
  const radiusId = useId()
  const stageRef = useRef<HTMLElement>(null)
  const mapRef = useRef<MlMap | null>(null)
  const onMap = useCallback((m: MlMap) => {
    mapRef.current = m
  }, [])
  // Demo: the ranked list is held back until the script has shown the map and the cost model.
  const [revealResults, setRevealResults] = useState(!demo)
  const [showRanks, setShowRanks] = useState(!demo)

  useEffect(() => {
    if (!demo) run(DEFAULT_CENTER, DEFAULT_RADIUS)
  }, [run, demo])

  const top = analysis?.ranked.slice(0, 5) ?? []
  const scan = analysis?.scan ?? null
  const profits = (analysis?.ranked ?? []).map((c) => c.model?.profit_ron_m3?.p50).filter((v): v is number => v != null)
  const running = status.kind === 'running'
  // Score 0..100: modelled profit normalised across the ranked cells, else the heuristic score.
  const pLo = profits.length ? Math.min(...profits) : 0
  const pHi = profits.length ? Math.max(...profits) : 0
  const scoreOf = (c: Cell) => {
    const p = c.model?.profit_ron_m3?.p50
    if (p == null || !scan) return Math.round(c.score)
    return pHi > pLo ? Math.round(((p - pLo) / (pHi - pLo)) * 100) : 100
  }
  const onPlace = (hit: Locality) => run([hit.lon, hit.lat], radiusKm, { label: hit.label, pos: [hit.lon, hit.lat] })

  return (
    <section ref={stageRef} className={demo ? 'stage demo-stage pred-demo' : 'stage'} aria-label="Harvest potential predictor">
      <PredictorMap state={state} demo={!!demo} showRanks={showRanks} onMap={onMap} initialView={demo ? DEMO_VIEW : undefined} framePadding={demo ? DEMO_FRAME : undefined} />

      {demo && (
        <PredictorDemo
          state={state}
          rootRef={stageRef}
          mapRef={mapRef}
          onRevealResults={() => setRevealResults(true)}
          onShowRanks={() => setShowRanks(true)}
          onRestart={demo.onRestart}
        />
      )}

      {!demo && status.kind !== 'running' && (
        <p className="hint-chip panel">Search a locality or click anywhere on the map to analyse the forest around it.</p>
      )}

      <aside className="dock" aria-label="Predictor">
        <div className="panel dock-scroll">
          <div className="pred-intro">
            <h1>Where the forest pays</h1>
            <p>
              Search a locality or click the map: every 500 m forest cell around the point is costed with a model and ranked by
              estimated profit. Protected areas are never ranked.
            </p>
            <LocalitySearch onSelect={onPlace} />
            <div className="field">
              <div className="field-row">
                <label htmlFor={radiusId}>Search radius</label>
                <output htmlFor={radiusId}>{radiusKm} km</output>
              </div>
              <input
                id={radiusId}
                type="range"
                min={2}
                max={6}
                step={1}
                value={radiusKm}
                onChange={(e) => setRadiusKm(Number(e.target.value))}
              />
            </div>
            <div className="pred-actions">
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                disabled={!center || running}
                onClick={() => center && run(center, radiusKm, state.place)}
              >
                Re-run this area
              </button>
              {!demo && (
                <Link to="/demo/predictor" className="btn btn-mint btn-sm">
                  <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
                    <path d="M5 3v10l8-5z" fill="currentColor" />
                  </svg>
                  Watch demo
                </Link>
              )}
            </div>
          </div>

          {running && (
            <div className="progress" role="status">
              <span className="spinner" aria-hidden="true" />
              {status.step}…
            </div>
          )}
          {status.kind === 'error' && (
            <div className="status error" role="alert" style={{ margin: '0 12px 12px' }}>
              {status.message}
              <button type="button" onClick={() => center && run(center, radiusKm, state.place)}>
                Try again
              </button>
            </div>
          )}

          {analysis && !running && revealResults && (
            <>
              <div className="panel-head">
                <h2>Most profitable zones</h2>
                <span className="count">
                  {analysis.ranked.length} of {analysis.cells.length} cells
                </span>
              </div>
              {analysis.warnings.length > 0 && (
                <ul className="warnings">
                  {analysis.warnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              )}
              {top.length > 0 && (
                <ul className="zones">
                  {top.map((c, i) => (
                    <li key={c.id} className={demo ? 'zone-in' : undefined} style={demo ? { animationDelay: `${i * 260}ms` } : undefined}>
                      <button
                        type="button"
                        className="zone-btn"
                        aria-pressed={selected?.id === c.id}
                        onClick={() => state.select(c.id)}
                      >
                        <span className="zone-rank">{i + 1}</span>
                        {c.model?.profit_ron_m3 ? (
                          <>
                            <span className="zone-name">
                              {ronM3(c.model.profit_ron_m3.p50)} RON/m³ <small>(P10–P90: {range(c.model.profit_ron_m3)})</small>
                            </span>
                            <span className="zone-sub">
                              Exploitation {c.model.exploit ? ronM3(c.model.exploit.p50) : 'n/a'} · transport{' '}
                              {c.model.transport ? ronM3(c.model.transport.p50) : 'n/a'} RON/m³
                            </span>
                            <span className="zone-sub">
                              {pct(c.forest)} forest · {c.slopeDeg.toFixed(0)}° slope · {km(c.skidM)} to road
                            </span>
                            <span className="zone-end">
                              <span className="zone-pts" aria-label={`score ${scoreOf(c)} of 100`}>
                                <b>{scoreOf(c)}</b>
                                <small>/100</small>
                              </span>
                              <span className="zone-total" aria-label={`total profit ${ron(c.model.profit_total_ron ?? 0)}`}>
                                {ron(c.model.profit_total_ron ?? 0)}
                              </span>
                            </span>
                          </>
                        ) : (
                          <>
                            <span className="zone-name">
                              {pct(c.forest)} forest · {c.slopeDeg.toFixed(0)}° slope
                            </span>
                            <span className="zone-sub">
                              {km(c.skidM)} to road · {c.haulKm.toFixed(0)} km to sawmill
                            </span>
                            <span className="zone-end">
                              <span className="zone-pts" aria-label={`score ${scoreOf(c)} of 100`}>
                                <b>{scoreOf(c)}</b>
                                <small>/100</small>
                              </span>
                            </span>
                          </>
                        )}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              {selected && selected.status === 'scored' && <ZoneDetail cell={selected} state={state} />}
              <p className="panel-note">
                {scan ? (
                  <>
                    Costs come from a model trained on <strong>synthetic data</strong> (syn-v1), not on real contracts. Timber
                    price ({scan.assumptions.timber_price_ron_m3} RON/m³) and standing volume ({scan.assumptions.standing_volume_m3_ha}{' '}
                    m³/ha, {Math.round(scan.assumptions.harvest_share * 100)}% harvested) are flat assumptions. Profit = price −
                    exploitation − transport; zones are ranked by total profit.{' '}
                  </>
                ) : (
                  <>Heuristic preview score, not a cost estimate. </>
                )}
                Inputs from open data: Sentinel-2 land cover, Terrarium elevation and OpenStreetMap ({analysis.sources.roads} roads,{' '}
                {analysis.sources.protectedAreas} protected areas, {analysis.sawmills.length} sawmills).
                {analysis.protectedCount > 0 && ` ${analysis.protectedCount} protected cells were excluded.`} Locality
                names: GeoNames (CC BY 4.0).
              </p>
            </>
          )}
        </div>
      </aside>

      <div className="metrics" style={{ right: 'auto' }}>
        <div className="panel scale">
          <span>{scan ? 'Profit per m³ (P50), RON' : 'Potential score within the area'}</span>
          <span className="scale-bar" aria-hidden="true" />
          <span className="scale-ends">
            <span>{scan && profits.length ? ronM3(Math.min(...profits)) : 0}</span>
            <span>{scan && profits.length ? ronM3(Math.max(...profits)) : 100}</span>
          </span>
          {scan && (
            <span className="scale-note">
              Model trained on synthetic data (syn-v1). Timber {scan.assumptions.timber_price_ron_m3} RON/m³ and{' '}
              {scan.assumptions.standing_volume_m3_ha} m³/ha are assumptions.
            </span>
          )}
          <span>
            <i className="dot" style={{ background: '#5aa9ff', opacity: 0.7 }} />
            Protected, excluded
          </span>
        </div>
      </div>
    </section>
  )
}
