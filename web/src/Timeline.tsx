import { useEffect, useMemo, useRef, useState } from 'preact/hooks'
import {
  ArrowRight,
  Check,
  Circle,
  CircleAlert,
  Clock3,
  Columns2,
  Flag,
  GitCommitHorizontal,
  Layers,
  ListOrdered,
  Pause,
  Play,
  Radio,
  SkipBack,
  Square,
  StepBack,
  StepForward,
  X,
} from 'lucide-preact'
import type { Api, SnapshotSummary, Step } from './types'
import { time } from './types'
import { nearest, positions, type Action, type Playhead } from './history'
import { Button, Select } from './Controls'
import './timeline.css'

function Preview({ row, x, api }: { row: SnapshotSummary; x: number; api: Api }) {
  const { seq, status, note, diffstat, trigger } = row
  const [paths, setPaths] = useState<string[] | null>(null)
  useEffect(() => {
    let active = true
    // A manual or Git trigger may have no file list of its own.
    const id = setTimeout(() => {
      api
        .snapshot(seq)
        .then((snapshot) => {
          if (active) setPaths(snapshot.files.filter((f) => f.status !== 'unchanged').map((f) => f.path))
        })
        .catch(() => {})
    }, 100)
    return () => {
      active = false
      clearTimeout(id)
    }
  }, [api, seq])
  return (
    <div class="tick-info pop" style={{ left: Math.max(6, Math.min(x - 145, innerWidth - 296)) + 'px' }}>
      <div class="mono">
        <b>#{seq}</b> {time(row.created_at)}
        <span class={'status ' + status}>
          {status === 'ok' ? <Check /> : <CircleAlert />}
          {status}
        </span>
      </div>
      {trigger.commit && (
        <p>
          <GitCommitHorizontal /> {trigger.commit.subject}
        </p>
      )}
      <div class="files mono">
        <span>{(paths ?? trigger.files).join(', ') || trigger.kind}</span>
        <span class="plus">+{diffstat.added}</span>
        <span class="minus">−{diffstat.removed}</span>
      </div>
      {note && <p>{note}</p>}
      {row.error_summary && <p class="minus">{row.error_summary}</p>}
    </div>
  )
}

function Ruler({
  api,
  rows,
  seq,
  byTime,
  seek,
}: {
  api: Api
  rows: SnapshotSummary[]
  seq: number
  byTime: boolean
  seek: (seq: number) => void
}) {
  const [hover, setHover] = useState<number | null>(null)
  const ref = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(900)
  useEffect(() => {
    const resize = new ResizeObserver(([e]) => setWidth(e.contentRect.width))
    resize.observe(ref.current!)
    return () => resize.disconnect()
  }, [])
  const points = useMemo(() => positions(rows, byTime), [rows, byTime])
  const row = rows[seq - 1]
  const locate = (x: number) => {
    const rect = ref.current!.getBoundingClientRect()
    return nearest(points, (x - rect.left) / rect.width)
  }
  let lastLabel = -Infinity
  const range = width / Math.max(rows.length - 1, 1)
  const every = Math.max(1, Math.floor(range / 10))
  return (
    <div
      ref={ref}
      class={'ruler' + (byTime ? ' time-spaced' : '')}
      role="slider"
      tabIndex={0}
      aria-label="Build timeline"
      aria-valuemin={row ? 1 : 0}
      aria-valuemax={rows.length}
      aria-valuenow={seq}
      aria-valuetext={
        row
          ? `Build ${seq} of ${rows.length}, ${time(row.created_at)}, ${row.status}` +
            (row.note ? ', note: ' + row.note : '')
          : 'No builds'
      }
      onKeyDown={(e) => {
        if (['ArrowUp', 'ArrowDown'].includes(e.key)) {
          e.preventDefault()
          seek(seq + (e.key === 'ArrowUp' ? 1 : -1))
        }
      }}
      onPointerDown={(e) => {
        if (!row || e.button !== 0) return
        e.currentTarget.setPointerCapture(e.pointerId)
        e.currentTarget.focus()
        seek(locate(e.clientX) + 1)
        setHover(null)
      }}
      onPointerMove={(e) => {
        if (!row) return
        const index = locate(e.clientX)
        if (e.currentTarget.hasPointerCapture(e.pointerId)) seek(index + 1)
        else if (e.pointerType === 'mouse') setHover(index)
      }}
      onPointerLeave={() => setHover(null)}
      onPointerCancel={() => setHover(null)}
    >
      <div
        class="rail"
        style={{ '--minor': (byTime || rows.length < 2 ? 12 : Math.max(range / every, 6)) + 'px' }}
      />
      {rows.map((item, i) => {
        const x = points[i] * width
        const last = i === rows.length - 1,
          current = item.seq === seq
        const labelWidth = byTime ? 78 : 38
        const showLabel = last || (x - lastLabel >= labelWidth && x <= width - labelWidth)
        if (showLabel) lastLabel = x
        const failed = item.status === 'error'
        return (
          <div
            key={item.seq}
            aria-hidden="true"
            style={{ left: points[i] * 100 + '%' }}
            class={[
              'tick',
              failed ? 'failed' : item.geometry_changed ? '' : 'same',
              current ? 'current' : '',
              hover === i ? 'over' : '',
            ].join(' ')}
          >
            <div class="tick-icons">
              {item.note && <Flag />}
              {item.trigger.kind === 'git' && <GitCommitHorizontal />}
            </div>
            <div class="bar" style={{ width: (failed ? 12 : Math.max(2, Math.min(10, range * 0.32))) + 'px' }}>
              {failed && <X />}
            </div>
            {showLabel && <span class="number">{byTime ? time(item.created_at) : item.seq}</span>}
          </div>
        )
      })}
      {hover !== null && rows[hover] && (
        <Preview api={api} key={hover} row={rows[hover]} x={points[hover] * width + (innerWidth - width) / 2} />
      )}
    </div>
  )
}

