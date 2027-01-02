import { useEffect, useMemo, useRef, useState } from 'react'
import type { CSSProperties } from 'react'
import type { PptxViewer } from '@aiden0z/pptx-renderer'
import 'highlight.js/styles/vs2015.css'
import { extensionOf } from './api'
import { readCsv } from './csv'
import { readPreviewText } from './previewText'
import { highlightCode, parseNotebook } from './notebook'
import type { ParsedNotebook } from './notebook'

interface FileViewerProps {
  file: File
  onClose: () => void
}

const IMAGE_EXTS = ['.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.svg']
const TEXT_EXTS = ['.csv', '.txt', '.sql', '.r', '.rmd', '.md', '.ipynb', '.json', '.toon']
// The files the Copy button shows for, so a converted result can be pasted without downloading it.
const COPYABLE_EXTS = ['.md', '.txt']
const COPY_FEEDBACK_MS = 2000
// Drawing every row of a huge CSV would freeze the page.
const MAX_CSV_ROWS = 1000

// The backend sends every converted file as application/octet-stream, and a browser
// saves that instead of showing it. This already picks how to render by extension, so
// it types the blob by extension too. Anything not listed keeps its own type.
const MIME_TYPES: Partial<Record<string, string>> = {
  '.pdf': 'application/pdf',
  '.svg': 'image/svg+xml',
}

const ZOOM_STEP = 0.1
const MIN_ZOOM = 0.25
const MAX_ZOOM = 3

// A previewed document is untrusted and its links land in this page, so only these keep
// their address.
const SAFE_LINK = /^(https?:|mailto:)/i

function lockDownLinks(root: HTMLElement) {
  for (const link of root.querySelectorAll('a')) {
    const href = link.getAttribute('href') ?? ''
    if (href.startsWith('#')) continue
    if (SAFE_LINK.test(href)) {
      // A new tab, so following a link never throws away the files loaded in this one.
      link.target = '_blank'
      link.rel = 'noopener noreferrer'
    } else {
      link.removeAttribute('href')
    }
  }
}

type LoadStatus =
  | { kind: 'loading' }
  | { kind: 'ready' }
  | { kind: 'error'; message: string }

type CopyState = 'idle' | 'copied' | 'failed'

const COPY_LABELS: Record<CopyState, string> = {
  idle: 'Copy',
  copied: 'Copied',
  failed: 'Copy failed',
}

/**
 * Preview a file before it's converted. Images and PDFs render directly, pptx decks and
 * docx documents are drawn in the browser, heic photos are decoded to a JPEG in the browser
 * first (no browser renders raw HEIC in an <img>), a csv shows as a table, plain-text
 * formats (txt, sql, R, md, Rmd, ipynb, json, toon) show as text. Anything else (xlsx, ...)
 * says so rather than showing nothing.
 */
