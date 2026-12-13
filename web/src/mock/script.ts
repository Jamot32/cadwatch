import type { Diff } from '../types'

export const entry = 'parts/bracket.py'

// Keep each historical file, its line numbers and arbitrary against= diffs
// consistent. These are sample Python reads, never executed by the viewer.
export function source(stage: number, flange: number) {
  const lines = [
    'from build123d import *',
    'from cadwatch_capture import show, step',
    'from tooling import (',
    '    base_plate, mount_holes,',
    '    motor_plate, bolt_grid, bore,',
    '    side_ribs, round_edges,',
    '    place_inserts,',
    ')',
    '',
    '# All dimensions in mm',
    'width = 96',
    'depth = 64',
    'gauge = 8',
    '',
    'base = base_plate(',
    '    width, depth, gauge,',
    `    corner_r=${stage >= 2 ? 7 : 0},`,
    ')',
  ]
  if (stage >= 3)
    lines.push(
      '',
      '# M6 feet and belt adjustment',
      'base = mount_holes(',
      '    base, radius=3.3,',
      `    travel=${stage >= 4 ? 9 : 0},`,
      `    counterbore=${stage >= 5 ? 6 : 'None'},`,
      ')',
    )
  if (stage >= 6)
    lines.push(
      '',
      '# Perpendicular motor face',
      'face = motor_plate(',
      '    width, 60, gauge,',
      '    height=68, radius=9,',
      ')',
    )
  if (stage >= 7)
    lines.push(
      '',
      '# Center on the shaft',
      'shaft_z = 39',
      'face = bore(face, shaft_z,',
      '            radius=11.5)',
    )
  if (stage >= 8)
    lines.push(
      '',
      '# NEMA 17 bolt pattern',
      stage >= 10 ? 'pitch = 31' : '# 31 mm on center',
      stage >= 10 ? 'grid = bolt_grid(pitch, shaft_z)' : 'grid = bolt_grid(31, shaft_z)',
      stage >= 9 ? 'hole_d = 6.0' : '# Drill all four seats',
      'hole_r = hole_d / 2',
      'for location in grid:',
      '    face -= location * Cylinder(hole_r, 10)',
    )
  if (stage >= 14)
    lines.push(
      '',
      '# Recess for the motor boss',
      'face = bore(face, shaft_z,',
      '            radius=16, depth=2)',
    )
  lines.push('', stage >= 6 ? 'body = base + face' : 'body = base')
  if (stage >= 11)
    lines.push(
      'step("Base plate", base)',
      'step("Mounting holes", body)',
      'ribs = side_ribs(',
      '    offset=39, width=8,',
      `    cutouts=${stage >= 12 ? 'True' : 'False'},`,
      ')',
    )
  if (stage >= 13) lines.push('body = round_edges(body, 1.2)', 'ribs = round_edges(ribs, 1.2)')
  if (stage >= 15)
    lines.push(
      'step("Ribs", body + ribs)',
      '',
      '# Press-fit brass inserts',
      `flange_r = ${flange.toFixed(1)}`,
      'with BuildPart() as bush:',
      '    Cylinder(2.96, 7.5)',
      '    with Locations((0, 0, 4.55)):',
      '        Cylinder(flange_r, 1.6)',
      '    Hole(1.65)',
      '',
      'inserts = place_inserts(',
      '    bush.part, grid,',
      ')',
      'show(body, "bracket")',
      'show(ribs, "gussets")',
      'show(inserts, "inserts", "#e2aa55")',
    )
  else {
    lines.push('show(body, name="bracket")')
    if (stage >= 11) lines.push('show(ribs, name="gussets")')
  }
  return lines.join('\n') + '\n'
}

export function diff(seq: number, after: string, from: number | null, before: string): Diff {
  const result: Diff = { from, to: seq, files: [] }
  if (before === after) return result
  const a = before.split('\n').slice(0, -1),
    b = after.split('\n').slice(0, -1)
  let start = 0,
    end = 0
  const n = Math.min(a.length, b.length)
  while (start < n && a[start] === b[start]) start++
  while (end < n - start && a.at(-1 - end) === b.at(-1 - end)) end++
  const contextStart = Math.max(0, start - 3)
  const trim = contextStart + Math.max(0, end - 3)
  const line = contextStart + 1
  const lines = [
    `--- ${before ? 'a/' + entry : '/dev/null'}`,
    `+++ b/${entry}`,
    `@@ -${before ? line : 0},${a.length - trim} +${line},${b.length - trim} @@`,
    ...a.slice(contextStart, start).map((s) => ' ' + s),
    ...a.slice(start, a.length - end).map((s) => '-' + s),
    ...b.slice(start, b.length - end).map((s) => '+' + s),
    ...b.slice(b.length - end, b.length - end + 3).map((s) => ' ' + s),
  ]
  result.files.push({
    path: entry,
    status: before ? 'modified' : 'added',
    unified: lines.join('\n') + '\n',
    added: b.length - start - end,
    removed: a.length - start - end,
  })
  return result
}
