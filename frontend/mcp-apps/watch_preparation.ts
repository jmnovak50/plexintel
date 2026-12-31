import type { Preparation } from './bridge'
import { note } from './private'

function fields(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

const pending = (value: unknown) => fields(value) && value.version === 'watch-preparing/1'
const fallback = 'In this chat, ask “Call show_watch_statistics again with the same report query and presentation. Omit prepared_only.” A new request may refresh expired data.'

// No report IDs, fetch URLs, API tokens or externally supplied method names.
export function prepareView(root: HTMLElement, value: unknown, call: Parameters<Preparation>[1],
  signal: AbortSignal, deliver: Parameters<Preparation>[3]): boolean {
  if (!fields(value) || !pending(value)) return false
  const { query, presentation } = value
  if (!fields(query) || query.scope !== 'server' || !fields(presentation) || value.report != null) return false

  const summary = document.getElementById('window-summary')!
  summary.textContent = 'Preparing history…'
  const message = note(call ? 'Keep this view open. Your host may ask you to approve each status check.' : fallback)
  root.replaceChildren(message)
  if (!call) return true

  const stop = document.createElement('button')
  stop.textContent = 'Stop checking'
  const now = document.createElement('button')
  now.textContent = 'Check now'
  root.append(stop, now)
  const active = new AbortController()
  let timer: number | undefined
  const deadline = performance.now() + 390_000
  let checks = 0
  const limit = window.setTimeout(() => finish(fallback), 390_000)
  function cancel() {
    clearTimeout(timer)
    clearTimeout(limit)
    active.abort()
    now.remove()
    stop.remove()
  }
  signal.addEventListener('abort', cancel, { once: true })
  function finish(text: string) {
    cancel()
    summary.textContent = 'Automatic checks stopped'
    message.textContent = text
  }
  stop.onclick = () => finish(fallback)
  now.onclick = () => {
    clearTimeout(timer)
    void check()
  }
  function schedule() {
    now.disabled = false
    if (checks >= 40 || performance.now() >= deadline) return finish(fallback)
    timer = window.setTimeout(check, checks < 2 ? 5000 : 10_000)
  }
  async function check() {
    if (!call || active.signal.aborted || now.disabled) return
    if (performance.now() >= deadline) return finish(fallback)
    try {
      now.disabled = true
      message.textContent = 'Checking… If prompted, confirm the prepared_only status call in your host.'
      checks++
      const next = await call('show_watch_statistics', { query, presentation, prepared_only: true }, active.signal)
      if (active.signal.aborted) return
      if (pending(next)) {
        message.textContent = 'Still preparing after ' + checks + (checks === 1 ? ' check.' : ' checks.')
        schedule()
      } else {
        if (!fields(next) || !fields(next.report) || next.report.scope !== 'server') {
          return finish('Invalid prepared result.')
        }
        deliver(next)
      }
    } catch (error) {
      if (active.signal.aborted) return
      if (error instanceof Error && error.message === 'Preparation expired') {
        finish('The prepared report expired or is unavailable. ' + fallback)
      } else {
        finish('The check failed or was cancelled. Check your access. ' + fallback)
      }
    }
  }
  schedule()
  return true
}
