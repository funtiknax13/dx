import { api } from './client'

export interface WorkoutCandidate {
  group_id: number
  group_name: string
  event_id: number
  event_title: string
  distance_km: number
  start_time: string | null
  recommended: boolean
  warnings: string[]
}

export interface Workout {
  id: number
  provider: string
  name: string
  activity_type: string
  sport: string
  started_at: string | null
  distance_km: number | null
  duration_seconds: number | null
  state: 'ready' | 'choice' | 'pending' | 'imported' | 'rejected' | 'replaced' | 'occupied' | 'unmatched'
  reason: string
  can_submit: boolean
  attendance_id: number | null
  group_id: number | null
  group_name: string | null
  event_title: string | null
  candidates: WorkoutCandidate[]
}

export interface WorkoutPrepared {
  token: string
  ready: boolean
  error: string | null
  workout: Workout
  distance_km: number | null
  duration_seconds: number | null
  elapsed_seconds: number | null
  timer_seconds: number | null
  duration_kind: 'timer' | 'elapsed' | 'summary'
}

export interface WorkoutSubmission {
  group_id: number
  preparation_token: string
  distance_km: number
  duration_seconds: number
  full_distance: boolean
  comment: string | null
}

export const workoutsApi = {
  prepare: (id: number) => api.post<WorkoutPrepared>(`/pilot/workouts/${id}/prepare`),
  submitPrepared: (id: number, data: WorkoutSubmission, images: File[], manual: boolean) => {
    if (!manual) return api.post(`/pilot/workouts/${id}/submit`, data)
    const form = new FormData()
    Object.entries(data).forEach(([key, value]) => { if (value !== null) form.append(key, String(value)) })
    images.forEach(image => form.append('images', image))
    return api.post(`/pilot/workouts/${id}/submit-manual`, form)
  },
  access: (token: string) => api.post<{ granted: boolean }>('/pilot/workouts/access', { token }),
  sync: (provider: string, older = false) => api.post<{
    provider: string; last_sync_at: string | null; has_more: boolean; received: number
  }>('/pilot/workouts/sync', undefined, { query: { provider, older } }),
  list: (provider: string) => api.get<Workout[]>('/pilot/workouts', { query: { provider } }),
  submit: (id: number, groupId: number, comment: string) => api.post<{
    attendance_id: number; group_id: number; result_id: number; status: 'pending'
  }>(`/pilot/workouts/${id}/submit`, { group_id: groupId, comment: comment.trim() || null }),
}
