import { describe, expect, it, vi } from 'vitest'
import { render } from 'preact-render-to-string'
import type { Api, Snapshot } from '../types'
import { DiffCode } from './Changes'
import { changes, parseDiff, splitDiff } from './diff'
import { python } from './python'
import { streamLines } from './Log'

const diff = [
  '--- a/part.py',
  '+++ b/part.py',
  '@@ -8,4 +8,3 @@ def make():',
  '     # shape',
  '-    h = 12',
  '-    w = 8',
  '+    h, w = 14, 8',
  ' ',
  '@@ -41 +40,2 @@',
  '---old',
  '+++new',
  '+    return "<script>"',
  '\\ No newline at end of file',
].join('\r\n')

describe('unified diffs', () => {
  it('tracks both line numbers, preserves blanks and resets at each hunk', () => {
    expect(parseDiff(diff)).toEqual([
      { kind: 'header', text: '@@ -8,4 +8,3 @@ def make():' },
      { kind: 'same', before: 8, after: 8, text: '    # shape' },
      { kind: 'removed', before: 9, text: '    h = 12' },
      { kind: 'removed', before: 10, text: '    w = 8' },
      { kind: 'added', after: 9, text: '    h, w = 14, 8' },
      { kind: 'same', before: 11, after: 10, text: '' },
      { kind: 'header', text: '@@ -41 +40,2 @@' },
      { kind: 'removed', before: 41, text: '--old' },
      { kind: 'added', after: 40, text: '++new' },
      { kind: 'added', after: 41, text: '    return "<script>"' },
      { kind: 'header', text: '\\ No newline at end of file' },
    ])
  })

  it('aligns replacements and preserves gaps where one side is longer', () => {
    const pairs = splitDiff(parseDiff(diff))
    expect(pairs.map(([a, b]) => [a?.before, b?.after])).toEqual([
      [undefined, undefined],
      [8, 8],
      [9, 9],
      [10, undefined],
      [11, 10],
      [undefined, undefined],
      [41, 40],
      [undefined, 41],
      [undefined, undefined],
    ])
  })

  it.each([false, true])(
    'renders safe Python highlighting and marks only the failing new line (split %s)',
    (split) => {
      const html = render(<DiffCode lines={parseDiff(diff)} split={split} errorLine={41} highlight={python} />)
      expect(html.includes('diff-pair')).toBe(split)
      expect(html.match(/data-failure/g)).toHaveLength(1)
      expect(html).toContain('tok-keyword">return')
      expect(html).toContain('tok-number">14')
      expect(html).toContain('tok-string')
      expect(html).toContain('&lt;script')
      expect(html).not.toContain('<script>')
    },
  )

  it('can show a failing line from a file outside the diff', async () => {
    const snapshot = {
      seq: 8,
      files: [{ path: 'lib/helpers.py' }],
      error: { file: '/project/lib/helpers.py', line: 2 },
    } as Snapshot
    const api = {
      diff: vi.fn().mockResolvedValue({ files: [] }),
      source: vi.fn().mockResolvedValue('a = 0\nb = 1 / a\n'),
    } as unknown as Api
    const [change] = await changes(api, snapshot)
    expect(api.source).toHaveBeenCalledWith(8, 'lib/helpers.py')
    expect(change.errorLine).toBe(2)
    expect(change.lines).toContainEqual({ kind: 'same', after: 2, text: 'b = 1 / a' })
  })
})

it('preserves live stdout, stderr, blank lines, and entry boundaries', () => {
  const lines = streamLines([
    { entry: 'one.py', stream: 'stdout', line: 'line\n' },
    { entry: 'one.py', stream: 'stdout', line: '' },
    { entry: 'two.py', stream: 'stderr', line: 'error' },
  ])
  expect(lines.map((l) => l.text).join('')).toBe('=== one.py ===\nline\n\n=== two.py ===\nerror\n')
  expect(lines.at(-1)?.kind).toBe('stderr')
})
