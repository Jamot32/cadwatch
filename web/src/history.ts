import type { SnapshotSummary } from './types'

export type Playhead = { seq: number; latest: number; playing: boolean; unseen: number }
export const initial: Playhead = { seq: 0, latest: 0, playing: false, unseen: 0 }
export type Action =
  | { type: 'arrive'; latest: number }
  | { type: 'seek'; seq: number }
  | { type: 'toggle' | 'advance' | 'pause' | 'live' }

export function move(state: Playhead, action: Action): Playhead {
  const { seq, latest, playing, unseen } = state
  switch (action.type) {
    case 'arrive':
      if (action.latest <= latest) return state
      return seq === latest
        ? { seq: action.latest, latest: action.latest, playing: false, unseen: 0 }
        : { ...state, latest: action.latest, unseen: unseen + action.latest - latest }
    case 'toggle':
      if (latest < 2) return state
      return { ...state, seq: !playing && seq === latest ? 1 : seq, playing: !playing }
    case 'advance':
      return playing ? moveTo(seq + 1, seq < latest) : state
    case 'seek':
      return moveTo(action.seq, false)
    case 'live':
      return moveTo(latest, false)
    case 'pause':
      return { ...state, playing: false }
  }
  function moveTo(target: number, play: boolean) {
    const next = Math.min(latest, Math.max(1, target))
    return { seq: next, latest, playing: play, unseen: Math.min(unseen, latest - next) }
  }
}

// A contiguous prefix is the only safe cursor for the contract's after= query.
export function append(history: SnapshotSummary[], incoming: SnapshotSummary[]): SnapshotSummary[] {
  const result = history.slice()
  for (const row of incoming) {
    if (!Number.isInteger(row.seq) || row.seq < 1 || row.seq > result.length + 1)
      throw new Error(`Expected build ${result.length + 1}, received ${row.seq}`)
    if (row.seq === result.length + 1) result.push(row)
  }
  return result.length === history.length ? history : result
}

export function positions(history: SnapshotSummary[], byTime: boolean) {
  if (byTime && history.length > 1) {
    const stamps = history.map((row) => Date.parse(row.created_at))
    const span = stamps.at(-1)! - stamps[0]
    if (span > 0 && stamps.every((v, i) => !i || v >= stamps[i - 1]))
      return stamps.map((t) => (t - stamps[0]) / span)
  }
  return history.map((_, i) => i / Math.max(1, history.length - 1))
}

export function nearest(points: number[], t: number) {
  let lo = 0,
    hi = points.length - 1
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (t > (points[mid] + points[mid + 1]) / 2) lo = mid + 1
    else hi = mid
  }
  return lo
}

export function caption(row: SnapshotSummary) {
  if (row.status === 'error') return row.error_summary ?? 'Build failed'
  const file = row.trigger.files[0]?.split('/').at(-1)
  const { added, removed } = row.diffstat
  return (
    row.trigger.commit?.subject ||
    row.note ||
    `${file ? 'edited ' + file : 'Build #' + row.seq} · +${added} −${removed}`
  )
}
