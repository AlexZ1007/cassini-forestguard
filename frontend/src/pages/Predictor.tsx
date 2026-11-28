import { useEffect, useId } from 'react'
import type { Cell } from '../predictor/engine'
import PredictorMap from '../predictor/PredictorMap'
import { DEFAULT_CENTER, DEFAULT_RADIUS, usePredictor, type PredictorState } from '../predictor/usePredictor'

const pct = (v: number) => `${Math.round(v * 100)}%`
const km = (m: number) => (m < 1000 ? `${Math.round(m)} m` : `${(m / 1000).toFixed(1)} km`)

function ZoneDetail({ cell, state }: { cell: Cell; state: PredictorState }) {
  const max = Math.max(1, ...cell.drivers.map((d) => Math.abs(d.impact)))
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
        Why it scores {cell.score}
      </h3>
      <ul className="drivers">
        {cell.drivers.map((d) => {
          const w = (Math.abs(d.impact) / max) * 50
          return (
            <li key={d.key}>
              <span>{d.label}</span>
              <span className="driver-bar" aria-hidden="true">
                <i className={d.impact >= 0 ? 'pos' : 'neg'} style={{ width: `${w}%` }} />
              </span>
              <output>
                {d.impact >= 0 ? '+' : '−'}
                {Math.abs(d.impact).toFixed(0)}
              </output>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

export default function Predictor() {
  const state = usePredictor({ center: DEFAULT_CENTER, radiusKm: DEFAULT_RADIUS })
  const { analysis, status, selected, run, center, radiusKm, setRadiusKm } = state
  const radiusId = useId()

  useEffect(() => {
    run(DEFAULT_CENTER, DEFAULT_RADIUS)
  }, [run])

  const top = analysis?.ranked.slice(0, 5) ?? []
  const running = status.kind === 'running'

  return (
    <section className="stage" aria-label="Harvest potential predictor">
      <PredictorMap state={state} />

      {status.kind !== 'running' && (
        <p className="hint-chip panel">Click anywhere on the map to analyse the forest around it.</p>
      )}

      <aside className="dock" aria-label="Predictor">
        <div className="panel dock-scroll">
          <div className="pred-intro">
            <h1>Where the forest pays</h1>
            <p>
              Every 500 m cell around your point is scored on forest cover, slope, access and haul
              distance. Protected areas are never ranked.
            </p>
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
                onClick={() => center && run(center, radiusKm)}
              >
                Re-run this area
              </button>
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
              <button type="button" onClick={() => center && run(center, radiusKm)}>
                Try again
              </button>
            </div>
          )}

          {analysis && !running && (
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
                    <li key={c.id}>
                      <button
                        type="button"
                        className="zone-btn"
                        aria-pressed={selected?.id === c.id}
                        onClick={() => state.select(c.id)}
                      >
                        <span className="zone-rank">{i + 1}</span>
                        <span className="zone-name">
                          {pct(c.forest)} forest · {c.slopeDeg.toFixed(0)}° slope
                        </span>
                        <span className="zone-sub">
                          {km(c.skidM)} to road · {c.haulKm.toFixed(0)} km to sawmill
                        </span>
                        <span className="zone-score" aria-label={`score ${c.score}`}>
                          {c.score}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              {selected && selected.status === 'scored' && <ZoneDetail cell={selected} state={state} />}
              <p className="panel-note">
                Preview score from open data: Sentinel-2 land cover, Terrarium elevation and OpenStreetMap ({analysis.sources.roads}{' '}
                roads, {analysis.sources.protectedAreas} protected areas, {analysis.sawmills.length} sawmills). It ranks cells
                within this area only; the trained economic model will replace it once it ships.
                {analysis.protectedCount > 0 && ` ${analysis.protectedCount} protected cells were excluded.`}
              </p>
            </>
          )}
        </div>
      </aside>

      <div className="metrics" style={{ right: 'auto' }}>
        <div className="panel scale">
          <span>Potential score within the area</span>
          <span className="scale-bar" aria-hidden="true" />
          <span className="scale-ends">
            <span>0</span>
            <span>100</span>
          </span>
          <span>
            <i className="dot" style={{ background: '#5aa9ff', opacity: 0.7 }} />
            Protected, excluded
          </span>
        </div>
      </div>
    </section>
  )
}
