// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Expense } from '../types';
import { ExpenseSheet } from './ExpenseSheet';

const TODAY = '2026-08-20';
const PAST = '2026-08-10';
const OTHER = '2026-08-05';

/** What the server would quote, by `FROM on-day`. A missing key is no rate. */
let quotes: Record<string, number>;
let rateRequests: string[];
let saved: { method: string; path: string; body: Record<string, unknown> } | null;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'], now: new Date(2026, 7, 20, 12, 0) });
  quotes = {
    [`JPY ${TODAY}`]: 0.25,
    [`JPY ${PAST}`]: 0.21,
    [`JPY ${OTHER}`]: 0.19,
    [`USD ${TODAY}`]: 33,
    [`USD ${PAST}`]: 32,
  };
  rateRequests = [];
  saved = null;
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
    const url = new URL(path, 'http://localhost');
    if (url.pathname === '/api/expenses/rate') {
      const key = `${url.searchParams.get('from_currency')} ${url.searchParams.get('on')}`;
      rateRequests.push(key);
      return Response.json({ rate: quotes[key] ?? null });
    }
    saved = {
      method: init?.method ?? 'GET',
      path: url.pathname,
      body: JSON.parse(String(init?.body)),
    };
    return Response.json({});
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function expenseOf(overrides: Partial<Expense> = {}): Expense {
  return {
    id: 5,
    source: 'manual',
    description: 'Ramen',
    merchant: 'Ichiran',
    place: null,
    spent_at: `${PAST}T20:36:00Z`,
    currency: 'JPY',
    total_minor: 1000,
    base_currency: 'THB',
    base_total_minor: 22000,
    fx_rate: 0.22,
    fx_rate_source: 'api',
    needs_review: true,
    note: null,
    items: [],
    ...overrides,
  } as Expense;
}

function open(expense?: Expense) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={client}>
      <ExpenseSheet baseCurrency="THB" expense={expense} onClose={onClose} />
    </QueryClientProvider>,
  );
  return onClose;
}

const type = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const pickCurrency = (value: string) => type('Currency', value);
const moveTo = (day: string) => type(/^When/, `${day}T20:36`);
const rateInput = () => screen.getByPlaceholderText<HTMLInputElement>(/0\.235|Fetching/);
const typeRate = (value: string) => fireEvent.change(rateInput(), { target: { value } });
const showsRate = (value: string) => waitFor(() => expect(rateInput().value).toBe(value));
const rateButton = () => screen.getByRole('button', { name: / rate$/ });

async function save(onClose: () => void) {
  fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  return saved!;
}

