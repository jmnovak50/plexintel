import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { after, before, test } from 'node:test'
import { build } from 'esbuild'
import { firefox } from 'playwright'
import { LATEST_PROTOCOL_VERSION } from '@modelcontextprotocol/ext-apps'

const recentHtml = await readFile(new URL('../../api/resources/recent_library_additions.html', import.meta.url), 'utf8')
const origin = 'https://plexintel.kabolly.com'
const poster = key => `${origin}/api/posters/${key}?w=180`
const movie = { title: 'Movie <b>fixture</b>', media_type: 'movie', year: 2026,
  rating_key: 42, poster_url: poster(42), added_at: '2026-03-04T12:00:00Z' }
const episode = { title: 'Pilot', media_type: 'episode', show_title: 'Show',
  season_number: 1, episode_number: 2, rating_key: 43, poster_url: poster(43) }
const result = { items: [movie, episode], count: 2, days: 7 }
const empty = { items: [], count: 0 }
const host = { hostInfo: { name: 'Fixture', version: '1' }, hostCapabilities: {}, hostContext: {},
  protocolVersion: LATEST_PROTOCOL_VERSION }
const posterCsp = `default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src ${origin}`
let browser
before(async () => {
  browser = await firefox.launch({ executablePath: process.env.PLAYWRIGHT_FIREFOX_EXECUTABLE_PATH })
})
after(async () => { await browser?.close() })

// Run the exact packaged resource as opaque srcdoc. All requests are intercepted,
// including the canonical HTTPS URLs. No real user data, server, cookies or DNS.
async function widget(t, { resource = 'recent_library_additions', legacy, official = false, payload = result, deferResize = false } = {}) {
  const html = resource === 'recent_library_additions' ? recentHtml :
    await readFile(new URL(`../../api/resources/${resource}.html`, import.meta.url), 'utf8')
  const csp = resource === 'watch_statistics' ? posterCsp.replace(origin, "'none'") : posterCsp
  const page = await browser.newPage()
  const requests = [], errors = []
  page.setDefaultTimeout(12000)
  page.on('pageerror', e => errors.push(e.message))
  t.after(async () => {
    await page.close()
    assert.deepEqual(errors, [])
  })
  await page.route('**/*', route => {
    const url = route.request().url()
    if (url === 'https://host.invalid/') return route.fulfill({ contentType: 'text/html',
      body: '<iframe width="950" height="700" sandbox="allow-scripts" referrerpolicy="no-referrer"></iframe>' })
    requests.push(url)
    if (resource === 'recommendations' && [42, 44, 45].some(k => poster(k) === url)) {
      const tone = url === poster(42) ? '#246760' : url === poster(44) ? '#804133' : '#37517f'
      return route.fulfill({ contentType: 'image/svg+xml', body:
        `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 270" width="180" height="270">
          <rect width="180" height="270" fill="${tone}"/><circle cx="110" cy="115" r="53" fill="#f5cb85"/>
          <path d="M0 85L130 220L180 140V270H0Z" fill="#122d3a"/><path d="M0 240L180 130V270H0Z" fill="#081a28"/>
          <text x="90" y="47" font-size="17" font-family="sans-serif" fill="#fff" text-anchor="middle">SAMPLE</text>
        </svg>` })
    }
    if (url === poster(42)) return route.fulfill({ contentType: 'image/svg+xml',
      body: '<svg xmlns="http://www.w3.org/2000/svg" width="180" height="270"><rect width="180" height="270" fill="navy"/></svg>' })
    return route.abort()
  })
  await page.goto('https://host.invalid/')
  if (official) {
    const bundle = await build({ stdin: { resolveDir: new URL('..', import.meta.url).pathname,
      contents: `import { AppBridge, PostMessageTransport } from '@modelcontextprotocol/ext-apps/app-bridge'
        window.start = async (parentFrame, payload) => {
          const bridge = new AppBridge(null, { name: 'Test host', version: '1' }, {}, { hostContext: {} })
          bridge.oninitialized = async () => {
            await bridge.sendToolInput({arguments: {items: payload.items}})
            await bridge.sendToolResult({content: [], structuredContent: payload})
          }
          await bridge.connect(new PostMessageTransport(parentFrame, parentFrame))
        }` }, write: false, bundle: true, platform: 'browser' })
    await page.addScriptTag({ content: bundle.outputFiles[0].text })
  }
  await page.evaluate(async ({ html, csp, legacy, result, deferResize }) => {
    const iframe = document.querySelector('iframe')
    window.messages = []
    window.send = message => iframe.contentWindow.postMessage({ jsonrpc: '2.0', ...message }, '*')
    window.addEventListener('message', event => {
      if (event.source === iframe.contentWindow) window.messages.push(event.data)
    })
    if (window.start) await window.start(iframe.contentWindow, result)
    const prelude = legacy ? '<script>window.openai={toolOutput:' + JSON.stringify(legacy).replaceAll('<', '\\u003c') + '}</script>' : ''
    const defer = deferResize
      ? '<script>window.framesPending=[];window.requestAnimationFrame=f=>framesPending.push(f)</script>' : ''
    iframe.srcdoc = `<meta http-equiv="Content-Security-Policy" content="${csp}">` + defer + prelude + html
  }, { html, csp, legacy, result: payload, deferResize })
  await page.waitForFunction(() => messages.some(m => m.method === 'ui/initialize'))
  const frame = page.frames()[1]
  const init = await page.evaluate(() => messages[0])
  const summary = frame.locator('#window-summary')
  const send = message => page.evaluate(m => window.send(m), message)
  const deliver = structuredContent => send({ method: 'ui/notifications/tool-result',
    params: { content: [], structuredContent } })
  const globals = toolOutput => frame.evaluate(toolOutput => {
    dispatchEvent(new CustomEvent('openai:set_globals', { detail: { globals: { toolOutput } } }))
  }, toolOutput)
  const ready = async () => {
    await send({ id: init.id, result: host })
    await page.waitForFunction(() => messages.some(m => m.method === 'ui/notifications/initialized'))
    await send({ method: 'ui/notifications/tool-input', params: { arguments: {} } })
  }
  const wait = text => frame.waitForFunction(text =>
    document.querySelector('#window-summary').textContent.includes(text), text)
  return { page, frame, init, summary, ready, send, deliver, globals, requests, wait }
}

