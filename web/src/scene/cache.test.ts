import { expect, it, vi } from 'vitest'
import { GeometryCache } from './cache'

function resource(bytes = 5) {
  return { bytes, dispose: vi.fn() }
}

it('evicts by last access, not insertion order, and disposes buffers once', async () => {
  const cache = new GeometryCache(10)
  const [a, b, c] = [resource(), resource(), resource()]
  const parts = { a, b, c }
  for (const hash of ['a', 'b', 'a', 'c'] as const) {
    const lease = cache.acquire(hash, async () => parts[hash])
    await lease.ready
    lease.release()
  }
  expect(a.dispose).not.toHaveBeenCalled()
  expect(c.dispose).not.toHaveBeenCalled()
  expect(b.dispose).toHaveBeenCalledOnce()
  cache.dispose()
  for (const item of [a, b, c]) expect(item.dispose).toHaveBeenCalledOnce()
})

it('coalesces simultaneous loads and pins oversized geometry until all viewers release it', async () => {
  const cache = new GeometryCache(4)
  const a = resource()
  const load = vi.fn(async () => a)
  const first = cache.acquire('hash', load)
  const next = cache.acquire('hash', load)
  expect(await first.ready).toBe(await next.ready)
  expect(load).toHaveBeenCalledOnce()
  first.release()
  first.release()
  expect(a.dispose).not.toHaveBeenCalled()
  next.release()
  expect(a.dispose).toHaveBeenCalledOnce()
})

it('retries failures and discards late results after disposal', async () => {
  const cache = new GeometryCache()
  const lease = cache.acquire('hash', async () => {
    throw new Error('offline')
  })
  await expect(lease.ready).rejects.toThrow('offline')
  lease.release()
  const a = resource()
  const next = cache.acquire('hash', async () => a)
  cache.dispose()
  await next.ready
  expect(a.dispose).toHaveBeenCalledOnce()
})
