import { useQueries, useQuery } from '@tanstack/react-query'
import { snapJourney, snapPath } from '../map/roads'
import { api } from './client'
import type { TimedPoint, TollPassage, VehicleTrace } from './types'

export const useDashboard = () => useQuery({ queryKey: ['dashboard'], queryFn: api.dashboard })

export const useLossLayer = () => useQuery({ queryKey: ['layers', 'loss'], queryFn: api.lossLayer })

export const useCase = (id: string) =>
  useQuery({ queryKey: ['case', id], queryFn: () => api.case(id) })

export const useJourney = (id: string) =>
  useQuery({ queryKey: ['case', id, 'journey'], queryFn: () => api.journey(id) })

/** A case's journey with every leg re-drawn on the OpenStreetMap road network. */
export const roadJourneyQuery = (id: string) => ({
  queryKey: ['case', id, 'journey', 'roads'],
  queryFn: async () => snapJourney(await api.journey(id)),
  staleTime: Infinity,
})

export const useRoadJourney = (id: string) => useQuery(roadJourneyQuery(id))

/** Road-routed journeys for several cases, combined into one stable result. */
export const useRoadJourneys = (ids: string[]) =>
  useQueries({
    queries: ids.map((id) => roadJourneyQuery(id)),
    combine: (results) => ({
      journeys: results.flatMap((q, i) => (q.data ? [{ caseId: ids[i], ...q.data }] : [])),
      routing: results.some((q) => q.isPending),
    }),
  })

export const useVehicleTrace = (id: string) =>
  useQuery({ queryKey: ['vehicle', id, 'trace'], queryFn: () => api.vehicleTrace(id) })

/** A trace's route and tachograph gaps re-drawn on the road network. */
export const useRoadTrace = (trace: VehicleTrace | undefined) =>
  useQuery({
    queryKey: ['vehicle', trace?.vehicle_id, 'trace', 'roads', trace],
    queryFn: async () => {
      // Toll passages are confirmed positions, so the route is split to pass through each.
      const tolls = trace!.toll_passages.filter((p) => p.matched)
      const parts: (TimedPoint | TollPassage)[][] = [[]]
      for (const p of [...trace!.route, ...tolls].sort((a, b) => a.ts.localeCompare(b.ts))) {
        parts[parts.length - 1].push(p)
        if ('gantry_id' in p) parts.push([p])
      }
      const route = { coords: [] as [number, number][], complete: true }
      for (const part of parts) {
        const snapped = await snapPath(part.map((p) => [p.lon, p.lat]))
        route.coords.push(...snapped.coords)
        route.complete &&= snapped.complete
      }
      const gaps: [number, number][][] = []
      for (const g of trace!.gaps) {
        const snapped = await snapPath([
          [g.start.lon, g.start.lat],
          [g.end.lon, g.end.lat],
        ])
        gaps.push(snapped.coords)
        route.complete &&= snapped.complete
      }
      return { route: route.coords, gaps, complete: route.complete }
    },
    enabled: !!trace,
    staleTime: Infinity,
  })
