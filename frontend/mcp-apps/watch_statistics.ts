import { prepareView } from './watch_preparation'
import { duration, durationFormat } from './duration'
import { array, boolean, enum as choices, type infer as Infer, literal, number, object, partialRecord, record, strictObject, string, union } from 'zod'
import { bars, timeline } from './charts'
import { localized } from './presentation'
import { disclosure, heading, mount, note } from './private'
import { tableView, textNode } from './table'

const names = {
  playback_count: 'Plays', watch_time_ms: 'Recorded time', active_users: 'Active viewers',
  unique_items: 'Unique items', unique_series: 'Unique series', movie_plays: 'Movies',
  episode_plays: 'Episodes', average_duration_ms: 'Average duration', source_watched_count: 'Flagged watched',
  average_engagement: 'Average engagement', engaged_count: 'Engaged plays', repeat_plays: 'Repeat plays',
}
const dimensions = {
  user: 'Viewer', media_type: 'Media type', item: 'Title', series: 'Series', season: 'Season',
  hour: 'Hour', day: 'Day', week: 'Week', month: 'Month', year: 'Year', platform: 'Platform',
  device: 'Device', product: 'Product', engagement_band: 'Engagement band',
}
type Metric = keyof typeof names
type Dimension = keyof typeof dimensions
const metric = choices(Object.keys(names) as [Metric, ...Metric[]])
const dimension = choices(Object.keys(dimensions) as [Dimension, ...Dimension[]])
const id = string().regex(/^[A-Za-z][A-Za-z0-9_]{0,39}$/)
const count = number().int().nonnegative()
const precision = count.max(6).nullish()
const metrics = array(metric).min(1).max(12)
const sectionSchema = union([
  strictObject({ type: choices(['kpi','table']), metrics, precision, duration_format: durationFormat.nullish(), comparison: boolean().nullish(), breakdown: id.nullish() }),
  strictObject({ type: choices(['bar','distribution','ranked','time_series']), metric, precision, breakdown: id, duration_format: durationFormat.nullish(),
    category: choices(['movies','series']).nullish(), orientation: choices(['vertical','horizontal']).nullish() }),
])
const measures = object({
  values: partialRecord(metric, number().nonnegative().nullable()), plays: count,
  eligible_runtimes: count.nullable(), missing_item_ids: count, missing_series_ids: count,
})
const interval = object({
  start: string().nullable(), first_record: string().nullish(), last_record: string().nullish(),
  history_complete: literal('unknown').optional(), end_exclusive: string(), open_plays: count, page_traversal_complete: literal(true),
  totals: measures, breakdowns: record(id, object({
    truncated: boolean(), group_count: count,
    rows: array(measures.extend({ dimensions: partialRecord(dimension, string()) })).max(100),
  })),
})
const schema = object({
  version: literal('watch-dashboard/1'),
  presentation: strictObject({
    ...localized, duration_format: durationFormat.default('human'), sections: array(sectionSchema).min(1).max(8),
    source_position: choices(['header','footer']).default('header'),
    expand_definitions: boolean().default(false), expand_coverage: boolean().default(false),
  }),
  query: object({ scope: choices(['server','self']).optional(), user: literal(null).optional(),
    viewer: string().nullish(), timezone: string().optional(), metrics, breakdowns: array(object({ id, dimensions: array(dimension).min(1).max(2),
    sort: object({ metric, direction: choices(['desc','asc']) }).nullish() })).max(5) }),
  report: object({
    version: literal('watch-statistics/1'), source: literal('Tracearr public v2 history'),
    scope: choices(['server','self']), subject: literal(null).optional(), timezone: string(), observed_at: string(), viewer: string().nullish(),
    fetched_at: string().nullish(), strategy: choices(['direct','prepared']).optional(),
    filters: object({ media_types: array(choices(['movie','episode'])), platform: string().nullish(),
      rating_key: count.nullish(), show_rating_key: count.nullish(), source_watched: boolean().nullish() }),
    coverage: array(string()), definitions: partialRecord(metric, string()),
    current: interval, previous: interval.nullable(),
    changes: partialRecord(metric, object({ difference: number().nullable(), percent: number().nullable() })).nullable(),
  }),
})
type Dashboard = Infer<typeof schema>
type Period = Infer<typeof interval>

