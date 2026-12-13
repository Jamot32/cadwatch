import { useState } from 'preact/hooks'
import { Quaternion, Vector3, type QuaternionTuple } from 'three'

export const views = ['Front', 'Back', 'Left', 'Right', 'Top', 'Bottom', 'Iso']

// Project local CAD unit vectors into the camera's screen plane. The face
// matrices also orient their text, including after an orbit around the back.
export function Orientation({ rotation, view }: { rotation: QuaternionTuple; view: (index: number) => void }) {
  const [hover, set] = useState(0)
  const inverse = new Quaternion(...rotation).invert()
  const x = new Vector3(1, 0, 0).applyQuaternion(inverse)
  const y = new Vector3(0, 0, -1).applyQuaternion(inverse)
  const z = new Vector3(0, 1, 0).applyQuaternion(inverse)
  const negative = (a: Vector3) => a.clone().negate()
  const faces = [
    [negative(y), x, z],
    [y, negative(x), z],
    [negative(x), negative(y), z],
    [x, y, z],
    [z, x, y],
    [negative(z), x, negative(y)],
  ]
  const colors = ['front', 'front', 'side', 'side', 'top', 'top']
  return (
    <>
      <svg class="cube" viewBox="-45 -45 90 90" role="group" aria-label="View cube">
        {faces.map(([n, u, v], i) =>
          n.z <= 0.001 ? null : (
            <g
              key={i}
              transform={`matrix(${u.x} ${-u.y} ${-v.x} ${v.y} ${n.x * 24} ${-n.y * 24})`}
              role="button"
              tabIndex={0}
              aria-label={views[i] + ' view'}
              onClick={() => view(i + 1)}
              onPointerEnter={() => set(i + 1)}
              onPointerLeave={() => set(0)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault()
                  view(i + 1)
                }
              }}
            >
              <rect
                x="-24"
                y="-24"
                width="48"
                height="48"
                rx="2"
                vector-effect="non-scaling-stroke"
                fill={hover === i + 1 ? 'var(--accent)' : `var(--cube-${colors[i]})`}
              />
              <text text-anchor="middle" y="3" fill={hover === i + 1 ? 'var(--ink)' : 'var(--text)'}>
                {views[i].toUpperCase()}
              </text>
              <title>
                {views[i]} ({i + 1})
              </title>
            </g>
          ),
        )}
      </svg>
      <svg class="triad" viewBox="-48 -48 96 96" aria-label="Coordinate axes" role="img">
        {[x, y, z]
          .map((axis, i) => ({ axis, name: 'XYZ'[i] }))
          .sort((a, b) => a.axis.z - b.axis.z)
          .map(({ axis, name }) => {
            if (axis.z < -0.975) return null
            return (
              <g key={name} style={{ color: `var(--${name.toLowerCase()})` }}>
                <line x2={axis.x * 28} y2={-axis.y * 28} stroke="currentColor" stroke-width="2" />
                <circle cx={axis.x * 28} cy={-axis.y * 28} r="2.4" fill="currentColor" />
                <text x={axis.x * 40} y={-axis.y * 40 + 4} text-anchor="middle" fill="currentColor">
                  {name}
                </text>
              </g>
            )
          })}
        <circle r="3" fill="var(--text)" />
      </svg>
    </>
  )
}
