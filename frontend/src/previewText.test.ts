import { describe, expect, it } from 'vitest'
import { readPreviewText } from './previewText'

describe('readPreviewText', () => {
  it('reads a Windows-1252 CSV without changing its line endings', async () => {
    const csv = new Blob(['name,city\r\ncaf', Uint8Array.of(0xe9), ',Z', Uint8Array.of(0xfc), 'rich\r\n'])
    expect(await readPreviewText(csv)).toBe('name,city\r\ncafé,Zürich\r\n')
  })

  it('prefers UTF-8 for accents and emoji and strips a leading BOM', async () => {
    const text = 'café,Zürich ☕️😀'
    expect(await readPreviewText(new Blob([text]))).toBe(text)
    expect(await readPreviewText(new Blob(['\uFEFF', text]))).toBe(text)
  })

  it.each([
    ['a little-endian BOM', Uint8Array.of(0xff, 0xfe, 0x41, 0x00)],
    ['a big-endian BOM', Uint8Array.of(0xfe, 0xff, 0x4e, 0x2d)],
    ['invalid UTF-8 with a NUL byte', Uint8Array.of(0xe9, 0x00)],
  ] as const)('rejects %s instead of showing garbled text', async (_, bytes) => {
    await expect(readPreviewText(new Blob([bytes]))).rejects.toThrow('UTF-16')
  })
})
