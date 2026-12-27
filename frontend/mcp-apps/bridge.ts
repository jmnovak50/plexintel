import { App, INITIALIZE_METHOD, INITIALIZED_METHOD, LATEST_PROTOCOL_VERSION,
  TOOL_RESULT_METHOD } from '@modelcontextprotocol/ext-apps'
import type { JSONRPCMessage, Transport } from '@modelcontextprotocol/client'
import { JSONRPCMessageSchema } from '@modelcontextprotocol/core'

// App.connect owns the handshake. Its v2.2 response schema accepts any version
// string, so check the selected version before the SDK acknowledges it. Unlike
// the default transport, also pin the responding parent's origin for this frame.
class ParentTransport implements Transport {
  onmessage?: Transport['onmessage']
  onclose?: Transport['onclose']
  private pending?: number | string
  private origin?: string
  private ready = false

  async start() {
    if (window.parent === window) throw new Error('Missing app host')
    window.addEventListener('message', this.receive)
  }

  async send(message: JSONRPCMessage) {
    if ('method' in message) {
      if (message.method === INITIALIZE_METHOD && 'id' in message) this.pending = message.id
      if (message.method === INITIALIZED_METHOD) this.ready = true
    }
    // The initial request contains only app identity, version and capabilities.
    // An opaque sandbox proxy has no addressable origin.
    const target = this.origin && this.origin !== 'null' ? this.origin : '*'
    window.parent.postMessage(message, target)
  }

  private receive = (event: MessageEvent) => {
    if (event.source !== window.parent || (this.origin && event.origin !== this.origin)) return
    const parsed = JSONRPCMessageSchema.safeParse(event.data)
    if (!parsed.success) return
    const message = parsed.data
    if (!this.ready) {
      if (this.pending === undefined || 'method' in message || message.id !== this.pending) return
      this.pending = undefined
      if ('result' in message && message.result.protocolVersion !== LATEST_PROTOCOL_VERSION) {
        this.onmessage?.({ jsonrpc: '2.0', id: message.id,
          error: { code: -32602, message: 'Unsupported MCP Apps protocol' } })
        return
      }
      this.origin = event.origin
    } else if ('method' in message && message.method === TOOL_RESULT_METHOD && 'id' in message) {
      return // Results are notifications, never requests.
    }
    this.onmessage?.(message)
  }

  async close() {
    window.removeEventListener('message', this.receive)
    this.onclose?.()
  }
}

export type ServerCall = (name: string, args: Record<string, unknown>, signal: AbortSignal) => Promise<unknown>
export type Preparation = (value: unknown, call: ServerCall | undefined,
  signal: AbortSignal, deliver: (value: unknown) => void) => boolean

interface View<T> {
  name: string
  normalize: (value: unknown) => T | null
  render: (value: T) => void
  clearPrivate?: () => void
  preparation?: Preparation
  status: (message: string) => void
}

export async function connectView<T>(view: View<T>) {
  const app = new App({ name: view.name, version: '1.0.0' }, {},
    { autoResize: false, webMcpBridge: false })
  const listeners = new AbortController()
  const { signal } = listeners
  // The SDK disconnects its ResizeObserver on teardown, but an animation
  // frame queued earlier can still try to notify a closed transport.
  const sendSizeChanged = app.sendSizeChanged.bind(app)
  app.sendSizeChanged = params => signal.aborted ? Promise.resolve() : sendSizeChanged(params)
  let stopResize: (() => void) | undefined
  let last: string | undefined
  const status = (message: string) => {
    if (!signal.aborted && last === undefined) view.status(message)
  }
  // Private apps never keep the last successful DOM through a replacement or denial.
  let standard = false
  let cancelled = false
  let retrieval: AbortController | undefined
  let preparing: string | undefined
  function clear() {
    retrieval?.abort()
    retrieval = undefined
    preparing = undefined
    if (!view.clearPrivate) return
    last = undefined
    view.clearPrivate()
  }
  function unavailable() {
    clear()
    status('The tool did not supply usable results.')
  }
  const call: ServerCall = async (name, args, signal) => {
    // Some hosts wait for explicit user approval before forwarding a tool call.
    const result = await app.callServerTool({ name, arguments: args }, { timeout: 125_000, signal })
    if (result.isError && result.content.some(item =>
      item.type === 'text' && item.text.includes('Watch statistics unavailable (expired)'))) {
      throw new Error('Preparation expired')
    }
    if (result.isError || !result.structuredContent) throw new Error('Report unavailable')
    return result.structuredContent
  }
  function deliver(value: unknown) {
    if (signal.aborted) return
    if (view.preparation) {
      // Only the origin-pinned, negotiated standard transport can initiate server calls.
      const invoke = standard && app.getHostCapabilities()?.serverTools ? call : undefined
      const signature = JSON.stringify([Boolean(invoke), value])
      if (retrieval && preparing === signature) return
      if (retrieval) clear()
      const task = new AbortController()
      if (view.preparation(value, invoke, task.signal, next => {
        if (!task.signal.aborted && retrieval === task) deliver(next)
      })) {
        last = undefined
        retrieval = task
        preparing = signature
        return
      }
    }
    let result: T | null
    try {
      result = view.normalize(value)
    } catch {
      return unavailable()
    }
    if (result === null) return unavailable()
    // Compare canonical, visible data only. Keep the DOM for repeated delivery,
    // but allow later updates (including a transition back to an earlier value).
    const key = JSON.stringify(result)
    if (last === key) return
    view.render(result)
    last = key
  }

  function legacy(output: unknown) {
    if (standard && view.clearPrivate) return
    if (output == null) return
    if (typeof output === 'object' && 'isError' in output && output.isError) return unavailable()
    deliver(typeof output === 'object' && 'structuredContent' in output ? output.structuredContent : output)
  }
  window.addEventListener('openai:set_globals', event => {
    const globals = (event as CustomEvent).detail?.globals
    if (!globals || typeof globals !== 'object') return
    if (view.clearPrivate) {
      if (globals.toolOutput?.isError) return unavailable()
      if ((!standard && 'toolInput' in globals) || ('toolOutput' in globals && globals.toolOutput == null)) {
        clear()
        status('Waiting for updated results…')
      }
    }
    legacy(globals.toolOutput)
  }, { signal })
  legacy((window as Window & { openai?: { toolOutput?: unknown } }).openai?.toolOutput)

  function dispose() {
    clear()
    listeners.abort()
    stopResize?.()
  }
  window.addEventListener('pagehide', () => { dispose(); void app.close() }, { signal })
  app.onteardown = async () => {
    dispose()
    // Let the SDK send the teardown acknowledgement before closing the transport.
    setTimeout(() => void app.close(), 0)
    return {}
  }
  if (view.clearPrivate) {
    app.ontoolinput = app.ontoolinputpartial = () => {
      cancelled = false
      clear()
      status('Waiting for updated results…')
    }
  }
  app.ontoolcancelled = () => {
    standard = cancelled = true
    clear()
    status('The tool call was cancelled.')
  }
  app.ontoolresult = result => {
    standard = true
    if (cancelled && view.clearPrivate) return
    if (result.isError) return unavailable()
    deliver(result.structuredContent)
  }
  app.onerror = () => {
    if (standard || !view.clearPrivate || last === undefined) unavailable()
  }
  try {
    await app.connect(new ParentTransport(), { timeout: 10_000 })
    if (!signal.aborted) stopResize = app.setupSizeChangedNotifications()
  } catch {
    // Older hosts can still deliver globals after the standard connection fails.
    status('Unable to initialize the app. Try opening the view again.')
  }
}
