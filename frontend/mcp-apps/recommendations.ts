import { array, enum as choices, literal, number, object, string } from 'zod'
import fields from '../../api/resources/recommendation_fields.json'
import { canonicalPoster, createPoster } from './poster'
import { ordered, presentationSchema, type Column } from './presentation'
import { disclosure, mount, note } from './private'
import { tableView, textNode } from './table'

const text = string().nullish()
const item = object({
  rank: number().int().positive(), rating_key: number().int().positive(), title: string(),
  media_type: string(), year: number().int().nullish(), show_title: text, poster_url: text,
  score: number().min(0).max(1), scored_at: text, summary: text, genres: text,
  duration: number().int().nullish(), title_traits: array(string()), taste_match: text, explanation: text,
})
const schema = object({
  version: literal('recommendations/1'), source: literal('PlexIntel predictions'),
  count: number().int().min(0).max(250), items: array(item).max(250),
  query: object({ limit: number().int().min(1).max(250), view: text, media_type: text,
    order_by: object({ field: choices(['score','title','year','media_type']), direction: choices(['asc','desc']) }) }),
  presentation: presentationSchema(fields),
})

function normalize(input: unknown) {
  const parsed = schema.safeParse(input)
  if (!parsed.success) return null
  const { count, items, presentation, query, source } = parsed.data
  if (presentation.sort && ['why', 'poster_url'].includes(presentation.sort.field)) return null
  if (!presentation.columns || count !== items.length || count > query.limit || items.some((r, i) => r.rank !== i + 1)) return null
  if (presentation.columns.some(c => c.label && ['score','rank','why','title_traits','taste_match','explanation'].includes(c.field))) return null
  return { count, query, presentation, source, items: items.map(r => ({
    ...r, poster_url: canonicalPoster(r.rating_key, r.poster_url),
    title_traits: r.title_traits.filter(t => t.trim()).join(' · '),
  })) }
}
type Item = NonNullable<ReturnType<typeof normalize>>['items'][number]

function evidence(row: Item, column: Column) {
  if (column.field !== 'why') return
  const evidence = []
  if (row.title_traits) evidence.push(textNode('value', 'Title Traits · ' + row.title_traits))
  if (row.taste_match?.trim()) evidence.push(textNode('value', 'Taste Match · ' + row.taste_match))
  if (row.explanation?.trim()) evidence.push(textNode('value', 'Legacy explanation · ' + row.explanation))
  if (!evidence.length) return note('No explanation available')
  return disclosure('Why?', ...evidence, note('SHAP-derived traits are associations. Viewing connections are factual context. Neither establishes the cause of a score.'))
}

function button(label: string) {
  const control = document.createElement('button')
  control.type = 'button'
  control.textContent = label
  return control
}

mount('PlexIntel recommendations', normalize, (root, { count, query, source, items, presentation: spec }) => {
  const rollup = items.some(i => i.media_type === 'show' || i.media_type === 'season')
  const order = query.order_by
  const label = fields[order.field].label
  const direction = order.direction === 'desc' ? 'descending' : 'ascending'
  const view = query.view ?? query.media_type ?? 'All'
  root.append(textNode('source', [source, view.charAt(0).toUpperCase() + view.slice(1),
    'Ranked by ' + label.toLowerCase() + ' ' + direction].join(' · ')))
  if (spec.title) root.append(textNode('caption', spec.title))
  if (spec.subtitle) root.append(note(spec.subtitle))
  if (rollup) root.append(note('Show and season scores are rollups of eligible episode predictions.'))
  if (spec.columns?.some(c => c.field === 'title_traits')) root.append(note('Title Traits are SHAP-derived associations.'))
  const controls = textNode('controls', '')
  const list = textNode('', '')
  const more = button('Show more')
  root.append(controls, list, more)
  const table = button('Table')
  const cards = button('Cards')
  const sort = document.createElement('select')
  sort.title = 'Reorder the returned selection only. Rank reflects the original query.'
  sort.setAttribute('aria-label', 'Sort returned recommendations')
  sort.add(new Option('Original rank', ''))
  const sortable = new Set(spec.columns?.map(c => c.field))
  if (spec.sort) sortable.add(spec.sort.field)
  for (const field of sortable) {
    if (['poster_url', 'why'].includes(field)) continue
    const name = fields[field as keyof typeof fields].label
    sort.add(new Option(name + ' ↓', field + ':desc'))
    sort.add(new Option(name + ' ↑', field + ':asc'))
  }
  sort.value = spec.sort ? spec.sort.field + ':' + spec.sort.direction : ''
  controls.append(table, cards, sort)
  const draw = tableView<Item>(list, {
    fields, defaults: [], key: row => String(row.rank), image: createPoster, customCell: evidence,
    composites: {
      title_year: r => String(r.title) + (r.year == null ? '' : ' (' + r.year + ')'),
      series_title: r => [r.show_title, r.title].filter(Boolean).join(' · '),
    },
  })
  const layout = (isCard: boolean) => {
    spec.layout = isCard ? 'cards' : 'table'
    table.setAttribute('aria-pressed', String(!isCard))
    cards.setAttribute('aria-pressed', String(isCard))
    list.classList.toggle('cards', isCard)
    list.classList.toggle('scroll', !isCard && spec.responsive === 'scroll')
  }
  table.onclick = () => layout(false)
  cards.onclick = () => layout(true)
  const batch = 25
  function renderPage() {
    const rows = ordered(items, spec, fields)
    let visible = Math.min(batch, rows.length)
    const append = draw(rows.slice(0, visible), spec, 'Recommendations', 'No eligible recommendations')
    function update() {
      more.hidden = visible >= rows.length
      more.textContent = 'Show ' + Math.min(batch, rows.length - visible) + ' more · ' + visible + ' of ' + count
    }
    more.onclick = () => {
      const extra = rows.slice(visible, visible + batch)
      append?.(extra)
      visible += extra.length
      update()
    }
    update()
    layout(spec.layout === 'cards')
  }
  sort.onchange = () => {
    const [field, direction] = sort.value.split(':')
    spec.sort = field ? { field, direction: direction === 'desc' ? 'desc' : 'asc' } : null
    renderPage()
  }
  renderPage()
  return count + (count === 1 ? ' recommendation' : ' recommendations')
})
