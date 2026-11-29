import type {
  CaseDetail,
  CaseSummary,
  Dashboard,
  FeatureCollection,
  Journey,
  RunRequest,
  RunStatus,
  ScanRequest,
  ScanResponse,
  VehicleTrace,
} from './types'

export class ApiError extends Error {
  status: number | null

  constructor(message: string, status: number | null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(`/api${path}`, init)
  } catch {
    throw new ApiError('API unreachable', null)
  }
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = (await res.json()) as { detail?: string }
      if (body.detail) detail = body.detail
    } catch {
      // keep statusText
    }
    // A dev proxy with no backend answers 5xx with an empty body.
    if (res.status >= 502 && res.status <= 504) throw new ApiError('API unreachable', res.status)
    throw new ApiError(detail || `HTTP ${res.status}`, res.status)
  }
  return (await res.json()) as T
}

export const api = {
  health: () => request<{ status: string; version: string }>('/health'),
  dashboard: () => request<Dashboard>('/dashboard'),
  cases: () => request<CaseSummary[]>('/cases'),
  case: (id: string) => request<CaseDetail>(`/cases/${encodeURIComponent(id)}`),
  journey: (id: string) => request<Journey>(`/cases/${encodeURIComponent(id)}/journey`),
  lossLayer: () => request<FeatureCollection>('/layers/loss'),
  vehicleTrace: (id: string) => request<VehicleTrace>(`/vehicles/${encodeURIComponent(id)}/trace`),
  createRun: (body: RunRequest) =>
    request<RunStatus>('/runs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  run: (id: string) => request<RunStatus>(`/runs/${encodeURIComponent(id)}`),
  costScan: (body: ScanRequest, signal?: AbortSignal) =>
    request<ScanResponse>('/costmodel/scan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    }),
}

export const reportPdfUrl = (id: string) => `/api/cases/${encodeURIComponent(id)}/report.pdf`

export const evidencePackUrl =(id: string) => `/api/cases/${encodeURIComponent(id)}/evidence.zip`

/** Download the evidence pack via fetch -> blob so API errors can be shown. */
export async function downloadEvidencePack(id: string): Promise<void> {
  let res: Response
  try {
    res = await fetch(evidencePackUrl(id))
  } catch {
    throw new ApiError('API unreachable', null)
  }
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = (await res.json()) as { detail?: string }
      if (body.detail) detail = body.detail
    } catch {
      // keep statusText
    }
    throw new ApiError(detail || `HTTP ${res.status}`, res.status)
  }
  const blob = await res.blob()
  const day = new Date().toISOString().slice(0, 10).replace(/-/g, '')
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `forestguard-case-${id}-${day}.zip`
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}
