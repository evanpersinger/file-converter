// Like the backend's read_text, try UTF-8 before falling back to Windows-1252.
export async function readPreviewText(file: Blob): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer())
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes)
  } catch {
    // A UTF-16 BOM can also precede text with no NUL bytes.
    const utf16Bom = (bytes[0] === 0xff && bytes[1] === 0xfe)
      || (bytes[0] === 0xfe && bytes[1] === 0xff)
    if (utf16Bom || bytes.includes(0)) {
      throw new Error('Expected UTF-8 or Windows-1252 text. UTF-16 is not supported.')
    }
    return new TextDecoder('windows-1252').decode(bytes)
  }
}
