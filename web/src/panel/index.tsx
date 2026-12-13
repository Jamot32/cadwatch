import { useState } from 'preact/hooks'
import type { Api, LogLine, Part, Snapshot, SnapshotSummary } from '../types'
import { Changes } from './Changes'
import { LiveLog, StoredLog } from './Log'
import { Notes } from './Notes'
import { Parts } from './Parts'
import './panel.css'

export interface PanelProps {
  tab: 'Changes' | 'Log' | 'Parts' | 'Notes'
  api: Api
  snapshot: Snapshot | null
  history: SnapshotSummary[]
  parts: Part[]
  selected: string | null
  hidden: Set<string>
  onSelect: (name: string | null) => void
  onToggle: (name: string) => void
  onSolo: (name: string) => void
  onSeek: (seq: number) => void
  log: LogLine[] | null
}

function Content(props: PanelProps) {
  const [split, setSplit] = useState(false)
  const { api, snapshot, tab, log, history, parts } = props
  if (tab === 'Notes') return <Notes {...props} />
  if (tab === 'Log' && log) return <LiveLog log={log} />
  if (!snapshot)
    return (
      <div class="panel-muted">{history.length ? 'Loading snapshot…' : 'Waiting for the first build.'}</div>
    )

  switch (tab) {
    case 'Changes':
      return <Changes key={snapshot.seq} api={api} snapshot={snapshot} split={split} onSplit={setSplit} />
    case 'Log':
      return <StoredLog key={snapshot.seq} api={api} snapshot={snapshot} />
    case 'Parts':
      return parts.length ? <Parts {...props} /> : <div class="panel-muted">No parts in this snapshot.</div>
  }
}

export function Panel(props: PanelProps) {
  return (
    <div class="panel-content">
      <Content {...props} />
    </div>
  )
}
