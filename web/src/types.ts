export type Vec3 = [number, number, number]
export type BBox = { min: Vec3; max: Vec3 }
export interface Part {
  name: string
  entry: string
  hash: string
  url: string
  color: string | null
  changed: boolean
  stale: boolean
  stats: {
    triangles: number
    bbox_mm: BBox
    volume_mm3: number | null
    watertight: boolean
  }
}
export interface Step {
  index: number
  label: string
  entry: string
  parts: Part[]
}
export interface Commit {
  sha: string
  subject: string
  author: string
  date: string
}
export interface Trigger {
  kind: 'initial' | 'file' | 'manual' | 'demo' | 'git'
  files: string[]
  commit: Commit | null
}
export interface SnapshotSummary {
  seq: number
  created_at: string
  status: 'ok' | 'error'
  duration_ms: number
  trigger: Trigger
  geometry_changed: boolean
  part_count: number
  changed_parts: string[]
  step_count: number
  note: string | null
  error_summary: string | null
  diffstat: { added: number; removed: number }
}
export interface FileInfo {
  path: string
  status: 'added' | 'modified' | 'deleted' | 'unchanged'
  hash: string
}
export interface Note {
  at: string
  author: string
  text: string
}
export interface BuildError {
  type: string
  message: string
  entry: string
  file: string | null
  line: number | null
  traceback: string
}
export interface Snapshot extends SnapshotSummary {
  parts: Part[]
  steps: Step[]
  files: FileInfo[]
  notes: Note[]
  error: BuildError | null
}
export interface Build {
  build_id: string
  started_at: string
  entries: string[]
  files: string[]
}
export interface Session {
  contract: 1
  app_version: string
  project: string
  root: string
  read_only: boolean
  status: 'idle' | 'building'
  build: Build | null
  watching: string[]
  entries: string[]
  latest_seq: number
  units: 'mm'
  up_axis: '+Z'
}
export interface DiffFile {
  path: string
  status: FileInfo['status']
  added: number
  removed: number
  unified: string
}
export interface Diff {
  from: number | null
  to: number
  files: DiffFile[]
}
export interface LogLine {
  entry: string
  stream: 'stdout' | 'stderr'
  line: string
}
export interface Transport {
  fetch(path: string, init?: RequestInit): Promise<Response>
  events(onEvent: (name: string, data: unknown) => void, onError: () => void): () => void
}
export interface Api {
  snapshot(seq: number): Promise<Snapshot>
  diff(seq: number, against?: number): Promise<Diff>
  source(seq: number, path: string): Promise<string>
  log(seq: number): Promise<string>
  blob(url: string): Promise<ArrayBuffer>
  rebuild(entries?: string[]): Promise<{ queued: boolean }>
  note(text: string, author: string): Promise<{ attached_to: 'next' }>
}

const palette = ['#acc3d4', '#deaa66', '#82b5aa', '#c79581', '#b7afcd', '#c4cdce']
export function partColor(part: Part): string {
  let hash = 0
  for (const ch of part.name) hash = (Math.imul(hash, 31) + ch.charCodeAt(0)) | 0
  return part.color ?? palette[(hash >>> 0) % palette.length]
}

export function bounds(parts: Part[]): BBox | null {
  if (!parts.length) return null
  const box: BBox = { min: [Infinity, Infinity, Infinity], max: [-Infinity, -Infinity, -Infinity] }
  for (const {
    stats: { bbox_mm },
  } of parts) {
    for (let i = 0; i < 3; i++) {
      box.min[i] = Math.min(box.min[i], bbox_mm.min[i])
      box.max[i] = Math.max(box.max[i], bbox_mm.max[i])
    }
  }
  return box
}
export const dimensions = (box: BBox) => box.max.map((n, i) => +(n - box.min[i]).toFixed(2)).join(' × ') + ' mm'
export const time = (iso: string) => new Date(iso).toTimeString().slice(0, 8)
