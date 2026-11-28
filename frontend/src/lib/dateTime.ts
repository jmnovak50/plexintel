const validZones = new Map<string, boolean>();
export function isValidTimeZone(value: string): boolean {
  const cached = validZones.get(value);
  if (cached !== undefined) return cached;
  try {
    new Intl.DateTimeFormat(undefined, { timeZone: value });
    const valid = value.length > 0;
    validZones.set(value, valid);
    return valid;
  } catch {
    validZones.set(value, false);
    return false;
  }
}

export function browserTimeZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
}

const naiveTimestamp = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;
const timestamp = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/;

// Legacy UTC timestamp columns omit an offset on the wire. Never interpret
// these as browser-local wall time; explicit offsets are always respected.
export function parseTimestamp(value: unknown): Date | null {
  if (value === null || value === undefined || value === '') return null;
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : new Date(value.getTime());
  if (typeof value !== 'number' &&
      (typeof value !== 'string' || !timestamp.test(value.trim()))) return null;
  const text = typeof value === 'string' ? value.trim().replace(' ', 'T') : value;
  const parsed = new Date(typeof text === 'string' && naiveTimestamp.test(text) ? `${text}Z` : text);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

type DisplayOptions = { empty?: string; naiveAsUtc?: boolean; locale?: string };
const formatters = new Map<string, Intl.DateTimeFormat>();

export function formatDateTime(value: unknown, timeZone = browserTimeZone(), options: DisplayOptions = {}): string {
  const empty = options.empty ?? '—';
  if (typeof value === 'string') {
    // Release dates are calendar dates, not instants to shift across midnight.
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
    // Some historical dimension records have explicitly unknown DB-local time.
    if (options.naiveAsUtc === false && naiveTimestamp.test(value.trim())) {
      return `${value.replace('T', ' ')} (DB local)`;
    }
  }
  const date = parseTimestamp(value);
  if (!date) return empty;
  const zone = isValidTimeZone(timeZone) ? timeZone : browserTimeZone();
  const key = `${options.locale ?? ''}|${zone}`;
  let formatter = formatters.get(key);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat(options.locale, {
      timeZone: zone, year: 'numeric', month: 'numeric', day: 'numeric',
      hour: 'numeric', minute: '2-digit', second: '2-digit', timeZoneName: 'short',
    });
    formatters.set(key, formatter);
  }
  return formatter.format(date);
}

function wallParts(date: Date, timeZone: string): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  }).formatToParts(date);
  const get = (type: string) => parts.find(p => p.type === type)?.value;
  return `${get('year')}-${get('month')}-${get('day')}T${get('hour')}:${get('minute')}:${get('second')}`;
}

export function dateTimeInputValue(value: string | undefined, timeZone: string): string {
  const date = parseTimestamp(value);
  return date ? wallParts(date, timeZone).slice(0, 16) : '';
}

export function dateTimeInputToUtc(value: string, timeZone: string): string {
  if (!value) return '';
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) throw new Error('Enter a valid date and time.');
  const wall = `${value}:00`;
  const estimate = Date.parse(`${wall}Z`);
  const candidates = new Set<number>();
  // The offsets on either side of a DST transition can both be valid. Reject
  // missing/repeated wall times instead of silently choosing a different instant.
  for (const hours of [-36, -12, 0, 12, 36]) {
    const sample = estimate + hours * 3600_000;
    const offset = Date.parse(`${wallParts(new Date(sample), timeZone)}Z`) - sample;
    const candidate = estimate - offset;
    if (wallParts(new Date(candidate), timeZone) === wall) candidates.add(candidate);
  }
  if (candidates.size !== 1) {
    throw new Error(`This time is ${candidates.size ? 'repeated' : 'unavailable'} in ${timeZone} because of a clock change. Choose another time.`);
  }
  return new Date([...candidates][0]).toISOString();
}
