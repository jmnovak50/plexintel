import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { after, before, test } from 'node:test'
import { build } from 'esbuild'
import { firefox } from 'playwright'
import { LATEST_PROTOCOL_VERSION } from '@modelcontextprotocol/ext-apps'

const html = await readFile(new URL('../../api/resources/recent_library_additions.html', import.meta.url), 'utf8')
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
const csp = `default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src ${origin}`
let browser
before(async () => {
  browser = await firefox.launch({ executablePath: process.env.PLAYWRIGHT_FIREFOX_EXECUTABLE_PATH })
})
after(async () => { await browser?.close() })

// Run the exact packaged resource as opaque srcdoc. All requests are intercepted,
// including the canonical HTTPS URLs. No real user data, server, cookies or DNS.
async function widget(t, { legacy, official = false } = {}) {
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
  await page.evaluate(async ({ html, csp, legacy, result }) => {
    const iframe = document.querySelector('iframe')
    window.messages = []
    window.send = message => iframe.contentWindow.postMessage({ jsonrpc: '2.0', ...message }, '*')
    window.addEventListener('message', event => {
      if (event.source === iframe.contentWindow) window.messages.push(event.data)
    })
    if (window.start) await window.start(iframe.contentWindow, result)
    const prelude = legacy ? '<script>window.openai={toolOutput:' + JSON.stringify(legacy) + '}</script>' : ''
    iframe.srcdoc = `<meta http-equiv="Content-Security-Policy" content="${csp}">` + prelude + html
  }, { html, csp, legacy, result })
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
