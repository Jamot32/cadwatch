import { OrthographicCamera, PerspectiveCamera, Vector3, type Mesh, type QuaternionTuple } from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import type { Vec3 } from '../types'

// Keep the distance in perspective-equivalent units so switching projections or
// linking a second canvas preserves the scale at the orbit target.
export interface CameraState {
  position: Vec3
  target: Vec3
}
type Camera = PerspectiveCamera | OrthographicCamera

const hero = new Vector3(0.66, 0.62, 1).normalize()
const directions = [
  [0, 0, 1],
  [0, 0, -1],
  [-1, 0, 0],
  [1, 0, 0],
  [0, 1, 1e-6],
  [0, -1, 1e-6],
  [1, 1, 1],
]
const halfFov = Math.tan((15 * Math.PI) / 180)

export class CameraRig {
  private controls: OrbitControls<Camera>
  private storageKey: string
  private saveTimer?: ReturnType<typeof setTimeout>
  private applying = false
  private hasPose = false
  get target() {
    return this.controls.target
  }
  get distance() {
    return this.controls.getDistance() / this.camera.zoom
  }
  private get direction() {
    return this.camera.position.clone().sub(this.target).normalize()
  }

  get camera() {
    return this.controls.object
  }
  private get aspect() {
    return (this.canvas.clientWidth || 1) / (this.canvas.clientHeight || 1)
  }
  // Protect horizontal framing in a narrow drawer, comparison, or phone view.
  private get tangent() {
    return halfFov * Math.max(1, 1.15 / this.aspect)
  }
  get mmPerPixel() {
    return (this.distance * this.tangent * 2) / (this.canvas.clientHeight || 1)
  }

  constructor(
    private canvas: HTMLCanvasElement,
    project: string,
    private onChange: (state: CameraState, quaternion: QuaternionTuple) => void,
  ) {
    this.storageKey = 'cadwatch.camera.' + project
    const camera = new PerspectiveCamera()
    camera.position.copy(hero).multiplyScalar(320)
    this.controls = new OrbitControls(camera, canvas)
    this.controls.rotateSpeed = 0.72
    this.controls.minDistance = 0.001
    this.controls.maxDistance = 1e9
    this.controls.minZoom = 1e-5
    this.controls.maxZoom = 1e5
    this.controls.addEventListener('change', this.changed)
    canvas.addEventListener('keydown', this.keydown)
    try {
      const saved: CameraState = JSON.parse(localStorage.getItem(this.storageKey) ?? 'null')
      const valid = (v: Vec3) => Array.isArray(v) && v.length === 3 && v.every(Number.isFinite)
      if (
        saved &&
        valid(saved.target) &&
        valid(saved.position) &&
        new Vector3(...saved.position).distanceTo(new Vector3(...saved.target)) >= 0.001
      ) {
        this.apply(saved)
      }
    } catch {
      /* Storage can be unavailable in private mode. */
    }
    this.project()
  }

  private state(): CameraState {
    return {
      target: this.target.toArray(),
      position: this.direction.multiplyScalar(this.distance).add(this.target).toArray(),
    }
  }

  private save = () => {
    try {
      localStorage.setItem(this.storageKey, JSON.stringify(this.state()))
    } catch {
      /* optional */
    }
    this.saveTimer = undefined
  }

  emit() {
    this.onChange(this.state(), this.camera.quaternion.toArray())
  }

  private changed = () => {
    if (this.applying) return
    this.project()
    this.emit()
    if (!this.hasPose) return
    clearTimeout(this.saveTimer)
    this.saveTimer = setTimeout(this.save, 150)
  }

  // Update the frustum alone on resize. Never orbit or re-fit here.
  project() {
    const camera = this.camera
    camera.far = Math.max(this.distance, this.controls.getDistance()) * 250
    if (camera instanceof PerspectiveCamera) {
      camera.aspect = this.aspect
      camera.near = this.distance / 200
      camera.fov = (Math.atan(this.tangent) * 360) / Math.PI
    } else {
      camera.near = -camera.far
      camera.top = this.tangent * this.controls.getDistance()
      camera.right = camera.top * this.aspect
      camera.bottom = -camera.top
      camera.left = -camera.right
    }
    camera.updateProjectionMatrix()
  }

