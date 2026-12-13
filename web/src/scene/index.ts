import { Group, Plane, Raycaster, Scene, Vector2, WebGLRenderer, type QuaternionTuple } from 'three'
import { bounds, type Part } from '../types'
import { GeometryCache } from './cache'
import { CameraRig, type CameraState } from './camera'
import { decode, DisplayPart } from './model'
import { Studio } from './studio'

export type { CameraState } from './camera'

export interface SceneOptions {
  grid: boolean
  edges: boolean
  wireframe: boolean
  ortho: boolean
  light: boolean
  section: null | { axis: 'X' | 'Y' | 'Z'; offset: number }
}

interface ViewerConfig {
  project: string
  getBlob(url: string): Promise<ArrayBuffer>
  onCamera(state: CameraState, quaternion: QuaternionTuple): void
  onHover(part: Part | null, x: number, y: number): void
  onSelect(part: Part | null): void
  onError(message: string): void
}

interface Layer {
  items: DisplayPart[]
  dispose(): void
}

export class Viewer {
  private renderer: WebGLRenderer
  private rig: CameraRig
  private scene = new Scene()
  private root = new Group()
  private studio = new Studio(this.scene, this.root)
  private plane: Plane | null = null
  private themeDirty = true
  private options: SceneOptions = {
    grid: true,
    edges: true,
    wireframe: false,
    ortho: false,
    light: false,
    section: null,
  }
  private cache = new GeometryCache<Awaited<ReturnType<typeof decode>>>()
  private selected: string | null = null
  private current?: Layer
  private outgoing?: Layer
  private animationStart = 0
  private crossfade = false
  private highlight = false
  private highlightTimer?: ReturnType<typeof setTimeout>
  private reduced = matchMedia('(prefers-reduced-motion: reduce)')
  private revision = 0
  private disposed = false
  private observer: ResizeObserver
  private frame = 0
  private pointer?: Vector2
  private ray = new Raycaster()
  private events = new AbortController()

  constructor(
    private canvas: HTMLCanvasElement,
    private config: ViewerConfig,
  ) {
    this.renderer = new WebGLRenderer({ canvas, antialias: true })
    this.renderer.localClippingEnabled = true
    this.renderer.shadowMap.enabled = true
    this.renderer.shadowMap.autoUpdate = false
    this.root.rotation.x = -Math.PI / 2
    this.scene.add(this.root)
    this.rig = new CameraRig(canvas, config.project, (state, rotation) => {
      this.invalidate()
      config.onCamera(state, rotation)
    })
    this.observer = new ResizeObserver(this.resize)
    this.observer.observe(canvas)
    this.resize()
    const { signal } = this.events
    window.addEventListener('resize', this.resize, { signal })
    canvas.addEventListener(
      'webglcontextrestored',
      () => {
        this.renderer.shadowMap.needsUpdate = true
        this.invalidate()
      },
      { signal },
    )
    canvas.addEventListener(
      'pointerdown',
      (e) => {
        this.pointer = e.button === 0 && e.isPrimary ? new Vector2(e.clientX, e.clientY) : undefined
      },
      { signal },
    )
    canvas.addEventListener(
      'pointerup',
      (e) => {
        const at = new Vector2(e.clientX, e.clientY)
        if (this.pointer && this.pointer.distanceTo(at) < 4) config.onSelect(this.pick(e))
        this.pointer = undefined
      },
      { signal },
    )
    canvas.addEventListener(
      'pointermove',
      (e) => {
        if (e.pointerType === 'touch') return
        config.onHover(e.buttons ? null : this.pick(e), e.clientX, e.clientY)
      },
      { signal },
    )
    canvas.addEventListener('pointerleave', () => config.onHover(null, 0, 0), { signal })
    this.rig.emit()
  }

  private resize = () => {
    const { clientWidth, clientHeight } = this.canvas
    if (!clientWidth || !clientHeight) return
    this.renderer.setDrawingBufferSize(clientWidth, clientHeight, Math.min(2, devicePixelRatio))
    this.rig.project()
    this.invalidate()
  }

  private pick(e: PointerEvent) {
    const rect = this.canvas.getBoundingClientRect()
    const point = new Vector2(
      ((e.clientX - rect.left) * 2) / rect.width - 1,
      1 - ((e.clientY - rect.top) * 2) / rect.height,
    )
    this.ray.setFromCamera(point, this.rig.camera)
    if (this.options.ortho) this.ray.ray.origin.addScaledVector(this.ray.ray.direction, this.rig.camera.near)
    const hit = this.ray
      .intersectObjects(this.meshes, false)
      .find((hit) => !this.plane || this.plane.distanceToPoint(hit.point) >= 0)
    return hit && hit.object.parent instanceof DisplayPart ? hit.object.parent.part : null
  }

  private get meshes() {
    return this.current?.items.flatMap((item) => item.pickable) ?? []
  }

  private lease(part: Part) {
    return this.cache.acquire(part.hash, async () => decode(await this.config.getBlob(part.url)))
  }

