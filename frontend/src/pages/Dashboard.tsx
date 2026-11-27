import { useMemo } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useDashboard, useLossLayer } from '../api/hooks'
import { ErrorBox, Loading, QueryGate } from '../components/Status'
import { CLASS_COLOR, type GeoLayer } from '../map/layers'
import MapView from '../map/MapView'

function LossMap() {
  const loss = useLossLayer()
  const navigate = useNavigate()
  const layers = useMemo<GeoLayer[]>(
    () =>
      loss.data
        ? [
            {
              id: 'loss-fill',
              data: loss.data as unknown as GeoLayer['data'],
              type: 'fill',
              paint: { 'fill-color': CLASS_COLOR, 'fill-opacity': 0.55 },
            },
            {
              id: 'loss-outline',
              data: loss.data as unknown as GeoLayer['data'],
              type: 'line',
              paint: { 'line-color': CLASS_COLOR, 'line-width': 2 },
            },
          ]
        : [],
    [loss.data],
  )
  if (loss.isError) return <ErrorBox error={loss.error} onRetry={() => void loss.refetch()} />
  return (
    <>
      <MapView
        layers={layers}
        onFeatureClick={(_, p) => {
          if (typeof p.case_id === 'string') void navigate(`/cases/${p.case_id}`)
        }}
      />
      {loss.isPending && <Loading what="loss areas" />}
    </>
  )
}

export default function Dashboard() {
  const dashboard = useDashboard()
  return (
    <section>
      <h1>Executive dashboard</h1>
      <QueryGate query={dashboard} what="dashboard">
        {(d) => (
          <>
            <div className="kpis">
              <Kpi label="Illegal hectares" value={d.kpis.illegal_ha.toFixed(1)} />
              <Kpi label="Open cases" value={d.kpis.open_cases} />
              <Kpi label="Vehicles involved" value={d.kpis.vehicles_involved} />
              <Kpi label="Border crossings" value={d.kpis.border_crossings} />
            </div>
            <div className="split">
              <div className="map-wrap">
                <LossMap />
                <Legend />
              </div>
              <table className="cases">
                <thead>
                  <tr>
                    <th>Severity</th>
                    <th>Case</th>
                    <th>Class</th>
                    <th>ha</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {d.cases.map((c) => (
                    <tr key={c.id}>
                      <td>
                        <span className="sev">{c.severity}</span>
                      </td>
                      <td>
                        <Link to={`/cases/${c.id}`}>{c.title}</Link>
                        {c.tamper_flag && <span className="tag">tamper</span>}
                        {c.border_crossed && <span className="tag">border</span>}
                      </td>
                      <td>
                        <span className={`cls ${c.classification}`}>{c.classification}</span>
                      </td>
                      <td>{c.area_ha.toFixed(1)}</td>
                      <td>
                        <Link to={`/replay/${c.id}`}>Replay</Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </QueryGate>
    </section>
  )
}

function Kpi({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="kpi">
      <div className="kpi-value">{value}</div>
      <div className="kpi-label">{label}</div>
    </div>
  )
}

function Legend() {
  return (
    <div className="legend">
      <span className="dot illegal" /> illegal <span className="dot partial" /> partial{' '}
      <span className="dot legal" /> legal
    </div>
  )
}
