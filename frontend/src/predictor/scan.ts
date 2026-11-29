// Cost-model scoring of the forest cells found by analyzeArea (POST /costmodel/scan).
import { api, ApiError } from '../api/client'
import type { Analysis, Cell } from './engine'

/** The scan endpoint takes at most this many cells per request. */
export const SCAN_MAX_CELLS = 200

export const FALLBACK_WARNING = 'Cost model unavailable: showing the heuristic score.'

/** Scored cells sent to the model: the 200 with the most forest. */
export function cellsToScan(analysis: Analysis): Cell[] {
  return analysis.cells
    .filter((c) => c.status === 'scored')
    .sort((a, b) => b.forest - a.forest)
    .slice(0, SCAN_MAX_CELLS)
}

/** Returns the analysis re-ranked by modelled profit, or the heuristic one plus a warning. */
export async function scoreWithModel(analysis: Analysis, signal: AbortSignal): Promise<Analysis> {
  const sent = cellsToScan(analysis)
  if (!sent.length) return analysis
  try {
    const res = await api.costScan(
      {
        features: sent.map((c) => ({
          type: 'Feature',
          id: c.id,
          geometry: { type: 'Polygon', coordinates: [c.ring] },
          properties: { forest_fraction: c.forest, skid_m: c.skidM, haul_km: c.haulKm },
        })),
        stand: { harvest_year: new Date().getFullYear() },
      },
      signal,
    )
    const byId = new Map(res.items.map((i) => [i.id, i]))
    const cells = analysis.cells.map((c) => {
      const item = byId.get(c.id)
      return item && !item.error && item.profit_ron_m3 && item.profit_total_ron != null ? { ...c, model: item } : c
    })
    const ranked = cells
      .filter((c) => c.model)
      .sort((a, b) => b.model!.profit_total_ron! - a.model!.profit_total_ron!)
    if (!ranked.length) return { ...analysis, warnings: [...analysis.warnings, FALLBACK_WARNING] }
    const failed = sent.length - ranked.length
    return {
      ...analysis,
      cells,
      ranked,
      warnings: failed
        ? [...analysis.warnings, `The cost model could not score ${failed} of ${sent.length} cells; they are left out of the ranking.`]
        : analysis.warnings,
      scan: { modelIds: res.model_ids, assumptions: res.assumptions, scanned: sent.length },
    }
  } catch (e) {
    if (signal.aborted) throw e
    const detail =
      e instanceof ApiError && e.status != null && ![502, 503, 504].includes(e.status) ? ` (${e.message})` : ''
    return { ...analysis, warnings: [...analysis.warnings, FALLBACK_WARNING + detail] }
  }
}
