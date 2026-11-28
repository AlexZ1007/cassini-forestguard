// DOM builders for map markers shared by the detector map and the 3D replay.
import type { CaseSummary } from '../api/types'
import { fmtDate } from './format'

const CLASS_LABEL: Record<string, string> = {
  illegal: 'Illegal cut',
  partial: 'Partial permit',
  legal: 'Permitted',
}


export function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string) {
  const e = document.createElement(tag)
  if (cls) e.className = cls
  if (text != null) e.textContent = text
  return e
}

export function flagElement(c: CaseSummary, onSelect: (id: string) => void) {
  const root = el('div', `flag ${c.classification}`)
  const card = el('button', 'flag-card')
  card.type = 'button'
  card.setAttribute('aria-label', `${c.title}, severity ${c.severity}`)
  card.append(el('span', 'flag-tab', CLASS_LABEL[c.classification] ?? c.classification))
  const body = el('div', 'flag-body')
  body.append(el('div', 'flag-grade', `Severity ${c.severity}`))
  const meta = el('dl', 'flag-meta')
  for (const [k, v] of [
    ['Area', `${c.area_ha.toFixed(1)} ha`],
    ['Trucks', String(c.vehicles)],
    ['Date', fmtDate(c.detected_at)],
    ['Case', c.id.replace('CASE-', '')],
  ]) {
    meta.append(el('dt', undefined, k), el('dd', undefined, v))
  }
  body.append(meta)
  card.append(body)
  card.addEventListener('click', () => onSelect(c.id))
  root.append(card, el('div', 'flag-stem'), el('div', 'flag-foot'))
  return root
}

export function pinElement(name: string, kind: string) {
  const root = el('div', `pin ${kind}`)
  root.append(el('div', 'pin-label', name), el('div', 'pin-dot'))
  return root
}

export const lineLength = (coords: [number, number][]) => {
  let d = 0
  for (let i = 1; i < coords.length; i++) {
    const [a, b] = [coords[i - 1], coords[i]]
    d += Math.hypot((b[0] - a[0]) * Math.cos((a[1] * Math.PI) / 180), b[1] - a[1]) * 111.32
  }
  return d
}

export function midpoint(coords: [number, number][]): [number, number] {
  const total = lineLength(coords)
  let acc = 0
  for (let i = 1; i < coords.length; i++) {
    const seg = lineLength([coords[i - 1], coords[i]])
    if (acc + seg >= total / 2) {
      const f = seg ? (total / 2 - acc) / seg : 0
      const [a, b] = [coords[i - 1], coords[i]]
      return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f]
    }
    acc += seg
  }
  return coords[0]
}

// Dash sequence that makes the route appear to flow (MapLibre "animate a line" pattern).
export const DASHES = [
  [0, 4, 3],
  [0.5, 4, 2.5],
  [1, 4, 2],
  [1.5, 4, 1.5],
  [2, 4, 1],
  [2.5, 4, 0.5],
  [3, 4, 0],
  [0, 0.5, 3, 3.5],
  [0, 1, 3, 3],
  [0, 1.5, 3, 2.5],
  [0, 2, 3, 2],
  [0, 2.5, 3, 1.5],
  [0, 3, 3, 1],
  [0, 3.5, 3, 0.5],
]

