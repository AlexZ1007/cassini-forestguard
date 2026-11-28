import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useLossLayer } from '../api/hooks'
import { routeOnRoads, type RoadRoute } from '../map/roads'
import { analyzeArea, type Analysis, type Cell, type LngLat, type LossZone, type Sawmill } from './engine'

export const DEFAULT_CENTER: LngLat = [24.255, 47.705]
export const DEFAULT_RADIUS = 4

type Status = { kind: 'idle' } | { kind: 'running'; step: string } | { kind: 'done' } | { kind: 'error'; message: string }

export interface HaulRoute {
  cellId: string
  sawmill: Sawmill
  road: RoadRoute
}

export function usePredictor(initial?: { center: LngLat; radiusKm: number }) {
  const lossQ = useLossLayer()
  const [radiusKm, setRadiusKm] = useState(initial?.radiusKm ?? DEFAULT_RADIUS)
  const [center, setCenter] = useState<LngLat | null>(initial?.center ?? null)
  const [analysis, setAnalysis] = useState<Analysis | null>(null)
  const [status, setStatus] = useState<Status>({ kind: 'idle' })
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [haul, setHaul] = useState<HaulRoute | null>(null)
  const ctrl = useRef<AbortController | null>(null)

  const loss = useMemo<LossZone[]>(
    () =>
      (lossQ.data?.features ?? []).map((f) => {
        const ring = ((f.geometry.coordinates as number[][][])[0] ?? []) as [number, number][]
        const cx = ring.reduce((s, p) => s + p[0], 0) / (ring.length || 1)
        const cy = ring.reduce((s, p) => s + p[1], 0) / (ring.length || 1)
        return {
          centroid: [cx, cy],
          areaHa: Number(f.properties.area_ha ?? 0),
          classification: String(f.properties.classification ?? ''),
        }
      }),
    [lossQ.data],
  )
  const lossRef = useRef(loss)
  useEffect(() => {
    lossRef.current = loss
  }, [loss])

  const run = useCallback((c: LngLat, r: number) => {
    ctrl.current?.abort()
    const ac = new AbortController()
    ctrl.current = ac
    setCenter(c)
    setRadiusKm(r)
    setSelectedId(null)
    setHaul(null)
    setStatus({ kind: 'running', step: 'Starting' })
    analyzeArea({
      center: c,
      radiusKm: r,
      loss: lossRef.current,
      signal: ac.signal,
      onProgress: (step) => !ac.signal.aborted && setStatus({ kind: 'running', step }),
    })
      .then((a) => {
        if (ac.signal.aborted) return
        setAnalysis(a)
        setSelectedId(a.ranked[0]?.id ?? null)
        setStatus({ kind: 'done' })
      })
      .catch((e: unknown) => {
        if (ac.signal.aborted) return
        setStatus({ kind: 'error', message: e instanceof Error ? e.message : String(e) })
      })
  }, [])

  useEffect(() => () => ctrl.current?.abort(), [])

  const selected: Cell | null = useMemo(
    () => analysis?.cells.find((c) => c.id === selectedId) ?? null,
    [analysis, selectedId],
  )

  // Haul route on real roads from the selected zone to the nearest mapped sawmill.
  useEffect(() => {
    if (!selected || selected.status !== 'scored' || !analysis?.sawmills.length) return
    const near = [...analysis.sawmills]
      .map((m) => ({ m, d: Math.hypot(m.pos[0] - selected.center[0], m.pos[1] - selected.center[1]) }))
      .sort((a, b) => a.d - b.d)[0].m
    let alive = true
    void routeOnRoads([selected.center, near.pos]).then((road) => {
      if (alive) setHaul(road ? { cellId: selected.id, sawmill: near, road } : null)
    })
    return () => {
      alive = false
    }
  }, [selected, analysis])

  return {
    center,
    radiusKm,
    setRadiusKm,
    analysis,
    status,
    selected,
    select: setSelectedId,
    haul: haul && haul.cellId === selectedId ? haul : null,
    run,
  }
}

export type PredictorState = ReturnType<typeof usePredictor>
