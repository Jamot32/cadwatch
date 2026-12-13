import type { ComponentChildren } from 'preact'
import { Boxes, FileDiff, NotebookText, Terminal, X } from 'lucide-preact'
import { useState } from 'preact/hooks'
import { Panel, type PanelProps } from './panel'
import { Button } from './Controls'

const tabs = { Changes: FileDiff, Log: Terminal, Parts: Boxes, Notes: NotebookText }
export type Tab = keyof typeof tabs

export function Inspector(
  props: PanelProps & {
    actions: ComponentChildren
    setTab: (tab: Tab) => void
    close: () => void
    overlay: boolean
  },
) {
  const [width, setWidth] = useState(404)
  const resize = (px: number) => setWidth(Math.max(344, Math.min(innerWidth * 0.55, px)))
  const names = Object.keys(tabs) as Tab[]
  return (
    <>
      {props.overlay && <div class="scrim" onClick={props.close} />}
      <aside aria-label="Inspector" style={{ '--inspector-width': width + 'px' }}>
        {!props.overlay && (
          <div
            class="grip"
            tabIndex={0}
            role="separator"
            aria-label="Resize inspector"
            aria-orientation="vertical"
            aria-valuenow={width}
            aria-valuemin={344}
            aria-valuemax={Math.round(innerWidth * 0.55)}
            onKeyDown={(e) => {
              if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
                e.preventDefault()
                resize(width + (e.key === 'ArrowLeft' ? 16 : -16))
              }
            }}
            onPointerDown={(e) => e.currentTarget.setPointerCapture(e.pointerId)}
            onPointerMove={(e) => {
              if (e.currentTarget.hasPointerCapture(e.pointerId)) resize(innerWidth - e.clientX)
            }}
          />
        )}
        {props.actions}
        <div class="tab-strip">
          <div
            class="tabs"
            role="tablist"
            aria-label="Build details"
            onKeyDown={(e) => {
              const i = names.indexOf(props.tab)
              if (!e.key.startsWith('Arrow')) return
              const next =
                names[
                  (i + (['ArrowRight', 'ArrowDown'].includes(e.key) ? 1 : -1) + names.length) % names.length
                ]
              e.preventDefault()
              props.setTab(next)
              document.getElementById('tab-' + next)?.focus()
            }}
          >
            {names.map((name) => {
              const Icon = tabs[name]
              return (
                <button
                  id={'tab-' + name}
                  key={name}
                  role="tab"
                  aria-selected={name === props.tab}
                  aria-controls="details"
                  tabIndex={name === props.tab ? 0 : -1}
                  onClick={() => props.setTab(name)}
                >
                  <Icon />
                  {name}
                </button>
              )
            })}
          </div>
          {props.overlay && (
            <Button label="Close inspector" keys="Esc" onClick={props.close}>
              <X />
            </Button>
          )}
        </div>
        <div id="details" role="tabpanel" aria-labelledby={'tab-' + props.tab}>
          <Panel {...props} />
        </div>
      </aside>
    </>
  )
}
