/**
 * Date utilities for handling UTC to local time conversion.
 *
 * This module provides functions to parse and format datetime strings
 * received from the backend, which stores all timestamps in UTC.
 * The frontend displays these in the user's local timezone with i18n support.
 *
 * Architecture:
 * - Backend returns datetime strings without timezone suffix (e.g., "2024-01-12T10:00:00")
 * - parseUTCDate() ensures these strings are correctly interpreted as UTC
 * - Formatting functions use i18n for localized output in user's language
 * - Relative time formatting (e.g., "5 minutes ago") for recent timestamps
 * - Short date formatting for older timestamps
 *
 * Usage:
 * ```ts
 * import { parseUTCDate, formatRelativeTime } from '../lib/dateUtils';
 *
 * // Parse UTC string from backend
 * const localDate = parseUTCDate('2024-01-12T10:00:00');
 *
 * // Show relative time for recent items
 * const relative = formatRelativeTime(utcString); // "5 分钟前" or "5 minutes ago"
 * ```
 *
 * @module lib/dateUtils
 */

import i18n from 'i18next';
import { getLocaleCode } from './i18n-helpers';

/**
 * Parse a UTC datetime string from backend and convert to local Date object.
 *
 * Backend returns datetime strings without timezone suffix (e.g., "2024-01-12T10:00:00").
 * This function ensures they are correctly interpreted as UTC by appending 'Z' if needed.
 *
 * @param dateString - UTC datetime string from backend (ISO 8601 format)
 * @returns Date object in local timezone
 *
 * @example
 * ```ts
 * // String without timezone suffix gets 'Z' appended
 * const date = parseUTCDate('2024-01-12T10:00:00');
 * // Equivalent to: new Date('2024-01-12T10:00:00Z')
 *
 * // Strings with timezone info are passed through
 * const dateWithZ = parseUTCDate('2024-01-12T10:00:00Z');
 * const dateWithOffset = parseUTCDate('2024-01-12T10:00:00+08:00');
 * ```
 */
export function parseUTCDate(dateString: string): Date {
  // A bare calendar date ("2024-01-12") has no time to shift; read it as a local day.
  const dateOnly = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateString);
  if (dateOnly) {
    return new Date(Number(dateOnly[1]), Number(dateOnly[2]) - 1, Number(dateOnly[3]));
  }
  // If the string doesn't end with 'Z' or timezone offset, append 'Z' to mark as UTC
  if (
    !dateString.endsWith("Z") &&
    !dateString.match(/[+-]\d{2}:\d{2}$/) &&
    !dateString.match(/[+-]\d{4}$/)
  ) {
    return new Date(dateString + "Z");
  }
  return new Date(dateString);
}

/**
 * Format a UTC datetime string to relative time (e.g., "刚刚", "5 分钟前").
 *
 * Produces human-readable relative timestamps for recent dates, falling back
 * to locale-formatted dates for items older than 7 days.
 *
 * Time thresholds:
 * - < 1 minute: "刚刚" (just now)
 * - < 60 minutes: "X 分钟前" (X minutes ago)
 * - < 24 hours: "X 小时前" (X hours ago)
 * - < 7 days: "X 天前" (X days ago)
 * - >= 7 days: Full date format (e.g., "Jan 12, 10:30 AM")
 *
 * @param dateString - UTC datetime string from backend
 * @returns Formatted relative time string in current language
 *
 * @example
 * ```ts
 * // Recent timestamp (5 minutes ago)
 * formatRelativeTime('2024-01-12T09:55:00'); // "5 分钟前" (zh) or "5 minutes ago" (en)
 *
 * // Older timestamp (more than 7 days)
 * formatRelativeTime('2024-01-01T10:00:00'); // "Jan 1, 10:00 AM"
 * ```
 */
