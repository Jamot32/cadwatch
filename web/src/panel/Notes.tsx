import { useEffect, useMemo, useState } from 'preact/hooks'
import { ArrowUpRight } from 'lucide-preact'
import { time, type Note } from '../types'
import type { PanelProps } from './index'

type Props = Pick<PanelProps, 'history' | 'api' | 'snapshot' | 'onSeek'>

export function Notes({ history, api, snapshot, onSeek }: Props) {
  const [notes, setNotes] = useState(new Map<number, Note[]>())
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const annotated = useMemo(() => history.filter((s) => s.note != null), [history])

  useEffect(() => {
    let active = true
    async function load() {
      // Summaries only carry the first note. Bound concurrent requests for long sessions.
      const collected = new Map<number, Note[]>()
      for (let i = 0; active && i < annotated.length; i += 4) {
        await Promise.all(
          annotated.slice(i, i + 4).map(async ({ seq }) => {
            try {
              collected.set(seq, (await api.snapshot(seq)).notes)
            } catch {
              if (active) setFailed(true)
            }
          }),
        )
      }
      if (active) setNotes(collected)
    }
    void load()
    return () => {
      active = false
    }
  }, [annotated, api, attempt])

  const entries = useMemo(
    () =>
      annotated
        .flatMap(({ seq, created_at, note }) =>
          (notes.get(seq) ?? [{ text: note, author: '', at: created_at }]).map((item, index) => ({
            ...item,
            seq,
            index,
          })),
        )
        .sort((a, b) => Date.parse(a.at) - Date.parse(b.at)),
    [notes, annotated],
  )
  if (!entries.length) return <div class="panel-muted">No notes yet.</div>
  return (
    <div class="panel-scroll">
      {failed && (
        <button
          class="panel-muted"
          onClick={() => {
            setFailed(false)
            setAttempt(attempt + 1)
          }}
        >
          Some snapshots have only a preview. Retry
        </button>
      )}
      {entries.map(({ text, author, at, seq, index }) => (
        <button
          key={seq + '-' + index}
          class="note-link"
          aria-current={seq === snapshot?.seq ? 'step' : undefined}
          title={'Go to snapshot #' + seq}
          onClick={() => onSeek(seq)}
        >
          <span class="panel-row">
            <span class="note-target">#{seq}</span>
            <strong>{author}</strong>
            <time dateTime={at}>{time(at)}</time>
            <ArrowUpRight />
          </span>
          <span class="note-text">{text}</span>
        </button>
      ))}
    </div>
  )
}
