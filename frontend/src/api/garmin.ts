import { api } from './client'

export interface GarminStatus {
  connected: boolean
  mfa_required: boolean
  account_name: string | null
  last_sync_at: string | null
  last_error: string | null
}

export interface GarminActivity {
  id: number
  name: string
  activity_type: string
  started_at: string | null
  distance_km: number | null
  duration_seconds: number | null
  state: 'ready' | 'imported' | 'occupied' | 'ambiguous' | 'unmatched'
  reason: string
  attendance_id: number | null
  group_id: number | null
  group_name: string | null
  event_title: string | null
}

const base = '/pilot/garmin'
export const garminApi = {
  access: (token: string) => api.post<GarminStatus>(`${base}/access`, { token }),
  status: () => api.get<GarminStatus>(`${base}/status`),
  connect: (email: string, password: string) =>
    api.post<GarminStatus>(`${base}/connect`, { email, password }),
  mfa: (code: string) => api.post<GarminStatus>(`${base}/mfa`, { code }),
  sync: () => api.post<GarminStatus>(`${base}/sync`),
  activities: () => api.get<GarminActivity[]>(`${base}/activities`),
  import: (id: number) => api.post<{ attendance_id: number; group_id: number; result_id: number }>(
    `${base}/activities/${id}/import`,
  ),
  disconnect: () => api.del<GarminStatus>(`${base}/connection`),
}
