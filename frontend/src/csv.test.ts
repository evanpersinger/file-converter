import { describe, expect, it } from 'vitest'
import { readCsv } from './csv'

const rowsOf = (csv: string) => readCsv(csv, 100).rows

describe('readCsv', () => {
  it.each([[','], [';'], ['\t']])('splits on %j when the header uses it', (separator) => {
    expect(rowsOf(`name${separator}city\nAda${separator}Paris\n`)).toEqual([
      ['name', 'city'],
      ['Ada', 'Paris'],
    ])
  })

  it('leaves a semicolon in a cell alone when the header has a comma', () => {
    expect(rowsOf('song,artists\nSweet,daze;MaceyOMaze\n')).toEqual([
      ['song', 'artists'],
      ['Sweet', 'daze;MaceyOMaze'],
    ])
  })

  it('splits on semicolons when the header has no comma, and leaves a comma in a cell alone', () => {
    expect(rowsOf('name;price\nCoffee;3,5\n')).toEqual([
      ['name', 'price'],
      ['Coffee', '3,5'],
    ])
  })

  it('splits on commas when the header has one, however many semicolons are in it', () => {
    expect(rowsOf('first; optional,last; optional\nSam,red; blue')).toEqual([
      ['first; optional', 'last; optional'],
      ['Sam', 'red; blue'],
    ])
  })

  it('keeps separators, newlines and doubled quotes inside a quoted cell', () => {
    expect(rowsOf('"a;b;c",note\r\n"one, two","line 1\nsays ""hi"""\r\n')).toEqual([
      ['a;b;c', 'note'],
      ['one, two', 'line 1\nsays "hi"'],
    ])
  })

  it('keeps a blank line as an empty row and widens the header to the longest row', () => {
    expect(rowsOf('name,age\n\nAda,36,extra\n')).toEqual([
      ['name', 'age', ''],
      ['', '', ''],
      ['Ada', '36', 'extra'],
    ])
  })

  it('stops at the row limit but counts every row', () => {
    expect(readCsv('n\n1\n2\n3\n', 2)).toEqual({ rows: [['n'], ['1']], total: 4 })
  })

  it('has no rows for an empty file', () => {
    expect(readCsv('', 100)).toEqual({ rows: [], total: 0 })
  })
})
