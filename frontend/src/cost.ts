import type { CostEstimate } from './api'

/** The estimates of every file in a batch, added up into one. */
export function totalEstimate(estimates: CostEstimate[]): CostEstimate {
  return estimates.reduce(
    (total, e) => ({ pages: total.pages + e.pages, low: total.low + e.low, high: total.high + e.high }),
    { pages: 0, low: 0, high: 0 },
  )
}

const dollars = (amount: number) => `$${amount.toFixed(2)}`

/** A cost range as the UI shows it, "$0.80-$2.40". One amount when both ends round the same. */
export function costRange({ low, high }: CostEstimate): string {
  if (high < 0.01) return 'under $0.01'
  return dollars(low) === dollars(high) ? `about ${dollars(high)}` : `${dollars(low)}-${dollars(high)}`
}

export const pageCount = (pages: number) => `${pages} ${pages === 1 ? 'page' : 'pages'}`
