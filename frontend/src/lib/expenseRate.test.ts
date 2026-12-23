import { describe, expect, it } from 'vitest';
import { fxRateToSend } from './expenseRate';

const base = { currency: 'JPY', baseCurrency: 'THB', rate: 0.2354, editedForCurrency: null as string | null };

describe('fxRateToSend', () => {
  it('sends a rate the user typed for the selected currency', () => {
    expect(fxRateToSend({ ...base, editedForCurrency: 'JPY' })).toBe(0.2354);
  });

  it('does not send a rate merely adopted or carried over from an expense', () => {
    expect(fxRateToSend(base)).toBeUndefined();
  });

  it('does not send a rate typed for a different currency', () => {
    expect(fxRateToSend({ ...base, currency: 'USD', editedForCurrency: 'JPY' })).toBeUndefined();
  });

  it('does not send a cleared rate', () => {
    expect(fxRateToSend({ ...base, rate: null, editedForCurrency: 'JPY' })).toBeUndefined();
  });

  it('does not send a rate for the base currency', () => {
    expect(
      fxRateToSend({ currency: 'THB', baseCurrency: 'THB', rate: 1, editedForCurrency: 'THB' }),
    ).toBeUndefined();
  });
});
