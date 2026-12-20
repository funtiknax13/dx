import { api } from './client'
import { garminApi, type GarminStatus } from './garmin'

export type WatchProvider = 'garmin' | 'suunto' | 'coros'
export type CorosRegion = 'eu' | 'us' | 'cn'
export const watchNames: Record<WatchProvider, string> = {
  garmin: 'Garmin', suunto: 'Suunto', coros: 'COROS',
}
export interface WatchStatus extends GarminStatus { region?: CorosRegion | null }

export const watchAccountsApi = {
  status: (provider: WatchProvider): Promise<WatchStatus> => provider === 'garmin'
    ? garminApi.status() : api.get(`/pilot/watches/${provider}/status`),
  connect: (provider: WatchProvider, username: string, password: string, region: CorosRegion) =>
    provider === 'garmin' ? garminApi.connect(username, password)
      : api.post<WatchStatus>(`/pilot/watches/${provider}/connect`, { username, password, region }),
  disconnect: (provider: WatchProvider) => provider === 'garmin' ? garminApi.disconnect()
    : api.del<WatchStatus>(`/pilot/watches/${provider}/connection`),
}
