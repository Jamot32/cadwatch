import { afterEach, expect, it, vi } from 'vitest'
import { client } from './api'
import { follow } from './feed'

afterEach(() => {
  vi.useRealTimers()
})
it('buffers events during sync and resyncs HTTP pages after reconnect without duplicate ticks', async () => {
  vi.useFakeTimers()
  let push!: (name: string, data: unknown) => void, drop!: () => void
  let latest = 2
  const fetch = vi.fn(async (path: string) => {
    if (path === '/api/session') return Response.json({ latest_seq: latest })
    const after = Number(new URL(path, 'http://test').searchParams.get('after'))
    return Response.json({ snapshots: [{ seq: after + 1 }], latest_seq: latest })
  })
  const history = vi.fn(),
    connection = vi.fn(),
    close = vi.fn()
  const stop = follow(
    client({
      fetch,
      events: (event, fail) => {
        push = event
        drop = fail
        push('hello', { latest_seq: latest })
        return close
      },
    }),
    { history, connection, session: vi.fn(), event: vi.fn() },
  )
  push('snapshot', { seq: 2 })
  push('snapshot', { seq: 3 })
  await vi.advanceTimersByTimeAsync(0)
  expect(history.mock.lastCall?.[0]).toHaveLength(3)
  drop()
  latest = 5
  expect(connection).toHaveBeenLastCalledWith(false)
  await vi.advanceTimersByTimeAsync(1000)
  push('snapshot', { seq: 5 })
  expect(fetch).toHaveBeenCalledWith('/api/snapshots?after=3&limit=500', undefined)
  expect(fetch.mock.calls.filter(([path]) => path === '/api/session')).toHaveLength(2)
  expect(history.mock.lastCall?.[0].map((s: { seq: number }) => s.seq)).toEqual([1, 2, 3, 4, 5])
  expect(connection).toHaveBeenLastCalledWith(true)
  push('snapshot', { seq: 7 })
  expect(connection).toHaveBeenLastCalledWith(false)
  stop()
  await vi.advanceTimersByTimeAsync(10000)
  // Both failed streams were closed once. Stopping cancels the pending retry.
  expect(close).toHaveBeenCalledTimes(2)
})

it('catches up a late hello and holds live events until the missing page arrives', async () => {
  vi.useFakeTimers()
  let push!: (name: string, data: unknown) => void
  let release!: (response: Response) => void
  const delayed = new Promise<Response>((resolve) => {
    release = resolve
  })
  const fetch = vi.fn(async (path: string) => {
    if (path === '/api/session') return Response.json({ latest_seq: 1 })
    if (path.includes('after=0')) return Response.json({ snapshots: [{ seq: 1 }], latest_seq: 1 })
    return delayed
  })
  const history = vi.fn(),
    event = vi.fn(),
    connection = vi.fn()
  const stop = follow(
    client({
      fetch,
      events: (hear) => {
        push = hear
        return vi.fn()
      },
    }),
    { history, event, connection, session: vi.fn() },
  )
  await vi.advanceTimersByTimeAsync(0)
  expect(history).toHaveBeenLastCalledWith([{ seq: 1 }])
  push('hello', { latest_seq: 3 })
  push('status', { status: 'idle' })
  push('snapshot', { seq: 3 })
  push('snapshot', { seq: 4 })
  expect(fetch).toHaveBeenLastCalledWith('/api/snapshots?after=1&limit=500', undefined)
  expect(event).not.toHaveBeenCalled()
  expect(connection).not.toHaveBeenCalled()
  release(Response.json({ snapshots: [{ seq: 2 }, { seq: 3 }], latest_seq: 3 }))
  await vi.advanceTimersByTimeAsync(0)
  expect(history).toHaveBeenLastCalledWith([{ seq: 1 }, { seq: 2 }, { seq: 3 }, { seq: 4 }])
  expect(event).toHaveBeenCalledExactlyOnceWith('status', { status: 'idle' })
  expect(connection).toHaveBeenCalledExactlyOnceWith(true)
  stop()
})

it('rechecks an in-flight empty HTTP page if hello announces a newer build', async () => {
  vi.useFakeTimers()
  let push!: (name: string, data: unknown) => void
  let pages = 0
  const fetch = async (path: string) => {
    if (path === '/api/session') return Response.json({ latest_seq: 0 })
    if (++pages === 1) {
      push('hello', { latest_seq: 1 })
      return Response.json({ snapshots: [], latest_seq: 0 })
    }
    return Response.json({ snapshots: [{ seq: 1 }], latest_seq: 1 })
  }
  const history = vi.fn(),
    connection = vi.fn()
  const stop = follow(
    client({
      fetch,
      events: (hear) => {
        push = hear
        return vi.fn()
      },
    }),
    { history, connection, session: vi.fn(), event: vi.fn() },
  )
  await vi.advanceTimersByTimeAsync(0)
  expect(pages).toBe(2)
  expect(history).toHaveBeenCalledExactlyOnceWith([{ seq: 1 }])
  expect(connection).toHaveBeenCalledExactlyOnceWith(true)
  stop()
})

it('backs off for 1, 2, 5 and 10 seconds, resetting after successful synchronization', async () => {
  vi.useFakeTimers()
  let push!: (name: string, data: unknown) => void, drop!: () => void
  let attempts = 0
  const stop = follow(
    client({
      fetch: async () => Response.json({ latest_seq: 0, snapshots: [] }),
      events: (hear, fail) => {
        attempts++
        push = hear
        drop = fail
        return vi.fn()
      },
    }),
    { history: vi.fn(), connection: vi.fn(), session: vi.fn(), event: vi.fn() },
  )
  await vi.advanceTimersByTimeAsync(0)
  for (const delay of [1000, 2000, 5000, 10000, 10000]) {
    const before = attempts
    drop()
    await vi.advanceTimersByTimeAsync(delay - 1)
    expect(attempts).toBe(before)
    await vi.advanceTimersByTimeAsync(1)
    expect(attempts).toBe(before + 1)
  }
  push('hello', { latest_seq: 0 })
  drop()
  await vi.advanceTimersByTimeAsync(1000)
  expect(attempts).toBe(7)
  stop()
})
