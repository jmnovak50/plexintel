import assert from 'node:assert/strict';
import test from 'node:test';
import { createRequire } from 'node:module';
import { build } from 'esbuild';

const compiled = await build({ entryPoints: ['src/lib/dateTime.ts'], absWorkingDir: new URL('..', import.meta.url).pathname,
  bundle: true, write: false, platform: 'node', format: 'cjs' });
const module = { exports: {} };
new Function('require', 'module', 'exports', compiled.outputFiles[0].text)(createRequire(import.meta.url), module, module.exports);
const { formatDateTime, parseTimestamp, dateTimeInputValue, dateTimeInputToUtc } = module.exports;
const display = (value, zone = 'America/Chicago', options = {}) => formatDateTime(value, zone, { locale: 'en-US', ...options });

test('the recommendation timestamp is UTC even when the browser is not', () => {
  const previous = process.env.TZ;
  try {
    process.env.TZ = 'Asia/Tokyo';
    assert.match(display('2026-11-28T13:05:01'), /7:05:01 AM CST/);
    assert.equal(display('2026-11-28T13:05:01'), display('2026-11-28T13:05:01Z'));
    assert.equal(display('2026-11-28T13:05:01Z'), display('2026-11-28T07:05:01-06:00'));
    assert.match(display('2026-11-28T13:05:01Z', 'America/New_York'), /8:05:01 AM EST/);
  } finally {
    if (previous === undefined) delete process.env.TZ;
    else process.env.TZ = previous;
  }
});

test('named preferences apply daylight saving and date boundaries', () => {
  assert.match(display('2026-06-28T13:05:01Z'), /8:05:01 AM CDT/);
  assert.match(display('2026-11-28T01:05:01Z'), /11\/27\/2026.*7:05:01 PM CST/);
  assert.match(display('2026-11-28T13:05:01Z', 'UTC'), /1:05:01 PM UTC/);
});

test('missing/invalid times and calendar dates are not invented or shifted', () => {
  assert.equal(display(null), '—');
  assert.equal(display('not a timestamp', 'UTC', { empty: 'Never' }), 'Never');
  assert.equal(display('2026-11-28', 'America/Los_Angeles'), '2026-11-28');
  assert.equal(display('2026-11-28T13:05:01', 'America/Chicago', { naiveAsUtc: false }), '2026-11-28 13:05:01 (DB local)');
  assert.equal(parseTimestamp('invalid'), null);
});

test('discovery date inputs use the selected zone and preserve the instant when redisplayed', () => {
  const utc = dateTimeInputToUtc('2026-11-28T07:05', 'America/Chicago');
  assert.equal(utc, '2026-11-28T13:05:00.000Z');
  assert.equal(dateTimeInputValue(utc, 'America/Los_Angeles'), '2026-11-28T05:05');
  assert.equal(dateTimeInputToUtc('2026-11-28T17:45', 'Asia/Kathmandu'), '2026-11-28T12:00:00.000Z');
  assert.equal(dateTimeInputToUtc('', 'America/Chicago'), '');
});

test('ambiguous and nonexistent discovery filter times fail explicitly', () => {
  assert.throws(() => dateTimeInputToUtc('2026-03-08T02:30', 'America/Chicago'), /unavailable/);
  assert.throws(() => dateTimeInputToUtc('2026-11-01T01:30', 'America/Chicago'), /repeated/);
  assert.throws(() => dateTimeInputToUtc('2026-04-05T01:45', 'Australia/Lord_Howe'), /repeated/);
  assert.equal(dateTimeInputToUtc('2026-11-01T02:30', 'America/Chicago'), '2026-11-01T08:30:00.000Z');
});
