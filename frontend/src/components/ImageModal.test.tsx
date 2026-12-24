// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ImageRecord } from '../types';
import { ImageModal } from './ImageModal';

const { remove } = vi.hoisted(() => ({
  remove: { isError: false, error: null as Error | null, mutate: vi.fn() },
}));

vi.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: null }) }));
vi.mock('../hooks/useData', () => {
  const idle = () => ({ isError: false, isPending: false, mutate: vi.fn(), reset: vi.fn() });
  return {
    useDeleteImage: () => remove,
    useImage: () => ({ data: undefined }),
    useReanalyzeImage: idle,
    useUpdateImage: idle,
  };
});
vi.mock('./ExpenseSheet', () => ({ ExpenseSheet: () => null }));
vi.mock('./PlaceAutocomplete', () => ({ PlaceAutocomplete: () => null }));

const image = {
  id: 7,
  original_url: '/api/images/7/original',
  status: 'analyzed',
  has_expense: true,
  lat: null,
  lng: null,
  place: null,
  taken_at: null,
} as unknown as ImageRecord;

const REASON = 'This photo’s expense marks the start of “Chiang Mai” — change that trip first';

function text(node: ReactNode): string {
  if (Array.isArray(node)) return node.map(text).join('');
  if (isValidElement<{ children?: ReactNode }>(node)) return text(node.props.children);
  return typeof node === 'string' ? node : '';
}

/** The suite has no DOM, so find the button in the element tree and call it. */
function findButton(node: ReactNode, label: string): ReactElement<{ onClick: () => void }> | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = findButton(child, label);
      if (found) return found;
    }
    return null;
  }
  if (!isValidElement<{ children?: ReactNode; onClick: () => void }>(node)) return null;
  if (node.type === 'button' && text(node).trim() === label) return node;
  return findButton(node.props.children, label);
}

function clickDelete(onClose: () => void) {
  let tree: ReactNode = null;
  function Probe() {
    tree = ImageModal({ image, onClose });
    return null;
  }
  renderToStaticMarkup(<Probe />);
  const button = findButton(tree, 'Delete');
  if (!button) throw new Error('no Delete button');
  button.props.onClick();
}

describe('ImageModal delete', () => {
  beforeEach(() => {
    vi.stubGlobal('confirm', () => true);
  });

  afterEach(() => {
    cleanup();
    Reflect.deleteProperty(Element.prototype, 'scrollIntoView');
    remove.isError = false;
    remove.error = null;
    remove.mutate.mockReset();
    vi.unstubAllGlobals();
  });

  it('shows why the server refused', () => {
    remove.isError = true;
    remove.error = new Error(REASON);
    const html = renderToStaticMarkup(<ImageModal image={image} onClose={() => {}} />);
    expect(html).toContain(REASON);
    expect(html).toContain('role="alert"');
  });

  it('shows no error before a delete has failed', () => {
    const html = renderToStaticMarkup(<ImageModal image={image} onClose={() => {}} />);
    expect(html).not.toContain('role="alert"');
  });

  it('brings each refusal into view, but not on every render', () => {
    const scrolled: Element[] = [];
    // jsdom has no layout, so it leaves this method out.
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this);
    };
    const modal = () => <ImageModal image={image} onClose={() => {}} />;
    const { rerender } = render(modal());
    expect(scrolled).toHaveLength(0);

    remove.isError = true;
    remove.error = new Error(REASON);
    rerender(modal());
    expect(scrolled).toEqual([screen.getByRole('alert')]);

    // Someone who scrolls back up to the photo is left where they are.
    rerender(modal());
    expect(scrolled).toHaveLength(1);

    // Trying again clears the error while the request is in flight.
    remove.isError = false;
    rerender(modal());
    remove.isError = true;
    rerender(modal());
    expect(scrolled).toHaveLength(2);
    expect(scrolled[1]).toBe(screen.getByRole('alert'));
  });

  it('closes only once the delete succeeds', () => {
    const onClose = vi.fn();
    clickDelete(onClose);
    expect(remove.mutate).toHaveBeenCalledWith(7, expect.anything());
    expect(onClose).not.toHaveBeenCalled();

    remove.mutate.mock.calls[0][1].onSuccess();
    expect(onClose).toHaveBeenCalledOnce();
  });
});
