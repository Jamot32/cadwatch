import { afterEach, expect, it, vi } from 'vitest'
import { client } from '../api'
import { bounds } from '../types'
import { createFixtures, createMock } from './index'

const mock = async (state = '') => client(await createMock(new URLSearchParams({ state })))
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('tracks the failed build, its exact source location, the fix and the refactor', async () => {
  const { api, page } = await mock()
  const { snapshots } = await page(0)
  expect(snapshots).toHaveLength(15)
  const lastGood = await api.snapshot(7)
  const bad = await api.snapshot(8)
  expect(bad.parts[0]).toEqual({ ...lastGood.parts[0], stale: true, changed: false })
  expect(bad.error).toMatchObject({ type: 'NameError', line: 42 })
  const text = await api.source(8, 'parts/bracket.py')
  expect(text.split('\n')[41]).toMatch(/hole_d/)
  expect((await api.diff(9, 7)).files[0].unified).toContain('+hole_d =')
  expect(await api.log(8)).toContain(bad.error!.traceback)
  expect(snapshots[9].geometry_changed).toBe(false)
  expect(snapshots[9].diffstat.added).toBeGreaterThan(0)
  expect((await page(14)).snapshots).toEqual(snapshots.slice(14))
  await expect(api.source(8, '../anything')).rejects.toThrow()
  await expect(api.snapshot(16)).rejects.toThrow()
})

it('exports immutable, dimensionally accurate GLBs for the three parts and intermediate steps', async () => {
  // GLTFExporter uses FileReader even for binary, texture-free geometry.
  vi.stubGlobal(
    'FileReader',
    class {
      result?: ArrayBuffer
      onloadend?: () => void
      async readAsArrayBuffer(blob: Blob) {
        this.result = await blob.arrayBuffer()
        this.onloadend?.()
      }
    },
  )
  const { api } = await mock()
  const { parts, steps } = await api.snapshot(15)
  expect(bounds(parts)).toEqual({ min: [-48, -32, 0], max: [48, 32, 68] })
  expect(parts.map((p) => p.name)).toEqual(['bracket', 'gussets', 'inserts'])
  expect(steps.map((s) => s.parts.length)).toEqual([1, 1, 2])
  expect(steps.flatMap((s) => s.parts).every((p) => !p.changed && !p.stale)).toBe(true)
  for (const part of parts) {
    const bytes = await api.blob(part.url)
    expect(new DataView(bytes).getUint32(0, true)).toBe(0x46546c67)
    expect(part.stats.volume_mm3).toBeGreaterThan(0)
    expect(part.hash).toMatch(/^[0-9a-f]{64}$/)
  }
})

it('attaches queued notes once and coalesces multiple rebuilds', async () => {
  const { api, session, events } = await mock('empty')
  vi.useFakeTimers()
  const hear = vi.fn()
  const close = events(hear, vi.fn())
  expect((await session()).latest_seq).toBe(0)
  await expect(api.note('', 'maker')).rejects.toThrow()
  await api.note('Test fit', 'maker')
  await Promise.all([api.rebuild(), api.rebuild(), api.rebuild()])
  expect((await session()).status).toBe('building')
  await vi.advanceTimersByTimeAsync(1800)
  await vi.waitFor(async () => expect((await session()).latest_seq).toBe(1))
  expect((await api.snapshot(1)).notes[0].text).toBe('Test fit')
  await vi.advanceTimersByTimeAsync(4000)
  await vi.waitFor(async () => expect((await session()).latest_seq).toBe(2))
  expect((await api.snapshot(2)).notes).toHaveLength(0)
  expect(hear.mock.calls.map(([name]) => name)).toContain('build_log')
  close()
})

it('provides commit subjects and refuses to rebuild a git replay', async () => {
  const { api, session } = await mock('replay')
  expect((await session()).read_only).toBe(true)
  expect((await api.snapshot(15)).trigger.commit?.subject).toContain('inserts')
  await expect(api.rebuild()).rejects.toThrow()
})

it('uses the fixture clock for event delivery and HTTP resync', async () => {
  vi.useFakeTimers()
  const snapshot = { seq: 1 }
  vi.stubGlobal('fetch', async (path: string) => {
    if (path.endsWith('session.json')) return Response.json({ latest_seq: 1 })
    if (path.endsWith('snapshots.json')) return Response.json({ snapshots: [snapshot] })
    return Response.json({ event: 'snapshot', t_ms: 500, data: snapshot })
  })
  const { events, page } = client(await createFixtures(new URLSearchParams()))
  const hear = vi.fn()
  const close = events(hear, vi.fn())
  expect((await page(0)).latest_seq).toBe(0)
  await vi.advanceTimersByTimeAsync(500)
  expect(hear).toHaveBeenCalledWith('snapshot', snapshot)
  expect((await page(0)).snapshots).toEqual([snapshot])
  close()
})
