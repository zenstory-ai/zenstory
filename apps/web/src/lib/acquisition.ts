/**
 * First-touch acquisition: where this browser first came from, sent with the
 * registration (email sign-up body or Google OAuth state) so the admin
 * acquisition view can count new accounts by channel.
 *
 * Kept for 30 days in localStorage. The first visit wins unless it carried no
 * signal (a direct visit) and a later one does. Only codes, the referrer's host
 * name and the landing path are kept: no full URLs, query strings or identifiers.
 * The server re-validates every field and derives the channel.
 */

import { getEntrySource } from './entrySource';

const ACQUISITION_KEY = 'zenstory:acquisition';
const MAX_AGE_MS = 30 * 24 * 60 * 60 * 1000;
const TOKEN_PATTERN = /^[a-z0-9][a-z0-9._-]{0,63}$/;
const ID_SEGMENT = /^(?:[0-9a-f]{8}-[0-9a-f-]{27}|\d+)$/i;
// Returns from our own redirects carry the referrer of the hop, not of the visitor.
const IGNORED_PATHS = ['/auth/callback', '/dashboard/billing/payment-return'];
const IGNORED_REFERRER_HOSTS = ['accounts.google.com', 'api.zenstory.ai'];

export interface Acquisition {
  source?: string;
  utm_source?: string;
  utm_medium?: string;
  utm_campaign?: string;
  referrer_host?: string;
  landing_path?: string;
}

interface StoredAcquisition extends Acquisition {
  captured_at: number;
}

const SITE_HOSTS = ['zenstory.ai', 'www.zenstory.ai', 'geo-preview.zenstory.ai'];
const hasSignal = (touch: Acquisition) =>
  Boolean(touch.utm_source || touch.utm_medium || touch.utm_campaign || touch.referrer_host || touch.source?.startsWith('org_') || touch.source === 'tool_deslop');

function upstreamHost(raw: string | null): string | undefined {
  const host = raw?.toLowerCase();
  if (!host || host.length > 253 || host === 'zenstory.ai' || host.endsWith('.zenstory.ai')
      || host.endsWith('.up.railway.app') || /\.(?:internal|local|localhost)$/.test(host)
      || IGNORED_REFERRER_HOSTS.includes(host)) return undefined;
  return /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(host) ? host : undefined;
}

function token(value: string | null): string | undefined {
  const normalized = value?.trim().toLowerCase();
  return normalized && TOKEN_PATTERN.test(normalized) ? normalized : undefined;
}

function referrerHost(referrer: string, ownHost: string): string | undefined {
  try {
    const url = new URL(referrer);
    if (!['https:', 'http:'].includes(url.protocol)) return undefined;
    const host = url.hostname.toLowerCase().replace(/\.$/, '');
    if (!host || host === ownHost || IGNORED_REFERRER_HOSTS.includes(host) || host.endsWith('.up.railway.app')) {
      return undefined;
    }
    return SITE_HOSTS.includes(host) ? host : upstreamHost(host);
  } catch {
    return undefined;
  }
}

function landingPath(pathname: string): string {
  const path = pathname
    .split('/')
    .map((segment) => (ID_SEGMENT.test(segment) ? ':id' : segment))
    .join('/');
  return path.slice(0, 200) || '/';
}

function readStored(): StoredAcquisition | null {
  const raw = localStorage.getItem(ACQUISITION_KEY);
  if (!raw) return null;
  const parsed: unknown = JSON.parse(raw);
  if (!parsed || typeof parsed !== 'object' || typeof (parsed as StoredAcquisition).captured_at !== 'number') {
    return null;
  }
  return parsed as StoredAcquisition;
}

/** Record this visit as the first touch when appropriate. Best effort: storage may be unavailable. */
export function rememberAcquisition(
  location: Pick<Location, 'pathname' | 'search' | 'hostname'> = window.location,
  referrer: string = document.referrer,
  now: number = Date.now(),
): void {
  try {
    if (IGNORED_PATHS.some((path) => location.pathname.startsWith(path))) return;
    const params = new URLSearchParams(location.search);
    const source = token(params.get('source'));
    const host = referrerHost(referrer, location.hostname.toLowerCase());
    const forwarded = params.has('org_ts') || params.has('org_ref');
    const timestamp = Number(params.get('org_ts'));
    const validHandoff = forwarded && (source?.startsWith('org_') || source === 'tool_deslop')
      && (location.pathname === '/login' || location.pathname === '/register')
      && (!referrer || (host && SITE_HOSTS.includes(host)))
      && Number.isSafeInteger(timestamp) && timestamp > 0 && timestamp <= now && now - timestamp < MAX_AGE_MS;
    const campaign = (key: string) => !forwarded || validHandoff ? token(params.get(key)) : undefined;
    const touch: Acquisition = {
      source,
      utm_source: campaign('utm_source'),
      utm_medium: campaign('utm_medium'),
      utm_campaign: campaign('utm_campaign'),
      referrer_host: (validHandoff ? upstreamHost(params.get('org_ref')) : undefined) ?? host,
      landing_path: landingPath(location.pathname),
    };
    const capturedAt = validHandoff ? timestamp : now;
    const stored = readStored();
    if (stored && now - stored.captured_at < MAX_AGE_MS
        && (!hasSignal(touch) || (hasSignal(stored) && stored.captured_at <= capturedAt))) return;
    const compact = Object.fromEntries(Object.entries(touch).filter(([, value]) => value !== undefined));
    localStorage.setItem(ACQUISITION_KEY, JSON.stringify({ ...compact, captured_at: capturedAt }));
  } catch {
    // Attribution is optional; never block the app on storage.
  }
}

/** The recorded first touch without its timestamp, or undefined. */
export function getAcquisition(now: number = Date.now()): Acquisition | undefined {
  try {
    const stored = readStored();
    if (!stored || now - stored.captured_at >= MAX_AGE_MS) return undefined;
    const { captured_at: _capturedAt, ...acquisition } = stored;
    // A SPA visit may reach login/register via a button after the first external touch.
    const entry = token(getEntrySource() ?? null);
    return entry ? { ...acquisition, source: entry } : acquisition;
  } catch {
    return undefined;
  }
}