test('official AppBridge delivers input and results only after initialization', async t => {
  const { page, init, wait } = await widget(t, { official: true })
  assert.equal(init.jsonrpc, '2.0')
  assert.equal(init.method, 'ui/initialize')
  assert.equal(init.params.protocolVersion, LATEST_PROTOCOL_VERSION)
  assert.deepEqual(init.params.appCapabilities, {})
  assert.ok(init.params.appInfo.name)
  await wait('2 items')
  await page.waitForFunction(() => messages.some(m => m.method === 'ui/notifications/size-changed' && m.params.height > 0))
  assert.deepEqual(await page.evaluate(() => messages.filter(m => !m.method.endsWith('size-changed')).map(m => m.method)),
    ['ui/initialize', 'ui/notifications/initialized'])
})

test('CSP allows a first-cell poster, preserves accessible rows and switches to cards', async t => {
  const { page, frame, ready, deliver, wait, requests } = await widget(t)
  await ready()
  await deliver(result)
  await wait('2 items from the past 7 days')
  const rows = frame.locator('article[role=row]')
  const first = rows.first().locator('> [role=cell]:first-child')
  const image = first.locator('img')
  await image.evaluate(img => img.decode())
  assert.equal(await image.evaluate(img => img.naturalWidth), 180)
  assert.equal(await image.getAttribute('alt'), 'Poster for ' + movie.title)
  assert.equal(await image.getAttribute('loading'), 'lazy')
  assert.equal(await first.locator('.title').textContent(), movie.title)
  assert.equal(await first.locator('b').count(), 0)
  assert.match(await rows.first().innerText(), /movie[\s\S]*2026/)
  assert.equal(await rows.last().locator('.episode-label').textContent(), 'S01E02')
  assert.equal(await rows.last().locator('.show-title').textContent(), 'Show')
  await rows.last().getByRole('img', { name: 'Poster unavailable for Pilot' }).waitFor()
  assert.deepEqual(requests.sort(), [poster(42), poster(43)])
  for (const width of [950, 661, 660, 375]) {
    await page.locator('iframe').evaluate((el, width) => el.width = width, width)
    await frame.waitForFunction(w => innerWidth === w, width)
    assert.equal(await frame.locator('.header').isVisible(), width > 660)
    assert.equal(await rows.first().locator('.label').first().isVisible(), width <= 660)
    assert.equal(await image.isVisible(), true)
    assert.equal(await frame.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
  }
  await deliver({ items: [{ ...movie, poster_url: 'https://untrusted.invalid/image' },
    { ...episode, poster_url: poster(42) }, { ...movie, poster_url: null }] })
  await wait('3 items')
  assert.equal(await frame.locator('.poster-placeholder').count(), 3)
  assert.equal(await frame.locator('img').count(), 0)
  assert.equal(requests.length, 2)
})

test('immediate globals, wrapped globals and standard results share one render, updates still work', async t => {
  const { page, frame, ready, deliver, globals, wait, requests } = await widget(t, { legacy: result })
  await wait('2 items')
  await frame.evaluate(() => { window.firstPoster = document.querySelector('img') })
  await globals({ structuredContent: result })
  await ready()
  await deliver({ ...result, items: [{ ...movie, extra: 1, show_title: null }, episode] })
  await deliver(result)
  await globals(result)
  await page.waitForTimeout(150)
  assert.equal(await frame.evaluate(() => document.querySelector('img') === window.firstPoster), true)
  assert.equal(requests.filter(url => url === poster(42)).length, 1)
  await deliver(empty)
  await wait('0 items')
  assert.match(await frame.locator('.empty').innerText(), /No recent library additions/)
  await globals({ structuredContent: result })
  await wait('2 items')
  assert.equal(await frame.getByRole('table').count(), 1)
})

test('rejects premature, wrong-id, foreign-frame, wrong-origin and invalid messages', async t => {
  const { page, frame, send, init, wait, ready, deliver, summary } = await widget(t)
  await send({ id: init.id + 1, result: host })
  await deliver(result)
  await frame.evaluate(({ init, host }) => window.postMessage({ jsonrpc: '2.0', id: init.id, result: host }, '*'),
    { init, host })
  await page.waitForTimeout(100)
  assert.equal(await page.evaluate(() => messages.length), 1)
  await ready()
  const notification = { jsonrpc: '2.0', method: 'ui/notifications/tool-result', params: { content: [], structuredContent: result } }
  await send({ ...notification, jsonrpc: '1.0' })
  await send({ ...notification, id: 99 })
  await send({ ...notification, method: 'unrelated' })
  await frame.evaluate(data => {
    window.postMessage(data, '*')
    // Firefox disallows a cross-origin WindowProxy in MessageEventInit.
    const event = new MessageEvent('message', { origin: 'https://other.invalid', data })
    Object.defineProperty(event, 'source', { value: window.parent })
    dispatchEvent(event)
  }, notification)
  await page.waitForTimeout(100)
  assert.match(await summary.innerText(), /Waiting/)
  await deliver(empty)
  await wait('0 items')
})

for (const [name, reply] of Object.entries({
  incompatible: { result: { ...host, protocolVersion: 'unknown' } },
  malformed: { result: { protocolVersion: LATEST_PROTOCOL_VERSION } },
  failure: { error: { code: -32603, message: 'synthetic failure' } },
})) {
  test(`initialization ${name} is never acknowledged and permits late legacy recovery`, async t => {
    const { page, send, init, wait, globals } = await widget(t)
    await send({ id: init.id, ...reply })
    await wait('Unable to initialize')
    assert.equal(await page.evaluate(() => messages.some(m => m.method === 'ui/notifications/initialized')), false)
    await globals(result)
    await wait('2 items')
  })
}

test('timeout preserves existing legacy output and stops waiting on a silent host', async t => {
  const legacy = await widget(t, { legacy: { structuredContent: empty } })
  const silent = await widget(t)
  silent.page.setDefaultTimeout(15000)
  await silent.wait('Unable to initialize')
  assert.equal(await legacy.summary.innerText(), '0 items')
  await silent.globals(result)
  await silent.wait('2 items')
})

test('missing, malformed and error results are distinct from a valid empty set', async t => {
  const { send, ready, wait, deliver, globals, frame } = await widget(t)
  await ready()
  await send({ method: 'ui/notifications/tool-result', params: { content: [] } })
  await wait('usable results')
  await deliver({ items: [null] })
  await deliver({ items: 'wrong' })
  await globals({ items: [movie], count: 2 })
  await send({ method: 'ui/notifications/tool-result', params: { isError: true, content: [], structuredContent: result } })
  await send({ method: 'ui/notifications/tool-cancelled', params: {} })
  await wait('cancelled')
  assert.equal(await frame.locator('#items > *').count(), 0)
  await deliver(empty)
  await wait('0 items')
})

test('teardown acknowledges the host and releases both delivery paths', async t => {
  const { page, frame, ready, deliver, send, globals, wait } = await widget(t)
  await ready()
  await deliver(empty)
  await wait('0 items')
  await send({ id: 'bye', method: 'ui/resource-teardown', params: {} })
  await page.waitForFunction(() => messages.some(m => m.id === 'bye' && m.result))
  await globals(result)
  await deliver(result)
  await page.waitForTimeout(100)
  assert.equal(await frame.locator('article').count(), 0)
})

const columns = (...fields) => fields.map(field => typeof field === 'string' ? { field } : field)
const values = (frame, row = 0) => frame.locator('article').nth(row).locator('.value').allTextContents()
const visibleFields = frame => frame.locator('article').first().locator('[role=cell]')
  .evaluateAll(cells => cells.map(c => c.dataset.field))
const compact = s => s.replace(/\s+/gu, ' ')
const detailed = {
  ...movie, rating: 7.25, summary: 'Very long text. '.repeat(160) + 'x'.repeat(240),
  actors: 'A, B', genres: 'Adventure, Drama', directors: 'C, D',
  duration: 5430000, duration_formatted: '01:30:30',
  added_at: '2026-12-26T01:40:00.123456Z', changed_at: null,
}
async function resize({ page, frame }, width) {
  await page.locator('iframe').evaluate((el, width) => el.width = width, width)
  await frame.waitForFunction(w => innerWidth === w, width)
  assert.equal(await frame.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
}

test('official SDK renders ordered poster, title, rating, long summary and localized date with no extras', async t => {
  const presentation = {
    title: 'December films', subtitle: 'Library selection', locale: 'en-US',
    columns: columns({ field: 'poster_url', size: 'small' }, 'title',
      { field: 'rating', align: 'right', precision: 1 }, 'summary',
      { field: 'added_at', label: 'Date & Time Added', format: 'datetime', timezone: 'America/Chicago' }),
  }
  const app = await widget(t, { official: true, payload: { items: [detailed], presentation } })
  const { frame, wait, requests } = app
  await wait('1 item')
  assert.equal(await frame.locator('h1').innerText(), presentation.title)
  assert.equal(await frame.locator('#subtitle').innerText(), presentation.subtitle)
  assert.deepEqual(await frame.getByRole('columnheader').allTextContents(),
    ['Poster', 'Title', 'Rating', 'Summary', 'Date & Time Added'])
  const image = frame.locator('article > :first-child img')
  await image.evaluate(img => img.decode())
  assert.equal((await image.boundingBox()).width, 54)
  assert.deepEqual(requests, [poster(42)])
  assert.equal(await frame.locator('[data-field=rating]').evaluate(e => getComputedStyle(e).textAlign), 'right')
  assert.deepEqual((await values(frame)).map(compact), [movie.title, '7.3', detailed.summary, 'Dec 25, 2026, 7:40 PM'])
  for (const width of [950, 661, 660, 375, 320]) {
    await resize(app, width)
    assert.deepEqual(await visibleFields(frame), presentation.columns.map(c => c.field))
    assert.equal(await frame.locator('.header').isVisible(), width > 660)
    assert.equal(await frame.locator('.long-text').evaluate(el => el.scrollWidth <= el.clientWidth), true)
  }
})

test('follow-up adds summary and time without duplicate rows or stale columns across delivery paths', async t => {
  const first = { items: [detailed], presentation: { columns: columns('poster_url', 'title') } }
  const app = await widget(t, { legacy: first })
  const { frame, wait, ready, deliver, globals } = app
  await wait('1 item')
  await resize(app, 360)
  assert.deepEqual(await visibleFields(frame), ['poster_url', 'title'])
  await frame.evaluate(() => { window.original = document.querySelector('article') })
  await ready()
  const next = { items: first.items, presentation: { timezone: 'America/Chicago',
    columns: columns('poster_url', 'title', 'summary', { field: 'added_at', format: 'datetime' }) } }
  await deliver(next)
  await frame.locator('.long-text').waitFor()
  await globals({ structuredContent: next })
  assert.deepEqual(await visibleFields(frame), ['poster_url', 'title', 'summary', 'added_at'])
  assert.equal(await frame.locator('article').count(), 1)
  assert.equal(await frame.locator('img').count(), 1)
  assert.equal(await frame.evaluate(() => document.querySelector('article') === window.original), true)
  assert.equal(compact((await values(frame))[2]), 'Dec 25, 2026, 7:40 PM')
  await globals({ items: [detailed], presentation: { columns: columns('poster_url', 'title', 'summary') } })
  assert.deepEqual(await visibleFields(frame), ['poster_url', 'title', 'summary'])
})

test('movie runtime, precision, bounded text, lists, labels and composites in cards', async t => {
  const { frame, ready, deliver, wait } = await widget(t)
  await ready()
  await deliver({ items: [detailed], presentation: { columns: columns('poster_url', 'rating', 'duration', 'added_at') } })
  await wait('1 item')
  assert.deepEqual(await visibleFields(frame), ['poster_url', 'rating', 'duration', 'added_at'])
  assert.deepEqual(await values(frame), ['7.3', '01:30:30', 'Dec 26, 2026'])
  await deliver({ items: [{ ...detailed, rating: 0.875 }], presentation: {
    layout: 'cards', title: 'Details', columns: columns(
      { field: 'title', format: 'title_year' }, 'actors', 'directors', 'genres',
      { field: 'summary', wrap: false, truncate: 4 }, { field: 'rating', format: 'percent', precision: 1 },
      'duration_formatted', 'rating_key') } })
  await frame.locator('.cards').waitFor()
  assert.deepEqual(await values(frame), [movie.title + ' (2026)', 'A · B', 'C · D', 'Adventure · Drama',
    'Very…', '87.5%', '01:30:30', '42'])
  assert.equal(await frame.locator('.nowrap').getAttribute('title'), detailed.summary)
  assert.equal(await frame.locator('.header').isVisible(), false)
  assert.equal(await frame.locator('img').count(), 0)
  assert.equal(await frame.locator('.label').first().isVisible(), true)
})

test('timestamp formats, DST transitions, unknown wall time, nulls and malformed dates', async t => {
  const { frame, ready, wait, deliver, requests } = await widget(t)
  await ready()
  const timestamps = ['2026-03-08T07:59:00Z', '2026-03-08T08:00:00Z', '2026-11-01T01:30:00',
    '2026-02-31T01:22:34Z', 'bad', null]
  await deliver({ items: timestamps.map((added_at, i) => ({ ...movie, rating_key: i + 1, added_at })),
    presentation: { timezone: 'America/Chicago', columns: columns(
      { field: 'added_at', format: 'time' }, { field: 'added_at', format: 'date', locale: 'en-GB' },
      'changed_at', 'summary', 'rating', 'duration') } })
  await wait('6 items')
  assert.deepEqual((await values(frame)).map(compact), ['1:59 AM', '8 Mar 2026', '—', '—', '—', '—'])
  assert.equal(compact((await values(frame, 1))[0]), '3:00 AM')
  assert.equal(compact((await values(frame, 2))[0]), '1:30 AM (local, offset unknown)')
  for (const i of [3, 4, 5]) assert.deepEqual(await values(frame, i), Array(6).fill('—'))
  assert.deepEqual(requests, [])
})

test('sorts stably with nulls last, respects fractional seconds and keeps episode identities', async t => {
  const app = await widget(t)
  const { frame, ready, wait, deliver, globals } = app
  const items = [null, 3, 3, 9].map((rating, i) => ({ ...episode, rating, rating_key: 43 + i,
    episode_number: i + 1, added_at: '2026-12-24T10:04:32.00000' + i + 'Z' }))
  const presentation = { sort: { field: 'rating', direction: 'desc' }, columns: columns(
    'poster_url', { field: 'title', format: 'series_title' }, { field: 'episode_number', format: 'episode' }, 'rating') }
  const keys = () => frame.locator('article').evaluateAll(rows => rows.map(r => r.dataset.key))
  await ready()
  await deliver({ items, presentation })
  await wait('4 items')
  assert.deepEqual(await keys(), ['46', '44', '45', '43'])
  assert.deepEqual(await values(frame), ['Show · Pilot', 'S01E04', '9.0'])
  await resize(app, 375)
  assert.equal(await frame.locator('.poster-placeholder').count(), 4)
  await globals({ items, presentation: { ...presentation, sort: { field: 'added_at' } } })
  assert.deepEqual(await keys(), ['43', '44', '45', '46'])
  await globals({ items: [], presentation })
  assert.equal(await frame.locator('article').count(), 0)
  assert.equal(await frame.locator('.empty').isVisible(), true)
})

test('wide selections scroll inside the widget and default poster controls also work', async t => {
  const app = await widget(t)
  const { frame, ready, deliver, wait, globals, page } = app
  await ready()
  await page.emulateMedia({ colorScheme: 'dark' })
  const manifest = JSON.parse(await readFile(new URL('../../api/resources/recent_addition_fields.json', import.meta.url)))
  await deliver({ items: [detailed], presentation: { responsive: 'scroll', columns: columns(...Object.keys(manifest)) } })
  await wait('1 item')
  for (const width of [950, 375]) {
    await resize(app, width)
    assert.equal(await frame.locator('#items').evaluate(n => n.scrollWidth > n.clientWidth), true)
    assert.deepEqual(await visibleFields(frame), Object.keys(manifest))
    assert.equal(await frame.locator('.header').isVisible(), true)
  }
  await globals({ items: [detailed], presentation: { show_posters: false } })
  assert.equal(await frame.locator('img').count(), 0)
  await globals({ items: [detailed], presentation: { poster_size: 'large' } })
  assert.equal((await frame.locator('.poster-frame').boundingBox()).width, 108)
})

test('malicious values are inert and unsupported specs never start a request', async t => {
  const { ready, deliver, frame, wait, globals, requests } = await widget(t)
  await ready()
  for (const bad of [{ html: '<script>' }, { timezone: 'Invalid/zone' }, { locale: '!!!' },
    { columns: columns('__proto__') }, { columns: columns({ field: 'title', format: 'image' }) },
    { columns: columns({ field: 'summary', size: 'url(https://invalid)' }) }]) {
    await globals({ items: [movie], presentation: bad })
    await wait('usable results')
    assert.equal(await frame.locator('article').count(), 0)
  }
  const attack = '<img src="https://attacker.invalid" onerror="alert(1)">'
  await deliver({ items: [{ ...movie, title: attack, summary: attack, poster_url: 'javascript:alert(1)' }],
    presentation: { title: attack, subtitle: attack, columns: columns('poster_url', { field: 'summary', label: attack }) } })
  await wait('1 item')
  for (const selector of ['h1', '#subtitle', '.value', '.header > :last-child']) {
    assert.equal(await frame.locator(selector).textContent(), attack)
  }
  assert.equal(await frame.locator('img').count(), 0)
  assert.deepEqual(requests, [])
})


test('teardown cancels a pending SDK size notification even after the frame callback was queued', async t => {
  const { page, frame, ready, send } = await widget(t, { deferResize: true })
  await ready()
  assert.ok(await frame.evaluate(() => framesPending.length > 0))
  await send({ method: 'ui/resource-teardown', id: 'stop', params: {} })
  await page.waitForFunction(() => messages.some(m => m.id === 'stop' && m.result))
  await frame.evaluate(async () => {
    await new Promise(resolve => setTimeout(resolve, 30))
    framesPending.splice(0).forEach(fn => fn(performance.now()))
    await new Promise(resolve => setTimeout(resolve, 30))
  })
  assert.equal(await page.evaluate(() => messages.some(m => m.method === 'ui/notifications/size-changed')), false)
})

// Synthetic figures intentionally do not add up. The UI must display the supplied totals.
const metrics = ['playback_count', 'watch_time_ms', 'average_engagement']
function measures(n) {
  return { values: { playback_count: n, watch_time_ms: 38765500, average_engagement: 0.731 },
    plays: n, eligible_runtimes: n, missing_item_ids: 0, missing_series_ids: 0 }
}
function groups(dimension, pairs) {
  return { group_count: pairs.length, truncated: false,
    rows: pairs.map(([label, n]) => ({ ...measures(n), dimensions: { [dimension]: label } })) }
}
const period = {
  start: '2026-01-02T12:00:00.000Z', end_exclusive: '2026-01-05T12:00:00.000Z', totals: measures(42),
  open_plays: 0, page_traversal_complete: true,
  breakdowns: { days: groups('day', [['2026-01-02', 8], ['2026-01-03', 17], ['2026-01-05', 12]]),
    platforms: groups('platform', [['Web', 12], ['TV', 4], ['iOS', 6]]) },
}
const dashboard = {
  version: 'watch-dashboard/1',
  query: { metrics, breakdowns: [{ id: 'days', dimensions: ['day'] },
    { id: 'platforms', dimensions: ['platform'], sort: { metric: 'playback_count', direction: 'desc' } }] },
  presentation: { sections: [{ type: 'kpi', metrics }, { type: 'time_series', metric: metrics[0], breakdown: 'days' },
    { type: 'ranked', metric: metrics[0], breakdown: 'platforms' },
    { type: 'bar', metric: metrics[0], breakdown: 'platforms', orientation: 'vertical' },
    { type: 'distribution', metric: metrics[0], breakdown: 'platforms' },
    { type: 'table', metrics, breakdown: 'days' }] },
  report: { source: 'Tracearr public v2 history', version: 'watch-statistics/1', scope: 'server',
    filters: { media_types: ['movie','episode'] }, observed_at: period.end_exclusive, timezone: 'UTC',
    definitions: { playback_count: 'Qualifying chains', watch_time_ms: 'Recorded duration', average_engagement: 'Eligible mean' },
    current: period, previous: { ...period, start: '2025-12-30T12:00:00.000Z', end_exclusive: period.start, totals: {
      ...measures(56), values: { playback_count: 56, watch_time_ms: 51687334, average_engagement: null } } },
    changes: { playback_count: { difference: -14, percent: -25 }, watch_time_ms: { difference: -12921834, percent: -25 },
      average_engagement: { difference: null, percent: null } }, coverage: ['No snapshot guarantee'] },
}

async function evidence(app, label) {
  if (!process.env.MCP_EVIDENCE) return
  await app.page.locator('iframe').screenshot({ path: process.env.MCP_EVIDENCE + '/' + label + '.png' })
}

test('dashboard uses server measures, comparison units, gaps, layouts and zero external resources', async t => {
  const app = await widget(t, { resource: 'watch_statistics', official: true, payload: dashboard })
  const { frame, wait, requests } = app
  await wait('42 plays')
  assert.deepEqual(await frame.locator('.total').allTextContents(), ['42', '10h 46m', '73.1%'])
  assert.match(await frame.locator('.change').first().innerText(), /-25%/)
  assert.match(await frame.locator('.change').nth(1).innerText(), /−3h 35m/)
  assert.match(await frame.locator('.change').last().innerText(), /Unavailable/)
  assert.equal(await frame.locator('svg circle').count(), 3)
  assert.equal((await frame.locator('svg path').getAttribute('d')).split('M').length, 3)
  assert.equal(await frame.locator('ol.bars li').count(), 3)
  assert.equal(await frame.locator('.vertical .fill').count(), 3)
  await frame.locator('svg circle').first().focus()
  assert.match(await frame.locator('.reading').innerText(), /2026-01-02 · 8/)
  await frame.locator('summary').last().click()
  assert.match(await frame.locator('#content').innerText(), /No snapshot guarantee/)
  for (const width of [950,660,375,320]) {
    await resize(app, width)
    await frame.evaluate(() => scrollTo(0, 0))
    if ([950,375].includes(width)) await evidence(app, 'watch-' + width)
  }
  assert.deepEqual(requests, [])
})

test('private dashboard clears invalid, failed, cancelled and stale deliveries', async t => {
  const { frame, send, deliver, globals, ready, wait } = await widget(t, { resource: 'watch_statistics', legacy: dashboard })
  await wait('42 plays')
  await globals(null)
  await wait('Waiting for updated')
  assert.equal(await frame.locator('#content > *').count(), 0)
  await ready()
  await deliver(dashboard)
  await wait('42 plays')
  await send({ method: 'ui/notifications/tool-input', params: { arguments: {} } })
  await wait('Waiting for updated')
  await deliver({ ...dashboard, presentation: { sections: [{ type: 'table', metrics: ['unique_items'] }] } })
  await wait('usable results')
  await deliver(dashboard)
  await wait('42 plays')
  await send({ method: 'ui/notifications/tool-result', params: { isError: true, content: [], structuredContent: dashboard } })
  await wait('usable results')
  await globals(dashboard)
  assert.equal(await frame.locator('#content > *').count(), 0)
  await deliver(dashboard)
  await wait('42 plays')
  await send({ method: 'ui/notifications/tool-cancelled', params: {} })
  await wait('cancelled')
  await deliver(dashboard)
  await frame.waitForTimeout(50)
  assert.equal(await frame.locator('#content > *').count(), 0)
})

function suggestions(count) {
  return {
    version: 'recommendations/1', source: 'PlexIntel predictions',
    query: { limit: count, view: 'movies', order_by: { field: 'score', direction: 'desc' } },
    presentation: { layout: 'table', columns: columns('poster_url', 'title', 'rank', 'year',
      { field: 'score', precision: 1 }, 'why') },
    count, items: Array.from({length: count}, (_, i) => ({
      rating_key: 42 + i, rank: i + 1, media_type: 'movie', poster_url: poster(42 + i),
      title: ['Copper Harbor', 'Second Crossing', 'The Windward Road', 'Signal Hill'][i] ?? 'Movie ' + (i + 1),
      summary: 'Two friends set out to map a changing coastline.', year: i === 1 ? null : 2024 - i % 12,
      genres: 'Drama, Adventure', duration: 6720000, score: .967 - i * .002,
      title_traits: i ? [] : ['Coastal settings', 'Ensemble stories'],
      taste_match: i ? null : 'You watched Island Light. Both films share a director.',
      explanation: i ? null : 'Maritime adventure',
    })),
  }
}

test('recommendations preserve service rank, lazy canonical posters and separate explanation evidence', async t => {
  const payload = suggestions(4)
  const app = await widget(t, { resource: 'recommendations', official: true, payload })
  const { frame, wait, requests, deliver, send } = app
  await wait('4 recommendations')
  const image = frame.locator('article > :first-child img').first()
  await image.evaluate(i => i.decode())
  assert.equal(await image.getAttribute('loading'), 'lazy')
  assert.equal(await image.getAttribute('referrerpolicy'), 'no-referrer')
  assert.equal(await image.evaluate(i => i.naturalWidth), 180)
  await frame.locator('.poster-placeholder').first().waitFor()
  const first = frame.locator('article').first()
  assert.equal(await first.locator('[data-field=score] .value').innerText(), '96.7%')
  assert.match(await frame.locator('article').nth(1).innerText(), /No explanation available/)
  await first.locator('summary').click()
  for (const pattern of [/Title Traits/, /Taste Match/, /Legacy explanation/, /Neither establishes/]) {
    assert.match(await first.innerText(), pattern)
  }
  const before = await image.elementHandle()
  await frame.getByRole('button', { name: 'Cards' }).click()
  assert.ok(await before.evaluate(el => el.isConnected))
  assert.equal(await frame.locator('details[open]').count(), 1)
  await frame.getByRole('button', { name: 'Table' }).click()
  await frame.evaluate(() => scrollTo(0,0))
  await evidence(app, 'recommendations-950')
  for (const width of [660,375,320]) {
    await resize(app, width)
    if (width <= 375) assert.ok((await frame.locator('#window-summary').boundingBox()).height < 25)
    if (width === 375) await evidence(app, 'recommendations-375')
  }
  assert.deepEqual(requests.sort(), [42,43,44,45].map(poster))
  await frame.locator('select').selectOption('score:asc')
  assert.equal(await first.locator('[data-field=rank] .value').textContent(), '4')
  await deliver({ ...payload, items: payload.items.map(r => ({...r, score: 99})) })
  await wait('usable results')
  assert.equal(await frame.locator('article').count(), 0)
  await deliver(payload)
  await wait('4 recommendations')
  await send({ method: 'ui/notifications/tool-result', params: { content: [], isError: true } })
  await wait('usable results')
  assert.equal(await frame.locator('img').count(), 0)
})

test('legacy recommendation cards handle missing data, unsafe URLs and presentation-only updates', async t => {
  const payload = suggestions(1)
  payload.items[0].poster_url = 'https://invalid.example/tracker'
  payload.items[0].taste_match = '<img src=x onerror=alert(1)>'
  payload.presentation = { layout: 'cards', columns: columns('poster_url','title','duration','score','why') }
  const { frame, globals, requests, wait } = await widget(t, { resource:'recommendations', legacy:payload })
  await wait('1 recommendation')
  assert.equal(await frame.locator('.cards .poster-placeholder').count(),1)
  assert.match(await frame.locator('[data-field=duration]').innerText(), /01:52:00/)
  await frame.locator('summary').click()
  assert.match(await frame.locator('details').innerText(), /<img src=x/)
  payload.presentation.columns = columns('poster_url','title','summary','year','score')
  await globals({ structuredContent: payload })
  await frame.locator('[data-field=summary]').waitFor()
  assert.equal(await frame.locator('[data-field=duration]').count(), 0)
  assert.equal(await frame.locator('article').count(), 1)
  assert.deepEqual(requests, [])
  await globals({isError:true})
  await wait('usable results')
  assert.equal(await frame.locator('article').count(), 0)
})

test('recommendation batches append rows without rebuilding earlier cards', async t => {
  const app = await widget(t, { resource:'recommendations' })
  const { frame, ready, deliver, wait } = app
  await ready()
  for (const size of [25,50,100,250]) {
    const data = suggestions(size)
    data.presentation.columns.push({ field: 'summary' })
    const start = performance.now()
    await deliver(data)
    await wait(size + ' recommendations')
    const first = performance.now() - start
    assert.equal(await frame.locator('article').count(), 25)
    const original = await frame.locator('article').first().elementHandle()
    const timings = await frame.evaluate(() => {
      const button = document.querySelector('#content > button')
      const start = performance.now()
      for (let batch = 0; batch < 9 && !button.hidden; batch++) button.click()
      const height = document.body.scrollHeight
      return { appendAndLayout: performance.now() - start, height }
    })
    assert.ok(await original.evaluate(el => el.isConnected))
    assert.equal(await frame.locator('article').count(), size)
    assert.equal(await frame.locator('article').last().locator('[data-field=rank] .value').innerText(), String(size))
    if (process.env.MCP_EVIDENCE) console.log('Fixture', size, 'first batch ms', Math.round(first), 'append ms', timings.appendAndLayout)
  }
})

test('ranked movie and series subsets preserve reported order and truncation warnings', async t => {
  const payload = structuredClone(dashboard)
  const group = groups('item', [['Episode A', 15], ['Movie B', 11], ['Movie C', 8]])
  group.rows.forEach((row,i) => { row.dimensions.media_type = i ? 'movie' : 'episode' })
  group.group_count = 101
  group.truncated = true
  const shows = groups('series', [['Not applicable', 19], ['Series A', 15]])
  shows.rows.forEach((row,i) => { row.dimensions.media_type = i ? 'episode' : 'movie' })
  payload.report.current.breakdowns = { films:group, shows }
  const sort = { metric:'playback_count', direction:'desc' }
  payload.query.breakdowns = [
    { id:'films', dimensions:['media_type','item'], sort },
    { id:'shows', dimensions:['media_type','series'], sort },
  ]
  payload.presentation.source_position = 'footer'
  payload.presentation.expand_definitions = true
  payload.presentation.expand_coverage = true
  payload.presentation.sections = [
    { type:'ranked', metric:'playback_count', breakdown:'films', category:'movies' },
    { type:'ranked', metric:'playback_count', breakdown:'shows', category:'series' },
  ]
  const { wait, frame } = await widget(t, { resource:'watch_statistics', legacy:payload })
  await wait('42 plays')
  assert.deepEqual(await frame.locator('li .category').allTextContents(), ['Movie B','Movie C','Series A'])
  assert.match(await frame.locator('section').first().innerText(), /Partial source/)
  assert.equal(await frame.locator('#content > details[open]').count(), 2)
  assert.equal(await frame.locator('#content > .source:last-child').count(), 1)
})

test('duration settings change display only and preserve authoritative rank', async t => {
  const app = await widget(t, { resource: 'watch_statistics' })
  const {frame, ready, deliver} = app
  await ready()
  for (const [duration_format, expected] of Object.entries({
    human: '10h 46m', hms: '10:46:05', minutes: '646.09 min', decimal_hours: '10.77 h',
    days: '0d 10h 46m', exact: '38765500 ms',
  })) {
    const data = structuredClone(dashboard)
    data.presentation.duration_format = duration_format
    data.presentation.sections[1].metric = 'watch_time_ms'
    data.presentation.sections[1].duration_format = 'exact'
    await deliver(data)
    await frame.waitForFunction(text => document.querySelectorAll('.total')[1]?.textContent === text, expected)
    assert.match(await frame.locator('.reading').innerText(), /38765500 ms/)
    assert.deepEqual(await frame.locator('ol .category').allTextContents(), ['Web', 'TV', 'iOS'])
  }
})

test('lifetime reports show verified and unresolved viewers, time coverage and safe product labels', async t => {
  const data = structuredClone(dashboard)
  Object.assign(data.report, { fetched_at: period.end_exclusive, strategy: 'prepared' })
  Object.assign(data.report.current, { start:null, first_record:period.start, last_record:period.end_exclusive,
    history_complete:'unknown', breakdowns:{
      viewers:groups('user', [['Example', 32], ['Unmapped viewer 1', 10]]),
      clients:groups('product', [['Apple TV', 21], ['Roku', 21]]),
    } })
  data.query.breakdowns = [{ id:'viewers', dimensions:['user'], sort:{metric:'playback_count', direction:'desc'} },
    { id:'clients', dimensions:['product'] }]
  data.presentation.sections = [
    {type:'ranked', metric:'playback_count', breakdown:'viewers'},
    {type:'bar', metric:'watch_time_ms', breakdown:'clients'},
    {type:'table', metrics, breakdown:'viewers'},
  ]
  const app = await widget(t, {resource:'watch_statistics', official:true, payload:data})
  await app.wait('42 plays')
  assert.deepEqual(await app.frame.locator('ol .category').allTextContents(), ['Example','Unmapped viewer 1'])
  const text = await app.frame.locator('#content').innerText()
  for (const word of ['Lifetime', 'Matching starts', 'Historical completeness unknown', 'Apple TV', 'Roku', '10h 46m'])
    assert.ok(text.includes(word))
  for (const width of [950, 375, 320]) {
    await resize(app, width)
    const lines = await app.frame.locator('ol .category').last().evaluate(label => {
      const range = document.createRange()
      range.setStart(label.firstChild, 0)
      range.setEnd(label.firstChild, 'Unmapped'.length)
      return range.getClientRects().length
    })
    assert.equal(lines, 1)
    if (width > 320) await evidence(app, 'historical-' + width)
  }
  assert.deepEqual(app.requests, [])
})

const preparing = { version: 'watch-preparing/1', report: null,
  query: { scope: 'server', period: { named: 'lifetime' } }, presentation: dashboard.presentation }

async function pollingApp(t) {
  const app = await widget(t, { resource: 'watch_statistics' })
  await app.send({ id: app.init.id, result: { ...host, hostCapabilities: { serverTools: {} } } })
  await app.page.waitForFunction(() => messages.some(m => m.method === 'ui/notifications/initialized'))
  // Accelerate only the app's timers, preserving the actual SDK and messaging.
  await app.page.clock.install()
  await app.page.clock.pauseAt(new Date(Date.now() + 1000))
  await app.deliver(preparing)
  await app.wait('Preparing')
  return app
}

async function nextCheck(app, index) {
  await app.page.clock.runFor(index < 2 ? 5050 : 10050)
  await app.page.waitForFunction(i => messages.filter(m => m.method === 'tools/call').length > i, index)
  return app.page.evaluate(i => messages.filter(m => m.method === 'tools/call')[i], index)
}

test('historical app checks automatically only with negotiated tools and renders the result', async t => {
  const app = await pollingApp(t)
  const first = await nextCheck(app, 0)
  await app.deliver(preparing) // Repeated host delivery must not restart the polling budget.
  assert.equal(first.params.name, 'show_watch_statistics')
  assert.deepEqual(first.params.arguments, {query:preparing.query, presentation:preparing.presentation, prepared_only:true})
  assert.equal(await app.frame.locator('.total').count(), 0)
  await app.send({id:first.id, result:{content:[], structuredContent:preparing}})
  await app.frame.getByText('Still preparing', {exact:false}).waitFor()
  const second = await nextCheck(app, 1)
  await app.send({id:second.id, result:{content:[], structuredContent:dashboard}})
  await app.wait('42 plays')
  await app.page.clock.fastForward(30000)
  assert.equal(await app.page.evaluate(() => messages.filter(m => m.method === 'tools/call').length), 2)
  assert.deepEqual(app.requests, [])
})

test('historical automatic retrieval stops on replacement, cancellation and denied responses', async t => {
  const app = await pollingApp(t)
  const first = await nextCheck(app, 0)
  await app.send({ method:'ui/notifications/tool-input', params:{arguments:{}} })
  await app.wait('Waiting')
  await app.send({id:first.id, result:{content:[], structuredContent:dashboard}})
  await app.deliver(preparing)
  await app.wait('Preparing')
  const second = await nextCheck(app, 1)
  await app.send({id:second.id, result:{content:[], isError:true, structuredContent:dashboard}})
  await app.wait('stopped')
  assert.equal(await app.frame.locator('.total').count(), 0)
  // Replaying the same notification after denial cannot resume checking.
  await app.deliver(preparing)
  await app.page.clock.runFor(6000)
  assert.equal(await app.page.evaluate(() => messages.filter(m => m.method === 'tools/call').length), 2)
  await app.wait('stopped')
  await app.send({method:'ui/notifications/tool-input',params:{arguments:{}}})
  await app.wait('Waiting')
  await app.deliver(preparing)
  await app.wait('Preparing')
  await app.frame.getByText('Stop checking').evaluate(button => button.click())
  await app.wait('stopped')
  await app.send({method:'ui/notifications/tool-input',params:{arguments:{}}})
  await app.wait('Waiting')
  await app.deliver(preparing)
  await app.wait('Preparing')
  await app.send({method:'ui/notifications/tool-cancelled',params:{}})
  await app.wait('cancelled')
  await app.page.clock.fastForward(60000)
  assert.equal(await app.page.evaluate(() => messages.filter(m => m.method === 'tools/call').length), 2)
  assert.equal(await app.frame.locator('#content > *').count(), 0)
})

test('historical checks stop after the deadline even after a suspended tab', async t => {
  const app = await pollingApp(t)
  await app.page.clock.fastForward(400000)
  await app.wait('stopped')
  assert.equal(await app.page.evaluate(() => messages.some(m => m.method === 'tools/call')), false)
})

test('historical legacy and no-serverTools hosts show manual fallback without a tool call', async t => {
  const app = await widget(t, { resource:'watch_statistics', legacy:preparing })
  await app.wait('Preparing')
  assert.match(await app.frame.locator('#content').innerText(), /same report/)
  await app.ready()
  await app.deliver(preparing)
  await app.wait('Preparing')
  assert.match(await app.frame.locator('#content').innerText(), /same report/)
  assert.equal(await app.frame.locator('#content button').count(), 0)
  assert.deepEqual(app.requests, [])
})

test('a host can wait for confirmation beyond 15 seconds without overlapping calls', async t => {
  const app = await pollingApp(t)
  await app.frame.getByText('Check now').evaluate(button => button.click())
  await app.page.waitForFunction(() => messages.some(m => m.method === 'tools/call'))
  await app.page.clock.runFor(65000)
  assert.equal(await app.frame.getByText('Check now').isDisabled(), true)
  const calls = await app.page.evaluate(() => messages.filter(m => m.method === 'tools/call'))
  assert.equal(calls.length, 1)
  assert.equal(calls[0].params.arguments.prepared_only, true)
  await app.send({id:calls[0].id, result:{content:[], structuredContent:dashboard}})
  await app.wait('42 plays')
  assert.deepEqual(app.requests, [])
})

test('an expired report offers an explicit conversational fallback without re-preparing', async t => {
  const app = await pollingApp(t)
  const first = await nextCheck(app, 0)
  await app.send({id:first.id, result:{isError:true, content:[{
    type:'text', text:'Watch statistics unavailable (expired). No totals returned.'
  }]}})
  await app.wait('stopped')
  assert.match(await app.frame.locator('#content').innerText(), /expired.*Omit prepared_only/)
  await app.page.clock.fastForward(400000)
  assert.equal(await app.page.evaluate(() => messages.filter(m => m.method === 'tools/call').length), 1)
  assert.equal(await app.frame.locator('.total').count(), 0)
})

const personal = {
  ...dashboard, query: { ...dashboard.query, scope: 'self', viewer: null, user: null, timezone: 'UTC' },
  report: { ...dashboard.report, scope: 'self', subject: null, strategy: 'direct', fetched_at: period.end_exclusive },
}

test('personal dashboard is responsive, direct and cleared between private reports', async t => {
  const app = await widget(t, { resource: 'watch_statistics', official: true, payload: personal })
  await app.wait('Personal · Only you · 42 plays')
  assert.deepEqual(await app.frame.locator('.total').allTextContents(), ['42', '10h 46m', '73.1%'])
  assert.equal(await app.frame.locator('input,select,button').count(), 0)
  for (const width of [950, 375, 320]) {
    await resize(app, width)
    if (width !== 320) await evidence(app, 'personal-' + width)
  }
  assert.deepEqual(app.requests, [])
})

test('personal dashboard rejects mixed scopes, selector injection and prepared data', async t => {
  const app = await widget(t, { resource: 'watch_statistics' })
  await app.ready()
  for (const changes of [
    { query: dashboard.query }, { report: dashboard.report },
    { query: { ...personal.query, user: 'other' } },
    { report: { ...personal.report, viewer: 'other' } },
    { report: { ...personal.report, subject: 'other' } },
    { report: { ...personal.report, strategy: 'prepared' } },
    { report: { ...personal.report, version: 'unknown' } },
  ]) {
    await app.deliver(personal)
    await app.wait('Personal')
    await app.deliver({ ...personal, ...changes })
    await app.wait('usable results')
    assert.equal(await app.frame.locator('.total').count(), 0)
  }
  await app.deliver(personal)
  await app.wait('Personal')
  await app.send({ method:'ui/notifications/tool-input', params:{arguments:{}} })
  await app.wait('Waiting')
  assert.equal(await app.frame.locator('.total').count(), 0)
  await app.deliver(dashboard)
  await app.wait('Server-wide')
  assert.doesNotMatch(await app.frame.locator('body').innerText(), /Personal/)
  assert.deepEqual(app.requests, [])
})

test('server preparation cannot deliver a personal report', async t => {
  const app = await pollingApp(t)
  const first = await nextCheck(app, 0)
  await app.send({id:first.id, result:{content:[], structuredContent:personal}})
  await app.wait('Automatic checks stopped')
  assert.equal(await app.frame.locator('.total').count(), 0)
})
