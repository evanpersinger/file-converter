// Paid API results from the LLM tab, kept in localStorage for 24 hours so they survive a
// reload or a closed tab. Only Markdown is saved, which is small enough for localStorage's ~5 MB.

export interface SavedResult {
  filename: string
  markdown: string
  savedAt: number
}

const STORAGE_KEY = 'savedApiResults'

// How many results are kept, newest first.
const MAX_SAVED = 20

// Results older than this are deleted, so nothing stays in the browser for good.
const MAX_AGE_MS = 24 * 60 * 60 * 1000

function isSavedResult(value: unknown): value is SavedResult {
  if (typeof value !== 'object' || value === null) return false
  const entry = value as Record<string, unknown>
  return typeof entry.filename === 'string'
    && typeof entry.markdown === 'string'
    && typeof entry.savedAt === 'number'
}

/**
 * The saved results from the last 24 hours, newest first. Older ones are deleted from
 * storage. [] when there are none or storage can't be read.
 */
export function loadSaved(): SavedResult[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '[]')
    const valid = Array.isArray(parsed) ? parsed.filter(isSavedResult) : []
    const cutoff = Date.now() - MAX_AGE_MS
    const fresh = valid.filter((r) => r.savedAt > cutoff)
    if (fresh.length < valid.length) localStorage.setItem(STORAGE_KEY, JSON.stringify(fresh))
    return fresh
  } catch {
    return []
  }
}

/**
 * Save a result, replacing an earlier one with the same name, the way the results list
 * does. When storage is full the oldest are dropped until it fits, and a result too big
 * to fit on its own is not saved.
 */
export function saveResult(result: SavedResult): void {
  let list = [result, ...loadSaved().filter((r) => r.filename !== result.filename)].slice(0, MAX_SAVED)
  while (list.length > 0) {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(list))
      return
    } catch {
      list = list.slice(0, -1)
    }
  }
}

/** Forget one saved result. */
export function removeSaved(filename: string): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(loadSaved().filter((r) => r.filename !== filename)))
  } catch {
    // Storage unavailable: nothing was saved to remove.
  }
}

/** Forget every saved result. */
export function clearSaved(): void {
  try {
    localStorage.removeItem(STORAGE_KEY)
  } catch {
    // Storage unavailable: nothing was saved to clear.
  }
}
