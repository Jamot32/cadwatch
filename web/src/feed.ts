import type { client } from './api'
import { append } from './history'
import type { Session, SnapshotSummary } from './types'

type Sink = {
  session: (session: Session) => void
  history: (rows: SnapshotSummary[]) => void
  connection: (online: boolean) => void
  event: (name: string, data: unknown) => void
}

// Creating an EventSource doesn't mean the server has subscribed us yet.
// Serve the HTTP history promptly, then cover any gap up to the SSE hello.
export function follow(source: ReturnType<typeof client>, sink: Sink) {
  let history: SnapshotSummary[] = []
  let close: (() => void) | undefined
  let timer: ReturnType<typeof setTimeout>
  let attempt = 0
  let generation = 0

  async function connect() {
    const id = ++generation
    let closed = false,
      ready = false
    let hello: Session | undefined
    let target = 0
    const queue: [string, unknown][] = []
    const inactive = () => closed || generation !== id

    function fail() {
      if (inactive()) return
      closed = true
      close?.()
      close = undefined
      sink.connection(false)
      timer = setTimeout(connect, [1000, 2000, 5000, 10000][Math.min(attempt++, 3)])
    }
    function online() {
      attempt = 0
      sink.connection(true)
    }
    async function catchUp() {
      ready = false
      try {
        let rows = history
        do {
          // A hello arriving during this request can move the target beyond
          // what the server could have sent in this particular response.
          const expected = target
          const { snapshots, latest_seq } = await source.page(rows.length)
          if (inactive()) return
          const next = append(rows, snapshots)
          if (next === rows && rows.length < Math.max(expected, latest_seq))
            throw new Error('Incomplete history')
          rows = next
          target = Math.max(target, latest_seq)
        } while (rows.length < target)
        if (history !== rows) sink.history((history = rows))
        ready = true
        for (const [name, data] of queue.splice(0)) handle(name, data)
        if (hello && !inactive()) online()
      } catch {
        fail()
      }
    }
    function handle(name: string, data: unknown) {
      if (inactive()) return
      if (name === 'hello') {
        hello = data as Session
        target = Math.max(target, hello.latest_seq ?? 0)
        sink.session(hello)
        if (ready) {
          if (history.length < target) void catchUp()
          else online()
        }
      } else if (!ready) queue.push([name, data])
      else if (name === 'snapshot') {
        try {
          const next = append(history, [data as SnapshotSummary])
          if (next !== history) sink.history((history = next))
        } catch {
          fail()
        }
      } else sink.event(name, data)
    }
    try {
      close = source.events(handle, fail)
      if (inactive()) {
        close()
        close = undefined
        return
      }
      const session = await source.session()
      if (inactive()) return
      // A slower HTTP response can report the previous build status for the same sequence.
      if (!hello || session.latest_seq > hello.latest_seq) sink.session(session)
      target = Math.max(target, session.latest_seq)
      await catchUp()
    } catch {
      fail()
    }
  }
  void connect()
  return () => {
    generation++
    clearTimeout(timer)
    close?.()
  }
}
