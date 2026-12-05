import { describe, expect, it } from 'vitest'
import { costRange, pageCount, totalEstimate } from './cost'

describe('totalEstimate', () => {
  it('adds up the pages and both ends of every file', () => {
    const total = totalEstimate([
      { pages: 3, low: 0.1, high: 0.5 },
      { pages: 1, low: 0.02, high: 0.25 },
    ])

    expect(total.pages).toBe(4)
    expect(total.low).toBeCloseTo(0.12)
    expect(total.high).toBeCloseTo(0.75)
  })

  it('is zero for no files', () => {
    expect(totalEstimate([])).toEqual({ pages: 0, low: 0, high: 0 })
  })
})

describe('costRange', () => {
  it('shows both ends in dollars and cents', () => {
    expect(costRange({ pages: 100, low: 0.8, high: 2.4 })).toBe('$0.80-$2.40')
  })

  it('says under a cent when even the high end is', () => {
    expect(costRange({ pages: 1, low: 0.001, high: 0.009 })).toBe('under $0.01')
  })

  it('shows one amount when both ends round to the same cents', () => {
    expect(costRange({ pages: 1, low: 0.011, high: 0.014 })).toBe('about $0.01')
  })
})

describe('pageCount', () => {
  it('uses the singular for one page', () => {
    expect(pageCount(1)).toBe('1 page')
    expect(pageCount(12)).toBe('12 pages')
  })
})
