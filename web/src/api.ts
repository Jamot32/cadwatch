import type { Api, Session, Snapshot, SnapshotSummary, Transport } from './types'

const eventNames = ['hello', 'status', 'file_changed', 'build_started', 'build_log', 'snapshot', 'note']
export const server: Transport = {
  fetch: (path, init) => fetch(path, init),
  events(onEvent, onError) {
    const stream = new EventSource('/api/events')
    for (const name of eventNames) {
      stream.addEventListener(name, ({ data }: MessageEvent) => {
        try {
          onEvent(name, JSON.parse(data))
        } catch {
          onError()
        }
      })
    }
    stream.onerror = onError
    return () => stream.close()
  },
}

export function client(transport: Transport) {
  const cache = new Map<number, Promise<Snapshot>>()
  async function request(path: string, body?: unknown) {
    const response = await transport.fetch(
      path,
      body
        ? {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
          }
        : undefined,
    )
    if (!response.ok) {
      const detail = await response.json().catch(() => null)
      throw new Error(detail?.message || `Request failed (${response.status})`)
    }
    return response
  }
  const root = '/api/snapshots'
  const api: Api = {
    snapshot(seq) {
      let result = cache.get(seq)
      if (!result) {
        result = request(`${root}/${seq}`)
          .then((r) => r.json() as Promise<Snapshot>)
          .catch((e) => {
            cache.delete(seq)
            throw e
          })
        cache.set(seq, result)
      }
      return result
    },
    diff: async (seq, against) =>
      (await request(`${root}/${seq}/diff` + (against == null ? '' : '?against=' + against))).json(),
    source: async (seq, path) =>
      (await request(`${root}/${seq}/source?path=${encodeURIComponent(path)}`)).text(),
    log: async (seq) => (await request(`${root}/${seq}/log`)).text(),
    blob: async (url) => (await request(url)).arrayBuffer(),
    rebuild: async (entries) => (await request('/api/rebuild', { entries })).json(),
    note: async (text, author) => (await request('/api/notes', { text, author })).json(),
  }
  async function session(): Promise<Session> {
    return (await request('/api/session')).json()
  }
  async function page(after: number): Promise<{ snapshots: SnapshotSummary[]; latest_seq: number }> {
    return (await request(`${root}?after=${after}&limit=500`)).json()
  }
  return { api, session, page, events: transport.events.bind(transport) }
}
