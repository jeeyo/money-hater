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
