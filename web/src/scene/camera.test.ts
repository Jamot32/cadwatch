import { afterEach, expect, it, vi } from 'vitest'
import { BoxGeometry, Mesh, Vector3 } from 'three'
import { CameraRig } from './camera'

const canvas = () =>
  Object.assign(new EventTarget(), {
    style: {},
    clientWidth: 1024,
    clientHeight: 680,
    ownerDocument: new EventTarget(),
  }) as unknown as HTMLCanvasElement

afterEach(() => vi.unstubAllGlobals())

it('fits transformed vertices once and keeps the same camera across later model swaps', () => {
  const rig = new CameraRig(canvas(), 'test', vi.fn())
  const mesh = new Mesh(new BoxGeometry(96, 64, 68))
  mesh.rotation.x = -Math.PI / 2
  mesh.position.set(40, 34, -20)
  rig.fit([mesh], true)
  rig.camera.updateMatrixWorld()
  const pos = mesh.geometry.getAttribute('position')
  const points = Array.from({ length: pos.count }, (_, i) =>
    new Vector3().fromBufferAttribute(pos, i).applyMatrix4(mesh.matrixWorld).project(rig.camera),
  )
  const extent = Math.max(...points.flatMap((v) => [Math.abs(v.x), Math.abs(v.y)]))
  expect(extent).toBeGreaterThanOrEqual(0.71)
  expect(extent).toBeLessThanOrEqual(0.74)
  const initial = rig.camera.position.clone()
  mesh.position.x += 40
  rig.fit([mesh], true)
  expect(rig.camera.position.equals(initial)).toBe(true)
  rig.fit([mesh])
  expect(rig.camera.position.x - initial.x).toBeCloseTo(40)
  rig.dispose()
})

it('keeps scale when switching projection and syncs without echoing changes', () => {
  const changed = vi.fn()
  const rig = new CameraRig(canvas(), 'test', changed)
  rig.apply({ position: [10, 20, 300], target: [10, 20, 0] })
  const scale = rig.mmPerPixel
  rig.setOrtho(true)
  expect(changed).not.toHaveBeenCalled()
  expect(rig.mmPerPixel).toBeCloseTo(scale)
  rig.view(5)
  expect(changed).toHaveBeenCalledOnce()
  expect(rig.camera.getWorldDirection(new Vector3()).y).toBeCloseTo(-1)
  rig.dispose()
})

it('restores each project pose independently across sessions', () => {
  const snapshots = new Map()
  vi.stubGlobal('localStorage', {
    getItem: snapshots.get.bind(snapshots),
    setItem: snapshots.set.bind(snapshots),
  })
  const first = new CameraRig(canvas(), 'a', vi.fn())
  first.fit([new Mesh(new BoxGeometry())])
  first.view(1)
  const position = first.camera.position.clone()
  first.dispose()
  for (const name of ['a', 'b']) {
    const rig = new CameraRig(canvas(), name, vi.fn())
    expect(rig.camera.position.distanceTo(position) < 0.001).toBe(name === 'a')
    rig.dispose()
  }
})

it('preserves the orbit radius for all seven standard views with a translated target', () => {
  const rig = new CameraRig(canvas(), 'test', vi.fn())
  rig.apply({ position: [10, 30, 300], target: [10, 30, 0] })
  const scale = rig.mmPerPixel
  for (const ortho of [false, true]) {
    rig.setOrtho(ortho)
    for (let index = 1; index <= 7; index++) {
      rig.view(index)
      expect(rig.mmPerPixel).toBeCloseTo(scale)
    }
  }
  rig.dispose()
})
