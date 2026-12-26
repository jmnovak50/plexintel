import { formatter, ordered, type Column, type Composites, type Presentation, type Registry, type Row } from './presentation'

export function textNode(className: string, value: string) {
  const el = document.createElement('div')
  el.className = className
  el.textContent = value
  return el
}

interface Dataset<T extends Row> {
  fields: Registry
  defaults: Column[]
  key: (row: T) => string
  composites: Composites
  image?: (row: T, column: Column) => HTMLElement
  customCell?: (row: T, column: Column) => HTMLElement | undefined
  // Some existing views group related values in a single default cell.
  decorateDefault?: (cell: HTMLElement, row: T, column: Column, spec: Presentation) => void
}

const sizes = {
  small: { width: 84, weight: 0.7 },
  medium: { width: 145, weight: 1 },
  large: { width: 250, weight: 2 },
}

export function tableView<T extends Row>(root: HTMLElement, dataset: Dataset<T>) {
  const { fields } = dataset
  const rows = new Map<string, HTMLElement>()
  return (items: T[], spec: Presentation, name: string, empty: string) => {
    root.className = 'items'
    root.setAttribute('aria-label', name)
    if (!items.length) {
      rows.clear()
      root.removeAttribute('role')
      root.replaceChildren(textNode('empty', empty))
      return
    }
    root.setAttribute('role', 'table')
    root.classList.add(spec.columns ? 'configured' : 'standard')
    root.classList.toggle('cards', spec.layout === 'cards')
    root.classList.toggle('scroll', spec.responsive === 'scroll' && spec.layout === 'table')
    root.dataset.posterSize = spec.poster_size
    const header = textNode('header', '')
    header.setAttribute('role', 'row')
    const columns = (spec.columns ?? dataset.defaults).map(c => {
      const field = fields[c.field]
      const format = c.format ?? field.formats[0]
      const label = c.label ?? field.labels?.[format] ?? field.label
      const size = c.size ?? (format === 'image' ? spec.poster_size
        : format === 'long_text' ? 'large' : format === 'integer' || format === 'decimal' ? 'small' : 'medium')
      const heading = textNode('', label)
      heading.setAttribute('role', 'columnheader')
      heading.style.textAlign = c.align ?? 'left'
      if (spec.sort?.field === c.field) heading.setAttribute('aria-sort',
        spec.sort.direction === 'asc' ? 'ascending' : 'descending')
      header.append(heading)
      const width = format === 'image' ? { small: 60, medium: 84, large: 112 }[size] : sizes[size].width
      const track = format === 'image' ? width + 'px' : 'minmax(0, ' + sizes[size].weight + 'fr)'
      return { c, label, format, size, width, track, print: formatter(c, format, spec, dataset.composites) }
    })
    root.style.setProperty('--columns', columns.map(c => c.track).join(' '))
    root.style.setProperty('--row-width', columns.reduce((w, c) => w + c.width + 14, 10) + 'px')
    const fragment = document.createDocumentFragment()
    fragment.append(header)
    const occurrences = new Map<string, number>()
    const used = new Set<string>()
    const buildRow = (item: T) => {
      const base = dataset.key(item)
      const occurrence = (occurrences.get(base) ?? 0) + 1
      occurrences.set(base, occurrence)
      const key = occurrence === 1 ? base : base + '-' + occurrence
      used.add(key)
      const row = rows.get(key) ?? document.createElement('article')
      rows.set(key, row)
      row.className = 'item'
      row.dataset.key = key
      row.setAttribute('role', 'row')
      row.replaceChildren()
      for (const { c, label, format, size, print } of columns) {
        const cell = textNode('cell', '')
        cell.setAttribute('role', 'cell')
        cell.dataset.field = c.field
        cell.dataset.size = size
        if (c.align) cell.style.textAlign = c.align
        cell.append(textNode('label', label))
        const custom = dataset.customCell?.(item, c)
        if (custom) {
          cell.append(custom)
        } else if (format === 'image' && dataset.image) {
          cell.append(dataset.image(item, c))
        } else {
          const full = print(item)
          let visible = full
          if (c.truncate && full.length > c.truncate) {
            const chars = Array.from(full)
            if (chars.length > c.truncate) visible = chars.slice(0, c.truncate).join('') + '…'
          }
          const value = textNode('value', visible)
          if (visible !== full || !c.wrap) {
            value.title = full
            value.setAttribute('aria-label', full)
          }
          if (!c.wrap) value.classList.add('nowrap')
          if (format === 'long_text') value.classList.add('long-text')
          cell.append(value)
        }
        if (!spec.columns) dataset.decorateDefault?.(cell, item, c, spec)
        row.append(cell)
      }
      return row
    }
    for (const item of ordered(items, spec, fields)) fragment.append(buildRow(item))
    for (const key of rows.keys()) if (!used.has(key)) rows.delete(key)
    root.replaceChildren(fragment)
    // The caller supplies the next batch in the same precomputed global order.
    return (next: T[]) => root.append(...next.map(buildRow))
  }
}
