import type { ComponentChildren } from 'preact'
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks'
import {
  ChevronDown,
  ChevronRight,
  FileCode,
  GitCommitHorizontal,
  MessageSquareText,
  Timer,
} from 'lucide-preact'
import { time, type Api, type Snapshot } from '../types'
import { changes, splitDiff, type Change, type Line } from './diff'
import { useRequest } from './useRequest'

type Highlight = (line: string) => ComponentChildren

interface CodeProps {
  lines: Line[]
  errorLine?: number
  split: boolean
  highlight?: Highlight
}

export function DiffCode({ lines, errorLine, split, highlight }: CodeProps) {
  function cell(line?: Line, left = false) {
    if (!line || (left && line.before === undefined)) return <div class="diff-space" />
    const number = left ? line.before : (line.after ?? line.before)
    const marked = !left && !!errorLine && line.after === errorLine
    const sign = line.kind === 'added' ? '+' : line.kind === 'removed' ? '−' : ' '
    return (
      <div class={'diff-line ' + line.kind} data-failure={marked || undefined}>
        {marked && <span class="sr-only">Failure at line </span>}
        <span class="diff-no">{number}</span>
        <span class="diff-sign">{sign}</span>
        <span class="diff-code">{highlight ? highlight(line.text) : line.text}</span>
      </div>
    )
  }

  function header(line: Line) {
    return <div class="diff-hunk">{line.text}</div>
  }

  return (
    <div class={'diff-codeblock' + (split ? ' split' : '')}>
      {split
        ? splitDiff(lines).map(([a, b]) =>
            a?.kind === 'header' ? (
              header(a)
            ) : (
              <div class="diff-pair">
                {cell(a, true)}
                {cell(b)}
              </div>
            ),
          )
        : lines.map((line) => (line.kind === 'header' ? header(line) : cell(line)))}
    </div>
  )
}

function FileSection({ change, split }: { change: Change; split: boolean }) {
  const { file, lines, errorLine } = change
  const [open, setOpen] = useState(!!errorLine || lines.length <= 120)
  const [highlight, setHighlight] = useState<Highlight>()
  const section = useRef<HTMLElement>(null)

  useEffect(() => {
    if (open && !highlight && /\.pyw?$/i.test(file.path)) {
      import('./python')
        .then((module) => setHighlight(() => module.python))
        .catch(() => {
          // Plain code stays usable if the optional grammar cannot be loaded.
        })
    }
  }, [file.path, open, highlight])

  useLayoutEffect(() => {
    if (errorLine && open)
      section.current?.querySelector('[data-failure]')?.scrollIntoView({ block: 'nearest' })
  }, [errorLine, open, split])

  const code = useMemo(
    () => open && <DiffCode lines={lines} errorLine={errorLine} split={split} highlight={highlight} />,
    [lines, errorLine, split, highlight, open],
  )
  const base = file.path.lastIndexOf('/') + 1
  return (
    <section class="diff-section" ref={section}>
      <button
        class="panel-row diff-file"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        title={file.path + ' · ' + file.status}
      >
        {open ? <ChevronDown /> : <ChevronRight />}
        <FileCode />
        <span class="diff-path">
          <span>{file.path.slice(0, base)}</span>
          {file.path.slice(base)}
        </span>
        {file.status === 'unchanged' ? (
          <span>Source</span>
        ) : (
          <span class="diff-stats">
            <span>+{file.added}</span>
            <span>−{file.removed}</span>
          </span>
        )}
      </button>
      {open && (lines.length ? code : <div class="panel-muted">{file.unified || 'No text changes'}</div>)}
    </section>
  )
}

interface Props {
  api: Api
  snapshot: Snapshot
  split: boolean
  onSplit: (split: boolean) => void
}

export function Changes({ api, snapshot, split, onSplit }: Props) {
  const { value, failed, retry } = useRequest(() => changes(api, snapshot))
  const {
    seq,
    trigger: { commit },
    note,
    created_at,
    duration_ms,
  } = snapshot
  const duration = duration_ms < 1000 ? duration_ms + ' ms' : (duration_ms / 1000).toFixed(2) + ' s'
  const count = value?.filter((c) => c.file.status !== 'unchanged').length
  return (
    <div class="panel-scroll">
      <div class="change-summary">
        <div class="panel-row change-meta">
          <strong>
            Snapshot <span class="mono">#{seq}</span>
          </strong>
          <time dateTime={created_at}>{time(created_at)}</time>
          <span title="Build duration">
            <Timer />
            {duration}
          </span>
        </div>
        {commit && (
          <div class="change-reason">
            <GitCommitHorizontal />
            <span>{commit.subject}</span>
          </div>
        )}
        {note && note !== commit?.subject && (
          <div class="change-reason">
            <MessageSquareText />
            <span>{note}</span>
          </div>
        )}
      </div>
      {failed ? (
        <button class="panel-muted" onClick={retry}>
          Couldn’t load changes. Retry
        </button>
      ) : !value ? (
        <div class="panel-muted">Loading changes…</div>
      ) : !value.length ? (
        <div class="panel-muted">No files changed since the last snapshot.</div>
      ) : (
        <>
          <div class="panel-row diff-controls">
            <span>
              {count} {count === 1 ? 'file' : 'files'} changed
            </span>
            <div class="diff-mode" role="group" aria-label="Diff layout">
              <button aria-pressed={!split} onClick={() => onSplit(false)}>
                Unified
              </button>
              <button aria-pressed={split} onClick={() => onSplit(true)}>
                Split
              </button>
            </div>
          </div>
          {value.map((c) => (
            <FileSection key={c.file.path} change={c} split={split} />
          ))}
        </>
      )}
    </div>
  )
}
