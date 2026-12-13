import {
  Box3,
  Color,
  DirectionalLight,
  DoubleSide,
  HemisphereLight,
  Mesh,
  PlaneGeometry,
  ShaderMaterial,
  ShadowMaterial,
  Vector3,
  type Group,
  type Scene,
} from 'three'
import type { BBox } from '../types'
import type { CameraRig } from './camera'

// Derivatives keep lines thin as they recede towards the horizon. Compute in
// authored XY coordinates so the origin stays fixed when the camera pans.
function draftingGrid() {
  return new ShaderMaterial({
    transparent: true,
    depthWrite: false,
    side: DoubleSide,
    forceSinglePass: true,
    uniforms: {
      stepMM: { value: 10 },
      dpi: { value: 1 },
      focus: { value: new Vector3() },
      span: { value: 200 },
      ink: { value: new Color() },
      x: { value: new Color() },
      y: { value: new Color() },
    },
    vertexShader: `
      varying vec2 point;
      void main() {
        vec4 world = modelMatrix * vec4(position, 1.0);
        point = vec2(world.x, -world.z);
        gl_Position = projectionMatrix * viewMatrix * world;
      }
    `,
    fragmentShader: `
      varying vec2 point;
      uniform float stepMM, dpi, span;
      uniform vec3 focus, ink, x, y;

      float grid(vec2 uv) {
        vec2 w = max(fwidth(uv), vec2(.00001));
        vec2 dist = abs(fract(uv - .5) - .5) / w;
        vec2 line = clamp(.5 + .4 * dpi - dist, 0., 1.) * (1. - smoothstep(.1, .5, w));
        return max(line.x, line.y);
      }

      void main() {
        vec2 axes = clamp(.5 + .58 * dpi - abs(point) / max(fwidth(point), vec2(.00001)), 0., 1.);
        vec3 tint = mix(mix(ink, y, axes.x), x, axes.y);
        float lines = max(grid(point / stepMM) * .12, grid(point / (stepMM * 5.)) * .24);
        float strength = max(lines, max(axes.x, axes.y) * .45);
        float fade = 1. - smoothstep(.28, 1.6, length(point - focus.xy) / span);
        gl_FragColor = vec4(tint, strength * fade);
        #include <colorspace_fragment>
      }
    `,
  })
}

export class Studio {
  private key = new DirectionalLight(0xfff8ed, 2.6)
  private grid = new Mesh(new PlaneGeometry(1, 1), draftingGrid())
  private floor = new Mesh(this.grid.geometry, new ShadowMaterial({ opacity: 0.29, depthWrite: false }))
  private background = new Color()
  readonly accent = new Color()

  constructor(scene: Scene, root: Group) {
    const rim = new DirectionalLight(0xd8e7ff, 0.82)
    rim.position.set(0.92, 0.39, -0.67)
    this.key.castShadow = true
    this.key.shadow.mapSize.set(1024, 1024)
    this.key.shadow.radius = 5
    this.key.shadow.intensity = 0.55
    this.key.shadow.bias = -0.00025
    this.floor.receiveShadow = true
    this.grid.renderOrder = -2
    this.floor.renderOrder = -1
    scene.background = this.background
    scene.add(new HemisphereLight(0xf8fbff, 0xa9b5cb, 1.3), rim, this.key, this.key.target)
    root.add(this.grid, this.floor)
    this.frame(null)
  }

  theme(canvas: HTMLCanvasElement) {
    const style = getComputedStyle(canvas)
    const color = (token: string) => style.getPropertyValue('--' + token).trim()
    this.background.set(color('scene'))
    this.accent.set(color('accent'))
    const { ink, x, y } = this.grid.material.uniforms
    ink.value.set(color('subtle'))
    x.value.set(color('x'))
    y.value.set(color('y'))
  }

  frame(bounds: BBox | null) {
    const box = bounds && new Box3(new Vector3(...bounds.min), new Vector3(...bounds.max))
    const radius = Math.max(0.001, box ? box.getSize(new Vector3()).length() * 0.58 : 100)
    const centre = box?.getCenter(new Vector3()) ?? new Vector3()
    this.floor.visible = !!box && box.min.z >= -radius * 0.001
    this.floor.scale.setScalar(4 * radius)
    this.floor.position.set(centre.x, centre.y, -0.0001 * radius)
    this.key.target.position.set(centre.x, centre.z, -centre.y)
    this.key.position
      .set(-0.67, 1, 0.76)
      .setLength(3 * radius)
      .add(this.key.target.position)
    const shadow = this.key.shadow
    shadow.normalBias = radius * 0.002
    const camera = shadow.camera
    camera.left = camera.bottom = -radius
    camera.right = camera.top = radius
    camera.near = radius
    camera.far = 6 * radius
    camera.updateProjectionMatrix()
  }

  update(rig: CameraRig, visible: boolean, dpi: number) {
    this.grid.visible = visible
    if (!visible) return
    const { target, mmPerPixel } = rig
    const uniforms = this.grid.material.uniforms
    const step = Math.log10(mmPerPixel * 20)
    const decade = 10 ** Math.floor(step)
    const unit = 10 ** (step - Math.floor(step))
    uniforms.stepMM.value = decade * (unit < 1.4 ? 1 : unit < 3.2 ? 2 : unit < 7 ? 5 : 10)
    uniforms.dpi.value = dpi
    uniforms.span.value = rig.distance * 0.8
    this.grid.position.set(target.x, -target.z, 0)
    this.grid.scale.setScalar(4 * uniforms.span.value)
    uniforms.focus.value.copy(this.grid.position)
  }

  dispose() {
    this.key.shadow.dispose()
    this.grid.geometry.dispose()
    this.grid.material.dispose()
    this.floor.material.dispose()
  }
}
