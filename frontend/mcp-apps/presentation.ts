import { array, boolean, enum as choices, number, strictObject, string, type infer as Infer } from 'zod'
import { isValidTimeZone } from '../src/lib/dateTime'

export type Registry = Record<string, { label: string, labels?: Record<string, string>, formats: string[] }>
const size = choices(['small', 'medium', 'large'])
const label = string().trim().min(1).max(100)
export const localized = {
  timezone: string().max(64).regex(/^[A-Za-z0-9_+-]+(\/[A-Za-z0-9_+-]+)*$/)
    .refine(isValidTimeZone).nullish(),
  locale: string().regex(/^[a-zA-Z]{2,3}(-[a-zA-Z]{4})?(-([a-zA-Z]{2}|[0-9]{3}))?$/)
    .refine(value => {
      try { return Intl.getCanonicalLocales(value).length === 1 } catch { return false }
    }).nullish(),
}

// A host can deliver results directly, including through legacy globals.
// Validate again before any value reaches the DOM or a formatter.
export function presentationSchema(fields: Registry) {
  const field = choices(Object.keys(fields))
  const column = strictObject({
    ...localized, field, label: label.nullish(), format: string().nullish(), size: size.nullish(),
    align: choices(['left', 'center', 'right']).nullish(), wrap: boolean().default(true),
    truncate: number().int().min(1).max(2000).nullish(),
    precision: number().int().min(0).max(6).nullish(),
  })
  return strictObject({
    ...localized, title: label.nullish(), subtitle: string().max(240).nullish(),
    layout: choices(['table', 'cards']).default('table'),
    responsive: choices(['cards', 'scroll']).default('cards'),
    columns: array(column).min(1).max(24).nullish(),
    sort: strictObject({ field, direction: choices(['asc', 'desc']).default('asc') }).nullish(),
    show_posters: boolean().default(true), poster_size: size.default('medium'),
  }).refine(spec => {
    const seen = new Set<string>()
    return spec.columns?.every(c => {
      const formats = fields[c.field].formats
      const fmt = c.format ?? formats[0]
      const key = c.field + '/' + fmt
      if (seen.has(key)) return false
      seen.add(key)
      return formats.includes(fmt) && (spec.show_posters || fmt !== 'image')
        && (c.precision == null || ['decimal', 'percent'].includes(fmt))
        && (!c.timezone || ['date', 'time', 'datetime'].includes(fmt))
    }) ?? true
  })
}

export type Presentation = Infer<ReturnType<typeof presentationSchema>>
export type Column = NonNullable<Presentation['columns']>[number]
export type Row = Record<string, string | number | null | undefined>
const missing = '—'

function timestamp(value: unknown) {
  if (typeof value !== 'string') return null
  const parts = /^(\d{4}-\d\d-\d\d)[T ]([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d)(?:\.(\d{1,6}))?)?(Z|[+-]\d\d:\d\d)?$/.exec(value)
  if (!parts) return null
  const [, day, hours, minutes, seconds = '00', fraction = '', offset] = parts
  const clock = day + 'T' + hours + ':' + minutes + ':' + seconds
  // UTC here is only a neutral calendar for formatting the original wall clock.
  // A wall time without an offset never participates in time-zone conversion.
  const wall = new Date(clock + 'Z')
  const instant = offset ? new Date(clock + offset) : null
  if (!Number.isFinite(wall.getTime()) || wall.toISOString().slice(0, 10) !== day ||
      (instant && !Number.isFinite(instant.getTime()))) return null
  return { instant, wall, micros: Number(fraction.padEnd(6, '0')) }
}

export function episodeLabel(season: unknown, episode: unknown) {
  const code = (n: unknown) => Number.isInteger(n) ? String(n).padStart(2, '0') : '??'
  return season == null && episode == null ? null : 'S' + code(season) + 'E' + code(episode)
}

export type Composites = Record<string, (row: Row) => string | null>
export function formatter(column: Column, format: string, spec: Presentation, composites: Composites) {
  const locale = column.locale ?? spec.locale ?? 'en-US'
  const zone = column.timezone ?? spec.timezone
  const precision = column.precision ?? (format === 'decimal' ? 1 : 0)
  const numeric = ['integer', 'decimal', 'percent'].includes(format)
    ? new Intl.NumberFormat(locale, {
      style: format === 'percent' ? 'percent' : 'decimal', useGrouping: format !== 'integer',
      minimumFractionDigits: precision, maximumFractionDigits: precision,
    }) : null
  const dateOptions: Intl.DateTimeFormatOptions = {
    ...(format !== 'time' && { year: 'numeric', month: 'short', day: 'numeric' }),
    ...(format !== 'date' && { hour: 'numeric', minute: '2-digit' }),
  }
  const date = ['date', 'time', 'datetime'].includes(format)
    ? new Intl.DateTimeFormat(locale, { ...dateOptions, timeZone: 'UTC' }) : null
  const zoned = date && zone ? new Intl.DateTimeFormat(locale, { ...dateOptions, timeZone: zone }) : null

  return (row: Row): string => {
    if (composites[format]) return composites[format](row) || missing
    const value = row[column.field]
    if (value == null || value === '') return missing
    if (date) {
      const stamp = timestamp(value)
      if (!stamp) return missing
      if (zoned && stamp.instant) return zoned.format(stamp.instant)
      return date.format(stamp.wall) + (zoned ? ' (local, offset unknown)' : '')
    }
    if (numeric) return typeof value === 'number' ? numeric.format(value) : missing
    if (format === 'duration') {
      if (typeof value !== 'number' || value < 0) return missing
      const s = Math.floor(value / 1000)
      return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
        .map(n => String(n).padStart(2, '0')).join(':')
    }
    if (format === 'list') return String(value).split(',').map(s => s.trim()).filter(Boolean).join(' · ') || missing
    return String(value)
  }
}

export function ordered<T extends Row>(rows: T[], spec: Presentation, fields: Registry): T[] {
  if (!spec.sort) return rows
  const { field, direction } = spec.sort
  const time = fields[field].formats.includes('datetime')
  const collator = new Intl.Collator(spec.locale ?? 'en-US', { numeric: true })
  const entries = rows.map(row => {
    const value = row[field]
    const stamp = time ? timestamp(value) : null
    return { row, value, stamp }
  })
  // For a mix of legacy and offset-bearing dates compare wall clocks consistently.
  const wall = entries.some(e => e.stamp && !e.stamp.instant)
  const keyed = entries.map(({ row, value, stamp }) => ({
    row, key: time ? (stamp ? (wall ? stamp.wall : stamp.instant!).getTime() : null) : value,
    micros: stamp?.micros ?? 0,
  }))
  return keyed.sort((a, b) => {
    const absent = (v: unknown) => v == null || v === ''
    if (absent(a.key) || absent(b.key)) return Number(absent(a.key)) - Number(absent(b.key))
    const cmp = typeof a.key === 'number' && typeof b.key === 'number'
      ? a.key - b.key || a.micros - b.micros : collator.compare(String(a.key), String(b.key))
    return direction === 'asc' ? cmp : -cmp
  }).map(entry => entry.row)
}
