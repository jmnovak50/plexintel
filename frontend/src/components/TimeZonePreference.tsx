import { browserTimeZone } from '../lib/dateTime';
import { useTimeZone } from '../context/TimeZoneContext';

export default function TimeZonePreference() {
  const preferences = useTimeZone();
  if (!preferences) return null;
  const { timezone, timezones, loaded, busy, error, message, saveTimeZone, retry } = preferences;
  const zones = [...new Set(['UTC', ...(timezone ? [timezone] : []), ...timezones])];
  return <section className="recs-surface mb-4 overflow-hidden" aria-labelledby="display-preferences-title">
    <div className="border-b border-slate-100 bg-slate-50/80 px-4 py-3">
      <h2 id="display-preferences-title" className="text-xs font-semibold uppercase tracking-wide text-slate-500">Display preferences</h2>
    </div>
    <div className="space-y-2 px-4 py-4 text-sm text-slate-700">
      <label htmlFor="display-time-zone" className="block font-medium text-slate-900">Time zone</label>
      <select id="display-time-zone" className="recs-input w-full sm:max-w-md" value={timezone ?? ''}
        disabled={!loaded || busy} aria-describedby="display-time-zone-help"
        onChange={event => void saveTimeZone(event.target.value || null)}>
        <option value="">Automatic — device time zone ({browserTimeZone()})</option>
        {zones.map(zone => <option key={zone} value={zone}>{zone.replace(/_/g, ' ')}</option>)}
      </select>
      <p id="display-time-zone-help" className="text-slate-600">Used for dates and times throughout PlexIntel. Daylight saving time is applied automatically.</p>
      {busy && <p role="status">Saving time zone…</p>}
      {message && <p role="status" className="text-emerald-700">{message}</p>}
      {error && <p role="alert" className="text-red-700">{error} {!loaded && <button className="underline" onClick={retry}>Retry</button>}</p>}
    </div>
  </section>;
}
