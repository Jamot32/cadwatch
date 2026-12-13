import type { ComponentChildren } from 'preact'
import { useEffect, useRef, useState } from 'preact/hooks'
import {
  Check,
  ChevronDown,
  CircleHelp,
  Monitor,
  Moon,
  PanelRight,
  RefreshCw,
  Sun,
  X,
  Radio,
  WifiOff,
  GitBranch,
} from 'lucide-preact'
import type { Session } from './types'
import mark from '../mark.svg'

export type Theme = 'dark' | 'light' | 'system'
export function Button({
  label,
  keys,
  active,
  disabled,
  children,
  onClick,
  className = '',
}: {
  label: string
  keys?: string
  active?: boolean
  disabled?: boolean
  children: ComponentChildren
  onClick: () => void
  className?: string
}) {
  return (
    <button
      class={'icon-btn ' + className}
      aria-label={label}
      data-tip={label}
      data-keys={keys}
      aria-pressed={active}
      disabled={disabled}
      onClick={onClick}
    >
      {children}
    </button>
  )
}

export function Timer({ started }: { started: string }) {
  const [now, set] = useState(Date.now())
  useEffect(() => {
    const id = setInterval(() => set(Date.now()), 100)
    return () => clearInterval(id)
  }, [])
  return (
    <span class="building">
      Building <span class="mono">{(Math.max(0, now - Date.parse(started)) / 1000).toFixed(1)} s</span>
    </span>
  )
}

export function Header({
  session,
  offline,
  theme,
  setTheme,
  help,
  togglePanel,
  open,
  rebuild,
  pending,
  files,
}: {
  session: Session | null
  offline: boolean
  theme: Theme
  setTheme: (theme: Theme) => void
  help: () => void
  togglePanel: () => void
  open: boolean
  rebuild: () => void
  pending: boolean
  files: string[]
}) {
  const [menu, setMenu] = useState(false)
  const choices = { dark: Moon, light: Sun, system: Monitor }
  const ThemeIcon = choices[theme]
  const watching = session?.watching.join(', ')
  const building = session?.status === 'building'
  return (
    <header class="header">
      <div class="brand">
        <img width="25" height="27" src={mark} alt="" />
        cadwatch
      </div>
      <span class="slash">/</span>
      <span class="project" title={session?.root}>
        {session?.project || '…'}
      </span>
      <span class="divider" />
      {offline ? (
        <span class="connection offline">
          <WifiOff />
          Reconnecting…
        </span>
      ) : session?.read_only ? (
        <span class="connection">
          <GitBranch />
          Read-only replay
        </span>
      ) : (
        session && (
          <span class="connection" title={watching}>
            <Radio />
            Watching <span class="globs mono">{watching}</span>
          </span>
        )
      )}
      <div class="spacer" />
      {building && session.build ? (
        <Timer started={session.build.started_at} />
      ) : (
        (pending || files.length > 0) && (
          <span class="building" title={files.join(', ')}>
            Queued
          </span>
        )
      )}
      {session && !session.read_only && (
        <Button className="rebuild" label="Rebuild" disabled={offline || pending} onClick={rebuild}>
          <RefreshCw />
          <span>Rebuild</span>
        </Button>
      )}
      <div
        class="menu-host"
        onFocusOut={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node)) setMenu(false)
        }}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            setMenu(false)
            e.currentTarget.querySelector('button')?.focus()
          }
        }}
      >
        <button
          class="icon-btn"
          data-tip="Theme"
          aria-label="Theme"
          aria-expanded={menu}
          onClick={() => setMenu(!menu)}
        >
          <ThemeIcon />
        </button>
        {menu && (
          <div class="pop theme-options">
            {(Object.keys(choices) as Theme[]).map((value) => {
              const Icon = choices[value]
              return (
                <button
                  key={value}
                  aria-pressed={value === theme}
                  onClick={() => {
                    setTheme(value)
                    setMenu(false)
                  }}
                >
                  <Icon />
                  {value}
                  {value === theme && <Check />}
                </button>
              )
            })}
          </div>
        )}
      </div>
      <Button label="Keyboard shortcuts" keys="?" onClick={help}>
        <CircleHelp />
      </Button>
      <span class="divider end" />
      <Button label={open ? 'Collapse inspector' : 'Open inspector'} keys="I" onClick={togglePanel}>
        <PanelRight />
      </Button>
    </header>
  )
}

