const SEPARATORS = [',', ';', '\t']

/** The separator used most in the header, outside quotes. A tie goes to the comma. */
function separatorOf(text: string): string {
  const header = /^(?:"[^"]*"|[^"\r\n])*/.exec(text)?.[0].replace(/"[^"]*"/g, '') ?? ''
  const uses = (separator: string) => header.split(separator).length
  return SEPARATORS.reduce((best, separator) => (uses(separator) > uses(best) ? separator : best))
}

/**
 * The first `maxRows` rows of a CSV, all padded to the same width, and how many rows the
 * file has in all. A blank line between rows is kept as an empty row.
 */
export function readCsv(csv: string, maxRows: number): { rows: string[][]; total: number } {
  const text = csv.replace(/^[\r\n]+/, '')
  const separator = separatorOf(text)
  const rows: string[][] = []
  let total = 0
  let row: string[] = []
  let cell = ''
  let quoted = false

  function endRow() {
    total += 1
    if (rows.length < maxRows) rows.push([...row, cell])
    row = []
    cell = ''
  }

  for (let i = 0; i < text.length; i++) {
    const char = text[i]
    if (quoted) {
      if (char !== '"') cell += char
      else if (text[i + 1] === '"') {
        cell += '"' // a doubled quote is one quote inside the cell
        i += 1
      } else quoted = false
    } else if (char === '"' && cell === '') {
      quoted = true
    } else if (char === separator) {
      row.push(cell)
      cell = ''
    } else if (char === '\n' || char === '\r') {
      if (char === '\r' && text[i + 1] === '\n') i += 1
      endRow()
    } else cell += char
  }
  if (cell || row.length) endRow() // the last line had no newline after it

  const width = rows.reduce((widest, { length }) => Math.max(widest, length), 0)
  return { rows: rows.map((r) => [...r, ...Array<string>(width - r.length).fill('')]), total }
}
