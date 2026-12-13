import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks'
import {
  Axis3D,
  Box,
  Boxes,
  CircleAlert,
  Cuboid,
  Grid2X2,
  Layers2,
  Maximize,
  PanelRightOpen,
  Scan,
  Slice,
  SquareDashed,
  X,
  WifiOff,
} from 'lucide-preact'
import type { QuaternionTuple } from 'three'
import {
  bounds,
  dimensions,
  type Api,
  type Part,
  type Session,
  type Snapshot,
  type SnapshotSummary,
} from './types'
import { Viewer, type CameraState, type SceneOptions } from './scene'
import { Button, Select, Timer } from './Controls'
import { useHotkeys, useSnapshot } from './hooks'
import { Orientation, views } from './Orientation'
import { caption } from './history'
import { Steps } from './Timeline'
import './viewport.css'

export interface Stage {
  viewer?: Viewer
  canvas?: HTMLCanvasElement
  ready?: Promise<void>
}
type Props = {
  retry: number
  stage: Stage
  api: Api
  session: Session
  offline: boolean
  light: boolean
  history: SnapshotSummary[]
  snapshot: Snapshot | null
  playing: boolean
  parts: Part[]
  selected: string | null
  hidden: Set<string>
  step: number | null
  onStep: (index: number | null) => void
  onSelect: (part: Part | null) => void
  onError: (message: string) => void
  openPanel: (tab?: 'Log' | 'Changes') => void
  compare: number
  setCompare: (seq: number) => void
}

type Axis = 'X' | 'Y' | 'Z'
type Hover = { part: Part; x: number; y: number }
const defaults: SceneOptions = {
  light: false,
  grid: true,
  edges: true,
  wireframe: false,
  ortho: false,
  section: null,
}
const noParts: Part[] = []

