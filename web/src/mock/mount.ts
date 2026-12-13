import {
  BufferGeometry,
  Float32BufferAttribute,
  Mesh,
  MeshStandardMaterial,
  ShapeUtils,
  Vector2,
  Vector3,
} from 'three'
import { GLTFExporter } from 'three/addons/exporters/GLTFExporter.js'
import { toCreasedNormals } from 'three/addons/utils/BufferGeometryUtils.js'
import type { Part } from '../types'

// Cross sections are counterclockwise in the machining plane. The same profile
// operation makes an outside wall, a counterbored slot or a stepped brass sleeve.
type Loop = { points: Vector2[]; depth: number }
type Outline = (radius: number) => Vector2[]
type Point2 = [depth: number, radius: number]
type Profile = Point2[]
type Point = [number, number, number]
type Orient = (u: number, v: number, depth: number) => Point

const pi = Math.PI
function arc(x: number, y: number, r: number, start: number, end: number, segments = 16) {
  return Array.from({ length: segments + 1 }, (_, i) => {
    const t = start + ((end - start) * i) / segments
    return new Vector2(x + r * Math.cos(t), y + r * Math.sin(t))
  })
}

const slot =
  (x: number, y: number, travel = 0): Outline =>
  (r) =>
    travel === 0
      ? arc(x, y, r, 0, 2 * pi, 64).slice(0, -1)
      : [...arc(x + travel, y, r, -pi / 2, pi / 2, 28), ...arc(x - travel, y, r, pi / 2, (3 * pi) / 2, 28)]

const panel =
  (bottom: number, top: number, lower: number, upper: number): Outline =>
  (offset) => [
    ...arc(48 - lower, bottom + lower, lower + offset, -pi / 2, 0),
    ...arc(48 - upper, top - upper, upper + offset, 0, pi / 2),
    ...arc(-48 + upper, top - upper, upper + offset, pi / 2, pi),
    ...arc(-48 + lower, bottom + lower, lower + offset, pi, 1.5 * pi),
  ]

const triangle =
  (left: number, right: number, bottom: number, top: number): Outline =>
  (r) => {
    const angle = pi - Math.atan2(right - left, top - bottom)
    return [
      ...arc(right, bottom, r, -pi / 2, 0),
      ...arc(right, top, r, 0, angle),
      ...arc(left, bottom, r, angle, 1.5 * pi),
    ]
  }

function sweep(outline: Outline, profile: Profile): Loop[] {
  return profile.map(([depth, radius]) => ({ points: outline(radius), depth }))
}

// Roll both exposed edges of an 8 mm plate through a quarter circle.
function roundEdges(radius: number): Profile {
  if (!radius)
    return [
      [0, 0],
      [8, 0],
    ]
  const lip = arc(radius, -radius, radius, pi / 2, pi, 7).reverse()
  return [...lip.map<Point2>((p) => [p.x, p.y]), ...lip.reverse().map<Point2>((p) => [8 - p.x, p.y])]
}

function solid(vertices: number[], orient: Orient, outer: Loop[], holes: Loop[][]) {
  for (const section of [outer, ...holes]) {
    for (let k = 1; k < section.length; k++) {
      const prev = section[k - 1],
        next = section[k]
      const lo = prev.points.map((p) => orient(p.x, p.y, prev.depth))
      const hi = next.points.map((p) => orient(p.x, p.y, next.depth))
      for (let i = 0; i < lo.length; i++) {
        const j = (i + 1) % lo.length
        if (section === outer) vertices.push(...lo[i], ...lo[j], ...hi[j], ...lo[i], ...hi[j], ...hi[i])
        else vertices.push(...lo[i], ...hi[j], ...lo[j], ...lo[i], ...hi[i], ...hi[j])
      }
    }
  }

  for (const top of [false, true]) {
    const [outline, ...cuts] = [outer, ...holes].map((loops) => loops[top ? loops.length - 1 : 0])
    const faces = ShapeUtils.triangulateShape(
      outline.points,
      cuts.map((loop) => loop.points),
    )
    const points = [outline, ...cuts].flatMap(({ points, depth }) => points.map((p) => orient(p.x, p.y, depth)))
    for (const [a, b, c] of faces) vertices.push(...points[a], ...points[top ? b : c], ...points[top ? c : b])
  }
}

const upright: Orient = (x, z, depth) => [x, 32 - depth, z]
const pattern = (half: number, low: number, high: number) =>
  [-half, half].flatMap((x) => [low, high].map((y) => [x, y] as const))
const bolts = pattern(15.5, 23.5, 54.5)

