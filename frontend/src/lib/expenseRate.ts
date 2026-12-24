import type { Expense } from '../types';
import { wallClockDay } from './format';

/**
 * Decide whether saving an expense should send `fx_rate` at all.
 *
 * Only a rate the user typed for the currency now selected is theirs to
 * stand behind. An adopted suggestion, a rate carried over from an
 * existing expense, and a rate typed for a currency the user has since
 * switched away from are all left out: the server looks a rate up (for
 * the day spent, not today), keeps a settled one, and reprices an
 * unconfirmed one when the day moves. Sending any of them would pin the
 * old rate and mark it as typed.
 */
export function fxRateToSend({
  currency,
  baseCurrency,
  rate,
  editedForCurrency,
}: {
  currency: string;
  baseCurrency: string;
  rate: number | null;
  /** Currency the user typed a rate for, or null if they have not. */
  editedForCurrency: string | null;
}): number | undefined {
  if (currency === baseCurrency || rate == null || editedForCurrency !== currency) {
    return undefined;
  }
  return rate;
}

/** ECB reference rates start here; an earlier day has no rate of its own. */
const FIRST_RATE_DAY = '1999-01-04';

/**
 * The day to quote a rate for, from a `datetime-local` value.
 *
 * Undefined for an empty picker and for a day before rates exist — which is
 * also what a half-typed year looks like ("0002-12-20") — where the server
 * falls back to today's rate anyway.
 */
export function quoteDay(spentAt: string): string | undefined {
  const day = spentAt.slice(0, 10);
  return day >= FIRST_RATE_DAY ? day : undefined;
}

/**
 * The rate already on an expense, and whether saving would keep it.
 *
 * Mirrors the server's PATCH rules: a settled rate (typed, or accepted by the
 * user) survives any date change, an unconfirmed one only lasts while the
 * expense stays on its day, and a new currency drops either.
 *
 * A rate that is not kept is still returned for the same currency, because the
 * server falls back to it when the new day's rate cannot be had.
 */
export function savedRate(
  expense: Pick<
    Expense,
    'currency' | 'spent_at' | 'fx_rate' | 'fx_rate_source' | 'needs_review'
  > | undefined,
  { currency, spentAt }: { currency: string; spentAt: string },
): { rate: number | null; kept: boolean } {
  if (!expense || currency !== expense.currency || expense.fx_rate == null) {
    return { rate: null, kept: false };
  }
  const settled = expense.fx_rate_source === 'manual' || !expense.needs_review;
  const sameDay =
    spentAt === '' ||
    (expense.spent_at != null && wallClockDay(expense.spent_at) === spentAt.slice(0, 10));
  return { rate: expense.fx_rate, kept: settled || sameDay };
}
