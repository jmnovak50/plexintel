import { textNode } from './table'

export interface Point { label: string, value: number | null, display: string }

// Coordinates and widths are visual scales only. Values and ranks come from the service.
export function bars(points: Point[], vertical: boolean, ranked: boolean) {
  const list = document.createElement(ranked ? 'ol' : 'ul')
  list.className = vertical ? 'bars vertical' : 'bars'
  const scale = Math.max(1e-12, ...points.map(p => p.value ?? 0))
  for (const p of points) {
    const row = document.createElement('li')
    const rail = textNode('rail', '')
    if (p.value !== null) {
      const fill = textNode('fill', '')
      fill.style[vertical ? 'height' : 'width'] = (100 * p.value / scale) + '%'
      rail.append(fill)
    }
    row.append(textNode('category', p.label), rail, textNode('amount', p.display))
    list.append(row)
  }
  return list
}

// Convert service bucket labels to positions, preserving repeated hours at DST boundaries.
function position(unit: string, label: string) {
  if (unit === 'year') return Number(label)
  if (unit === 'month') return Number(label.slice(0, 4)) * 12 + Number(label.slice(5))
  if (unit === 'week') {
    const fourth = new Date(Date.UTC(Number(label.slice(0, 4)), 0, 4))
    return (fourth.getTime() / 86400000 - (fourth.getUTCDay() + 6) % 7) / 7 + Number(label.slice(6))
  }
  return Date.parse(label) / (unit === 'day' ? 86400000 : 3600000)
}

function svgElement<K extends keyof SVGElementTagNameMap>(name: K, attrs: Record<string, string | number>) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', name)
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v))
  return el
}

export function timeline(points: Point[], unit: string) {
  const root = textNode('timeline', '')
  const svg = svgElement('svg', { viewBox: '0 0 600 166', role: 'img', 'aria-label': 'Activity by ' + unit })
  const readout = textNode('reading', '')
  const data = points.map(p => ({ ...p, x: position(unit, p.label) })).sort((a, b) => a.x - b.x)
  if (data.some(p => !Number.isFinite(p.x))) return textNode('note', 'See the exact time buckets below.')
  const max = Math.max(1e-12, ...points.map(p => p.value ?? 0))
  const span = data[data.length - 1].x - data[0].x
  let path = ''
  let last = -Infinity
  for (const p of data) {
    if (p.value === null) continue
    const x = span ? 10 + (p.x - data[0].x) * 580 / span : 300
    const y = 154 - 142 * p.value / max
    // No invented zero buckets or interpolation across unreported periods.
    path += (p.x - last <= 1.000001 ? 'L' : 'M') + x + ' ' + y
    last = p.x
    const label = p.label + ' · ' + p.display
    const dot = svgElement('circle', { cx: x, cy: y, r: 4, tabindex: 0, 'aria-label': label })
    const select = () => { readout.textContent = label }
    for (const event of ['focus', 'pointerenter', 'click']) dot.addEventListener(event, select)
    svg.append(dot)
    select()
  }
  svg.prepend(svgElement('path', { d: path, fill: 'none', stroke: 'currentColor', 'stroke-width': 2.5 }))
  const axis = textNode('axis', '')
  axis.append(textNode('', data[0].label), textNode('', data[data.length - 1].label))
  root.append(readout, svg, axis)
  return root
}
