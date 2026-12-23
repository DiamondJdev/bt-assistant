import assert from 'node:assert/strict';
import { test } from 'node:test';
import { PROVIDER_NAMES, bothUnavailable, fallbackNotice, optionLabel, switchLabel } from '../bt/client/providers.mjs';

const options = { locale: 'en-US', timeZone: 'UTC' };
const now = new Date('2026-12-03T16:00:00Z');
const at = iso => Date.parse(iso) / 1000;
const status = (key, extra = {}) => ({ key, installed: true, signed_in: true, status: 'ready', reset_at: null, ...extra });

test('names include codex', () => {
  assert.equal(PROVIDER_NAMES.codex, 'Codex');
  assert.equal(PROVIDER_NAMES.claude, 'Claude');
});

test('option label shows readiness and greys anything not ready', () => {
  assert.deepEqual(optionLabel(status('codex'), now, options), { label: 'Codex', disabled: false });
  assert.deepEqual(
    optionLabel(status('codex', { status: 'limited', reset_at: at('2026-12-03T16:10:00Z') }), now, options),
    { label: 'Codex · limited until 4:10 PM', disabled: true });
  assert.deepEqual(optionLabel(status('codex', { status: 'limited' }), now, options), { label: 'Codex · limited', disabled: true });
  assert.deepEqual(optionLabel(status('codex', { status: 'error', signed_in: false }), now, options),
    { label: 'Codex · signed out', disabled: true });
  assert.deepEqual(optionLabel(status('claude', { status: 'error', installed: false, signed_in: false }), now, options),
    { label: 'Claude · not installed', disabled: true });
});

test('switch label names the fallback', () => {
  assert.equal(switchLabel('codex', null), 'Codex');
  assert.equal(switchLabel('codex', 'claude'), 'Codex (fell back from Claude)');
});

test('fallback notice explains why the other provider answered', () => {
  const limit = { from: 'claude', to: 'codex', kind: 'usage_limit', reset_at: at('2026-12-03T16:10:00Z') };
  assert.equal(fallbackNotice(limit, now, options),
    "Claude's usage limit was reached, so Codex answered. Try Claude again at 4:10 PM.");
  assert.equal(fallbackNotice({ from: 'claude', to: 'codex', kind: 'usage_limit' }, now, options),
    "Claude's usage limit was reached, so Codex answered.");
  assert.equal(fallbackNotice({ from: 'claude', to: 'codex', kind: 'auth' }, now, options), 'Claude is signed out, so Codex answered.');
  assert.equal(fallbackNotice({ from: 'codex', to: 'claude', kind: 'crashed' }, now, options), 'Codex failed, so Claude answered.');
});

test('both unavailable lists each provider in order', () => {
  const failures = [
    { provider: 'claude', kind: 'usage_limit', message: "Claude's usage limit was reached.", reset_at: at('2026-12-03T16:10:00Z') },
    { provider: 'codex', kind: 'auth', message: "Codex is signed out. Sign in from BT's settings in the Mac app." },
  ];
  assert.equal(bothUnavailable(failures, now, options),
    "Claude's usage limit was reached. Try again at 4:10 PM. Codex is signed out. Sign in from BT's settings in the Mac app.");
});