  prefetch(parts: Part[]) {
    if (this.disposed) return
    for (const part of parts) {
      const lease = this.lease(part)
      // Speculation is silent. A failed load will retry if that part becomes visible.
      void lease.ready.then(lease.release, lease.release)
    }
  }

  async show(parts: Part[], ghosts: Part[], crossfade: boolean, highlight = true) {
    if (this.disposed) return
    const revision = ++this.revision
    const all = [...parts, ...ghosts]
    const leases = all.map((part) => this.lease(part))
    const release = () => leases.forEach((l) => l.release())
    try {
      const models = await Promise.all(leases.map((l) => l.ready))
      if (revision !== this.revision) return release()
      const items = models.map(({ solids }, i) => new DisplayPart(all[i], solids, i >= parts.length))
      for (const item of items) {
        item.configure(this.options, this.plane)
        this.root.add(item)
      }
      this.dropOutgoing()
      this.outgoing = this.current
      this.outgoing?.items.forEach((item) => {
        for (const mesh of item.pickable) mesh.castShadow = false
      })
      this.current = {
        items,
        dispose: () => {
          items.forEach((item) => item.dispose())
          release()
        },
      }
      this.studio.frame(bounds(parts))
      this.renderer.shadowMap.needsUpdate = true
      this.rig.fit(this.meshes, true)
      this.config.onHover(null, 0, 0)
      this.animationStart = performance.now()
      this.highlight = highlight && parts.some((part) => part.changed && !part.stale)
      this.crossfade = crossfade && !!this.outgoing
      clearTimeout(this.highlightTimer)
      if (this.highlight && this.reduced.matches) {
        this.highlightTimer = setTimeout(() => this.invalidate(), 2000)
      }
      this.invalidate()
    } catch (error) {
      release()
      if (revision === this.revision)
        this.config.onError('Cannot load geometry. ' + (error instanceof Error ? error.message : String(error)))
    }
  }

  private dropOutgoing() {
    this.outgoing?.dispose()
    this.outgoing = undefined
  }

  setOptions(options: SceneOptions) {
    if (options.light !== this.options.light) this.themeDirty = true
    this.options = options
    this.rig.setOrtho(options.ortho)
    this.plane = null
    if (options.section) {
      const { axis, offset } = options.section
      // Three clips the negative half-space. Keep CAD coordinates <= offset.
      this.plane = new Plane().setComponents(
        axis === 'X' ? -1 : 0,
        axis === 'Z' ? -1 : 0,
        axis === 'Y' ? 1 : 0,
        offset,
      )
    }
    for (const layer of [this.current, this.outgoing]) {
      layer?.items.forEach((item) => item.configure(options, this.plane))
    }
    this.renderer.shadowMap.needsUpdate = true
    this.invalidate()
  }

  setCamera(camera: CameraState) {
    this.rig.apply(camera)
    this.invalidate()
  }

  view(index: number) {
    this.rig.view(index)
  }
  fit() {
    this.rig.fit(this.meshes)
  }

  select(name: string | null) {
    this.selected = name
    this.invalidate()
  }

  private invalidate() {
    if (this.frame || this.disposed) return
    this.frame = requestAnimationFrame(() => {
      this.frame = 0
      this.draw()
    })
  }

  // Render only on interaction, data changes, short transitions or recorder demand.
  draw() {
    if (this.disposed) return
    // Read CSS tokens after the app has committed the new theme.
    if (this.themeDirty) {
      this.studio.theme(this.canvas)
      this.themeDirty = false
    }
    const elapsed = performance.now() - this.animationStart
    const reduced = this.reduced.matches
    const blend = this.crossfade && !reduced ? Math.min(1, elapsed / 250) : 1
    const highlight = !this.highlight ? 0 : reduced ? Number(elapsed < 2000) : Math.max(0, 1 - elapsed / 1200)
    const mmPerPixel = this.rig.mmPerPixel
    this.current?.items.forEach((item) =>
      item.style(this.options, this.canvas, this.studio.accent, mmPerPixel, this.selected, highlight, blend),
    )
    this.outgoing?.items.forEach((item) => {
      item.visible = blend < 1
      if (item.visible)
        item.style(this.options, this.canvas, this.studio.accent, mmPerPixel, this.selected, 0, 1 - blend)
    })
    this.studio.update(this.rig, this.options.grid, this.renderer.getPixelRatio())
    this.renderer.render(this.scene, this.rig.camera)
    // Retain the old materials until this draw so Three reuses shader programs.
    if (blend === 1) this.dropOutgoing()
    if (blend < 1 || (highlight > 0 && !reduced)) this.invalidate()
  }

  dispose() {
    this.disposed = true
    this.revision++
    clearTimeout(this.highlightTimer)
    cancelAnimationFrame(this.frame)
    this.observer.disconnect()
    this.events.abort()
    this.current?.dispose()
    this.dropOutgoing()
    this.cache.dispose()
    this.studio.dispose()
    this.rig.dispose()
    this.renderer.dispose()
  }
}