export function Viewport(props: Props) {
  const {
    retry,
    stage,
    api,
    session,
    offline,
    light,
    history,
    snapshot,
    playing,
    parts,
    selected,
    hidden,
    onSelect,
    onError,
    step,
    onStep,
    openPanel,
    compare,
    setCompare,
  } = props
  const canvas = useRef<HTMLCanvasElement>(null),
    otherCanvas = useRef<HTMLCanvasElement>(null)
  const other = useRef<Viewer | null>(null),
    pose = useRef<CameraState | null>(null)
  const [rotation, rotate] = useState<QuaternionTuple>([0, 0, 0, 1])
  const [hover, setHover] = useState<Hover | null>(null)
  const [tools, update] = useState(defaults)
  const [menu, showViews] = useState(false)
  const [ghost, setGhost] = useState(false)
  const seq = snapshot?.seq ?? 0
  const prior = useSnapshot(api, ghost ? Math.max(0, seq - 1) : 0, !offline, onError, retry)
  const baseline = useSnapshot(api, compare, !offline, onError, retry)
  const visible = useMemo(() => parts.filter((p) => !hidden.has(p.name)), [parts, hidden])
  const ghosts = useMemo(
    () => (ghost && prior?.seq === seq - 1 ? prior.parts.filter((p) => !hidden.has(p.name)) : noParts),
    [ghost, prior, seq, hidden],
  )
  const box = bounds(visible)
  const section = tools.section
  const clipBounds = bounds([...visible, ...ghosts, ...(baseline?.parts ?? [])])
  const axes: Axis[] = ['X', 'Y', 'Z']
  function changeAxis(axis: Axis) {
    const i = axes.indexOf(axis)
    const offset = clipBounds ? (clipBounds.max[i] + clipBounds.min[i]) / 2 : 0
    update({ ...tools, section: { axis, offset } })
  }
  const index = section ? axes.indexOf(section.axis) : 0
  const view = (i: number) => {
    stage.viewer?.view(i)
    showViews(false)
  }
  const commands: Record<string, () => void> = {
    f: () => stage.viewer?.fit(),
    o: () => update({ ...tools, ortho: !tools.ortho }),
    e: () => update({ ...tools, edges: !tools.edges }),
    w: () => update({ ...tools, wireframe: !tools.wireframe }),
    g: () => update({ ...tools, grid: !tools.grid }),
    d: () => setGhost(!ghost),
    x: () => (section ? update({ ...tools, section: null }) : changeAxis('Z')),
    escape: () => showViews(false),
  }
  useHotkeys((key) => {
    if (+key >= 1 && +key <= 7) view(+key)
    else commands[key]?.()
  }, 'viewer')

  const pick = useRef(onSelect)
  pick.current = onSelect
  const prev = useRef({ seq: 0, latest: 0, playing: false })
  useLayoutEffect(() => {
    function onHover(part: Part | null, x: number, y: number) {
      setHover(part ? { part, x, y } : null)
    }
    stage.canvas = canvas.current!
    try {
      stage.viewer = new Viewer(stage.canvas, {
        project: session.root,
        getBlob: api.blob,
        onHover,
        onSelect: (p) => pick.current(p),
        onError,
        onCamera(state, q) {
          pose.current = state
          rotate(q)
          other.current?.setCamera(state)
        },
      })
    } catch (e) {
      onError('Unable to initialize the 3D view. ' + (e as Error).message)
    }
    return () => {
      stage.viewer?.dispose()
      stage.viewer = undefined
      stage.canvas = undefined
      stage.ready = undefined
    }
  }, [stage, api, session.root])
  const paired = !!compare
  useLayoutEffect(() => {
    if (!paired) return
    let mounted = false
    const secondary = new Viewer(otherCanvas.current!, {
      project: session.root,
      getBlob: api.blob,
      onHover: () => {},
      onSelect: () => {},
      onError,
      onCamera(state, q) {
        if (!mounted) return
        pose.current = state
        rotate(q)
        stage.viewer?.setCamera(state)
      },
    })
    other.current = secondary
    if (pose.current) secondary.setCamera(pose.current)
    mounted = true
    return () => {
      other.current = null
      secondary.dispose()
    }
  }, [paired, session.root, stage, api])
  useLayoutEffect(() => {
    const options = { ...tools, light }
    stage.viewer?.setOptions(options)
    other.current?.setOptions(options)
  }, [tools, light, paired, stage])
  useLayoutEffect(() => {
    if (!snapshot) {
      if (prev.current.seq) void stage.viewer?.show(noParts, noParts, false, false)
      return
    }
    const last = prev.current
    const fade = last.playing && last.seq !== seq
    const highlight = last.latest > 0 && seq === history.length && seq > last.latest
    stage.ready = stage.viewer?.show(visible, ghosts, fade, highlight)
    prev.current = { seq, latest: history.length, playing }
  }, [stage, visible, ghosts, snapshot, retry])
  useEffect(() => {
    prev.current.playing = playing
  }, [playing])
  useLayoutEffect(() => {
    stage.viewer?.select(selected)
  }, [stage, selected])
  useLayoutEffect(() => {
    if (baseline?.seq === compare) void other.current?.show(baseline.parts, noParts, false, false)
  }, [baseline, compare, retry])
  useEffect(() => {
    let current = true
    if (seq)
      for (let i = Math.max(1, seq - 3); i <= Math.min(history.length, seq + 3); i++) {
        if (i === seq) continue
        api
          .snapshot(i)
          .then((data) => {
            if (current) stage.viewer?.prefetch(data.parts)
          })
          .catch(() => {})
      }
    return () => {
      current = false
    }
  }, [api, stage, seq, history.length, offline])

  const err = snapshot?.error
  const failed = snapshot?.status === 'error'
  const text = snapshot && (playing || snapshot.trigger.commit) ? caption(snapshot) : ''
  const hasSteps = !!snapshot?.steps.length
  return (
    <section
      class={'viewport' + (paired ? ' paired' : '') + (hasSteps ? ' has-steps' : '')}
      aria-label="Model viewport"
    >
      <div class="canvases">
        <canvas
          ref={canvas}
          tabIndex={0}
          aria-label="3D model. Drag to orbit, right-drag to pan, scroll to zoom."
        />
        {paired && <canvas ref={otherCanvas} tabIndex={0} aria-label="Reference model, synchronized camera" />}
      </div>
      {paired && (
        <div class="compare-labels">
          <span>A · #{seq}</span>
          <div>
            B{' '}
            <Select label="Compare against" value={compare} onChange={(v) => setCompare(+v)}>
              {history.map((row) => (
                <option value={row.seq} key={row.seq}>
                  #{row.seq}
                </option>
              ))}
            </Select>
            <Button label="Close comparison" onClick={() => setCompare(0)}>
              <X />
            </Button>
          </div>
        </div>
      )}
      <Orientation rotation={rotation} view={view} />
      <div class="tools">
        <Button label="Fit model" keys="F" onClick={commands.f}>
          <Maximize />
        </Button>
        <div
          onFocusOut={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node)) showViews(false)
          }}
        >
          <Button label="Standard views" keys="1–7" active={menu} onClick={() => showViews(!menu)}>
            <Box />
          </Button>
          {menu && (
            <div class="pop view-menu">
              {views.map((name, i) => (
                <button key={name} onClick={() => view(i + 1)}>
                  {name}
                  <kbd>{i + 1}</kbd>
                </button>
              ))}
            </div>
          )}
        </div>
        <Button
          label={tools.ortho ? 'Orthographic · switch to perspective' : 'Perspective · switch to orthographic'}
          keys="O"
          active={tools.ortho}
          onClick={commands.o}
        >
          <Cuboid />
        </Button>
        <hr />
        <Button label="Feature edges" keys="E" active={tools.edges} onClick={commands.e}>
          <SquareDashed />
        </Button>
        <Button label="Wireframe" keys="W" active={tools.wireframe} onClick={commands.w}>
          <Boxes />
        </Button>
        <Button label="Ghost previous build" keys="D" active={ghost} onClick={commands.d}>
          <Layers2 />
        </Button>
        <Button label="Section plane" keys="X" active={!!section} onClick={commands.x}>
          <Slice />
        </Button>
        <hr />
        <Button label="Grid" keys="G" active={tools.grid} onClick={commands.g}>
          <Grid2X2 />
        </Button>
      </div>
      {section && (
        <div class="pop section-tools">
          <div>
            <strong>Section plane</strong>
            <Button label="Close section" keys="X" onClick={commands.x}>
              <X />
            </Button>
          </div>
          <div>
            {axes.map((a) => (
              <button class="icon-btn" key={a} aria-pressed={section.axis === a} onClick={() => changeAxis(a)}>
                {a}
              </button>
            ))}
            <span class="mono">{+section.offset.toFixed(2)} mm</span>
          </div>
          <input
            type="range"
            aria-label="Section offset"
            min={Math.min(clipBounds?.min[index] ?? -100, section.offset)}
            max={Math.max(clipBounds?.max[index] ?? 100, section.offset)}
            value={section.offset}
            step="any"
            onInput={(e) => update({ ...tools, section: { ...section, offset: +e.currentTarget.value } })}
          />
        </div>
      )}
      {box && (
        <div class="dims mono" title="Visible width × depth × height">
          <Scan />
          {dimensions(box)}
        </div>
      )}
      {hover && (
        <div
          class="hover-info pop"
          style={{
            left: Math.max(4, Math.min(innerWidth - 240, hover.x + 16)) + 'px',
            top: Math.min(innerHeight - 112, hover.y + 16) + 'px',
          }}
        >
          <strong>{hover.part.name}</strong>
          <div>{dimensions(hover.part.stats.bbox_mm)}</div>
          <div>{hover.part.stats.triangles.toLocaleString()} triangles</div>
        </div>
      )}
      {!history.length && (
        <div class="empty">
          <Axis3D />
          <h1>{offline ? 'Reconnecting…' : 'Waiting for the first build'}</h1>
          <p>
            Save a watched file to start, or run <code>cadwatch demo</code>
          </p>
          <dl>
            <dt>Watching</dt>
            <dd>{session.watching.join(', ') || '—'}</dd>
            <dt>Entries</dt>
            <dd>{session.entries.join(', ') || '—'}</dd>
          </dl>
        </div>
      )}
      {failed && (
        <div class="failure">
          <CircleAlert />
          <strong>Build failed</strong>
          <span>
            {err
              ? `${err.type}: ${err.message}` +
                (err.file ? ' · ' + err.file.split('/').at(-1) + (err.line ? ':' + err.line : '') : '')
              : snapshot.error_summary}
          </span>
          <button onClick={() => openPanel('Log')}>View log</button>
          <button onClick={() => openPanel('Changes')}>View diff</button>
        </div>
      )}
      {failed && playing && <div key={seq} class="flash" />}
      {text && <div class={'caption' + (failed ? ' error' : '')}>{text}</div>}
      {hasSteps && <Steps steps={snapshot!.steps} step={step} onStep={onStep} />}
      <div class="mobile-bar">
        {offline ? (
          <span>
            <WifiOff />
            Reconnecting…
          </span>
        ) : session.build ? (
          <Timer started={session.build.started_at} />
        ) : null}
        <Button label="Open inspector" keys="I" onClick={() => openPanel()}>
          <PanelRightOpen />
        </Button>
      </div>
      {session.status === 'building' && <div role="progressbar" aria-label="Building" class="progress" />}
    </section>
  )
}
