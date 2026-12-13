import type { BuildError, Note, Part, Session, Snapshot, SnapshotSummary, Transport } from '../types'
import { asset, bracket, digest, gussets, inserts } from './mount'
import { diff, entry, source } from './script'
import { page } from './http'
export { createFixtures } from './fixtures'

const story = [
  ['Size the base plate', 'Starting with an 8 mm plate to match the stock on hand.'],
  ['Round the front corners'],
  ['Drill mounting holes'],
  ['Slot the front mounts', 'Slotted the front pair so the belt tension can be adjusted.'],
  ['Counterbore the mounting holes'],
  ['Add the motor plate', 'The upright clears the motor body by 8 mm.'],
  ['Cut the shaft opening'],
  ['Lay out the NEMA 17 bolt pattern'],
  ['Define the missing hole diameter', 'Fixed the drill diameter and checked the 31 mm bolt spacing.'],
  ['Extract the bolt pitch constant'],
  ['Brace the upright', 'Added a rib on each side to keep the motor face square under load.'],
  ['Lighten the ribs'],
  ['Soften the exposed edges', 'Rounded the exposed edges with a 1.2 mm fillet.'],
  ['Recess the motor boss'],
  [
    'Fit four brass inserts',
    'Added brass inserts so the motor can be removed without wearing out the threads.',
  ],
]
const flangeSizes = [4.5, 4.2, 4.8]
const iso = (ms = Date.now()) => new Date(ms).toISOString()
const entries = [entry]
const missing = () => Response.json({ error: 'not_found', message: 'Not found' }, { status: 404 })

function errorAt(text: string): BuildError {
  const line = text.split('\n').findIndex((s) => s.includes('hole_d /')) + 1
  const message = "name 'hole_d' is not defined"
  return {
    type: 'NameError',
    message,
    entry,
    file: entry,
    line,
    traceback: `Traceback (most recent call last):\n  File "${entry}", line ${line}, in <module>\n    hole_r = hole_d / 2\nNameError: ${message}`,
  }
}

async function buildAssets() {
  // Geometry only changes at these milestones. Carried-over parts share blobs.
  const plates = await Promise.all(
    [1, 2, 3, 4, 5, 6, 7, 9, 13, 14].map(async (stage) => ({
      stage,
      ...(await asset(bracket(stage), 'bracket', entry, '#b2c3d5')),
    })),
  )
  const ribs = await Promise.all(
    [11, 12, 13].map(async (stage) => ({
      stage,
      ...(await asset(gussets(stage), 'gussets', entry, '#a8bed1')),
    })),
  )
  const flanges = await Promise.all(
    flangeSizes.map(async (radius) => ({
      radius,
      ...(await asset(inserts(radius), 'inserts', entry, '#e2aa55')),
    })),
  )
  const blobs = new Map([...plates, ...ribs, ...flanges].map((a) => [a.part.url, a.binary]))
  function parts(stage: number, flange = 4.5) {
    const model = [plates.findLast((p) => stage >= p.stage)!.part]
    if (stage >= 11) model.push(ribs.findLast((p) => stage >= p.stage)!.part)
    if (stage >= 15) model.push(flanges.find((p) => p.radius === flange)!.part)
    return model
  }
  return { blobs, parts }
}

