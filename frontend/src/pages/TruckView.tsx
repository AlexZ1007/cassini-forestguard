import { useMemo } from 'react'
import { Link, useParams } from 'react-router-dom'
import type { Feature, VehicleTrace } from '../api/types'
import { useRoadTrace, useVehicleTrace } from '../api/hooks'
import { QueryGate } from '../components/Status'
import { fc, type GeoLayer } from '../map/layers'
import MapView from '../map/MapView'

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

function traceLayers(t: VehicleTrace, roads: { route: number[][]; gaps: number[][][] }): GeoLayer[] {
  const route = fc([line(roads.route)])
  return [
    {
      id: 'route-glow',
      type: 'line',
      data: route,
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: { 'line-color': '#ff9d2e', 'line-width': 14, 'line-blur': 10, 'line-opacity': 0.4 },
    },
    {
      id: 'route',
      type: 'line',
      data: route,
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: { 'line-color': '#ffc35a', 'line-width': 3.5 },
    },
    {
      id: 'gaps',
      type: 'line',
      data: fc(roads.gaps.map((g) => line(g))),
      paint: { 'line-color': '#ff5a4f', 'line-width': 3, 'line-dasharray': [2, 2] },
    },
    {
      id: 'toll',
      type: 'circle',
      data: fc(t.toll_passages.map((p) => point(p.lon, p.lat, { matched: p.matched }))),
      paint: {
        'circle-radius': 7,
        'circle-color': ['case', ['get', 'matched'], '#2fd07a', '#ff5a4f'],
        'circle-stroke-color': '#0c0e0d',
        'circle-stroke-width': 2,
      },
    },
    {
      id: 'stops',
      type: 'circle',
      data: fc(t.stops.map((s) => point(s.lon, s.lat, { kind: s.kind }))),
      paint: {
        'circle-radius': 8,
        'circle-color': ['match', ['get', 'kind'], 'deposit', '#a769ff', 'border', '#ffb020', '#b2b8b4'],
        'circle-stroke-color': '#0c0e0d',
        'circle-stroke-width': 2,
      },
    },
  ]
}

export default function TruckView() {
  const { id = '' } = useParams()
  const query = useVehicleTrace(id)
  const roads = useRoadTrace(query.data)
  // Nothing is drawn until routing settles, so the map fits the road geometry.
  const layers = useMemo(
    () => (query.data && roads.data ? traceLayers(query.data, roads.data) : []),
    [query.data, roads.data],
  )

  return (
    <section className="page-pad">
      <nav className="crumbs" aria-label="Breadcrumb">
        <Link to="/detector">&larr; Detector</Link>
        <span>Vehicle {id}</span>
      </nav>
      <QueryGate query={query} what="vehicle trace">
        {(t) => {
          const events = [
            ...t.stops.map((s) => ({ ts: s.arrival, text: `Stop (${s.kind}) ${s.name ?? ''}`, bad: false })),
            ...t.toll_passages.map((p) => ({
              ts: p.ts,
              text: `Toll gantry ${p.gantry_id}: ${p.matched ? 'matched' : 'not matched by the tachograph'}`,
              bad: !p.matched,
            })),
            ...t.gaps.map((g) => ({
              ts: g.start.ts,
              text: `Tachograph gap until ${g.end.ts.replace('T', ' ').slice(11, 16)}`,
              bad: true,
            })),
          ].sort((a, b) => a.ts.localeCompare(b.ts))
          return (
            <>
              <div className="truck-hero">
                <div>
                  <h1 className="page-title">
                    {t.vehicle_id} <span style={{ color: 'var(--text-3)' }}>{t.plate}</span>
                  </h1>
                  <div className="page-meta">
                    <span>{t.vehicle_class}</span>
                    <span>
                      toll consistency{' '}
                      <strong>
                        {t.toll_consistency == null ? 'n/a' : `${(t.toll_consistency * 100).toFixed(0)}%`}
                      </strong>
                    </span>
                    {t.tamper_flag ? <span className="tag">tamper flag</span> : <span>no tamper flag</span>}
                  </div>
                </div>
              </div>
              <div className="split">
                <div>
                  <MapView layers={layers} />
                  <p className="page-meta" role="status">
                    {!roads.data
                      ? 'Routing on roads…'
                      : roads.data.complete
                        ? 'Path is the likely road route (OpenStreetMap) between recorded positions, not a recorded track.'
                        : 'Road routing unavailable for part of this trace; those stretches are straight lines.'}
                  </p>
                </div>
                <div className="side">
                  <h2>Timeline (UTC)</h2>
                  <ol className="timeline">
                    {events.map((e) => (
                      <li key={e.ts + e.text}>
                        <time dateTime={e.ts}>{e.ts.replace('T', ' ').slice(0, 16)}</time>
                        <span className={e.bad ? 'bad' : ''}>{e.text}</span>
                      </li>
                    ))}
                  </ol>
                </div>
              </div>
            </>
          )
        }}
      </QueryGate>
    </section>
  )
}
