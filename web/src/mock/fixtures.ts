import type { Session, SnapshotSummary, Transport } from '../types'
import { page } from './http'

type Recorded = { event: string; data: unknown; t_ms: number }

// Replay as a read-only stream. HTTP catch-up sees only snapshots that have
// been emitted so playback cannot jump ahead of the fixture's recorded clock.
export async function createFixtures(_params: URLSearchParams): Promise<Transport> {
  const [sessionFile, historyFile, logFile] = await Promise.all(
    ['api/session.json', 'api/snapshots.json', 'events.jsonl'].map((path) => fetch('/fixtures/' + path)),
  )
  if (!sessionFile.ok || !historyFile.ok) throw new Error('Export cadwatch fixtures into fixtures/ first.')
  const session: Session = await sessionFile.json()
  const { snapshots }: { snapshots: SnapshotSummary[] } = await historyFile.json()
  const recorded: Recorded[] = logFile.ok
    ? (await logFile.text())
        .trim()
        .split('\n')
        .filter(Boolean)
        .map((line) => JSON.parse(line))
    : []
  const first = recorded.find((e) => e.event === 'snapshot')
  session.latest_seq = first ? (first.data as SnapshotSummary).seq - 1 : snapshots.length
  session.read_only = true
  session.status = 'idle'
  session.build = null
  let cursor = 0
  const start = Date.now()

  return {
    events(hear) {
      hear('hello', structuredClone(session))
      let timer: ReturnType<typeof setTimeout>
      function next() {
        if (cursor >= recorded.length) return
        const { event, data, t_ms } = recorded[cursor]
        timer = setTimeout(
          () => {
            cursor++
            if (event === 'snapshot') session.latest_seq = (data as SnapshotSummary).seq
            if (event === 'status') Object.assign(session, data)
            if (event !== 'hello') hear(event, data)
            next()
          },
          start + t_ms - Date.now(),
        )
      }
      next()
      return () => clearTimeout(timer)
    },
    async fetch(path, init) {
      const { pathname, searchParams } = new URL(path, 'http://localhost')
      if (init?.method === 'POST')
        return Response.json({ error: 'read_only', message: 'Recorded fixture' }, { status: 409 })
      if (pathname === '/api/session') return Response.json(session)
      if (pathname === '/api/snapshots') return page(snapshots.slice(0, session.latest_seq), searchParams)
      if (/^\/api\/blobs\/[a-f0-9]{64}\.glb$/.test(pathname)) return fetch('/fixtures' + pathname)
      const match = /^\/api\/snapshots\/(\d+)(?:\/(diff|log))?$/.exec(pathname)
      if (!match || Number(match[1]) > session.latest_seq)
        return Response.json({ error: 'not_found', message: 'Missing fixture' }, { status: 404 })
      return fetch('/fixtures' + pathname + (match[2] === 'log' ? '.txt' : '.json'))
    },
  }
}
