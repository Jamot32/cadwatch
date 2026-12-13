import { useLayoutEffect, useRef } from 'preact/hooks'
import { CircleCheck, Eye, EyeOff, Focus, TriangleAlert } from 'lucide-preact'
import { dimensions, partColor } from '../types'
import type { PanelProps } from './index'

type Props = Pick<PanelProps, 'parts' | 'selected' | 'hidden' | 'onSelect' | 'onToggle' | 'onSolo'>

export function Parts({ parts, selected, hidden, onSelect, onToggle, onSolo }: Props) {
  const list = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    list.current?.querySelector('[aria-pressed="true"].part-info')?.scrollIntoView({ block: 'nearest' })
  }, [selected])
  const visible = parts.filter((p) => !hidden.has(p.name)).length

  return (
    <div class="panel-scroll" ref={list}>
      <div class="panel-muted parts-heading">
        <span class="mono">
          {visible}/{parts.length}
        </span>{' '}
        visible
        {parts.length > 1 && <span>Double-click a part to isolate</span>}
      </div>
      {parts.map((p) => {
        const {
          name,
          stats: { watertight, triangles, volume_mm3, bbox_mm },
        } = p
        const shown = !hidden.has(name)
        const solo = shown && visible === 1
        const eyeLabel = (shown ? 'Hide ' : 'Show ') + name
        const soloLabel = solo ? 'Show all parts' : 'Isolate ' + name
        return (
          <div
            key={name}
            class="part-row"
            data-selected={selected === name || undefined}
            data-hidden={!shown || undefined}
          >
            <button
              class="part-info"
              aria-pressed={selected === name}
              onClick={() => onSelect(selected === name ? null : name)}
              onDblClick={() => {
                onSelect(name)
                onSolo(name)
              }}
            >
              <span class="panel-row part-name">
                <span class="part-swatch" style={{ backgroundColor: partColor(p) }} />
                <strong>{name}</strong>
              </span>
              <span class="part-entry">{p.entry}</span>
              <span class="part-metrics">
                <span>{dimensions(bbox_mm)}</span>
                <span>{volume_mm3 === null ? '—' : +(volume_mm3 / 1000).toFixed(3)} cm³</span>
                <span>{triangles.toLocaleString()} triangles</span>
              </span>
              <span class="panel-row part-badges">
                {watertight ? (
                  <span>
                    <CircleCheck />
                    Watertight
                  </span>
                ) : (
                  <span class="part-warning" title="Open meshes can fail to print">
                    <TriangleAlert />
                    Not watertight
                  </span>
                )}
                {p.stale ? (
                  <span class="part-warning">Stale</span>
                ) : (
                  p.changed && <span class="part-changed">Changed</span>
                )}
              </span>
            </button>
            <div class="part-actions">
              {parts.length > 1 && (
                <button
                  class="icon-btn"
                  aria-label={soloLabel}
                  data-tip={soloLabel}
                  aria-pressed={solo}
                  onClick={() => onSolo(name)}
                >
                  <Focus />
                </button>
              )}
              <button class="icon-btn" aria-label={eyeLabel} data-tip={eyeLabel} onClick={() => onToggle(name)}>
                {shown ? <Eye /> : <EyeOff />}
              </button>
            </div>
          </div>
        )
      })}
    </div>
  )
}
