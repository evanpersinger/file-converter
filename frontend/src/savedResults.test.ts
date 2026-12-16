import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { clearSaved, loadSaved, removeSaved, saveResult, type SavedResult } from './savedResults'

const STORAGE_KEY = 'savedApiResults'

// An in-memory localStorage. `quota` caps the characters it holds, like a browser's
// storage limit, and `broken` makes every call throw, like storage that is turned off.
class FakeStorage {
  items = new Map<string, string>()
  quota = Infinity
  broken = false

  getItem(key: string): string | null {
    if (this.broken) throw new Error('storage disabled')
    return this.items.get(key) ?? null
  }

  setItem(key: string, value: string): void {
    if (this.broken) throw new Error('storage disabled')
    const others = [...this.items].filter(([k]) => k !== key)
    const size = others.reduce((total, [k, v]) => total + k.length + v.length, 0) + key.length + value.length
    if (size > this.quota) throw new DOMException('quota exceeded', 'QuotaExceededError')
    this.items.set(key, value)
  }

  removeItem(key: string): void {
    if (this.broken) throw new Error('storage disabled')
    this.items.delete(key)
  }
}

let storage: FakeStorage

beforeEach(() => {
  storage = new FakeStorage()
  vi.stubGlobal('localStorage', storage)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

const DAY_MS = 24 * 60 * 60 * 1000

const result = (filename: string, markdown = `# ${filename}`, savedAt = Date.now()): SavedResult => ({
  filename,
  markdown,
  savedAt,
})

const savedNames = () => loadSaved().map((r) => r.filename)

describe('loadSaved', () => {
  it('returns nothing when nothing has been saved', () => {
    expect(loadSaved()).toEqual([])
  })

  it('returns nothing when the stored text is not JSON', () => {
    storage.items.set(STORAGE_KEY, '{not json')

    expect(loadSaved()).toEqual([])
  })

  it('returns nothing when the stored JSON is not a list', () => {
    storage.items.set(STORAGE_KEY, JSON.stringify({ filename: 'a.md' }))

    expect(loadSaved()).toEqual([])
  })

  it('skips entries that are missing a field or have the wrong type', () => {
    const good = result('good.md')
    storage.items.set(STORAGE_KEY, JSON.stringify([
      good,
      { filename: 'no-markdown.md', savedAt: 1 },
      { filename: 'bad-time.md', markdown: 'x', savedAt: 'yesterday' },
      null,
      'a string',
    ]))

    expect(loadSaved()).toEqual([good])
  })

  it('returns nothing when storage cannot be read', () => {
    storage.broken = true

    expect(loadSaved()).toEqual([])
  })

  it('deletes results older than 24 hours from storage', () => {
    const fresh = result('fresh.md', 'x', Date.now() - DAY_MS + 60_000)
    storage.items.set(STORAGE_KEY, JSON.stringify([fresh, result('stale.md', 'x', Date.now() - DAY_MS - 1)]))

    expect(loadSaved()).toEqual([fresh])
    expect(JSON.parse(storage.items.get(STORAGE_KEY) ?? '[]')).toEqual([fresh])
  })
})

describe('saveResult', () => {
  it('keeps the name, Markdown and time of a saved result', () => {
    const saved = result('notes.md', '# Notes\n\nSome text', Date.now() - 1_000)

    saveResult(saved)

    expect(loadSaved()).toEqual([saved])
  })

  it('lists the newest result first', () => {
    saveResult(result('first.md'))
    saveResult(result('second.md'))

    expect(savedNames()).toEqual(['second.md', 'first.md'])
  })

  it('replaces an earlier result with the same name and moves it to the front', () => {
    // built once, so the expected times are the saved ones and not a millisecond later
    const b = result('b.md')
    const newA = result('a.md', 'new')
    saveResult(result('a.md', 'old'))
    saveResult(b)

    saveResult(newA)

    expect(loadSaved()).toEqual([newA, b])
  })

  it('keeps only the newest 20 results', () => {
    for (let n = 1; n <= 25; n++) saveResult(result(`file${n}.md`))

    const names = savedNames()
    expect(names).toHaveLength(20)
    expect(names[0]).toBe('file25.md')
    expect(names.at(-1)).toBe('file6.md')
  })

  it('drops the oldest results when storage is full so the new one fits', () => {
    saveResult(result('oldest.md', 'x'.repeat(100)))
    saveResult(result('middle.md', 'x'.repeat(100)))
    storage.quota = (storage.items.get(STORAGE_KEY) ?? '').length + STORAGE_KEY.length

    saveResult(result('newest.md', 'x'.repeat(100)))

    expect(savedNames()).toEqual(['newest.md', 'middle.md'])
  })

  it('does not save a result too big to fit on its own and keeps the earlier ones', () => {
    saveResult(result('small.md', 'x'))
    storage.quota = 200

    saveResult(result('huge.md', 'x'.repeat(1_000)))

    expect(savedNames()).toEqual(['small.md'])
  })

  it('does not throw when storage is unavailable', () => {
    storage.broken = true

    expect(() => saveResult(result('a.md'))).not.toThrow()
  })
})

describe('removeSaved', () => {
  it('forgets only the result with that name', () => {
    saveResult(result('keep.md'))
    saveResult(result('drop.md'))

    removeSaved('drop.md')

    expect(savedNames()).toEqual(['keep.md'])
  })

  it('leaves the list alone when no result has that name', () => {
    saveResult(result('a.md'))

    removeSaved('missing.md')

    expect(savedNames()).toEqual(['a.md'])
  })

  it('does not throw when storage is unavailable', () => {
    storage.broken = true

    expect(() => removeSaved('a.md')).not.toThrow()
  })
})

describe('clearSaved', () => {
  it('forgets every saved result', () => {
    saveResult(result('a.md'))
    saveResult(result('b.md'))

    clearSaved()

    expect(loadSaved()).toEqual([])
  })

  it('does not throw when storage is unavailable', () => {
    storage.broken = true

    expect(() => clearSaved()).not.toThrow()
  })
})
