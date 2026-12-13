import type { Api, DiffFile, Snapshot } from '../types'

export interface Line {
  kind: 'added' | 'removed' | 'same' | 'header'
  text: string
  before?: number
  after?: number
}

export function parseDiff(unified: string): Line[] {
  const lines: Line[] = []
  let before = 0,
    after = 0,
    inHunk = false
  for (const raw of unified.split(/\r?\n/)) {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(raw)
    if (hunk) {
      inHunk = true
      before = Number(hunk[1])
      after = Number(hunk[2])
      lines.push({ kind: 'header', text: raw })
      continue
    }
    // Skip file headers, but keep source lines beginning with --- or +++.
    if (!inHunk) continue
    const text = raw.slice(1)
    switch (raw[0]) {
      case '-':
        lines.push({ kind: 'removed', before: before++, text })
        break
      case '+':
        lines.push({ kind: 'added', after: after++, text })
        break
      case ' ':
        lines.push({ kind: 'same', before: before++, after: after++, text })
        break
      case '\\':
        lines.push({ kind: 'header', text: raw })
        break
    }
  }
  return lines
}

export type Pair = [Line | undefined, Line | undefined]

/** Line up replacements within a run. Never align across a context line or hunk. */
export function splitDiff(lines: Line[]): Pair[] {
  const pairs: Pair[] = []
  for (let i = 0; i < lines.length;) {
    const line = lines[i]
    if (line.kind === 'same' || line.kind === 'header') {
      pairs.push([line, line])
      i++
      continue
    }
    const old: Line[] = [],
      next: Line[] = []
    while (lines[i]?.kind === 'removed') old.push(lines[i++])
    while (lines[i]?.kind === 'added') next.push(lines[i++])
    for (let j = 0; j < Math.max(old.length, next.length); j++) pairs.push([old[j], next[j]])
  }
  return pairs
}

export interface Change {
  file: DiffFile
  lines: Line[]
  errorLine?: number
}

export async function changes(api: Api, snapshot: Snapshot): Promise<Change[]> {
  const { files } = await api.diff(snapshot.seq)
  const result: Change[] = files.map((file) => ({ file, lines: parseDiff(file.unified) }))
  const error = snapshot.error
  if (!error?.file || !error.line) return result

  const filePath = error.file.replaceAll('\\', '/')
  const paths = snapshot.files.map((f) => f.path)
  const path =
    paths.find((p) => p === filePath) ??
    paths.filter((p) => filePath.endsWith('/' + p)).sort((a, b) => b.length - a.length)[0] ??
    filePath
  let target = result.find((change) => change.file.path === path)
  if (!target) {
    target = { file: { path, status: 'unchanged', added: 0, removed: 0, unified: '' }, lines: [] }
    result.unshift(target)
  }
  const number = error.line
  target.errorLine = number
  if (!target.lines.some((l) => l.after === number)) {
    // The traceback can point outside a changed hunk, even into an unchanged file.
    const context: Line[] = [{ kind: 'header', text: 'Source at failure' }]
    const text = await api.source(snapshot.seq, path).catch(() => '')
    const source = text.split(/\r?\n/)
    if (text && number <= source.length) {
      for (let n = Math.max(1, number - 2); n <= Math.min(source.length, number + 2); n++)
        context.push({ kind: 'same', after: n, text: source[n - 1] })
    } else {
      context.push({ kind: 'same', after: number, text: 'Source unavailable' })
    }
    target.lines.unshift(...context)
  }
  return result
}
