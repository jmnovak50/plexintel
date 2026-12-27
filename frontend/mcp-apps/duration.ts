import { enum as choices, type infer as Infer } from 'zod'

export const durationFormat = choices(['human', 'hms', 'decimal_hours', 'minutes', 'days', 'exact'])
type Format = Infer<typeof durationFormat>

// Display conversion only. Service order, millisecond totals and change values remain intact.
export function duration(value: number, style: Format, locale: string, precision?: number | null) {
  const ms = Math.abs(value)
  const sign = value < 0 ? '−' : ''
  const decimal = (n: number) => n.toLocaleString(locale, { maximumFractionDigits: precision ?? 2 })
  const minutes = Math.floor(ms / 60000)
  const hours = Math.floor(minutes / 60)
  const seconds = Math.floor(ms / 1000) % 60
  switch (style) {
    case 'decimal_hours': return sign + decimal(ms / 3600000) + ' h'
    case 'minutes': return sign + decimal(ms / 60000) + ' min'
    case 'exact': return sign + String(ms) + ' ms'
    case 'hms': return sign + [hours, minutes % 60, seconds].map(v => String(v).padStart(2, '0')).join(':')
    case 'days': return sign + Math.floor(hours / 24) + 'd ' + hours % 24 + 'h ' + minutes % 60 + 'm'
    case 'human':
      if (ms > 0 && !minutes) return sign + '<1m'
      return sign + (hours ? hours + 'h ' : '') + minutes % 60 + 'm'
  }
}
