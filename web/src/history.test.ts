import { expect, it } from 'vitest'
import { append, initial, move, nearest, positions } from './history'
import type { SnapshotSummary } from './types'

const row = (seq: number, ms = seq) => ({ seq, created_at: new Date(ms).toISOString() }) as SnapshotSummary

it('follows the head until a scrub, counts new builds and rejoins live', () => {
  const live = move(initial, { type: 'arrive', latest: 5 })
  expect(live.seq).toBe(5)
  const past = move(live, { type: 'seek', seq: 3 })
  const more = move(past, { type: 'arrive', latest: 7 })
  expect(more).toEqual({ seq: 3, latest: 7, unseen: 2, playing: false })
  expect(move(more, { type: 'live' })).toEqual({ seq: 7, latest: 7, unseen: 0, playing: false })
})

it('replays from the start at the head, pauses, resumes, and stops at the last tick', () => {
  const live = move(initial, { type: 'arrive', latest: 3 })
  const start = move(live, { type: 'toggle' })
  expect(start.seq).toBe(1)
  const middle = move(start, { type: 'advance' })
  expect(middle.playing).toBe(true)
  const pause = move(middle, { type: 'toggle' })
  expect(move(pause, { type: 'advance' })).toEqual(pause)
  const last = move(move(pause, { type: 'toggle' }), { type: 'advance' })
  expect(last).toEqual({ ...live, playing: true })
  expect(move(last, { type: 'advance' })).toEqual(live)
  expect(move(start, { type: 'seek', seq: 2 }).playing).toBe(false)
})

it('ignores overlapping events but never jumps over a missing seq', () => {
  const rows = append([], [row(1), row(2)])
  expect(append(rows, [row(1), row(2)])).toBe(rows)
  for (const seq of [0, -1, 2.5, 4]) expect(() => append(rows, [row(seq)])).toThrow()
  expect(append(rows, [row(2), row(3)])).toHaveLength(3)
})

it('maps pointer positions to the closest tick in both spacing modes', () => {
  const rows = [row(1, 0), row(2, 90), row(3, 100)]
  expect(nearest(positions(rows, true), 0.38)).toBe(0)
  expect(nearest(positions(rows, false), 0.38)).toBe(1)
  expect(positions([row(1, 4), row(2, 4)], true)).toEqual([0, 1])
})
