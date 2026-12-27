import { connectView, type Preparation } from './bridge'
import { textNode } from './table'

export function mount<T>(name: string, normalize: (value: unknown) => T | null,
  draw: (root: HTMLElement, result: T) => string,
  preparation?: (root: HTMLElement, ...args: Parameters<Preparation>) => boolean) {
  const root = document.getElementById('content')!
  const summary = document.getElementById('window-summary')!
  function clearPrivate() {
    root.replaceChildren()
    summary.textContent = ''
  }
  void connectView({
    name, normalize, clearPrivate,
    preparation: preparation && ((...args) => preparation(root, ...args)),
    status: message => { summary.textContent = message },
    render(result) {
      clearPrivate()
      try {
        summary.textContent = draw(root, result)
      } catch {
        clearPrivate()
        summary.textContent = 'Unable to display this result.'
      }
    },
  })
}

export function disclosure(title: string, ...children: HTMLElement[]) {
  const details = document.createElement('details')
  const heading = document.createElement('summary')
  heading.textContent = title
  details.append(heading, ...children)
  return details
}

export function heading(label: string) {
  const h = document.createElement('h2')
  h.textContent = label
  return h
}

export function note(label: string) {
  return textNode('note', label)
}
