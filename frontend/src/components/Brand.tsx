import type { SVGProps } from 'react'

export function Wordmark({ className = '' }: { className?: string }) {
  return (
    <span className={`wordmark ${className}`}>
      Forest<span>Guard</span>
    </span>
  )
}

/** Four-point sparkle, as used on the landing page grid. */
export function Sparkle(props: SVGProps<SVGSVGElement>) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" {...props}>
      <path
        d="M12 0c.6 6.4 5.6 11.4 12 12-6.4.6-11.4 5.6-12 12-.6-6.4-5.6-11.4-12-12C6.4 11.4 11.4 6.4 12 0Z"
        fill="currentColor"
      />
    </svg>
  )
}

// ---------------------------------------------------------------- isometric truck

type P3 = [number, number, number]
const ISO = (p: P3): [number, number] => [(p[0] - p[1]) * 0.866, (p[0] + p[1]) * 0.5 - p[2]]
const pts = (ps: P3[]) => ps.map((p) => ISO(p).map((v) => v.toFixed(2)).join(',')).join(' ')

interface BoxColors {
  top: string
  side: string // +y face
  front: string // +x face
}

function Box({ x0, x1, y0, y1, z0, z1, c }: { x0: number; x1: number; y0: number; y1: number; z0: number; z1: number; c: BoxColors }) {
  return (
    <g>
      <polygon points={pts([[x0, y1, z0], [x1, y1, z0], [x1, y1, z1], [x0, y1, z1]])} fill={c.side} />
      <polygon points={pts([[x1, y0, z0], [x1, y1, z0], [x1, y1, z1], [x1, y0, z1]])} fill={c.front} />
      <polygon points={pts([[x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]])} fill={c.top} />
    </g>
  )
}

function Wheel({ x, y, r = 0.62 }: { x: number; y: number; r?: number }) {
  const ring = (rad: number): P3[] =>
    Array.from({ length: 24 }, (_, i) => {
      const a = (i / 24) * Math.PI * 2
      return [x + Math.cos(a) * rad, y, r + Math.sin(a) * rad]
    })
  return (
    <g>
      <polygon points={pts(ring(r))} fill="#262842" />
      <polygon points={pts(ring(r * 0.48))} fill="#d9dbf2" />
    </g>
  )
}

/**
 * Low-poly timber truck in isometric projection (after the reference render): pale trailer,
 * periwinkle cab, soft shadow. Pure SVG so it scales and animates cleanly.
 */
export function IsoTruck({ className = '', logs = true }: { className?: string; logs?: boolean }) {
  const cab = { top: '#9aa0f4', side: '#6c74e6', front: '#565dcf' }
  const trailer = { top: '#fdfdff', side: '#e6e7f5', front: '#cfd1ea' }
  const steel = { top: '#5a5e94', side: '#3b3f73', front: '#2e3160' }
  const log = { top: '#d7b48a', side: '#a87b4f', front: '#e8cfa6' }
  return (
    <svg className={className} viewBox="-9 -4 20 13" role="img" aria-label="Timber truck">
      <defs>
        <filter id="truck-shadow" x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation="0.45" />
        </filter>
      </defs>
      <polygon
        points={pts([[-0.6, 0.6, 0], [14.6, 0.6, 0], [14.6, 4.6, 0], [-0.6, 4.6, 0]])}
        fill="#3b3f73"
        opacity="0.22"
        filter="url(#truck-shadow)"
        transform="translate(0.6 0.25)"
      />
      <Box x0={0} x1={13.6} y0={0.5} y1={2.9} z0={0.7} z1={1.25} c={steel} />
      {logs ? (
        <g>
          {[
            [0.25, 1.35, 1.25],
            [1.35, 2.45, 1.25],
            [2.45, 3.4, 1.25],
            [0.8, 1.9, 2.2],
            [1.9, 2.95, 2.2],
            [1.35, 2.45, 3.1],
          ].map(([y0, y1, z0], i) => (
            <Box key={i} x0={0.2} x1={9.4} y0={y0} y1={y1} z0={z0} z1={z0 + 0.95} c={log} />
          ))}
          {[0.6, 3.4, 6.2, 9.0].map((x) => (
            <Box key={x} x0={x} x1={x + 0.22} y0={0.15} y1={3.55} z0={1.25} z1={4.1} c={steel} />
          ))}
        </g>
      ) : (
        <Box x0={0} x1={9.6} y0={0} y1={3.4} z0={1.25} z1={4.6} c={trailer} />
      )}
      <Box x0={10} x1={13.4} y0={0.1} y1={3.3} z0={1.25} z1={4.2} c={cab} />
      <Box x0={10} x1={11.6} y0={0.25} y1={3.15} z0={4.2} z1={4.85} c={cab} />
      {/* windscreen and side window */}
      <polygon points={pts([[13.42, 0.45, 2.9], [13.42, 2.95, 2.9], [13.42, 2.95, 3.95], [13.42, 0.45, 3.95]])} fill="#c9d6ff" />
      <polygon points={pts([[11.9, 3.32, 2.9], [13.1, 3.32, 2.9], [13.1, 3.32, 3.9], [11.9, 3.32, 3.9]])} fill="#c9d6ff" />
      {/* headlights */}
      <polygon points={pts([[13.43, 0.35, 1.5], [13.43, 0.95, 1.5], [13.43, 0.95, 1.8], [13.43, 0.35, 1.8]])} fill="#fffbe6" />
      <polygon points={pts([[13.43, 2.45, 1.5], [13.43, 3.05, 1.5], [13.43, 3.05, 1.8], [13.43, 2.45, 1.8]])} fill="#fffbe6" />
      {[1.4, 2.9, 7.8, 12.2].map((x) => (
        <Wheel key={x} x={x} y={3.36} />
      ))}
    </svg>
  )
}