function normalize(input: unknown) {
  const parsed = schema.safeParse(input)
  if (!parsed.success) return null
  const { presentation, query, report } = parsed.data
  // Older server payloads omitted query.scope. Personal reports always require
  // an explicit self query, no selector and a fresh direct result.
  if ((query.scope ?? 'server') !== report.scope || (query.viewer ?? null) !== (report.viewer ?? null)
    || (query.timezone && query.timezone !== report.timezone)) return null
  if (report.scope === 'self') {
    if (report.viewer != null || report.strategy !== 'direct' || !report.fetched_at) return null
    for (const period of [report.current, report.previous]) {
      if (!period) continue
      if ((period.totals.values.active_users ?? 0) > 1) return null
      for (const group of Object.values(period.breakdowns)) {
        if (group.rows.some(row => row.dimensions.user != null && row.dimensions.user !== 'Self')) return null
      }
    }
  }
  if (presentation.timezone && presentation.timezone !== report.timezone) return null
  for (const s of presentation.sections) {
    const keys = 'metric' in s ? [s.metric] : s.metrics
    if (keys.some(k => !query.metrics.includes(k) || !report.definitions[k] || !(k in report.current.totals.values))) return null
    if ('metrics' in s && s.comparison && (s.breakdown || !report.previous)) return null
    if (!s.breakdown) {
      if (report.previous && keys.some(k => !(k in report.previous!.totals.values) || !report.changes?.[k])) return null
      continue
    }
    const group = report.current.breakdowns[s.breakdown]
    const b = query.breakdowns.find(b => b.id === s.breakdown)
    if (!group || !b || s.type === 'kpi') return null
    if ('metric' in s && s.category && (s.type !== 'ranked' || !b.dimensions.includes('media_type') ||
      !b.dimensions.includes(s.category === 'movies' ? 'item' : 'series'))) return null
    if (s.type === 'ranked' && b.sort?.metric !== s.metric) return null
    if (s.type === 'time_series' && (b.sort || b.dimensions.length !== 1 || !['hour','day','week','month','year'].includes(b.dimensions[0]))) return null
    if (group.rows.some(r => b.dimensions.some(d => !(d in r.dimensions)) || keys.some(k => !(k in r.values)))) return null
  }
  return parsed.data
}

function format(k: Metric, n: number | null | undefined, locale: string, style: Infer<typeof durationFormat>, precision?: number | null) {
  if (n == null) return 'Unavailable'
  if (k.endsWith('_ms')) return duration(n, style, locale, precision)
  const percent = k === 'average_engagement'
  return n.toLocaleString(locale, { style: percent ? 'percent' : 'decimal', maximumFractionDigits: precision ?? (percent ? 1 : 0) })
}

function grid(columns: string[], rows: string[][]) {
  const root = textNode('', '')
  const fields = Object.fromEntries(columns.map((label, i) => [String(i), { label, formats: ['text'] }]))
  const draw = tableView(root, { fields, defaults: [], composites: {}, key: r => String(r[0]) })
  draw(rows.map(r => Object.fromEntries(r.map((v, i) => [String(i), v]))), {
    layout: 'table', columns: Object.keys(fields).map(field => ({ field, wrap: true })),
    responsive: 'cards', show_posters: false, poster_size: 'medium',
  }, columns.join(', '), 'No groups reported')
  return root
}

function totals(section: HTMLElement, data: Dashboard, s: Extract<Infer<typeof sectionSchema>, { metrics: Metric[] }>) {
  const { current, previous, changes } = data.report
  const locale = data.presentation.locale ?? 'en-US'
  const compare = previous && s.comparison !== false
  const cards = textNode('kpis', '')
  const rows = s.metrics.map(k => {
    const print = (v?: number | null) => format(k, v, locale, s.duration_format ?? data.presentation.duration_format, s.precision)
    const value = print(current.totals.values[k])
    const card = textNode('kpi', '')
    card.append(textNode('category', names[k]), textNode('total', value))
    cards.append(card)
    const cells = [names[k], value]
    if (compare && previous) {
      const old = print(previous.totals.values[k])
      const delta = changes![k]!
      const diff = delta.difference
      const change = diff != null && k === 'average_engagement'
        ? (diff * 100).toLocaleString(locale, { signDisplay: 'exceptZero', maximumFractionDigits: s.precision ?? 1 }) + ' pp'
        : (diff != null && diff > 0 ? '+' : '') + print(diff)
      const pct = delta.percent == null ? 'Unavailable' : delta.percent.toLocaleString(locale,
        { signDisplay: 'exceptZero', maximumFractionDigits: s.precision ?? 1 }) + '%'
      cells.push(old, change, pct)
      card.append(textNode('change', diff == null ? 'Unavailable' : change + ' · ' + pct), note('Comparison ' + old))
    }
    return cells
  })
  section.append(s.type === 'kpi' ? cards : grid(['Metric', 'Current', ...(compare ? ['Comparison','Difference','Change'] : [])], rows))
}

function coverage(p: Period) {
  const t = p.totals
  return [t.eligible_runtimes == null ? 'Runtime coverage not evaluated' : 'Runtime coverage ' + t.eligible_runtimes + '/' + t.plays,
    p.open_plays + ' open plays', t.missing_item_ids && t.missing_item_ids + ' missing item IDs',
    t.missing_series_ids && t.missing_series_ids + ' missing series IDs'].filter(Boolean).join(' · ')
}

