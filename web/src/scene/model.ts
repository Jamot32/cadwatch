import {
  BackSide,
  BufferGeometry,
  Color,
  DoubleSide,
  EdgesGeometry,
  FrontSide,
  Group,
  LineDashedMaterial,
  LineSegments,
  Material,
  Mesh,
  MeshStandardMaterial,
  Plane,
  ShaderMaterial,
  Texture,
  Vector2,
  type Matrix4,
} from 'three'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { toCreasedNormals } from 'three/addons/utils/BufferGeometryUtils.js'
import { partColor, type Part } from '../types'
import type { SceneOptions } from './index'

interface Solid {
  matrix: Matrix4
  surface: BufferGeometry
  edges: EdgesGeometry
}

const gltf = new GLTFLoader()
const buffers = (g: BufferGeometry) =>
  Object.values(g.attributes).reduce((n, attr) => n + attr.array.byteLength, g.index?.array.byteLength ?? 0)

// GLBs may contain several nested objects. Keep their transforms in CAD space
// and share both triangle and feature-edge buffers across replays.
export async function decode(bytes: ArrayBuffer) {
  const { scene } = await gltf.parseAsync(bytes, '')
  const solids: Solid[] = []
  scene.updateMatrixWorld()
  scene.traverse((node) => {
    if (!(node instanceof Mesh)) return
    const geometry: BufferGeometry = node.geometry
    const surface = geometry.hasAttribute('normal') ? geometry : toCreasedNormals(geometry, Math.PI / 6)
    const edges = new EdgesGeometry(surface, 20)
    const lines = new LineSegments(edges, new LineDashedMaterial())
    lines.computeLineDistances()
    lines.material.dispose()
    solids.push({ matrix: node.matrixWorld.clone(), surface, edges })
    const materials: Material[] = Array.isArray(node.material) ? node.material : [node.material]
    for (const material of materials) {
      for (const prop of Object.values(material)) {
        if (prop instanceof Texture) {
          prop.dispose()
          prop.image?.close?.()
        }
      }
      material.dispose()
    }
    if (geometry !== surface) geometry.dispose()
  })
  if (!solids.length) throw new Error('No mesh found in model')
  return {
    solids,
    bytes: solids.reduce((total, s) => total + buffers(s.surface) + buffers(s.edges), 0),
    dispose: () =>
      solids.forEach(({ surface, edges }) => {
        surface.dispose()
        edges.dispose()
      }),
  }
}

// A small screen-space shell keeps rounded silhouettes legible even when
// no edge on the perimeter exceeds the 20 degree feature threshold.
function silhouette(stale: boolean) {
  return new ShaderMaterial({
    clipping: true,
    transparent: true,
    depthWrite: false,
    side: BackSide,
    uniforms: {
      color: { value: new Color() },
      scale: { value: new Vector2() },
      opacity: { value: 1 },
      dash: { value: stale ? 8 : 0 },
    },
    vertexShader: `
      #include <clipping_planes_pars_vertex>
      uniform vec2 scale;
      varying vec2 direction;
      void main() {
        vec4 mvPosition = modelViewMatrix * vec4(position, 1.);
        direction = normalize(normalMatrix * normal).xy;
        gl_Position = projectionMatrix * mvPosition;
        gl_Position.xy += direction * scale * gl_Position.w;
        #include <clipping_planes_vertex>
      }
    `,
    fragmentShader: `
      #include <clipping_planes_pars_fragment>
      uniform vec3 color;
      uniform float opacity, dash;
      varying vec2 direction;
      void main() {
        #include <clipping_planes_fragment>
        float at = abs(direction.x) > abs(direction.y) ? gl_FragCoord.y : gl_FragCoord.x;
        if (dash > 0. && mod(at, dash) > dash * .55) discard;
        gl_FragColor = vec4(color, opacity);
        #include <colorspace_fragment>
      }
    `,
  })
}

export class DisplayPart extends Group {
  readonly pickable: Mesh[] = []
  private surface: MeshStandardMaterial
  private line = new LineDashedMaterial({ transparent: true, depthWrite: false })
  private shell: ShaderMaterial

  constructor(
    readonly part: Part,
    solids: Solid[],
    readonly ghost: boolean,
  ) {
    super()
    this.surface = new MeshStandardMaterial({
      color: ghost ? 0xb6bbc1 : partColor(part),
      roughness: 0.8,
      metalness: 0,
      polygonOffset: true,
      polygonOffsetFactor: ghost ? 2 : 1,
      polygonOffsetUnits: ghost ? 2 : 1,
      forceSinglePass: true,
      clipShadows: true,
    })
    this.shell = silhouette(part.stale)
    for (const { matrix, surface, edges } of solids) {
      const mesh = new Mesh(surface, this.surface)
      const lines = new LineSegments(edges, this.line)
      const outline = new Mesh(surface, this.shell)
      mesh.applyMatrix4(matrix)
      lines.renderOrder = 2
      outline.renderOrder = 1
      mesh.castShadow = mesh.receiveShadow = !ghost && !part.stale
      mesh.add(lines, outline)
      this.add(mesh)
      if (!ghost) this.pickable.push(mesh)
    }
  }

  configure(options: SceneOptions, plane: Plane | null) {
    this.surface.wireframe = options.wireframe && !this.ghost
    const side = plane || options.wireframe ? DoubleSide : FrontSide
    if (this.surface.side !== side) {
      this.surface.side = side
      this.surface.needsUpdate = true
    }
    for (const material of [this.surface, this.line, this.shell]) {
      const clipping = material.clippingPlanes != null
      material.clippingPlanes = plane ? [plane] : null
      if (clipping !== !!plane) material.needsUpdate = true
    }
  }

  style(
    options: SceneOptions,
    canvas: HTMLCanvasElement,
    accent: Color,
    mmPerPixel: number,
    selected: string | null,
    highlight: number,
    fade: number,
  ) {
    const stale = this.part.stale && !this.ghost
    const signal = this.ghost ? 0 : this.part.name === selected ? 1 : this.part.changed ? highlight : 0
    const opacity = this.ghost ? 0.22 : stale ? 0.4 : 1
    this.surface.opacity = opacity * fade
    if (this.surface.transparent !== this.surface.opacity < 1) {
      this.surface.transparent = this.surface.opacity < 1
      this.surface.needsUpdate = true
    }
    this.surface.depthWrite = !this.ghost

    const edge = options.edges && !options.wireframe ? (this.ghost ? 0.2 : 0.36) : 0
    this.line.color
      .set(stale ? (options.light ? 0x43505e : 0xc2d0de) : this.ghost ? 0xafb4bb : 0x0c1621)
      .lerp(accent, signal)
    this.line.opacity = (stale ? 0.85 : edge + (1 - edge) * signal) * fade
    this.line.dashSize = 5 * mmPerPixel
    this.line.gapSize = stale ? 3 * mmPerPixel : 0
    this.line.visible = this.line.opacity > 0

    this.shell.visible = !options.wireframe && (stale || signal > 0)
    if (!this.shell.visible) return
    const u = this.shell.uniforms
    u.scale.value.set(3.5 / canvas.clientWidth, 3.5 / canvas.clientHeight)
    u.dash.value = stale ? (8 * canvas.width) / canvas.clientWidth : 0
    u.color.value.copy(stale ? this.line.color : accent)
    u.opacity.value = (stale ? 0.9 : signal) * fade
  }

  dispose() {
    this.removeFromParent()
    this.surface.dispose()
    this.shell.dispose()
    this.line.dispose()
  }
}
