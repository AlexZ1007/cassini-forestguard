import { useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { downloadEvidencePack } from '../api/client'
import { useCase } from '../api/hooks'
import { QueryGate } from '../components/Status'
import { CLASS_COLOR, type GeoLayer } from '../map/layers'
import MapView from '../map/MapView'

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
  const layers = useMemo<GeoLayer[]>(
    () =>
      zone
        ? [
            {
              id: 'zone',
              data: { type: 'FeatureCollection', features: [zone] } as unknown as GeoLayer['data'],
              type: 'fill',
              paint: { 'fill-color': CLASS_COLOR, 'fill-opacity': 0.55 },
            },
          ]
        : [],
    [zone],
  )

  return (
    <section>
      <p>
        <Link to="/">&larr; Dashboard</Link>
      </p>
      <QueryGate query={query} what="case">
        {(c) => (
          <>
            <h1>{c.title}</h1>
            <p>
              <span className={`cls ${c.classification}`}>{c.classification}</span> · severity{' '}
              <strong>{c.severity}</strong> · {c.area_ha.toFixed(1)} ha · coverage{' '}
              {(c.coverage * 100).toFixed(0)}% · detected by {c.method} ·{' '}
              <Link to={`/replay/${c.id}`}>Replay</Link> ·{' '}
              <button type="button" onClick={downloadPack} disabled={packState.busy}>
                {packState.busy ? 'Preparing…' : 'Download evidence pack'}
              </button>
              {packState.error && (
                <span role="alert" style={{ color: '#b71c1c', marginLeft: 8 }}>
                  {packState.error}
                </span>
              )}
            </p>
            <div className="split">
              <MapView layers={layers} />
              <div>
                <h2>Vehicles</h2>
                <table className="cases">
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
                <h2>Permits checked</h2>
                {c.permits.length === 0 ? (
                  <p>None found near this area.</p>
                ) : (
                  <ul>
                    {c.permits.map((p) => (
                      <li key={p.permit_id}>
                        {p.permit_id} · {p.volume_m3} m³ · {p.emitted_at.slice(0, 10)}
                      </li>
                    ))}
                  </ul>
                )}
                <h2>Score breakdown</h2>
                <table className="cases">
                  <tbody>
                    {Object.entries(c.score_breakdown).map(([k, v]) => (
                      <tr key={k}>
                        <td>{k.replace(/_/g, ' ')}</td>
                        <td>{v.toFixed(0)}</td>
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
