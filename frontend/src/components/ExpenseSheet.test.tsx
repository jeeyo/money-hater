import { describe, expect, it } from 'vitest';
import { fxRateToSend } from '../lib/expenseRate';

/**
 * Save-decision scenarios for ExpenseSheet. No DOM testing library is
 * installed (adding one is outside this card's file scope), so these drive
 * the same state the sheet keeps — `rate` and `editedForCurrency`, with
 * the currency switch clearing both — through the helper handleSubmit
 * uses to decide whether `fx_rate` goes in the body at all.
 */
describe('ExpenseSheet save: fx_rate', () => {
  it('sends no fx_rate when only the date or note changed on edit', () => {
    // Rate carried over from the existing expense, never typed.
    expect(
      fxRateToSend({ currency: 'JPY', baseCurrency: 'THB', rate: 0.2354, editedForCurrency: null }),
    ).toBeUndefined();
  });

  it('sends a typed rate when adding a foreign expense', () => {
    expect(
      fxRateToSend({ currency: 'JPY', baseCurrency: 'THB', rate: 0.24, editedForCurrency: 'JPY' }),
    ).toBe(0.24);
  });

  it('sends a typed rate when editing a foreign expense', () => {
    expect(
      fxRateToSend({ currency: 'JPY', baseCurrency: 'THB', rate: 0.24, editedForCurrency: 'JPY' }),
    ).toBe(0.24);
  });

  it('does not send a rate from before a currency change for the new currency', () => {
    // Typing a JPY rate, then switching to USD: the switch clears the
    // rate and editedForCurrency, so nothing stale is sent.
    const afterSwitch = { currency: 'USD', baseCurrency: 'THB', rate: null, editedForCurrency: null };
    expect(fxRateToSend(afterSwitch)).toBeUndefined();
    // Even if a stale edited flag somehow survived, the helper rejects a
    // rate whose currency is not the one being saved.
    expect(fxRateToSend({ ...afterSwitch, rate: 0.2354, editedForCurrency: 'JPY' })).toBeUndefined();
  });

  it('sends a rate typed after the currency change, for the new currency', () => {
    expect(
      fxRateToSend({ currency: 'USD', baseCurrency: 'THB', rate: 36.5, editedForCurrency: 'USD' }),
    ).toBe(36.5);
  });
});