export function Steps({
  steps,
  step,
  onStep,
}: {
  steps: Step[]
  step: number | null
  onStep: (index: number | null) => void
}) {
  const [dragging, setDragging] = useState(false)
  return (
    <div
      class="steps"
      role="group"
      aria-label="Model steps"
      onPointerDown={(e) => {
        if (e.button !== 0) return
        setDragging(true)
        if ((e.target as Element).hasPointerCapture(e.pointerId))
          (e.target as Element).releasePointerCapture(e.pointerId)
      }}
      onPointerUp={() => setDragging(false)}
      onPointerLeave={() => setDragging(false)}
    >
      <span>
        <Layers />
        Steps
      </span>
      {[...steps.map((s) => s.label), 'Final'].map((label, index) => {
        const value = index === steps.length ? null : index
        return (
          <div key={index}>
            {index > 0 && <ArrowRight />}
            <button
              aria-pressed={step === value}
              onClick={() => onStep(value)}
              onPointerEnter={(e) => {
                if (dragging && e.buttons) onStep(value)
              }}
            >
              {label}
            </button>
          </div>
        )
      })}
    </div>
  )
}

type TimelineProps = {
  api: Api
  rows: SnapshotSummary[]
  head: Playhead
  send: (action: Action) => void
  speed: number
  setSpeed: (speed: number) => void
  compare: boolean
  toggleCompare: () => void
  recording: boolean
  record: () => void
  readOnly: boolean
}
export function Timeline({
  api,
  rows,
  head,
  send,
  speed,
  setSpeed,
  compare,
  toggleCompare,
  recording,
  record,
  readOnly,
}: TimelineProps) {
  const [byTime, setTime] = useState(false)
  const { seq, latest, playing, unseen } = head
  const live = seq === latest,
    row = rows[seq - 1]
  const seek = (seq: number) => send({ type: 'seek', seq })
  return (
    <footer class="timeline">
      <div class="transport">
        <Button label="First build" keys="Home" disabled={seq <= 1} onClick={() => seek(1)}>
          <SkipBack />
        </Button>
        <Button label="Previous build" keys="←" disabled={seq <= 1} onClick={() => seek(seq - 1)}>
          <StepBack />
        </Button>
        <Button
          className="play"
          label={playing ? 'Pause' : 'Play'}
          keys="Space"
          disabled={latest < 2}
          onClick={() => send({ type: 'toggle' })}
        >
          {playing ? <Pause /> : <Play />}
        </Button>
        <Button label="Next build" keys="→" disabled={live} onClick={() => seek(seq + 1)}>
          <StepForward />
        </Button>
        <Select label="Playback speed" value={speed} onChange={(v) => setSpeed(+v)} className="speed">
          {[0.25, 0.5, 1, 1.5, 2, 4].map((n) => (
            <option value={n} key={n}>
              {n}×
            </option>
          ))}
        </Select>
        <span class="divider" />
        <span class="sequence mono">
          <strong>#{seq}</strong> / {latest}
        </span>
        {row && <span class="stamp mono">{time(row.created_at)}</span>}
        {row && (
          <span class={'status ' + row.status}>
            {row.status === 'ok' ? <Check /> : <CircleAlert />}
            {row.status}
          </span>
        )}
        <div class="spacer" />
        <Button
          label={byTime ? 'By time · Switch to build number spacing' : 'By index · Switch to time spacing'}
          active={byTime}
          className="spacing"
          onClick={() => setTime(!byTime)}
        >
          {byTime ? <Clock3 /> : <ListOrdered />}
          <span>{byTime ? 'By time' : 'By index'}</span>
        </Button>
        <span class="divider" />
        <Button
          label="Compare snapshots"
          active={compare}
          disabled={latest < 2 || recording}
          onClick={toggleCompare}
        >
          <Columns2 />
        </Button>
        <Button
          label={recording ? 'Stop recording' : 'Record WebM'}
          className={'rec ' + (recording ? 'on' : '')}
          disabled={latest < 2}
          onClick={record}
        >
          {recording ? <Square /> : <Circle />}
        </Button>
        {readOnly ? (
          <button class="latest" disabled={live} onClick={() => send({ type: 'live' })}>
            Latest
          </button>
        ) : (
          <button
            class={'live ' + (live ? 'filled' : '')}
            onClick={() => send({ type: 'live' })}
            data-tip="Go live"
            data-keys="L"
          >
            <Radio />
            {live ? 'LIVE' : 'Go live'}
            {!live && unseen > 0 && <span> · {unseen} new</span>}
          </button>
        )}
      </div>
      <Ruler api={api} rows={rows} seq={seq} byTime={byTime} seek={seek} />
    </footer>
  )
}
