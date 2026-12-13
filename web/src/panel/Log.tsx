import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks'
import { Copy, CopyCheck, Terminal } from 'lucide-preact'
import type { Api, LogLine, Snapshot } from '../types'
import { useRequest } from './useRequest'

interface Output {
  text: string
  kind?: 'heading' | 'stderr' | 'stdout'
}

export function streamLines(log: LogLine[]): Output[] {
  const lines: Output[] = []
  let currentEntry: string | undefined
  for (const { entry, stream, line } of log) {
    if (entry !== currentEntry) {
      lines.push({ text: '=== ' + entry + ' ===\n', kind: 'heading' })
      currentEntry = entry
    }
    lines.push({ text: line.endsWith('\n') ? line : line + '\n', kind: stream })
  }
  return lines
}

// The stored API is plain text. Only mark entry boundaries and actual tracebacks.
function storedLines(log: string): Output[] {
  let traceback = false
  return log.split(/(?<=\n)/).map((text) => {
    if (text.startsWith('=== ')) {
      traceback = false
      return { text, kind: 'heading' }
    }
    if (text.startsWith('Traceback (most recent call last)')) traceback = true
    return { text, kind: traceback ? 'stderr' : 'stdout' }
  })
}

function OutputView({ title, lines }: { title: string; lines: Output[] }) {
  const [result, setResult] = useState('')
  const bottom = useRef(true)
  const pane = useRef<HTMLPreElement>(null)
  useLayoutEffect(() => {
    const el = pane.current
    if (el && bottom.current) el.scrollTop = el.scrollHeight
  }, [lines])
  useEffect(() => {
    if (!result) return
    const timer = setTimeout(() => setResult(''), 2000)
    return () => clearTimeout(timer)
  }, [result])
  async function copy() {
    try {
      await navigator.clipboard.writeText(lines.map((line) => line.text).join(''))
      setResult('Copied')
    } catch {
      setResult('Copy unavailable')
    }
  }
  return (
    <>
      <div class="panel-row log-toolbar">
        <Terminal />
        <span>{title}</span>
        <button onClick={copy} disabled={!lines.length} aria-live="polite">
          {result === 'Copied' ? <CopyCheck /> : <Copy />}
          {result || 'Copy'}
        </button>
      </div>
      <pre
        class="panel-scroll panel-output"
        ref={pane}
        tabIndex={0}
        aria-label="Build log"
        onScroll={(event) => {
          const el = event.currentTarget
          bottom.current = el.scrollTop + el.clientHeight >= el.scrollHeight - 4
        }}
      >
        {lines.length ? lines.map(({ kind, text }) => <span class={kind}>{text}</span>) : 'Waiting for output…'}
      </pre>
    </>
  )
}

export function StoredLog({ snapshot, api }: { snapshot: Snapshot; api: Api }) {
  const { value, failed, retry } = useRequest(() => api.log(snapshot.seq))
  const lines = useMemo(() => (value ? storedLines(value) : []), [value])
  if (failed)
    return (
      <button class="panel-muted" onClick={retry}>
        Couldn’t load log. Retry
      </button>
    )
  if (!value)
    return <div class="panel-muted">{value === '' ? 'No output for this build.' : 'Loading log…'}</div>
  return <OutputView title={'Snapshot #' + snapshot.seq} lines={lines} />
}

export function LiveLog({ log }: { log: LogLine[] }) {
  const lines = useMemo(() => streamLines(log), [log])
  return <OutputView title="Building" lines={lines} />
}