export function formatRelativeTime(dateString: string, now: Date = new Date()): string {
  const date = parseUTCDate(dateString);
  const diffMs = now.getTime() - date.getTime();
  const diffMins = Math.floor(diffMs / 60000);
  const diffHours = Math.floor(diffMs / 3600000);
  const diffDays = Math.floor(diffMs / 86400000);

  if (diffMins < 1) return i18n.t('relativeTime.justNow');
  if (diffMins < 60) return i18n.t('relativeTime.minutesAgo', { count: diffMins });
  if (diffHours < 24) return i18n.t('relativeTime.hoursAgo', { count: diffHours });
  if (diffDays < 7) return i18n.t('relativeTime.daysAgo', { count: diffDays });

  return date.toLocaleDateString(getLocaleCode(), {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

const ADMIN_DATE_TIME_FORMAT: Intl.DateTimeFormatOptions = {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
};

/**
 * Format a backend timestamp in the viewer's local time.
 *
 * Accepts naive UTC ("2024-01-12T10:00:00"), offset ISO strings and bare
 * calendar dates. Empty or unparseable values render as "-".
 */
export function formatAdminDateTime(
  value: string | null | undefined,
  options: Intl.DateTimeFormatOptions = ADMIN_DATE_TIME_FORMAT,
): string {
  if (!value) return "-";
  const date = parseUTCDate(value);
  if (Number.isNaN(date.getTime())) return "-";
  return date.toLocaleString(getLocaleCode(), options);
}

/** Like formatAdminDateTime, without the time of day. */
export function formatAdminDate(value: string | null | undefined): string {
  return formatAdminDateTime(value, { year: "numeric", month: "2-digit", day: "2-digit" });
}

const ONE_DAY_MS = 24 * 60 * 60 * 1000;
const BEIJING_UTC_OFFSET_MS = 8 * 60 * 60 * 1000;
const BEIJING_RESET_GRACE_MS = 5 * 1000; // 00:00:05 UTC+8

/**
 * Milliseconds until the next Beijing midnight quota reset (00:00:05 UTC+8).
 */
export function msUntilNextBeijingMidnightReset(nowMs: number = Date.now()): number {
  const beijingNowMs = nowMs + BEIJING_UTC_OFFSET_MS;
  const beijingDayStartMs = Math.floor(beijingNowMs / ONE_DAY_MS) * ONE_DAY_MS;
  const todayResetMs = beijingDayStartMs + BEIJING_RESET_GRACE_MS;
  const targetBeijingMs =
    beijingNowMs < todayResetMs ? todayResetMs : todayResetMs + ONE_DAY_MS;
  return Math.max(1000, targetBeijingMs - beijingNowMs);
}

/** True when two timestamps fall on different Beijing (UTC+8) calendar days. */
export function isDifferentBeijingDay(aMs: number, bMs: number): boolean {
  const dayA = Math.floor((aMs + BEIJING_UTC_OFFSET_MS) / ONE_DAY_MS);
  const dayB = Math.floor((bMs + BEIJING_UTC_OFFSET_MS) / ONE_DAY_MS);
  return dayA !== dayB;
}

/**
 * Format a quota period bound as a Beijing calendar date, the calendar quota
 * periods follow. With `exclusiveEnd` the value is a period's end (the instant
 * the next period starts), so the last day inside the period is shown.
 */
/** Format an instant as its Beijing month and day ("11月4日" / "November 4") for near-term dates. */
export function formatBeijingMonthDay(value: string): string {
  const date = parseUTCDate(value);
  if (Number.isNaN(date.getTime())) return "-";
  return date.toLocaleDateString(getLocaleCode(), { month: "long", day: "numeric", timeZone: "Asia/Shanghai" });
}

export function formatBeijingPeriodDate(
  value: string | null | undefined,
  { exclusiveEnd = false }: { exclusiveEnd?: boolean } = {},
): string {
  if (!value) return "-";
  const date = parseUTCDate(value);
  if (Number.isNaN(date.getTime())) return "-";
  const shown = exclusiveEnd ? new Date(date.getTime() - ONE_DAY_MS) : date;
  return shown.toLocaleDateString(getLocaleCode(), {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    timeZone: "Asia/Shanghai",
  });
}

/**
 * Format the daily 00:00 UTC+8 (16:00 UTC) quota reset clock time in the viewer's
 * local timezone (e.g. "4:00 PM" in UTC, "12:00 PM" in EDT, "11:00 PM" in WIB).
 * Returns null when the viewer's local timezone already matches 00:00 UTC+8.
 */
export function formatDailyResetLocalTime(
  language?: string,
  timeZone?: string,
  now: Date = new Date(),
): string | null {
  const utc8Midnight = new Date(
    Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), 16, 0, 0),
  );
  const locale = language ? getLocaleCode(language) : "en-US";
  const options: Intl.DateTimeFormatOptions = { hour: "numeric", minute: "2-digit" };
  try {
    const local = new Intl.DateTimeFormat(locale, { ...options, timeZone }).format(utc8Midnight);
    const utc8 = new Intl.DateTimeFormat(locale, { ...options, timeZone: "Asia/Shanghai" }).format(utc8Midnight);
    return local === utc8 ? null : local;
  } catch {
    return null;
  }
}