  apply(state: CameraState) {
    this.applying = true
    this.camera.zoom = 1
    this.camera.position.fromArray(state.position)
    this.target.fromArray(state.target)
    this.controls.update()
    this.project()
    this.hasPose = true
    this.applying = false
  }

  setOrtho(ortho: boolean) {
    if (ortho === this.camera instanceof OrthographicCamera) return
    const state = this.state()
    const previousPose = this.hasPose
    this.controls.object = ortho ? new OrthographicCamera() : new PerspectiveCamera()
    this.apply(state)
    this.hasPose = previousPose
  }

  view(index: number) {
    const dir = directions[index - 1]
    if (!dir) return
    const radius = this.controls.getDistance()
    this.camera.position.fromArray(dir).setLength(radius).add(this.target)
    this.controls.update()
  }

  fit(meshes: Mesh[], firstOnly = false) {
    if (!meshes.length || (firstOnly && this.hasPose)) return
    // Fit the actual silhouette. For each vertex the frustum imposes
    // |x - targetX| <= slope * (distance - z), and likewise for y.
    // Intersect those intervals to find the nearest centred camera.
    const inverse = this.camera.quaternion.clone().invert()
    const sx = this.tangent * this.aspect * 0.72
    const sy = this.tangent * 0.73
    const perspective = this.camera instanceof PerspectiveCamera
    const point = new Vector3()
    let left = Infinity,
      right = -Infinity,
      bottom = Infinity,
      top = -Infinity
    let near = -Infinity,
      far = Infinity
    for (const mesh of meshes) {
      mesh.updateWorldMatrix(true, false)
      const positions = mesh.geometry.getAttribute('position')
      for (let i = 0; i < positions.count; i++) {
        point.fromBufferAttribute(positions, i).applyMatrix4(mesh.matrixWorld).applyQuaternion(inverse)
        const z = perspective ? point.z : 0
        left = Math.min(left, point.x - sx * z)
        right = Math.max(right, point.x + sx * z)
        bottom = Math.min(bottom, point.y - sy * z)
        top = Math.max(top, point.y + sy * z)
        near = Math.max(near, point.z)
        far = Math.min(far, point.z)
      }
    }
    if (!Number.isFinite(near)) return
    const centre = (near + far) / 2
    const distance = Math.max((right - left) / (2 * sx), (top - bottom) / (2 * sy))
    const offset = Math.max(0.01, distance - (perspective ? centre : 0), (near - centre) * 1.05)
    const target = new Vector3((left + right) / 2, (bottom + top) / 2, centre).applyQuaternion(
      this.camera.quaternion,
    )
    this.apply({
      target: target.toArray(),
      position: this.direction.multiplyScalar(offset).add(target).toArray(),
    })
    this.changed()
  }

  private keydown = (event: KeyboardEvent) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return
    const controls = this.controls
    const angle = Math.PI / 24
    switch (event.key === '+' || event.key === '-' ? event.key : event.shiftKey && event.key.toLowerCase()) {
      case 'arrowleft':
        controls.rotateLeft(angle)
        break
      case 'arrowright':
        controls.rotateLeft(-angle)
        break
      case 'arrowup':
        controls.rotateUp(angle)
        break
      case 'arrowdown':
        controls.rotateUp(-angle)
        break
      case 'a':
        controls.pan(-24, 0)
        break
      case 'd':
        controls.pan(24, 0)
        break
      case 'w':
        controls.pan(0, -24)
        break
      case 's':
        controls.pan(0, 24)
        break
      case '+':
        controls.dollyIn(0.86)
        break
      case '-':
        controls.dollyOut(0.86)
        break
      default:
        return
    }
    event.preventDefault()
    event.stopPropagation()
  }

  dispose() {
    clearTimeout(this.saveTimer)
    if (this.saveTimer) this.save()
    this.canvas.removeEventListener('keydown', this.keydown)
    this.controls.dispose()
  }
}