export default function FileViewer({ file, onClose }: FileViewerProps) {
  const ext = extensionOf(file.name)
  const isImage = IMAGE_EXTS.includes(ext)
  const isPdf = ext === '.pdf'
  const isPptx = ext === '.pptx'
  const isDocx = ext === '.docx'
  const isHeic = ext === '.heic'
  const isText = TEXT_EXTS.includes(ext)
  const isCsv = ext === '.csv'
  const isMarkdown = ext === '.md'
  const isR = ext === '.r'
  const isIpynb = ext === '.ipynb'
  const canCopy = COPYABLE_EXTS.includes(ext)

  const [url, setUrl] = useState<string | null>(null)
  const [text, setText] = useState<string | null>(null)
  const [textError, setTextError] = useState<string | null>(null)
  const [copyState, setCopyState] = useState<CopyState>('idle')
  const [highlightedR, setHighlightedR] = useState<string | null>(null)
  const [notebook, setNotebook] = useState<ParsedNotebook | null>(null)
  // Highlighted HTML for a notebook's code cells, keyed by cell index. A cell missing
  // here (unsupported language, or not code) just renders as plain text.
  const [highlightedCells, setHighlightedCells] = useState<Record<number, string>>({})
  const [pptxStatus, setPptxStatus] = useState<LoadStatus>({ kind: 'loading' })
  const [heicStatus, setHeicStatus] = useState<LoadStatus>({ kind: 'loading' })
  const pptxRef = useRef<HTMLDivElement>(null)
  const pptxViewerRef = useRef<PptxViewer | null>(null)
  const [docxStatus, setDocxStatus] = useState<LoadStatus>({ kind: 'loading' })
  const docxRef = useRef<HTMLDivElement>(null)
  // Null until the image loads and its natural size is known.
  const [naturalWidth, setNaturalWidth] = useState<number | null>(null)
  // Fraction of natural size, e.g. 1 = 100%. An image or docx page starts at whatever
  // fits the preview box, computed once it loads, and text starts at 1. For a pptx it is a
  // fraction of the size that fits the box (1 = a slide fills the width). Null until the
  // preview has loaded, and for the ones with no zoom buttons (a PDF brings its own).
  const [zoom, setZoom] = useState<number | null>(null)
  const bodyRef = useRef<HTMLDivElement>(null)
  const zoomStyle = { zoom: zoom ?? 1 }

  useEffect(() => {
    if (!isImage && !isPdf) return
    const objectUrl = URL.createObjectURL(file.slice(0, file.size, MIME_TYPES[ext] ?? file.type))
    setUrl(objectUrl)
    return () => URL.revokeObjectURL(objectUrl)
  }, [file, ext, isImage, isPdf])

  useEffect(() => {
    if (!isHeic) return
    setHeicStatus({ kind: 'loading' })
    // Cleared up front: without this, a stale url from whatever file was previewed
    // before this one (already revoked by its own effect's cleanup) would render as
    // a broken image until the decode below finishes.
    setUrl(null)
    let active = true
    let objectUrl: string | null = null

    async function decode() {
      try {
        // Loaded on demand so the WASM HEIC decoder stays out of the initial bundle
        // for everyone who never previews a heic photo.
        const heic2any = (await import('heic2any')).default
        const converted = await heic2any({ blob: file, toType: 'image/jpeg' })
        const jpeg = Array.isArray(converted) ? converted[0] : converted
        if (!active) return
        objectUrl = URL.createObjectURL(jpeg)
        setUrl(objectUrl)
        setHeicStatus({ kind: 'ready' })
      } catch (error) {
        if (!active) return
        setHeicStatus({
          kind: 'error',
          message: error instanceof Error ? error.message : 'unknown error',
        })
      }
    }
    void decode()

    return () => {
      active = false
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [file, isHeic])

  useEffect(() => {
    if (!isText) return
    setText(null)
    setTextError(null)
    // A stale read finishing after the file changed must not overwrite the new one.
    let active = true
    readPreviewText(file).then((content) => {
      if (!active) return
      setText(content)
      setZoom(1)
    }).catch((error: unknown) => {
      if (active) setTextError(error instanceof Error ? error.message : 'unknown error')
    })
    return () => {
      active = false
    }
  }, [file, isText])

  useEffect(() => {
    if (!isR || text === null) {
      setHighlightedR(null)
      return
    }
    const source = text // re-bound so the closure below sees it as a definite string
    let active = true
    highlightCode(source, 'r').then((html) => {
      if (active) setHighlightedR(html)
    })
    return () => {
      active = false
    }
  }, [isR, text])

  useEffect(() => {
    if (!isIpynb || text === null) {
      setNotebook(null)
      return
    }
    setNotebook(parseNotebook(text))
  }, [isIpynb, text])

  useEffect(() => {
    if (!notebook) {
      setHighlightedCells({})
      return
    }
    const { cells, language } = notebook // re-bound, same reason as `source` above
    let active = true

    async function highlightCells() {
      const entries = await Promise.all(
        cells.map(async (cell, index) => {
          if (cell.type !== 'code') return null
          const html = await highlightCode(cell.source, language)
          return html ? ([index, html] as const) : null
        }),
      )
      if (!active) return
      const found = entries.filter((entry): entry is readonly [number, string] => entry !== null)
      setHighlightedCells(Object.fromEntries(found))
    }
    void highlightCells()

    return () => {
      active = false
    }
  }, [notebook])

  useEffect(() => {
    const container = pptxRef.current
    if (!isPptx || !container) return
    setPptxStatus({ kind: 'loading' })
    const controller = new AbortController()

    async function render(target: HTMLDivElement) {
      try {
        // Loaded on demand so the renderer and its chart library stay out of the
        // initial bundle for everyone who never previews a deck.
        const [pptx, buffer] = await Promise.all([
          import('@aiden0z/pptx-renderer'),
          file.arrayBuffer(),
        ])
        const viewer = await pptx.PptxViewer.open(buffer, target, {
          // Users upload these, so cap what a hostile zip can unpack to.
          zipLimits: pptx.RECOMMENDED_ZIP_LIMITS,
          listOptions: { windowed: true },
          scrollContainer: target,
          signal: controller.signal,
        })
        if (controller.signal.aborted) {
          viewer.destroy()
          return
        }
        pptxViewerRef.current = viewer
        setZoom(1)
        setPptxStatus({ kind: 'ready' })
      } catch (error) {
        if (controller.signal.aborted) return
        setPptxStatus({
          kind: 'error',
          message: error instanceof Error ? error.message : 'unknown error',
        })
      }
    }
    void render(container)

    return () => {
      controller.abort()
      pptxViewerRef.current?.destroy()
      pptxViewerRef.current = null
    }
  }, [file, isPptx])

  useEffect(() => {
    const container = docxRef.current
    if (!isDocx || !container) return
    setDocxStatus({ kind: 'loading' })
    // Its own div each run, so a render that finishes late draws into one already removed.
    const target = document.createElement('div')
    container.appendChild(target)
    let active = true

    async function render(box: HTMLDivElement) {
      try {
        // Loaded on demand so the renderer stays out of the initial bundle for everyone
        // who never previews a document.
        const { renderAsync } = await import('docx-preview')
        await renderAsync(file, target, undefined, {
          // HTML embedded in the file would go into an unsandboxed iframe and run its scripts.
          renderAltChunks: false,
          // The library never frees the object URLs it would otherwise make for images.
          useBase64URL: true,
        })
        if (!active) return
        lockDownLinks(target)
        const page = target.querySelector<HTMLElement>('section.docx')
        const fitScale = page ? Math.min(1, box.clientWidth / page.offsetWidth) : 1
        setZoom(Math.max(MIN_ZOOM, fitScale))
        setDocxStatus({ kind: 'ready' })
      } catch (error) {
        if (!active) return
        setDocxStatus({
          kind: 'error',
          message: error instanceof Error ? error.message : 'unknown error',
        })
      }
    }
    void render(container)

    return () => {
      active = false
      target.remove()
    }
  }, [file, isDocx])

  // The renderer scales relative to fitting the box too, so the fraction maps straight
  // onto its percent.
  useEffect(() => {
    const viewer = pptxViewerRef.current
    if (zoom === null || !viewer) return
    const percent = Math.round(zoom * 100)
    if (viewer.zoomPercent !== percent) void viewer.setZoom(percent)
  }, [zoom])

  useEffect(() => {
    setNaturalWidth(null)
    setZoom(null)
  }, [file])

  // The View button that opened this never lost focus, since the overlay just covers
  // it rather than taking focus itself. Closing via a key (Escape) is itself a
  // keyboard event, which flips the browser's focus-ring heuristic back on for that
  // still-focused button, so its focus ring reappears once the overlay unmounts.
  // Blurring on the way out prevents that, regardless of which way it was closed.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      ;(document.activeElement as HTMLElement | null)?.blur()
      onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  // Puts "Copied" or "Copy failed" back to "Copy" after a moment.
  useEffect(() => {
    if (copyState === 'idle') return
    const timer = setTimeout(() => setCopyState('idle'), COPY_FEEDBACK_MS)
    return () => clearTimeout(timer)
  }, [copyState])

  async function handleCopy() {
    if (text === null) return
    try {
      await navigator.clipboard.writeText(text)
      setCopyState('copied')
    } catch {
      setCopyState('failed')
    }
  }

  function handleClose() {
    ;(document.activeElement as HTMLElement | null)?.blur()
    onClose()
  }

  return (
    <div className="viewer-overlay" onClick={handleClose}>
      {/* Stops a click inside the box from bubbling to the overlay and closing it. */}
      <div className="viewer-box" onClick={(e) => e.stopPropagation()}>
        <div className="viewer-header">
          <span className="viewer-title" title={file.name}>{file.name}</span>

          {zoom !== null && (
            <div className="viewer-zoom">
              <button
                type="button"
                className="remove"
                onClick={() => setZoom((z) => Math.max(MIN_ZOOM, (z ?? 1) - ZOOM_STEP))}
                disabled={zoom <= MIN_ZOOM}
                aria-label="Zoom out"
              >
                &minus;
              </button>
              <span>{Math.round(zoom * 100)}%</span>
              <button
                type="button"
                className="remove"
                onClick={() => setZoom((z) => Math.min(MAX_ZOOM, (z ?? 1) + ZOOM_STEP))}
                disabled={zoom >= MAX_ZOOM}
                aria-label="Zoom in"
              >
                +
              </button>
            </div>
          )}

          {canCopy && (
            <button type="button" className="view" onClick={handleCopy} disabled={text === null}>
              {COPY_LABELS[copyState]}
            </button>
          )}

          <button type="button" className="remove" onClick={handleClose} aria-label="Close preview">
            &times;
          </button>
        </div>

        <div className="viewer-body" ref={bodyRef}>
          {(isImage || isHeic) && url && (
            <img
              src={url}
              alt={file.name}
              // Fires once the browser knows the image's real pixel size. Fit-to-box
              // never enlarges past that size, only shrinks, so this is also the
              // ceiling for the starting zoom.
              onLoad={(e) => {
                const { naturalWidth: w, naturalHeight: h } = e.currentTarget
                setNaturalWidth(w)
                const box = bodyRef.current?.getBoundingClientRect()
                const fitScale = box ? Math.min(1, box.width / w, box.height / h) : 1
                setZoom(Math.max(MIN_ZOOM, fitScale))
              }}
              style={
                zoom !== null && naturalWidth !== null
                  ? { width: `${naturalWidth * zoom}px`, maxWidth: 'none', maxHeight: 'none' }
                  : undefined
              }
            />
          )}
          {isPdf && url && <iframe src={url} title={file.name} />}
          {isPptx && (
            <div className="pptx-wrap">
              {/* The renderer draws the slides into this div. */}
              <div className="pptx-container" ref={pptxRef} />
              {pptxStatus.kind === 'loading' && <p className="muted pptx-status">Loading...</p>}
              {pptxStatus.kind === 'error' && (
                <p className="muted pptx-status">
                  Could not preview this presentation: {pptxStatus.message}
                </p>
              )}
            </div>
          )}
          {isDocx && (
            <div className="docx-wrap">
              <div className="docx-scroll">
                {/* The renderer draws the pages into this div. */}
                <div className="docx-preview" ref={docxRef} style={zoomStyle} />
              </div>
              {docxStatus.kind === 'loading' && <p className="muted docx-status">Loading...</p>}
              {docxStatus.kind === 'error' && (
                <p className="muted docx-status">
                  Could not preview this document: {docxStatus.message}
                </p>
              )}
            </div>
          )}
          {isHeic && !url && (
            heicStatus.kind === 'error'
              ? <p className="muted">Could not preview this photo: {heicStatus.message}</p>
              : <p className="muted">Loading...</p>
          )}
          {isText && (
            textError !== null
              ? <p className="muted">Could not preview this file: {textError}</p>
              : text === null ? <p className="muted">Loading...</p>
              : isCsv ? <CsvTable text={text} tableStyle={zoomStyle} />
              : isIpynb
                ? (
                  notebook
                    ? (
                      <Notebook
                        notebook={notebook}
                        highlightedCells={highlightedCells}
                        cellStyle={zoomStyle}
                      />
                    )
                    : <pre><span className="viewer-text" style={zoomStyle}>{text}</span></pre>
                )
                : isR && highlightedR !== null
                  ? <pre><code className="hljs" style={zoomStyle} dangerouslySetInnerHTML={{ __html: highlightedR }} /></pre>
                  : (
                    <pre className={isMarkdown ? 'markdown' : undefined}>
                      <span className="viewer-text" style={zoomStyle}>{text}</span>
                    </pre>
                  )
          )}
          {!isImage && !isPdf && !isPptx && !isDocx && !isHeic && !isText && (
            <p className="muted">No preview available for this file type yet</p>
          )}
        </div>
      </div>
    </div>
  )
}

function CsvTable({ text, tableStyle }: { text: string; tableStyle: CSSProperties }) {
  const { rows, total } = useMemo(() => readCsv(text, MAX_CSV_ROWS + 1), [text]) // + 1 for the header
  if (rows.length === 0) return <p className="muted">This file is empty</p>

  const [header, ...body] = rows
  // Rows and cells have no stable id, and they are only ever replaced wholesale (a new file
  // read), never reordered in place, so their index is the key.
  return (
    <div className="csv-preview">
      <div className="csv-scroll">
        <table style={tableStyle}>
          <thead>
            <tr>{header.map((cell, index) => <th key={index} scope="col">{cell}</th>)}</tr>
          </thead>
          <tbody>
            {body.map((row, rowIndex) => (
              <tr key={rowIndex}>{row.map((cell, index) => <td key={index}>{cell}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
      {total > rows.length && (
        <p className="muted">
          Showing the first {body.length.toLocaleString()} of {(total - 1).toLocaleString()} rows
        </p>
      )}
    </div>
  )
}

function Notebook({
  notebook,
  highlightedCells,
  cellStyle,
}: {
  notebook: ParsedNotebook
  highlightedCells: Record<number, string>
  cellStyle: CSSProperties
}) {
  return (
    <div className="notebook">
      {notebook.cells.map((cell, index) => (
        // nbformat gives cells no stable id, and this list is only ever replaced
        // wholesale (a new file parsed), never reordered in place.
        <div key={index} className={`nb-cell nb-${cell.type}`} style={cellStyle}>
          {cell.type === 'code' && cell.executionCount !== null && (
            <span className="nb-label">In [{cell.executionCount}]:</span>
          )}
          {cell.type === 'code' && highlightedCells[index] !== undefined
            ? <pre><code className="hljs" dangerouslySetInnerHTML={{ __html: highlightedCells[index] }} /></pre>
            : <pre>{cell.source}</pre>}
          {cell.outputs.map((output, outputIndex) => (
            <div key={outputIndex} className={`nb-output nb-output-${output.kind}`}>
              {output.kind === 'image' && output.imageUrl && <img src={output.imageUrl} alt="cell output" />}
              {output.kind !== 'image' && output.text && <pre>{output.text}</pre>}
            </div>
          ))}
        </div>
      ))}
    </div>
  )
}
