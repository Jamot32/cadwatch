import { render } from 'preact'
import { useEffect, useLayoutEffect, useRef, useState } from 'preact/hooks'
import { X } from 'lucide-preact'
import './tokens.css'
import './shell.css'
import { client, server } from './api'
import { useFeed, useHotkeys, useMedia, useSnapshot } from './hooks'
import { Button, Header, Help, type Theme, Tooltip } from './Controls'
import { Inspector, type Tab } from './Inspector'
import { Timeline } from './Timeline'
import { Viewport, type Stage } from './Viewport'
import { caption, type Action } from './history'
import { record } from './record'
import type { Part } from './types'

function useTheme() {
  const [theme, setTheme] = useState<Theme>(() => {
    try {
      const saved = localStorage.getItem('cadwatch.theme')
      if (saved === 'light' || saved === 'dark') return saved
    } catch {
      /* Optional preference storage */
    }
    return 'system'
  })
  const systemLight = useMedia('(prefers-color-scheme:light)')
  const light = theme === 'system' ? systemLight : theme === 'light'
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = light ? 'light' : 'dark'
    try {
      localStorage.setItem('cadwatch.theme', theme)
    } catch {
      /* Optional */
    }
  }, [theme, light])
  return { theme, setTheme, light }
}

const none: Part[] = []
function App({ source }: { source: ReturnType<typeof client> }) {
  const {
    head,
    dispatch,
    history,
    session,
    offline,
    log,
    files,
    announcement,
    pending,
    rebuild,
    error,
    setError,
  } = useFeed(source)
  const { seq, latest, playing } = head
  const { api } = source
  const { theme, setTheme, light } = useTheme()
  const overlay = useMedia('(max-width:1279px)')
  const phone = useMedia('(max-width:899px)')
  const [help, setHelp] = useState(false)
  const [tab, setTab] = useState<Tab>('Changes')
  const [open, setOpen] = useState(!overlay)
  const [speed, setSpeed] = useState(1)
  const [step, setStep] = useState<number | null>(null)
  const [compare, setCompare] = useState(0)
  const [recording, setRecording] = useState(false)
  const [selected, setSelected] = useState<string | null>(null)
  const [hidden, setHidden] = useState(new Set<string>())
  const [retry, setRetry] = useState(0)
  function loadFailed(message: string) {
    dispatch({ type: 'pause' })
    setError(message)
  }
  const snapshot = useSnapshot(api, seq, !offline, loadFailed, retry)
  const parts = (step === null ? null : snapshot?.steps[step]?.parts) ?? snapshot?.parts ?? none
  const stage = useRef<Stage>({}).current
  const stop = useRef<(() => void) | null>(null)
  const subtitle = useRef('')
  subtitle.current = snapshot ? caption(snapshot) : ''
  const duration = 900 / speed
  useEffect(() => setOpen(!overlay), [overlay])
  useLayoutEffect(() => setStep(null), [seq])
  useEffect(() => {
    if (!playing || snapshot?.seq !== seq) return
    // Start the hold after GLB decoding so a cold cache cannot skip builds.
    let active = true
    let timer: ReturnType<typeof setTimeout>
    void Promise.resolve(stage.ready).then(() => {
      if (active) timer = setTimeout(() => dispatch({ type: 'advance' }), duration)
    })
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [seq, playing, snapshot, duration])
  useEffect(() => {
    if (!recording || playing) return
    const id = setTimeout(() => stop.current?.(), 0)
    return () => clearTimeout(id)
  }, [recording, playing])
  function send(action: Action) {
    if (action.type !== 'arrive') setStep(null)
    dispatch(action)
  }
  function openPanel(next?: Tab) {
    if (next) setTab(next)
    setOpen(true)
  }
  function toggleRecord() {
    if (recording) {
      stop.current?.()
      return
    }
    if (!stage.canvas || !stage.viewer) return
    setCompare(0)
    setRecording(true)
    if (!playing) send({ type: 'toggle' })
    stop.current = record(
      stage.canvas,
      () => stage.viewer?.draw(),
      () => subtitle.current,
      (message) => {
        setRecording(false)
        stop.current = null
        if (message) setError(message)
      },
    )
  }
  useHotkeys((key) => {
    switch (key) {
      case '?':
        setHelp(true)
        break
      case ' ':
        send({ type: 'toggle' })
        break
      case 'arrowleft':
        send({ type: 'seek', seq: seq - 1 })
        break
      case 'arrowright':
        send({ type: 'seek', seq: seq + 1 })
        break
      case 'home':
        send({ type: 'seek', seq: 1 })
        break
      case 'end':
      case 'l':
        send({ type: 'live' })
        break
      case 'i':
        setOpen(!open)
        break
      case 'escape':
        if (error) setError('')
        else if (open && overlay) setOpen(false)
        else if (compare) setCompare(0)
        else setSelected(null)
    }
  })
  const header = (
    <Header
      {...{ session, offline, theme, setTheme, open, rebuild, pending, files }}
      help={() => setHelp(true)}
      togglePanel={() => setOpen(!open)}
    />
  )
  return (
    <>
      {!phone && header}
      <main>
        {session ? (
          <Viewport
            {...{
              stage,
              retry,
              api,
              session,
              offline,
              light,
              history,
              snapshot,
              playing,
              parts,
              hidden,
              selected,
              step,
              compare,
              setCompare,
              openPanel,
            }}
            onError={loadFailed}
            onSelect={(part) => {
              setSelected(part?.name ?? null)
              if (part) openPanel('Parts')
            }}
            onStep={(i) => {
              dispatch({ type: 'pause' })
              setStep(i)
            }}
          />
        ) : (
          <div class="waiting">{offline ? 'Reconnecting…' : 'Connecting…'}</div>
        )}
        {open && (
          <Inspector
            actions={phone ? header : null}
            {...{ api, tab, setTab, history, snapshot, parts, hidden, selected, overlay }}
            close={() => setOpen(false)}
            log={session?.status === 'building' && seq === latest ? log : null}
            onSelect={setSelected}
            onToggle={(name) => {
              const next = new Set(hidden)
              if (next.has(name)) next.delete(name)
              else next.add(name)
              setHidden(next)
            }}
            onSolo={(name) => {
              const visible = parts.filter((p) => !hidden.has(p.name))
              const reset = visible.length === 1 && visible[0].name === name
              setHidden(new Set(reset ? [] : parts.map((p) => p.name).filter((n) => n !== name)))
            }}
            onSeek={(seq) => {
              send({ type: 'seek', seq })
              if (overlay) setOpen(false)
            }}
          />
        )}
      </main>
      <Timeline
        {...{ api, head, send, speed, setSpeed, recording }}
        rows={history}
        readOnly={!!session?.read_only}
        compare={!!compare}
        toggleCompare={() => setCompare(compare ? 0 : seq > 1 ? seq - 1 : latest)}
        record={toggleRecord}
      />
      {help && <Help close={() => setHelp(false)} />}
      <div aria-live="polite" class="sr-only">
        {announcement}
      </div>
      {error && (
        <div class="toast" role="alert">
          {error}
          {error.startsWith('Cannot load ') && (
            <button
              onClick={() => {
                setError('')
                setRetry((n) => n + 1)
              }}
            >
              Retry
            </button>
          )}
          <Button label="Dismiss" onClick={() => setError('')}>
            <X />
          </Button>
        </div>
      )}
      <Tooltip />
    </>
  )
}

async function start() {
  const params = new URLSearchParams(location.search)
  let transport = server
  if (params.get('fixtures') === '1') transport = await (await import('./mock')).createFixtures(params)
  else if ((params.get('mock') ?? import.meta.env.VITE_MOCK) === '1')
    transport = await (await import('./mock')).createMock(params)
  render(<App source={client(transport)} />, document.getElementById('app')!)
}
void start().catch((error) =>
  render(
    <div class="waiting" role="alert">
      {error.message}
    </div>,
    document.getElementById('app')!,
  ),
)
