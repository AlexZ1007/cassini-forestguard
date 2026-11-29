// Hand-written types matching backend/src/forestguard/api/schemas.py.
// Timestamps are ISO 8601 strings; coordinates are WGS84 [lon, lat].

export type Classification = 'legal' | 'partial' | 'illegal'
export type StopKind = 'deposit' | 'border' | 'other'

export interface Geometry {
  type: string
  coordinates: unknown
}

export interface Feature {
  type: 'Feature'
  id: string | null
  geometry: Geometry
  properties: Record<string, unknown>
}

export interface FeatureCollection {
  type: 'FeatureCollection'
  features: Feature[]
}

export interface TimedPoint {
  lon: number
  lat: number
  ts: string
}

export interface Stop {
  id: string
  kind: StopKind
  name: string | null
  lon: number
  lat: number
  arrival: string
  departure: string | null
  vehicle_id: string
}

export interface Handoff {
  deposit_id: string
  from_vehicle: string
  to_vehicle: string
  ts: string
  score: number
}

export interface BorderEvent {
  name: string
  lon: number
  lat: number
  ts: string
  vehicle_id: string
}

export interface Kpis {
  illegal_ha: number
  open_cases: number
  vehicles_involved: number
  border_crossings: number
}

export interface CaseSummary {
  id: string
  title: string
  classification: Classification
  severity: number
  area_ha: number
  detected_at: string
  vehicles: number
  border_crossed: boolean
  tamper_flag: boolean
  centroid: [number, number]
}

export interface Dashboard {
  run_id: string
  kpis: Kpis
  cases: CaseSummary[]
}

export interface Permit {
  permit_id: string
  emitted_at: string
  lon: number
  lat: number
  volume_m3: number
}

export interface CaseVehicle {
  vehicle_id: string
  plate: string
  vehicle_class: string
  toll_consistency: number | null // null: no toll passages
  tamper_flag: boolean
}

export interface Leg {
  vehicle_id: string
  from_node: string
  to_node: string
  dep_ts: string
  arr_ts: string
  confidence: number
  path: TimedPoint[]
}

export interface CaseDetail extends CaseSummary {
  zone: Feature
  coverage: number
  method: string
  permits: Permit[]
  vehicle_list: CaseVehicle[]
  journey_confidence: number
  score_breakdown: Record<string, number>
}

export interface Journey {
  case_id: string
  confidence: number
  legs: Leg[]
  stops: Stop[]
  handoffs: Handoff[]
  border_events: BorderEvent[]
}

export interface TollPassage {
  gantry_id: string
  lon: number
  lat: number
  ts: string
  matched: boolean
}

export interface TraceGap {
  start: TimedPoint
  end: TimedPoint
}

export interface VehicleTrace {
  vehicle_id: string
  plate: string
  vehicle_class: string
  route: TimedPoint[]
  stops: Stop[]
  toll_passages: TollPassage[]
  gaps: TraceGap[]
  toll_consistency: number | null // null: no toll passages
  tamper_flag: boolean
}

export interface RunRequest {
  aoi: string
  before: string
  after: string
  stages?: number[] | null
}

export interface StageStatus {
  stage: number
  name: string
  status: 'pending' | 'running' | 'done' | 'failed'
  error?: string | null
}

export interface RunStatus {
  id: string
  aoi: string
  before: string
  after: string
  status: 'queued' | 'running' | 'done' | 'failed'
  created_at: string
  stages: StageStatus[]
}

// ---------------------------------------------------------------- cost-model scan

export interface Quantiles {
  p10: number
  p50: number
  p90: number
}

export interface ScanDriver {
  feature: string
  label: string
  /** Signed RON/m³ effect of this feature on the predicted cost. */
  impact: number
}

export interface ScanItem {
  id: string
  exploit: Quantiles | null
  transport: Quantiles | null // null when no transport model is active
  profit_ron_m3: Quantiles | null
  volume_m3: number | null
  profit_total_ron: number | null
  drivers: ScanDriver[]
  flags: string[]
  terrain: Record<string, number | null>
  error: string | null
}

export interface ScanAssumptions {
  timber_price_ron_m3: number
  standing_volume_m3_ha: number
  harvest_share: number
}

export interface ScanRequest {
  features: {
    type: 'Feature'
    id: string
    geometry: { type: 'Polygon'; coordinates: number[][][] }
    properties: { forest_fraction: number; skid_m: number; haul_km: number }
  }[]
  stand: { harvest_year: number }
}

export interface ScanResponse {
  model_ids: Record<string, string | null>
  assumptions: ScanAssumptions
  items: ScanItem[]
}