export async function createMock(params: URLSearchParams): Promise<Transport> {
  const state = params.get('state')
  const replay = state === 'replay'
  const session: Session = {
    contract: 1,
    app_version: '0.1.0',
    project: 'motor-mount',
    root: '/projects/motor-mount',
    read_only: replay,
    status: 'idle',
    build: null,
    watching: ['parts/**/*.py'],
    entries,
    latest_seq: 0,
    units: 'mm',
    up_axis: '+Z',
  }
  const { parts, blobs } = await buildAssets()
  const snapshots: Snapshot[] = [],
    summaries: SnapshotSummary[] = [],
    scripts: string[] = []
  const pending: Note[] = []
  const listeners = new Set<Parameters<Transport['events']>[0]>()
  function emit(name: string, data: unknown) {
    for (const hear of listeners) hear(name, structuredClone(data))
  }

  async function append(kind: SnapshotSummary['trigger']['kind'], at: number, duration: number) {
    const seq = summaries.length + 1
    const prev = snapshots.at(-1)
    const flange = flangeSizes[seq % flangeSizes.length]
    const text = source(seq, flange)
    const file = diff(seq, text, prev?.seq ?? null, scripts.at(-1) ?? '').files[0]
    const hash = await digest(new TextEncoder().encode(text))
    const error = seq === 8 ? errorAt(text) : null
    const model = parts(seq, flange).map((part) => ({
      ...part,
      stale: !!error,
      changed: !prev?.parts.some((p) => p.name === part.name && p.hash === part.hash),
    }))
    const changed = model.filter((p) => p.changed).map((p) => p.name)
    const steps: Snapshot['steps'] = []
    function step(label: string, parts: Part[]) {
      steps.push({ index: steps.length, entry, label, parts })
    }
    if (seq >= 11) {
      step('Base plate', parts(5))
      step('Mounting holes', [{ ...model[0], changed: false }])
      if (seq >= 15) step('Ribs', parts(14))
    }

    const [subject, note] = story[seq - 1] ?? [`Adjust the insert flange radius to ${flange} mm`]
    const notes = pending.splice(0)
    if (note && !replay) notes.push({ at: iso(at - 350), author: 'agent', text: note })
    const commit = replay ? { sha: hash.slice(0, 40), subject, author: 'Alex Kim', date: iso(at) } : null
    const summary: SnapshotSummary = {
      seq,
      created_at: iso(at),
      duration_ms: duration,
      status: error ? 'error' : 'ok',
      trigger: { kind, files: file ? entries : [], commit },
      geometry_changed: !!changed.length,
      part_count: model.length,
      changed_parts: changed,
      step_count: steps.length,
      note: notes[0]?.text ?? null,
      error_summary: error ? `${error.type}: ${error.message} (${entry}:${error.line})` : null,
      diffstat: { added: file?.added ?? 0, removed: file?.removed ?? 0 },
    }
    scripts.push(text)
    summaries.push(summary)
    snapshots.push({
      ...summary,
      parts: model,
      steps,
      notes,
      error,
      files: [{ path: entry, status: file?.status ?? 'unchanged', hash }],
    })
    session.latest_seq = seq
    emit('snapshot', summary)
  }

  const count = state === 'empty' ? 0 : state === 'error' ? 8 : state === 'stress' ? 40 : story.length
  const elapsed = [0, 16, 27, 44, 52, 71, 94, 108, 114, 143, 169, 186, 208, 225, 252]
  while (elapsed.length < count) elapsed.push(elapsed.at(-1)! + 5)
  const start = Date.now() - (elapsed[count - 1] ?? 0) * 1000
  for (let i = 0; i < count; i++) {
    await append(replay ? 'git' : 'demo', start + elapsed[i] * 1000, 625 + ((i * 479) % 1250))
  }

  let queued = false
  function run(manual: boolean, duration = 1650) {
    if (session.build) {
      queued = true
      return
    }
    const files = manual ? [] : entries
    const at = iso(),
      build_id = `mock-${session.latest_seq + 1}`
    if (!manual) emit('file_changed', { files, at })
    session.status = 'building'
    session.build = { build_id, started_at: at, entries, files }
    emit('build_started', { build_id, entries, files, at })
    emit('status', { status: 'building', build: session.build })
    const log = (line: string, stream = 'stdout') => emit('build_log', { build_id, entry, stream, line })
    setTimeout(() => log('Building motor-mount…'), 100)
    setTimeout(() => log('Checking mounting clearances…'), duration * 0.3)
    setTimeout(() => log('Tessellating solids…'), duration * 0.7)
    setTimeout(async () => {
      if (session.latest_seq === 7) log("NameError: name 'hole_d' is not defined", 'stderr')
      await append(manual ? 'manual' : 'file', Date.now(), duration)
      session.build = null
      session.status = 'idle'
      emit('status', { status: 'idle', build: null })
      if (queued) {
        queued = false
        run(true)
      }
    }, duration)
  }

  const offlineUntil = Date.now() + 16_000
  let first = true
  return {
    events(hear, fail) {
      listeners.add(hear)
      const disconnected = state === 'disconnected' && Date.now() < offlineUntil
      if (!disconnected || first) hear('hello', structuredClone(session))
      const drop = disconnected ? setTimeout(fail, first ? 800 : 10) : undefined
      if (first && state === 'building') run(false, 15_000)
      first = false
      const timer = state === 'live' ? setInterval(() => run(false), 4500) : undefined
      return () => {
        listeners.delete(hear)
        clearInterval(timer)
        clearTimeout(drop)
      }
    },
    async fetch(path, init) {
      const { pathname, searchParams } = new URL(path, 'http://localhost')
      const json = Response.json
      if (init?.method === 'POST') {
        if (pathname === '/api/rebuild') {
          if (replay) return json({ error: 'read_only', message: 'Read-only session' }, { status: 409 })
          run(true)
          return json({ queued: true }, { status: 202 })
        }
        if (pathname === '/api/notes') {
          const data = await new Response(init.body).json().catch(() => null)
          if (typeof data?.text !== 'string' || !data.text.length || data.text.length > 2000)
            return json({ error: 'invalid_note', message: 'Use 1–2000 characters' }, { status: 400 })
          const note = { at: iso(), text: data.text, author: data.author ?? 'agent' }
          pending.push(note)
          emit('note', { ...note, attached_to: 'next' })
          return json({ attached_to: 'next' }, { status: 201 })
        }
        return missing()
      }
      if (pathname === '/api/session') return json(session)
      if (pathname === '/api/snapshots') return page(summaries, searchParams)
      const blob = blobs.get(pathname)
      if (blob)
        return new Response(await blob(), {
          headers: {
            'Content-Type': 'model/gltf-binary',
            'Cache-Control': 'public, max-age=31536000, immutable',
          },
        })
      const match = /^\/api\/snapshots\/(\d+)(?:\/(diff|source|log))?$/.exec(pathname)
      if (!match) return missing()
      const seq = Number(match[1])
      const snapshot = snapshots[seq - 1]
      if (!snapshot) return missing()
      switch (match[2]) {
        case 'diff': {
          const from = Number(searchParams.get('against') ?? seq - 1)
          if (from !== 0 && !snapshots[from - 1]) return missing()
          return json(diff(seq, scripts[seq - 1], from || null, scripts[from - 1] ?? ''))
        }
        case 'source':
          return searchParams.get('path') === entry ? new Response(scripts[seq - 1]) : missing()
        case 'log':
          return new Response(
            [
              `=== ${entry} ===`,
              'Building motor-mount…',
              'Checking mounting clearances…',
              ...(snapshot.error
                ? [snapshot.error.traceback]
                : [
                    'Tessellating solids…',
                    ...snapshot.parts.map((p) => `${p.name}  ${p.stats.triangles} triangles`),
                    `Completed in ${snapshot.duration_ms} ms`,
                  ]),
              '',
            ].join('\n'),
          )
        default:
          return json(snapshot)
      }
    },
  }
}
