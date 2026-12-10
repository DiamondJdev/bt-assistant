// Labels for the provider switch. Pure, so node --test covers them; app.mjs does the DOM.
import { resetText, usageLimitMessage } from './limit.mjs';

export const PROVIDER_NAMES = { claude: 'Claude', codex: 'Codex', ollama: 'Ollama', openai: 'OpenAI' };
export const SWITCHABLE = ['claude', 'codex'];

const nameOf = key => PROVIDER_NAMES[key] ?? key;

// One <option>'s text, and whether it can be picked.
export function optionLabel(status, now = new Date(), options = {}) {
  const name = nameOf(status.key);
  if (status.status === 'ready') return { label: name, disabled: false };
  let why;
  if (status.status === 'limited') {
    const when = resetText(status.reset_at, now, options);
    why = when ? `limited until ${when.replace(/^at /, '')}` : 'limited';
  } else {
    why = !status.installed ? 'not installed' : !status.signed_in ? 'signed out' : 'unavailable';
  }
  return { label: `${name} · ${why}`, disabled: true };
}

export function switchLabel(provider, fallbackFrom) {
  return fallbackFrom ? `${nameOf(provider)} (fell back from ${nameOf(fallbackFrom)})` : nameOf(provider);
}

export function fallbackNotice(fallback, now = new Date(), options = {}) {
  const from = nameOf(fallback.from);
  const to = nameOf(fallback.to);
  if (fallback.kind === 'usage_limit') {
    const when = resetText(fallback.reset_at, now, options);
    return `${from}'s usage limit was reached, so ${to} answered.${when ? ` Try ${from} again ${when}.` : ''}`;
  }
  if (fallback.kind === 'auth') return `${from} is signed out, so ${to} answered.`;
  return `${from} failed, so ${to} answered.`;
}

export function bothUnavailable(failures, now = new Date(), options = {}) {
  return failures.map(f => usageLimitMessage(f.message, f.reset_at, now, options)).join(' ');
}
