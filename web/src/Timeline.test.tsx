import { render } from 'preact-render-to-string'
import { expect, it, vi } from 'vitest'
import { client } from './api'
import { createMock } from './mock'
import { Timeline } from './Timeline'

it('gives the scrubber an accessible description, visible status bars and a count of arrivals', async () => {
  const source = client(await createMock(new URLSearchParams('state=stress')))
  const { snapshots: rows } = await source.page(0)
  expect(rows).toHaveLength(40)
  const html = render(
    <Timeline
      api={source.api}
      rows={rows}
      head={{ seq: 15, latest: 40, playing: false, unseen: 3 }}
      send={vi.fn()}
      speed={1}
      setSpeed={vi.fn()}
      compare={false}
      toggleCompare={vi.fn()}
      recording={false}
      record={vi.fn()}
      readOnly={false}
    />,
  )
  expect(html).toContain('role="slider"')
  expect(html).toContain('Build 15 of 40')
  expect(html).toContain('note: Added brass inserts')
  expect(html).toContain('3 new')
  expect(html).toContain('tick failed')
  expect(html).toContain('tick same')
  expect(html.match(/class="bar" style="width:\s*[0-9.]+px/g)).toHaveLength(40)
})
