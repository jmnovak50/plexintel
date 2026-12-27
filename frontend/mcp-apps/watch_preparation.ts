import type { Preparation } from './bridge'
import { note } from './private'

function fields(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

const pending = (value: unknown) => fields(value) && value.version === 'watch-preparing/1'
const fallback = 'Request the same report again in a few minutes.'

// No report IDs, fetch URLs, API tokens or externally supplied method names.
export function prepareView(root: HTMLElement, value: unknown, call: Parameters<Preparation>[1],
  signal: AbortSignal, deliver: Parameters<Preparation>[3]): boolean {
  if (!fields(value) || !pending(value)) return false
  const { query, presentation } = value
  if (!fields(query) || query.scope !== 'server' || !fields(presentation) || value.report !== null) return false

  const summary = document.getElementById('window-summary')!
  summary.textContent = 'Preparing history…'
  const message = note(call ? 'The report will appear here when ready.' : fallback)
  root.replaceChildren(message)
  if (!call) return true

  const stop = document.createElement('button')
  stop.textContent = 'Stop checking'
  root.append(stop)
  const active = new AbortController()
  let timer: number | undefined
  const deadline = performance.now() + 390_000
  let checks = 0
  function cancel() {
    clearTimeout(timer)
    active.abort()
    stop.remove()
  }
  signal.addEventListener('abort', cancel, { once: true })
  function finish(text: string) {
    cancel()
    summary.textContent = 'Automatic checks stopped'
    message.textContent = text
  }
  stop.onclick = () => finish(fallback)
  function schedule() {
    if (checks >= 40 || performance.now() >= deadline) return finish(fallback)
    timer = window.setTimeout(check, checks < 2 ? 5000 : 10_000)
  }
  async function check() {
    if (!call || active.signal.aborted) return
    if (performance.now() >= deadline) return finish(fallback)
    try {
      checks++
      const next = await call('show_watch_statistics', { query, presentation, prepared_only: true }, active.signal)
      if (active.signal.aborted) return
      if (pending(next)) {
        message.textContent = 'Still preparing after ' + checks + (checks === 1 ? ' check.' : ' checks.')
        schedule()
      } else {
        deliver(next)
      }
    } catch {
      if (!active.signal.aborted) finish('Unable to retrieve this report. Check access and request it again.')
    }
  }
  schedule()
  return true
}
