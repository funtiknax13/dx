import { api } from './client'
import { workoutsApi } from './workouts'

export interface GarminStatus {
  connected: boolean
  mfa_required: boolean
  account_name: string | null
  last_sync_at: string | null
  last_error: string | null
  has_more: boolean
}

const base = '/pilot/garmin'
export const garminApi = {
  access: (token: string) => api.post<GarminStatus>(`${base}/access`, { token }),
  status: () => api.get<GarminStatus>(`${base}/status`),
  connect: (email: string, password: string) =>
    api.post<GarminStatus>(`${base}/connect`, { email, password }),
  mfa: (code: string) => api.post<GarminStatus>(`${base}/mfa`, { code }),
  sync: (older = false) => workoutsApi.sync('garmin', older),
  activities: () => workoutsApi.list('garmin'),
  disconnect: () => api.del<GarminStatus>(`${base}/connection`),
}
