import { useSyncExternalStore } from 'react'

// Keep the completed season fixed across January; the current year is not a recap.
export const RECAP_YEAR = 2026
export const RECAP_URL = `/recap/${RECAP_YEAR}`
const CHANGED = 'dh:recap-seen'
const memorySeen = new Set<string>()

function storageKey(userId: number, year: number) {
  return `dh.recap.seen.${userId}.${year}`
}

function seen(userId: number, year: number): boolean {
  const key = storageKey(userId, year)
  try { return localStorage.getItem(key) === '1' }
  catch { return memorySeen.has(key) }
}

function subscribe(onChange: () => void) {
  window.addEventListener(CHANGED, onChange)
  window.addEventListener('storage', onChange)
  return () => {
    window.removeEventListener(CHANGED, onChange)
    window.removeEventListener('storage', onChange)
  }
}

export function markRecapSeen(userId: number, year: number) {
  if (seen(userId, year)) return
  memorySeen.add(storageKey(userId, year))
  try { localStorage.setItem(storageKey(userId, year), '1') } catch { /* private/storage-limited browser */ }
  window.dispatchEvent(new Event(CHANGED))
}

export function useRecapReminder(userId?: number, year = RECAP_YEAR): boolean {
  return useSyncExternalStore(subscribe, () => userId !== undefined && !seen(userId, year), () => false)
}
