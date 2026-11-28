import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useLocation } from 'react-router-dom';
import { browserTimeZone, formatDateTime, isValidTimeZone } from '../lib/dateTime';

const TimeZoneContext = createContext<{
  timezone: string | null;
  effectiveTimeZone: string;
  timezones: string[];
  loaded: boolean;
  busy: boolean;
  error: string | null;
  message: string | null;
  saveTimeZone: (zone: string | null) => Promise<void>;
  retry: () => void;
} | null>(null);

async function preferencesResponse(response: Response): Promise<{ timezone: string | null; timezones?: string[] }> {
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Unable to save or load your time zone.');
  if (data.timezone !== null && (typeof data.timezone !== 'string' || !isValidTimeZone(data.timezone))) {
    throw new Error('Your saved time zone is not supported by this browser.');
  }
  return data;
}

export function TimeZoneProvider({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const authenticatedPage = pathname === '/recs' || pathname === '/requests' || pathname.startsWith('/admin');
  const [timezone, setTimezone] = useState<string | null>(null);
  const [timezones, setTimezones] = useState<string[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const generation = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    generation.current += 1;
    setTimezone(null);
    setLoaded(false);
    setBusy(false);
    setError(null);
    setMessage(null);
    if (!authenticatedPage) return () => controller.abort();
    fetch('/api/me/display-preferences', { credentials: 'include', signal: controller.signal })
      .then(preferencesResponse)
      .then(data => {
        if (controller.signal.aborted) return;
        setTimezone(data.timezone);
        setTimezones((data.timezones ?? []).filter(isValidTimeZone));
        setLoaded(true);
      })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : 'Unable to load your time zone.');
      });
    return () => controller.abort();
  }, [authenticatedPage, reload]);

  const saveTimeZone = useCallback(async (zone: string | null) => {
    const version = generation.current;
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const response = await fetch('/api/me/display-preferences', {
        method: 'PUT', credentials: 'include', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ timezone: zone }),
      });
      const data = await preferencesResponse(response);
      if (generation.current === version) {
        setTimezone(data.timezone);
        setMessage('Time zone saved.');
      }
    } catch (reason) {
      if (generation.current === version) setError(reason instanceof Error ? reason.message : 'Unable to save your time zone.');
    } finally {
      if (generation.current === version) setBusy(false);
    }
  }, []);

  const effectiveTimeZone = timezone ?? browserTimeZone();
  const value = useMemo(() => ({ timezone, effectiveTimeZone, timezones, loaded, busy, error, message,
    saveTimeZone, retry: () => setReload(n => n + 1) }),
  [timezone, effectiveTimeZone, timezones, loaded, busy, error, message, saveTimeZone]);
  return <TimeZoneContext.Provider value={value}>{children}</TimeZoneContext.Provider>;
}

export function useTimeZone() {
  return useContext(TimeZoneContext);
}

export function useDateTime() {
  const context = useTimeZone();
  const timeZone = context?.effectiveTimeZone ?? browserTimeZone();
  return useCallback((value: unknown, options?: Parameters<typeof formatDateTime>[2]) =>
    formatDateTime(value, timeZone, options), [timeZone]);
}
