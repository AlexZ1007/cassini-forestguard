import { useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { downloadEvidencePack } from '../api/client'
import { useCase, useRoadJourney } from '../api/hooks'
import type { FeatureCollection } from '../api/types'
import { QueryGate } from '../components/Status'
import DetectorMap from '../detector/DetectorMap'

export default function CaseDetail() {
  const { id = '' } = useParams()
  const query = useCase(id)
  const zone = query.data?.zone
  const [packState, setPackState] = useState<{ busy: boolean; error: string | null }>({
    busy: false,
    error: null,
  })
  const downloadPack = async () => {
    setPackState({ busy: true, error: null })
    try {
      await downloadEvidencePack(id)
      setPackState({ busy: false, error: null })
    } catch (e) {
      setPackState({ busy: false, error: e instanceof Error ? e.message : String(e) })
    }
  }
  const journeyQ = useRoadJourney(id)
  const mapCases = useMemo(() => (query.data ? [query.data] : []), [query.data])
  const loss = useMemo<FeatureCollection | undefined>(
    () => (zone ? { type: 'FeatureCollection', features: [zone] } : undefined),
    [zone],
  )
  const routes = useMemo(
    () => (journeyQ.data ? [{ caseId: id, journey: journeyQ.data.journey }] : []),
    [id, journeyQ.data],
  )

  return (
    <section className="page-pad">
      <nav className="crumbs" aria-label="Breadcrumb">
        <Link to="/detector">&larr; Detector</Link>
        <span>Case {id}</span>
      </nav>
      <QueryGate query={query} what="case">
        {(c) => (
          <>
            <h1 className="page-title">{c.title}</h1>
            <div className="page-meta">
              <span className={`cls ${c.classification}`}>{c.classification}</span>
              <span>
                severity <strong>{c.severity}</strong>
              </span>
              <span>
                <strong>{c.area_ha.toFixed(1)}</strong> ha
              </span>
              <span>coverage {(c.coverage * 100).toFixed(0)}%</span>
              <span>detected by {c.method}</span>
            </div>
            <div className="alert-actions" style={{ marginBottom: '1.5rem' }}>
              {c.vehicles > 0 && (
                <Link className="btn btn-ghost" to={`/replay/${c.id}`}>
                  3D replay
                </Link>
              )}
              <button type="button" className="btn btn-ghost" onClick={downloadPack} disabled={packState.busy}>
                {packState.busy ? 'Preparing…' : 'Download evidence pack'}
              </button>
              {packState.error && (
                <span role="alert" className="status" style={{ color: 'var(--illegal)', alignSelf: 'center' }}>
                  {packState.error}
                </span>
              )}
            </div>
            <div className="split">
              <div>
                <DetectorMap
                  cases={mapCases}
                  loss={loss}
                  routes={routes}
                  selected={c.id}
                  onSelect={() => {}}
                  embedded
                  className="map"
                />
                <p className="page-meta" role="status">
                  {journeyQ.isPending
                    ? 'Routing on roads…'
                    : journeyQ.isError
                      ? 'The incident path could not be loaded; only the cut area is shown.'
                      : journeyQ.data.journey.legs.length === 0
                        ? 'No truck path has been traced for this cut.'
                        : 'Path is the likely road route (OpenStreetMap) between recorded positions, not a recorded track.'}
                </p>
              </div>
              <div className="side">
                <h2>Vehicles</h2>
                {c.vehicle_list.length === 0 ? (
                  <p className="status">No truck has been linked to this cut.</p>
                ) : (
                  <table className="data">
                    <thead>
                      <tr>
                        <th>Vehicle</th>
                        <th>Plate</th>
                        <th>Class</th>
                        <th>Toll match</th>
                      </tr>
                    </thead>
                    <tbody>
                      {c.vehicle_list.map((v) => (
                        <tr key={v.vehicle_id}>
                          <td>
                            <Link to={`/vehicles/${v.vehicle_id}`}>{v.vehicle_id}</Link>
                            {v.tamper_flag && <span className="tag">tamper</span>}
                          </td>
                          <td>{v.plate}</td>
                          <td>{v.vehicle_class}</td>
                          <td>{v.toll_consistency == null ? 'n/a' : `${(v.toll_consistency * 100).toFixed(0)}%`}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
                <h2>Permits checked</h2>
                {c.permits.length === 0 ? (
                  <p className="status">No harvesting permit was found near this area.</p>
                ) : (
                  <table className="data">
                    <tbody>
                      {c.permits.map((p) => (
                        <tr key={p.permit_id}>
                          <td>{p.permit_id}</td>
                          <td>{p.volume_m3} m³</td>
                          <td>{p.emitted_at.slice(0, 10)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
                <h2>Score breakdown</h2>
                <table className="data">
                  <tbody>
                    {Object.entries(c.score_breakdown).map(([k, v]) => (
                      <tr key={k}>
                        <td style={{ textTransform: 'capitalize' }}>{k.replace(/_/g, ' ')}</td>
                        <td style={{ textAlign: 'right' }}>{v.toFixed(0)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}
      </QueryGate>
    </section>
  )
}
