import { useMemo } from 'react'
import { useDashboard, useLossLayer, useRoadJourneys } from '../api/hooks'
import type { CaseRoutes } from './DetectorMap'

/** Dashboard KPIs, loss zones and road-routed journeys for every case with trucks. */
export function useDetectorData() {
  const dashboard = useDashboard()
  const loss = useLossLayer()
  const traced = useMemo(
    () => (dashboard.data?.cases ?? []).filter((c) => c.vehicles > 0).map((c) => c.id),
    [dashboard.data],
  )
  const { journeys, routing } = useRoadJourneys(traced)
  const routes = useMemo<CaseRoutes[]>(
    () => journeys.map((j) => ({ caseId: j.caseId, journey: j.journey })),
    [journeys],
  )
  const roadKm = journeys.reduce((s, j) => s + j.roadKm, 0)
  return { dashboard, loss, routes, roadKm, routing }
}