mount('PlexIntel watch statistics', normalize, (root, data) => {
  const { report, query, presentation } = data
  const { current, previous, filters } = report
  const stamp = (iso: string) => iso.replace('T', ' ').replace('.000Z', 'Z')
  const intervalText = (p: Period) => (p.start ? stamp(p.start) : 'Lifetime · available history') + ' → ' + stamp(p.end_exclusive) + ' (exclusive)'
  const scope = report.scope === 'self' ? 'Personal · Only you' : report.viewer ? 'Server · Selected viewer' : 'Server-wide'
  const source = textNode('source', [report.source, report.timezone].filter(Boolean).join(' · '))
  if (presentation.source_position === 'header') root.append(source)
  const observed = (p: Period) => p.first_record && p.last_record
    ? 'Matching starts ' + stamp(p.first_record) + ' → ' + stamp(p.last_record)
    : p.totals.plays === 0 ? 'No qualifying records. Activity unknown.' : ''
  if (report.fetched_at) root.append(note('Fetched ' + stamp(report.fetched_at) + ' · ' + report.strategy + ' · Historical completeness unknown'))
  root.append(note(intervalText(current)), note(observed(current)), note([filters.media_types.join(' + '), filters.platform,
      filters.rating_key && 'Selected item', filters.show_rating_key && 'Selected series',
      filters.source_watched != null && 'Watched flag ' + filters.source_watched].filter(Boolean).join(' · ')),
    note(coverage(current)))
  if (previous) root.append(note('Comparison ' + intervalText(previous)), note(observed(previous)), note(coverage(previous)))
  for (const s of presentation.sections) {
    const container = document.createElement('section')
    root.append(container)
    if (!s.breakdown) {
      if ('metrics' in s) totals(container, data, s)
      continue
    }
    const group = current.breakdowns[s.breakdown]
    const b = query.breakdowns.find(b => b.id === s.breakdown)!
    const keys = 'metric' in s ? [s.metric] : s.metrics
    // Display a subset of the ordered service rows. Never total across categories or invent missing groups.
    const category = s.type === 'ranked' ? s.category : null
    const rows = category ? group.rows.filter(r => r.dimensions.media_type === (category === 'movies' ? 'movie' : 'episode')) : group.rows
    const dims = category ? b.dimensions.filter(d => d !== 'media_type') : b.dimensions
    const labels = dims.map(d => dimensions[d])
    const values = keys.map(k => names[k])
    const by = category === 'movies' ? 'Movie' : labels.join(' / ')
    container.append(heading(values.join(' · ') + ' by ' + by))
    if (group.truncated) container.append(note('Partial source · received ' + group.rows.length + ' of ' + group.group_count + ' groups'))
    if (!rows.length) { container.append(note('No groups reported')); continue }
    const cells = rows.map(row => [...dims.map(d => row.dimensions[d]!),
      ...keys.map(k => format(k, row.values[k], presentation.locale ?? 'en-US', s.duration_format ?? presentation.duration_format, s.precision))])
    const table = () => grid([...labels, ...values], cells)
    if (!('metric' in s)) { container.append(table()); continue }
    const points = rows.map((row, i) => ({
      label: cells[i].slice(0, labels.length).join(' · '), value: row.values[s.metric]!, display: cells[i][labels.length],
    }))
    if (s.type === 'time_series') {
      container.append(timeline(points, b.dimensions[0]), note('Only reported buckets are plotted. Missing intervals are left blank.'))
    } else {
      const chart = bars(points, s.orientation === 'vertical', s.type === 'ranked')
      if (dims.includes('user') && s.orientation !== 'vertical') {
        // Reserve enough room for ranked pseudonyms without splitting ordinary words on mobile.
        for (const row of chart.querySelectorAll('li')) {
          row.style.gridTemplateColumns = 'minmax(0, 1fr) minmax(0, 1fr) fit-content(30%)'
        }
      }
      container.append(chart)
    }
    container.append(disclosure('View data', table()))
  }
  const definitions = disclosure('Metric definitions',
    ...query.metrics.map(k => note(names[k] + ' — ' + report.definitions[k])),
    ...(previous ? [note('pp means percentage points. Change is relative to the comparison period.')] : []))
  const notes = disclosure('Coverage and reporting boundaries', ...report.coverage.map(note), note('Observed ' + report.observed_at))
  definitions.open = presentation.expand_definitions
  notes.open = presentation.expand_coverage
  root.append(definitions, notes)
  if (presentation.source_position === 'footer') root.append(source)
  return [scope, report.viewer, current.totals.plays + (current.totals.plays === 1 ? ' play' : ' plays')].filter(Boolean).join(' · ')
}, prepareView)
