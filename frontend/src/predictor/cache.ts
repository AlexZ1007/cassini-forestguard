// Pre-computed predictor results for demo places, so they open instantly and do not depend on
// the public Overpass / land-cover / routing services. Files live in public/predictor-cache/ and
// hold a full Analysis (already scored by the cost model) plus the haul routes of the top zones.
// To refresh one, run analyzeArea + scoreWithModel for the entry in the browser and save the
// result in this format (generated 2026-11-28 against cost models syn-v1).
import { primeRoute, type RoadRoute } from '../map/roads'
import type { Analysis, LngLat } from './engine'

interface CacheFile {
  version: 1
  center: LngLat
  radiusKm: number
  createdAt: string
  /** The Analysis with `ranked` stored as ids and the cost model's per-cell terrain echo dropped. */
  analysis: Omit<Analysis, 'ranked'> & { rankedIds: string[] }
  routes: { points: LngLat[]; road: RoadRoute }[]
}

interface Entry {
  center: LngLat
  radiusKm: number
  file: string
}

export const PRECACHED: Entry[] = [{ center: [25.56667, 45.5], radiusKm: 4, file: 'predeal-brasov.json' }]

const near = (a: LngLat, b: LngLat) => Math.abs(a[0] - b[0]) < 1e-4 && Math.abs(a[1] - b[1]) < 1e-4

const loaded = new Map<string, Promise<Analysis | null>>()

/** The cached analysis for this exact centre and radius, or null when there is none. */
export function loadPrecached(center: LngLat, radiusKm: number): Promise<Analysis | null> | null {
  const entry = PRECACHED.find((e) => e.radiusKm === radiusKm && near(e.center, center))
  if (!entry) return null
  let p = loaded.get(entry.file)
  if (!p) {
    p = fetch(`${import.meta.env.BASE_URL}predictor-cache/${entry.file}`)
      .then((r) => (r.ok ? (r.json() as Promise<CacheFile>) : null))
      .then((data) => {
        if (!data || data.version !== 1) return null
        for (const r of data.routes) primeRoute(r.points, r.road)
        const { rankedIds, ...rest } = data.analysis
        const byId = new Map(rest.cells.map((c) => [c.id, c]))
        const ranked = rankedIds.map((id) => byId.get(id)).filter((c) => c != null)
        return { ...rest, ranked } satisfies Analysis
      })
      .catch(() => null)
    loaded.set(entry.file, p)
    void p.then((a) => a || loaded.delete(entry.file))
  }
  return p
}

/** Starts downloading a cached place early (e.g. when a demo opens). */
export function prefetchPrecached(center: LngLat, radiusKm: number) {
  void loadPrecached(center, radiusKm)
}
