import { getLocaleCode } from "./i18n-helpers";
import { getNumberFormat } from "./intlCache";

/** ¥ with 2 decimals from ¥1 up and up to 4 below, so tiny cache-hit costs stay visible. */
export function formatCny(value: string | number, locale = getLocaleCode()): string {
  const amount = Number(value) || 0;
  const maxFrac = Math.abs(amount) >= 1 ? 2 : 4;
  return `¥${getNumberFormat(locale, {
    minimumFractionDigits: 2,
    maximumFractionDigits: maxFrac,
  }).format(amount)}`;
}
