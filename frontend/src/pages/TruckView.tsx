import { useMemo } from 'react'
import { Link, useParams } from 'react-router-dom'
import type { Feature, VehicleTrace } from '../api/types'
import { useVehicleTrace } from '../api/hooks'
import { QueryGate } from '../components/Status'
import type { GeoLayer } from '../map/layers'
import MapView from '../map/MapView'

const fc = (features: unknown[]) =>
  ({ type: 'FeatureCollection', features }) as unknown as GeoLayer['data']

const line = (coords: number[][], properties = {}): Feature => ({
  type: 'Feature',
  id: null,
  geometry: { type: 'LineString', coordinates: coords },
  properties,
})

const point = (lon: number, lat: number, properties: Record<string, unknown>): Feature => ({
  type: 'Feature',
  id: null,
  geometry: { type: 'Point', coordinates: [lon, lat] },
  properties,
})

function traceLayers(t: VehicleTrace): GeoLayer[] {
  return [
    {
      id: 'route',
      type: 'line',
      data: fc([line(t.route.map((p) => [p.lon, p.lat]))]),
      paint: { 'line-color': '#1d4ed8', 'line-width': 4 },
    },
    {
      id: 'gaps',
      type: 'line',
      data: fc(t.gaps.map((g) => line([[g.start.lon, g.start.lat], [g.end.lon, g.end.lat]]))),
      paint: { 'line-color': '#d62828', 'line-width': 4, 'line-dasharray': [2, 2] },
    },
    {
      id: 'toll',
      type: 'circle',
      data: fc(t.toll_passages.map((p) => point(p.lon, p.lat, { matched: p.matched }))),
      paint: {
        'circle-radius': 7,
        'circle-color': ['case', ['get', 'matched'], '#2e9e4f', '#d62828'],
        'circle-stroke-color': '#fff',
        'circle-stroke-width': 2,
      },
    },
    {
      id: 'stops',
      type: 'circle',
      data: fc(t.stops.map((s) => point(s.lon, s.lat, { kind: s.kind }))),
      paint: {
        'circle-radius': 9,
        'circle-color': ['match', ['get', 'kind'], 'deposit', '#7c3aed', 'border', '#f4a300',
          '#555555'],
        'circle-stroke-color': '#fff',
        'circle-stroke-width': 2,
      },
    },
  ]
}

export default function TruckView() {
  const { id = '' } = useParams()
  const query = useVehicleTrace(id)
  const layers = useMemo(() => (query.data ? traceLayers(query.data) : []), [query.data])

  return (
    <section>
      <p>
        <Link to="/">&larr; Dashboard</Link>
      </p>
      <QueryGate query={query} what="vehicle trace">
        {(t) => {
          const events = [
            ...t.stops.map((s) => ({ ts: s.arrival, text: `Stop (${s.kind}) ${s.name ?? ''}` })),
            ...t.toll_passages.map((p) => ({
              ts: p.ts,
              text: `Toll ${p.gantry_id} (${p.matched ? 'matched' : 'UNMATCHED'})`,
            })),
          ].sort((a, b) => a.ts.localeCompare(b.ts))
          return (
            <>
              <h1>
                Vehicle {t.vehicle_id} <small>{t.plate}</small>
              </h1>
              <p>
                {t.vehicle_class} · toll consistency {(t.toll_consistency * 100).toFixed(0)}% ·{' '}
                {t.tamper_flag ? <span className="tag">tamper flag</span> : 'no tamper flag'}
              </p>
              <div className="split">
                <MapView layers={layers} />
                <table className="cases">
                  <thead>
                    <tr>
                      <th>Time (UTC)</th>
                      <th>Event</th>
                    </tr>
                  </thead>
                  <tbody>
                    {events.map((e) => (
                      <tr key={e.ts + e.text}>
                        <td>{e.ts.replace('T', ' ').slice(0, 16)}</td>
                        <td>{e.text}</td>
                      </tr>
                    ))}
                    {t.gaps.map((g) => (
                      <tr key={g.start.ts}>
                        <td>{g.start.ts.replace('T', ' ').slice(0, 16)}</td>
                        <td>Tachograph gap until {g.end.ts.replace('T', ' ').slice(11, 16)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )
        }}
      </QueryGate>
    </section>
  )
}
