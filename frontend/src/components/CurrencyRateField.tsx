import { RefreshCw } from 'lucide-react';
import { formatMoney, localDateString, parseLocalDate, toMinor } from '../lib/format';
import { inputClass, labelClass } from './Sheet';

/** "today's rate", or "Dec 20 rate" — with the year once it is not this one. */
function quoteLabel(day: string | undefined): string {
  const today = localDateString(new Date());
  // A future day has no rate yet, so the server quotes today's for it
  if (!day || day >= today) return "today's rate";
  const name = parseLocalDate(day).toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    ...(day.slice(0, 4) === today.slice(0, 4) ? {} : { year: 'numeric' }),
  });
  return `${name} rate`;
}

/**
 * Shows the reference rate for a foreign amount and lets the user override it —
 * a card or a money changer rarely matches the reference rate exactly.
 */
export function CurrencyRateField({
  amount,
  currency,
  baseCurrency,
  rate,
  edited,
  reference,
  day,
  loading,
  onRateChange,
  onUseReference,
}: {
  amount: number;
  currency: string;
  baseCurrency: string;
  /** The rate on show: typed when `edited`, otherwise the reference rate. */
  rate: number | null;
  edited: boolean;
  /** Where the reference rate comes from: the expense itself, or a quote. */
  reference: 'saved' | 'quote';
  /** The day a quote is for (YYYY-MM-DD); today when left out. */
  day?: string;
  /** The quote is on its way; any rate on show meanwhile is the old one. */
  loading: boolean;
  onRateChange: (rate: number | null) => void;
  /** Drop a typed rate and go back to the reference one. */
  onUseReference: () => void;
}) {
  if (currency === baseCurrency) return null;

  const converted = rate != null && amount > 0 ? toMinor(amount * rate, baseCurrency) : null;
  const label = reference === 'saved' ? 'saved rate' : quoteLabel(day);
  const theLabel = label.startsWith('today') ? label : `the ${label}`;

  return (
    <div className="space-y-2 rounded-xl bg-money-bg p-3">
      <div className="flex items-center justify-between">
        <span className={labelClass}>
          Rate — 1 {currency} in {baseCurrency}
        </span>
        <button
          type="button"
          onClick={onUseReference}
          className="flex items-center gap-1 text-xs font-medium text-money"
        >
          <RefreshCw className={`size-3 ${loading ? 'animate-spin' : ''}`} /> {label}
        </button>
      </div>
      <input
        type="number"
        step="any"
        inputMode="decimal"
        aria-label={`Rate — 1 ${currency} in ${baseCurrency}`}
        value={rate ?? ''}
        placeholder={loading ? 'Fetching…' : 'e.g. 0.235'}
        onChange={(e) => onRateChange(e.target.value ? Number(e.target.value) : null)}
        className={inputClass}
      />
      {converted != null ? (
        <p className="text-sm text-money">
          = <span className="font-semibold">{formatMoney(converted, baseCurrency)}</span>
          {!edited && (
            <span className="ml-1 text-xs text-money">
              {loading ? `— fetching ${theLabel}…` : `at ${theLabel}`}
            </span>
          )}
        </p>
      ) : (
        <p className="text-xs text-money">
          {rate != null
            ? 'Enter an amount to convert it.'
            : loading
              ? 'Fetching the rate…'
              : 'No rate available — enter the rate you got to convert this.'}
        </p>
      )}
    </div>
  );
}