describe('adding an expense', () => {
  it('sends no fx_rate after a typed rate is swapped for the reference one', async () => {
    const onClose = open();
    type('Amount', '1000');
    pickCurrency('JPY');
    await showsRate('0.25');
    typeRate('0.3');
    expect(rateInput().value).toBe('0.3');
    fireEvent.click(rateButton());
    await showsRate('0.25');

    const { method, body } = await save(onClose);
    expect(method).toBe('POST');
    expect(body).toMatchObject({ total: 1000, currency: 'JPY' });
    expect(body).not.toHaveProperty('fx_rate');
  });

  it('sends a typed rate that is left in place', async () => {
    const onClose = open();
    type('Amount', '1000');
    pickCurrency('JPY');
    await showsRate('0.25');
    typeRate('0.3');
    // A typed rate is the user's own, whichever day it is filed under
    moveTo(PAST);
    expect(rateInput().value).toBe('0.3');

    expect((await save(onClose)).body.fx_rate).toBe(0.3);
  });

  it('drops a typed rate when the currency changes', async () => {
    const onClose = open();
    type('Amount', '1000');
    pickCurrency('JPY');
    typeRate('0.3');
    pickCurrency('USD');
    await showsRate('33');

    expect((await save(onClose)).body).not.toHaveProperty('fx_rate');
  });

  it("quotes today's rate for today", async () => {
    open();
    type('Amount', '1000');
    pickCurrency('JPY');
    await showsRate('0.25');
    expect(rateRequests).toEqual([`JPY ${TODAY}`]);
    expect(rateButton().textContent).toContain("today's rate");
    expect(screen.getByText("at today's rate")).toBeTruthy();
  });

  it("quotes a past day's rate and names the day", async () => {
    const onClose = open();
    type('Amount', '1000');
    moveTo(PAST);
    pickCurrency('JPY');
    await showsRate('0.21');
    expect(rateRequests).toEqual([`JPY ${PAST}`]);
    expect(rateButton().textContent).toMatch(/10/);
    expect(screen.queryByText(/today's rate/)).toBeNull();

    expect((await save(onClose)).body).not.toHaveProperty('fx_rate');
  });

  it('does not ask for a rate on a half-typed year', async () => {
    open();
    pickCurrency('JPY');
    await showsRate('0.25');
    moveTo('0002-08-10');
    await waitFor(() => expect(rateRequests).toContain('JPY null'));
    expect(rateRequests.join()).not.toContain('0002');
  });
});

describe('editing an expense', () => {
  it('sends no fx_rate when only the note changed', async () => {
    const onClose = open(expenseOf());
    type('Note', 'cash');
    const { method, path, body } = await save(onClose);
    expect([method, path]).toEqual(['PATCH', '/api/expenses/5']);
    expect(body.note).toBe('cash');
    expect(body).not.toHaveProperty('fx_rate');
    expect(rateRequests).toEqual([]);
  });

  it('sends a typed rate that is left in place', async () => {
    const onClose = open(expenseOf());
    typeRate('0.3');
    expect((await save(onClose)).body.fx_rate).toBe(0.3);
  });

  it('puts the saved rate back, since that is what saving keeps', async () => {
    const onClose = open(expenseOf());
    typeRate('0.3');
    fireEvent.click(rateButton());
    expect(rateInput().value).toBe('0.22');
    expect(screen.getByText('at the saved rate')).toBeTruthy();
    expect((await save(onClose)).body).not.toHaveProperty('fx_rate');
  });

  it('sends no fx_rate after a new currency’s typed rate is swapped for the reference one', async () => {
    const onClose = open(expenseOf());
    pickCurrency('USD');
    await showsRate('32');
    typeRate('35');
    fireEvent.click(rateButton());
    await showsRate('32');

    const { body } = await save(onClose);
    expect(body.currency).toBe('USD');
    expect(body).not.toHaveProperty('fx_rate');
  });

  it('restores the saved rate when the currency is switched back', async () => {
    open(expenseOf());
    pickCurrency('USD');
    await showsRate('32');
    pickCurrency('JPY');
    expect(rateInput().value).toBe('0.22');
  });

  it("previews the new day's rate for an unconfirmed expense, and restores it on the way back", async () => {
    const onClose = open(expenseOf());
    expect(rateInput().value).toBe('0.22');
    moveTo(OTHER);
    // Until the quote lands the old rate is still up, but not passed off as final
    expect(rateInput().value).toBe('0.22');
    expect(screen.getByText(/fetching the .*5.* rate/)).toBeTruthy();
    expect(screen.queryByText('at the saved rate')).toBeNull();
    await showsRate('0.19');
    expect(rateRequests).toEqual([`JPY ${OTHER}`]);
    moveTo(PAST);
    expect(rateInput().value).toBe('0.22');
    moveTo(OTHER);
    await showsRate('0.19');
    expect((await save(onClose)).body).not.toHaveProperty('fx_rate');
  });

  it('keeps showing the old rate when the new day has no quote', async () => {
    delete quotes[`JPY ${OTHER}`];
    open(expenseOf());
    moveTo(OTHER);
    await waitFor(() => expect(rateRequests).toEqual([`JPY ${OTHER}`]));
    await waitFor(() => expect(document.querySelector('.animate-spin')).toBeNull());
    expect(rateInput().value).toBe('0.22');
    expect(screen.getByText('at the saved rate')).toBeTruthy();
  });

  it.each([
    ['typed', { fx_rate_source: 'manual', needs_review: false }],
    ['typed but flagged', { fx_rate_source: 'manual', needs_review: true }],
    ['accepted', { fx_rate_source: 'api', needs_review: false }],
  ] as const)('leaves a settled rate alone when the day moves (%s)', async (_name, settled) => {
    const onClose = open(expenseOf(settled));
    moveTo(OTHER);
    expect((await save(onClose)).body).not.toHaveProperty('fx_rate');
    expect(rateInput().value).toBe('0.22');
    expect(rateRequests).toEqual([]);
  });
});
