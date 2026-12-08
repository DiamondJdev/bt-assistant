import assert from 'node:assert/strict';
import { test } from 'node:test';
import { usageLimitMessage } from '../bt/client/limit.mjs';

const MESSAGE = "Claude's usage limit was reached.";
const options = { locale: 'en-US', timeZone: 'America/Chicago' };
// Thursday, 3 Dec 2026, 10:00 in Chicago (UTC-6).
const now = new Date('2026-12-03T16:00:00Z');
const at = iso => Date.parse(iso) / 1000;

test('plain message without reset_at', () => {
  assert.equal(usageLimitMessage(MESSAGE, undefined, now, options), MESSAGE);
  assert.equal(usageLimitMessage(MESSAGE, at('2026-12-02T21:00:00Z'), now, options), MESSAGE);
});

test('reset today shows only the local time', () => {
  assert.equal(usageLimitMessage(MESSAGE, at('2026-12-03T21:00:00Z'), now, options), `${MESSAGE} Try again at 3:00 PM.`);
});

test('reset on a later day adds the weekday or date', () => {
  // 00:30 UTC Friday is still Thursday evening in Chicago.
  assert.equal(usageLimitMessage(MESSAGE, at('2026-12-04T00:30:00Z'), now, options), `${MESSAGE} Try again at 6:30 PM.`);
  assert.equal(usageLimitMessage(MESSAGE, at('2026-12-04T15:05:00Z'), now, options), `${MESSAGE} Try again tomorrow at 9:05 AM.`);
  assert.equal(usageLimitMessage(MESSAGE, at('2026-12-08T06:00:00Z'), now, options), `${MESSAGE} Try again Tue at 12:00 AM.`);
  assert.equal(usageLimitMessage(MESSAGE, at('2026-12-10T19:00:00Z'), now, options), `${MESSAGE} Try again Dec 10 at 1:00 PM.`);
});