export function bracket(stage: number) {
  const vertices: number[] = []
  const corners = stage >= 2 ? 7 : 0.1
  const rolled = roundEdges(stage >= 13 ? 1.2 : 0)
  const feet =
    stage >= 3
      ? pattern(22, -16, 10).map(([x, y]) =>
          sweep(
            slot(x, y, stage >= 4 && y < 0 ? 4.5 : 0),
            stage < 5
              ? [
                  [0, 3.3],
                  [8, 3.3],
                ]
              : [
                  [0, 3.3],
                  [5, 3.3],
                  [5, 6],
                  [7.6, 6],
                  [8, 6.4],
                ],
          ),
        )
      : []
  solid(vertices, (x, y, z) => [x, y, z], sweep(panel(-32, 32, corners, 1.5), rolled), feet)
  if (stage < 6) return vertices

  const holes: Loop[][] = []
  if (stage >= 7)
    holes.push(
      sweep(
        slot(0, 39),
        stage < 14
          ? [
              [0, 11.5],
              [8, 11.5],
            ]
          : [
              [0, 11.5],
              [5.5, 11.5],
              [6, 12],
              [6, 16],
              [7.5, 16],
              [8, 16.5],
            ],
      ),
    )
  if (stage >= 9) {
    for (const [x, z] of bolts)
      holes.push(
        sweep(slot(x, z), [
          [0, 3],
          [8, 3],
        ]),
      )
  }
  solid(vertices, upright, sweep(panel(8, 68, 1.5, 9), rolled), holes)
  return vertices
}

export function gussets(stage: number) {
  const vertices: number[] = []
  const shape = sweep(
    triangle(-23, 21, 11, 57),
    roundEdges(stage >= 13 ? 1.2 : 0).map(([d, r]) => [d, r + 3]),
  )
  const cut = sweep(triangle(-6, 13, 19, 38), [
    [0, 4.1],
    [0.6, 3.5],
    [7.4, 3.5],
    [8, 4.1],
  ])
  for (const x of [-39, 39]) {
    solid(vertices, (y, z, d) => [x + d - 4, y, z], shape, stage >= 12 ? [cut] : [])
  }
  return vertices
}

export function inserts(flange: number) {
  const vertices: number[] = []
  for (const [x, z] of bolts) {
    const shape = slot(x, z)
    solid(
      vertices,
      upright,
      sweep(shape, [
        [0.5, 2.6],
        [0.8, 2.96],
        [8.02, 2.96],
        [8.02, flange],
        [9.3, flange],
        [9.65, flange - 0.35],
      ]),
      [
        sweep(shape, [
          [0.5, 1.65],
          [9.15, 1.65],
          [9.65, 2.15],
        ]),
      ],
    )
  }
  return vertices
}

export async function digest(bytes: BufferSource) {
  const hash = await crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(hash), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

async function exportGlb(geometry: BufferGeometry): Promise<ArrayBuffer> {
  const mesh = new Mesh(toCreasedNormals(geometry, pi / 6), new MeshStandardMaterial())
  try {
    return (await new GLTFExporter().parseAsync(mesh, { binary: true })) as ArrayBuffer
  } finally {
    mesh.geometry.dispose()
    mesh.material.dispose()
  }
}

// Derive stats from the same triangles the user will inspect. GLB export waits
// until a blob is actually requested, including for intermediate build steps.
export async function asset(vertices: number[], name: string, entry: string, color: string) {
  const geometry = new BufferGeometry()
  const pos = new Float32BufferAttribute(vertices, 3)
  geometry.setAttribute('position', pos)
  geometry.computeBoundingBox()
  const { min, max } = geometry.boundingBox!
  const a = new Vector3(),
    b = new Vector3(),
    c = new Vector3()
  let volume = 0
  for (let i = 0; i < pos.count; i += 3) {
    a.fromBufferAttribute(pos, i)
    b.fromBufferAttribute(pos, i + 1)
    c.fromBufferAttribute(pos, i + 2)
    volume += a.dot(b.cross(c)) / 6
  }
  const hash = await digest(pos.array.buffer as ArrayBuffer)
  const part: Part = {
    name,
    entry,
    hash,
    color,
    changed: false,
    stale: false,
    url: `/api/blobs/${hash}.glb`,
    stats: {
      triangles: pos.count / 3,
      bbox_mm: { min: min.toArray(), max: max.toArray() },
      volume_mm3: Math.round(volume * 10) / 10,
      watertight: true,
    },
  }
  let glb: Promise<ArrayBuffer> | undefined
  return { part, binary: () => (glb ??= exportGlb(geometry)) }
}
