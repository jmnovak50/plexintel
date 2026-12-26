import { canonicalPoster, createPoster } from './poster'
import { object, number, string, array, type infer as Infer } from 'zod'
import { connectView } from './bridge'
import fields from '../../api/resources/recent_addition_fields.json'
import { presentationSchema, episodeLabel } from './presentation'
import { tableView, textNode } from './table'

const presentation = presentationSchema(fields)

const itemSchema = object({
  rating_key: number().int().positive(),
  title: string(),
  media_type: string(),
  show_title: string().nullable().default(null),
  season_number: number().int().nullable().default(null),
  episode_number: number().int().nullable().default(null),
  year: number().int().nullable().default(null),
  summary: string().nullable().default(null),
  rating: number().nullable().default(null),
  duration: number().int().nullable().default(null),
  duration_formatted: string().nullable().default(null),
  genres: string().nullable().default(null),
  actors: string().nullable().default(null),
  directors: string().nullable().default(null),
  added_at: string().nullable().default(null),
  changed_at: string().nullable().default(null),
  poster_url: string().nullable().default(null),
})
const resultSchema = object({
  presentation: presentation.nullish(),
  items: array(itemSchema),
  count: number().int().nonnegative().optional(),
  days: number().int().positive().nullish(),
})
type Item = Infer<typeof itemSchema>

function normalize(value: unknown) {
  const parsed = resultSchema.safeParse(value)
  if (!parsed.success) return null
  const { items, count, days } = parsed.data
  if (count !== undefined && count !== items.length) return null
  return {
    presentation: parsed.data.presentation ?? presentation.parse({}),
    days: days ?? null,
    count: items.length,
    items: items.map(item => ({ ...item, poster_url: canonicalPoster(item.rating_key, item.poster_url) })),
  }
}

const itemsRoot = document.getElementById('items')!
const summaryRoot = document.getElementById('window-summary')!
const heading = document.querySelector('h1')!
const subtitle = document.getElementById('subtitle')!

const draw = tableView<Item>(itemsRoot, {
  fields,
  key: item => String(item.rating_key),
  defaults: ['title', 'media_type', 'year', 'added_at'].map(field => ({ field, wrap: true })),
  image: createPoster,
  composites: {
    episode: row => episodeLabel(row.season_number, row.episode_number),
    title_year: row => String(row.title) + (row.year != null ? ' (' + row.year + ')' : ''),
    series_title: row => [row.show_title, row.title].filter(Boolean).join(' · '),
  },
  decorateDefault(cell, item, column, spec) {
    if (column.field === 'added_at') cell.classList.add('cell-added')
    if (column.field !== 'title') return
    const wrap = textNode('title-wrap', '')
    wrap.append(textNode('title', item.title || 'Untitled'))
    if (item.show_title) wrap.append(textNode('show-title', item.show_title))
    const code = episodeLabel(item.season_number, item.episode_number)
    if (code) wrap.append(textNode('episode-label', code))
    cell.className = 'title-cell'
    cell.replaceChildren(wrap)
    if (spec.show_posters) cell.prepend(createPoster(item))
  },
})

function render(result: NonNullable<ReturnType<typeof normalize>>) {
  const { count, days, presentation: spec } = result
  heading.textContent = spec.title ?? 'Recent additions'
  subtitle.textContent = spec.subtitle ?? ''
  subtitle.hidden = !spec.subtitle
  summaryRoot.textContent = count + (count === 1 ? ' item' : ' items')
    + (days === null ? '' : ' from the past ' + days + ' days')
  draw(result.items, spec, heading.textContent, 'No recent library additions were supplied for this view.')
}

void connectView({
  name: 'PlexIntel Recent Additions',
  normalize,
  render,
  status: message => { summaryRoot.textContent = message },
})