const shortcuts = [
  [
    'Playback',
    ['Play or pause', 'Space'],
    ['Previous / next build', '← →'],
    ['First / last build', 'Home End'],
    ['Go live', 'L'],
    ['Show or hide inspector', 'I'],
    ['Show shortcuts', '?'],
    ['Close popover', 'Esc'],
  ],
  [
    'Viewport',
    ['Fit visible parts', 'F'],
    ['Front / back', '1 2'],
    ['Left / right', '3 4'],
    ['Top / bottom', '5 6'],
    ['Isometric', '7'],
    ['Change projection', 'O'],
    ['Edges / wireframe', 'E W'],
    ['Ghost previous build', 'D'],
    ['Section plane', 'X'],
    ['Grid', 'G'],
  ],
] as const
export function Help({ close }: { close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    ref.current?.showModal()
  }, [])
  return (
    <dialog
      ref={ref}
      aria-labelledby="help-title"
      onClose={close}
      onClick={(e) => {
        if (e.target === ref.current) ref.current?.close()
      }}
    >
      <section>
        <div class="help-heading">
          <h2 id="help-title">Keyboard shortcuts</h2>
          <Button label="Close shortcuts" keys="Esc" onClick={() => ref.current?.close()}>
            <X />
          </Button>
        </div>
        <div class="shortcuts">
          {shortcuts.map(([name, ...rows]) => (
            <div key={name}>
              <h3>{name}</h3>
              {rows.map(([what, key]) => (
                <div key={key}>
                  <span>{what}</span>
                  {key.split(' ').map((k) => (
                    <kbd key={k}>{k}</kbd>
                  ))}
                </div>
              ))}
            </div>
          ))}
        </div>
        <p>
          Drag to orbit, right-drag to pan and scroll to zoom. With the viewport focused, use Shift + arrows to
          orbit, Shift + W A S D to pan and + / − to zoom.
        </p>
        <p>In Parts, double-click a part to isolate it. Double-click again to restore the assembly.</p>
      </section>
    </dialog>
  )
}

export function Select({
  label,
  value,
  children,
  onChange,
  className = '',
}: {
  label: string
  value: string | number
  children: ComponentChildren
  onChange: (value: string) => void
  className?: string
}) {
  return (
    <span class={'select ' + className}>
      <select aria-label={label} value={value} onChange={(e) => onChange(e.currentTarget.value)}>
        {children}
      </select>
      <ChevronDown />
    </span>
  )
}

// One fixed tooltip avoids clipping by scrolling toolbars and mobile sheets.
export function Tooltip() {
  const [tip, set] = useState<HTMLElement | null>(null)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    let timeout: ReturnType<typeof setTimeout>
    function hide() {
      clearTimeout(timeout)
      set(null)
    }
    function show(e: Event) {
      const el = (e.target as Element)?.closest<HTMLElement>('[data-tip]')
      if (!el || (e.type === 'focusin' && !el.matches(':focus-visible'))) return
      clearTimeout(timeout)
      timeout = setTimeout(() => {
        if (el.isConnected) set(el)
      }, 350)
    }
    window.addEventListener('pointerover', show)
    window.addEventListener('focusin', show)
    const exits = ['pointerout', 'pointerdown', 'focusout', 'keydown', 'blur']
    exits.forEach((event) => window.addEventListener(event, hide))
    return () => {
      window.removeEventListener('pointerover', show)
      window.removeEventListener('focusin', show)
      exits.forEach((event) => window.removeEventListener(event, hide))
      clearTimeout(timeout)
    }
  }, [])
  useEffect(() => {
    if (!tip || !ref.current) return
    const el = ref.current,
      box = tip.getBoundingClientRect()
    const side = tip.closest('.tools')
    const x = side ? box.right + 14 : box.x + (box.width - el.offsetWidth) / 2
    el.style.left = Math.max(6, Math.min(innerWidth - el.offsetWidth - 6, x)) + 'px'
    el.style.top = (side ? box.y : box.y < 60 ? box.bottom + 8 : box.y - el.offsetHeight - 8) + 'px'
    el.style.visibility = 'visible'
  }, [tip])
  return (
    tip && (
      <div ref={ref} class="tip">
        {tip.dataset.tip}
        {tip.dataset.keys && <kbd>{tip.dataset.keys}</kbd>}
      </div>
    )
  )
}
