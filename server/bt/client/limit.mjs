// The server sends reset_at as unix seconds and leaves formatting to the client,
// so the time is in the viewer's time zone. Options exist for tests.
export function usageLimitMessage(message, resetAt, now = new Date(), options = {}) {
  const when = resetText(resetAt, now, options);
  return when ? `${message} Try again ${when}.` : message;
}

// "at 3:00 PM", "tomorrow at 9:05 AM", "Tue at 12:00 AM"; null when unknown or past.
export function resetText(resetAt, now = new Date(), { locale, timeZone } = {}) {
  if (typeof resetAt !== 'number' || !Number.isFinite(resetAt)) return null;
  const reset = new Date(resetAt * 1000);
  if (reset <= now) return null;
  const format = extra => new Intl.DateTimeFormat(locale, { timeZone, ...extra }).format(reset);
  const days = Math.round((dayNumber(reset, timeZone) - dayNumber(now, timeZone)) / 86400000);
  const day = days <= 0 ? ''
    : days === 1 ? 'tomorrow '
    : days < 7 ? `${format({ weekday: 'short' })} `
    : `${format({ month: 'short', day: 'numeric' })} `;
  return `${day}at ${format({ hour: 'numeric', minute: '2-digit' })}`;
}

// Midnight UTC of the date shown in the time zone ("2026-12-03"), so day differences ignore DST.
const dayNumber = (date, timeZone) => Date.parse(date.toLocaleDateString('en-CA', { timeZone }));
