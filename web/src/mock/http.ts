import type { SnapshotSummary } from '../types'

export function page(rows: SnapshotSummary[], params: URLSearchParams) {
  const after = Number(params.get('after') ?? 0),
    limit = Number(params.get('limit') ?? 500)
  return Response.json({ snapshots: rows.slice(after, after + limit), latest_seq: rows.length })
}
