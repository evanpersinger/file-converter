import { describe, expect, it } from 'vitest'
import type { FormatMap, Target } from './types'
import { variantsIn } from './variants'

const route = (id: string, ext: string, group: string | null = null): Target => ({
  id, label: id, ext, group, script: null, provider: null,
})

const formats = (
  byExtension: FormatMap['byExtension'],
  unavailable: FormatMap['unavailable'] = {},
): FormatMap => ({ allFormats: [], byExtension, unavailable })

const ids = (map: FormatMap) => variantsIn(map).map((v) => v.id)

describe('variantsIn', () => {
  it('returns the second route to a format, not the first', () => {
    expect(ids(formats({
      '.pdf': [route('pdf->md', '.md'), route('pdf->md-liteparse', '.md'), route('pdf->txt', '.txt')],
    }))).toEqual(['pdf->md-liteparse'])
  })

  it('lists a variant once when several file types share it', () => {
    const images = [route('img->txt', '.txt'), route('img->txt-tables', '.txt')]
    expect(ids(formats({ '.png': images, '.webp': images }))).toEqual(['img->txt-tables'])
  })

  it('leaves out the LLM routes', () => {
    expect(ids(formats({
      '.pdf': [route('pdf->md', '.md'), route('pdf->md-ai', '.md', 'llm')],
    }))).toEqual([])
  })

  it('still lists a variant the backend cannot run right now', () => {
    const blocked = [route('pdf->md', '.md'), route('pdf->md-liteparse', '.md')]
      .map((r) => ({ ...r, reason: 'Tesseract OCR is not installed' }))
    expect(ids(formats({}, { '.pdf': blocked }))).toEqual(['pdf->md-liteparse'])
  })
})
