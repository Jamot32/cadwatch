import { useEffect, useLayoutEffect, useReducer, useState } from 'preact/hooks'
import { follow } from './feed'
import { move, initial } from './history'
import type { Api, Build, LogLine, Note, Session, Snapshot, SnapshotSummary } from './types'
import type { client } from './api'

export function useMedia(query: string) {
  const [value, set] = useState(() => matchMedia(query).matches)
  useEffect(() => {
    const list = matchMedia(query)
    const changed = () => set(list.matches)
    changed()
    list.addEventListener('change', changed)
    return () => list.removeEventListener('change', changed)
  }, [query])
  return value
}

export function useHotkeys(action: (key: string) => void, scope: 'viewer' | 'app' = 'app') {
  useLayoutEffect(() => {
    function handle(e: KeyboardEvent) {
      const target = e.target as HTMLElement
      if (e.defaultPrevented || e.altKey || e.metaKey || e.ctrlKey || document.querySelector('dialog[open]'))
        return
      if (
        e.key !== 'Escape' &&
        (target.matches('input,textarea,select,[contenteditable=true]') ||
          (e.key === ' ' && target.closest('button,[role="button"]')?.matches(':focus-visible')))
      )
        return
      const key = e.key.toLowerCase()
      const keys =
        scope === 'viewer'
          ? ['f', 'o', 'e', 'w', 'd', 'x', 'g', '1', '2', '3', '4', '5', '6', '7', 'escape']
          : [' ', 'arrowleft', 'arrowright', 'home', 'end', 'l', 'i', '?', 'escape']
      if (!keys.includes(key)) return
      if (e.repeat && !key.startsWith('arrow')) return
      if (key === ' ' || key.startsWith('arrow') || key === 'home' || key === 'end') e.preventDefault()
      action(key)
    }
    window.addEventListener('keydown', handle)
    return () => window.removeEventListener('keydown', handle)
  })
}

export function useFeed(source: ReturnType<typeof client>) {
  const [head, dispatch] = useReducer(move, initial)
  const [history, setHistory] = useState<SnapshotSummary[]>([])
  const [session, setSession] = useState<Session | null>(null)
  const [offline, setOffline] = useState(false)
  const [log, setLog] = useState<LogLine[]>([])
  const [files, setFiles] = useState<string[]>([])
  const [announcement, announce] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    let seen = 0
    let currentBuild: string | undefined
    const changeBuild = (build: Build | null) => {
      if (build?.build_id !== currentBuild) setLog([])
      currentBuild = build?.build_id
    }
    return follow(source, {
      session: (s) => {
        changeBuild(s.build)
        setSession(s)
        document.title = s.project + ' · cadwatch'
      },
      connection: (online) => setOffline(!online),
      history(rows) {
        const row = rows.at(-1)!
        if (row.seq > seen) {
          announce(
            row.status === 'error'
              ? `Build ${row.seq} failed. ${row.error_summary}`
              : `Build ${row.seq} complete. ${row.note ?? ''}`,
          )
          seen = row.seq
        }
        setPending(false)
        setHistory(rows)
        dispatch({ type: 'arrive', latest: row.seq })
      },
      event(name, data) {
        switch (name) {
          case 'file_changed':
            setFiles((data as { files: string[] }).files)
            break
          case 'build_started': {
            const build = data as Omit<Build, 'started_at'> & { at: string }
            setSession((s) => s && { ...s, status: 'building', build: { ...build, started_at: build.at } })
            changeBuild({ ...build, started_at: build.at })
            setFiles([])
            setPending(false)
            break
          }
          case 'status': {
            const status = data as Pick<Session, 'build' | 'status'>
            changeBuild(status.build)
            setSession((s) => s && { ...s, ...status })
            break
          }
          case 'build_log': {
            const line = data as LogLine & { build_id: string }
            if (line.build_id === currentBuild) setLog((lines) => [...lines, line])
            break
          }
          case 'note':
            announce('Note for next build. ' + (data as Note).text)
            break
        }
      },
    })
  }, [source])
  async function rebuild() {
    setPending(true)
    try {
      await source.api.rebuild()
    } catch (e) {
      setPending(false)
      setError('Rebuild failed. ' + (e as Error).message)
    }
  }
  return {
    head,
    dispatch,
    session,
    history,
    offline,
    log,
    files,
    announcement,
    pending,
    rebuild,
    error,
    setError,
  }
}

export function useSnapshot(
  api: Api,
  seq: number,
  online: boolean,
  onError: (message: string) => void,
  retry = 0,
) {
  const [snapshot, set] = useState<Snapshot | null>(null)
  useLayoutEffect(() => {
    if (!seq) {
      set(null)
      return
    }
    let current = true
    api
      .snapshot(seq)
      .then((row) => {
        if (current) set(row)
      })
      .catch((e) => {
        if (current) {
          set(null)
          onError(`Cannot load build #${seq}. ${e.message}`)
        }
      })
    return () => {
      current = false
    }
  }, [api, seq, online, retry])
  return snapshot
}
