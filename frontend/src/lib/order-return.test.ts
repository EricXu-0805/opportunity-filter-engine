import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const release = vi.hoisted(() => ({ payments: true }));
vi.mock('./release-scope', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./release-scope')>();
  return {
    ...actual,
    RELEASE_SCOPE: { ...actual.RELEASE_SCOPE, get payments() { return release.payments; } },
  };
});

import {
  ORDER_RETURN_MAX_AGE_MS,
  forgetOrderReturn,
  markOrderReturn,
  sweepOrderReturn,
  takeOrderReturn,
} from './order-return';
import { PACKAGES } from './pricing';
import { STORAGE_KEYS } from './storage-keys';

const KEY = STORAGE_KEYS.ORDER_RETURN;
const NOW = Date.UTC(2027, 0, 5, 12, 0, 0);

function at(address: string) {
  window.history.replaceState(null, '', address);
}

function kept(): unknown {
  const raw = localStorage.getItem(KEY);
  return raw === null ? null : JSON.parse(raw);
}

function plant(value: unknown) {
  localStorage.setItem(KEY, typeof value === 'string' ? value : JSON.stringify(value));
}

const FRESH = { v: 1, package: 'full_package', opportunity: 'lab:abc-1', at: NOW };
/** What the order page keeps for a tab where a link has led to an order. */
const TAB = STORAGE_KEYS.ORDER_USED_LINK;
const TAB_KEPT = JSON.stringify({ links: ['package=full_package'], order: '11111111', visits: ['k1'] });

beforeEach(() => {
  release.payments = true;
  vi.spyOn(Date, 'now').mockReturnValue(NOW);
  localStorage.clear();
  sessionStorage.clear();
  at('/');
});

afterEach(() => {
  at('/');
});

describe('a sign-in that starts on the order page', () => {
  it('keeps the package and the lab the address names, and when', () => {
    at('/order?package=full_package&opportunity=lab:abc-1');
    markOrderReturn();
    expect(kept()).toEqual({ v: 1, package: 'full_package', opportunity: 'lab:abc-1', at: NOW });
    expect(takeOrderReturn()).toBe('/order?package=full_package&opportunity=lab%3Aabc-1');
  });

  it('answers the order page alone for a visitor who was on it without a link', () => {
    at('/order');
    markOrderReturn();
    expect(kept()).toEqual({ v: 1, package: null, opportunity: null, at: NOW });
    expect(takeOrderReturn()).toBe('/order');
  });

  it.each(PACKAGES.map((p) => p.id))('accepts the package %s from the price list', (id) => {
    at(`/order?package=${id}`);
    markOrderReturn();
    expect(takeOrderReturn()).toBe(`/order?package=${id}`);
  });

  it('builds the link in the order the order page reads it back', () => {
    at('/order?opportunity=lab:abc-1&utm_source=x&package=full_package');
    markOrderReturn();
    const answer = takeOrderReturn()!;
    expect(answer.slice('/order?'.length)).toBe(
      new URLSearchParams([['package', 'full_package'], ['opportunity', 'lab:abc-1']]).toString(),
    );
  });

  it('drops what the address holds that is not a package or a lab', () => {
    at('/order?package=../x&opportunity=a%20b&next=//elsewhere.invalid&utm_source=x');
    markOrderReturn();
    expect(kept()).toEqual({ v: 1, package: null, opportunity: null, at: NOW });
    expect(takeOrderReturn()).toBe('/order');
  });

  // The two shapes the order page writes: with the browser's names for its
  // visits, and without. OrderClient.test.tsx lets the page itself write one.
  it.each([
    { links: ['package=full_package'], order: '11111111', visits: ['k1'] },
    { links: ['package=full_package'], order: '11111111' },
  ])('answers the order page alone when this tab has already kept an order for a link, %j', (record) => {
    // The link was used: the way back is what the account holds, not the form again.
    sessionStorage.setItem(STORAGE_KEYS.ORDER_USED_LINK, JSON.stringify(record));
    at('/order?package=full_package&opportunity=lab:abc-1');
    markOrderReturn();
    expect(kept()).toEqual({ v: 1, package: null, opportunity: null, at: NOW });
    expect(takeOrderReturn()).toBe('/order');
  });

  it('answers the order page alone when the tab the sign-in lands in has kept an order', () => {
    // Started in a tab that kept none: the link is kept.
    at('/order?package=full_package&opportunity=lab:abc-1');
    markOrderReturn();
    expect(kept()).toEqual(FRESH);
    // The emailed link is opened in a tab where that link already led to an order.
    sessionStorage.setItem(
      STORAGE_KEYS.ORDER_USED_LINK,
      JSON.stringify({ links: ['package=full_package&opportunity=lab%3Aabc-1'], order: '11111111', visits: ['k1'] }),
    );
    at('/auth/callback');
    expect(takeOrderReturn()).toBe('/order');
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it.each(['null', '{', '"x"', '{"links":["package=full_package"]}', '{"order":7}'])(
    'keeps the link when what the tab holds is not an order for a link (%s)',
    (held) => {
      sessionStorage.setItem(STORAGE_KEYS.ORDER_USED_LINK, held);
      at('/order?package=full_package');
      markOrderReturn();
      expect(takeOrderReturn()).toBe('/order?package=full_package');
    },
  );

  it('replaces what an earlier sign-in kept', () => {
    plant({ ...FRESH, package: 'single_email', opportunity: 'lab:old' });
    at('/order?package=full_package');
    markOrderReturn();
    expect(kept()).toEqual({ v: 1, package: 'full_package', opportunity: null, at: NOW });
  });

  it('removes what an earlier sign-in kept even when it cannot write', () => {
    plant({ ...FRESH, package: 'single_email' });
    at('/order?package=full_package');
    const write = vi.spyOn(window.localStorage, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError');
    });
    expect(() => markOrderReturn()).not.toThrow();
    write.mockRestore();
    expect(localStorage.getItem(KEY)).toBeNull();
  });
});

describe('a sign-in that starts anywhere else', () => {
  it.each(['/', '/results', '/account', '/pricing', '/auth/sign-in', '/auth/callback', '/orders', '/order/x', '/order/'])(
    'removes what an earlier sign-in kept (%s)',
    (address) => {
      plant(FRESH);
      at(address);
      markOrderReturn();
      expect(localStorage.getItem(KEY)).toBeNull();
    },
  );

  it('writes nothing', () => {
    at('/results?package=full_package');
    markOrderReturn();
    expect(localStorage.length).toBe(0);
  });
});

describe('while the order page is closed', () => {
  beforeEach(() => {
    release.payments = false;
  });

  it('keeps nothing at the order address, and removes what was kept', () => {
    plant(FRESH);
    at('/order?package=full_package');
    markOrderReturn();
    expect(localStorage.length).toBe(0);
  });

  it('sends nobody to the order page, and removes what was kept', () => {
    plant(FRESH);
    expect(takeOrderReturn()).toBeNull();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it('removes what was kept when a page loads', () => {
    plant(FRESH);
    sweepOrderReturn();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it('sends nobody to the order page from a tab that kept an order either', () => {
    sessionStorage.setItem(TAB, TAB_KEPT);
    plant(FRESH);
    expect(takeOrderReturn()).toBeNull();
    expect(localStorage.getItem(KEY)).toBeNull();
  });
});

describe('what was kept', () => {
  it('is used once', () => {
    plant(FRESH);
    expect(takeOrderReturn()).toBe('/order?package=full_package&opportunity=lab%3Aabc-1');
    expect(localStorage.getItem(KEY)).toBeNull();
    expect(takeOrderReturn()).toBeNull();
  });

  it('lasts an hour', () => {
    // In figures: the tests below take the constant from the module.
    expect(ORDER_RETURN_MAX_AGE_MS).toBe(3_600_000);
    plant({ ...FRESH, at: NOW - 59 * 60 * 1000 });
    expect(takeOrderReturn()).toBe('/order?package=full_package&opportunity=lab%3Aabc-1');
  });

  it.each([
    ['an hour old', NOW - ORDER_RETURN_MAX_AGE_MS, true],
    ['a millisecond past an hour', NOW - ORDER_RETURN_MAX_AGE_MS - 1, false],
    ['five seconds ahead of this clock', NOW + 5_000, true],
    ['a minute ahead of this clock', NOW + 60_000, true],
    ['more than a minute ahead of this clock', NOW + 60_001, false],
  ])('%s: used %s', (_name, stamp, used) => {
    plant({ ...FRESH, at: stamp });
    expect(takeOrderReturn()).toBe(used ? '/order?package=full_package&opportunity=lab%3Aabc-1' : null);
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it.each([
    ['a string that is an address', '"https://elsewhere.invalid/order"'],
    ['an address under another name', { path: '//elsewhere.invalid', at: NOW }],
    ['no version', { package: 'full_package', opportunity: null, at: NOW }],
    ['another version', { ...FRESH, v: 2 }],
    ['a version that is text', { ...FRESH, v: '1' }],
    ['a package that climbs out', { ...FRESH, package: '../../admin' }],
    ['a package that carries a parameter', { ...FRESH, package: 'full_package&next=//elsewhere.invalid' }],
    ['a package in upper case', { ...FRESH, package: 'FULL_PACKAGE' }],
    ['a package of 41 characters', { ...FRESH, package: 'a'.repeat(41) }],
    ['a package that is a number', { ...FRESH, package: 7 }],
    ['a package left out', { v: 1, opportunity: null, at: NOW }],
    ['a lab with a space', { ...FRESH, opportunity: 'a b' }],
    ['a lab with a query', { ...FRESH, opportunity: 'id?x=1' }],
    ['a lab with a fragment', { ...FRESH, opportunity: 'id#frag' }],
    ['a lab with markup', { ...FRESH, opportunity: '<script>' }],
    ['a lab of 81 characters', { ...FRESH, opportunity: 'a'.repeat(81) }],
    ['a lab left out', { v: 1, package: null, at: NOW }],
    ['a time that is text', { ...FRESH, at: String(NOW) }],
    ['a time that is not a number', { ...FRESH, at: null }],
    ['a time past the end of numbers', '{"v":1,"package":null,"opportunity":null,"at":1e999}'],
    ['a time before the start of numbers', '{"v":1,"package":null,"opportunity":null,"at":-1e999}'],
    ['a list', []],
    ['a number', 7],
    ['null', null],
    ['text that does not parse', '{'],
  ])('is not used, and is removed, when it is %s', (_name, value) => {
    plant(value);
    expect(takeOrderReturn()).toBeNull();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  // The tab's own record decides which address, never whether there is one.
  it.each([
    ['past its hour', { ...FRESH, at: NOW - ORDER_RETURN_MAX_AGE_MS - 1 }],
    ['of another version', { ...FRESH, v: 2 }],
    ['out of shape', { ...FRESH, package: '../x' }],
    ['not a record', '{'],
  ])('is not used when it is %s, in a tab that kept an order as anywhere', (_name, value) => {
    sessionStorage.setItem(TAB, TAB_KEPT);
    plant(value);
    expect(takeOrderReturn()).toBeNull();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it('never carries more than a package and a lab to the order page', () => {
    plant({ ...FRESH, next: '//elsewhere.invalid', path: '/admin', note: 'x' });
    const answer = new URL(takeOrderReturn()!, 'https://site.invalid');
    expect(answer.origin).toBe('https://site.invalid');
    expect(answer.pathname).toBe('/order');
    expect([...answer.searchParams.keys()]).toEqual(['package', 'opportunity']);
  });

  it('is forgotten on request', () => {
    plant(FRESH);
    forgetOrderReturn();
    expect(localStorage.getItem(KEY)).toBeNull();
  });
});

describe('when a page loads', () => {
  it('leaves what a sign-in in progress kept', () => {
    plant(FRESH);
    sweepOrderReturn();
    expect(kept()).toEqual(FRESH);
  });

  it.each([
    ['past its hour', { ...FRESH, at: NOW - ORDER_RETURN_MAX_AGE_MS - 1 }],
    ['out of shape', { ...FRESH, package: '../x' }],
    ['not a record', '{'],
    ['null', null],
    ['a number', 7],
  ])('removes what is %s', (_name, value) => {
    plant(value);
    sweepOrderReturn();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it('writes nothing when nothing was kept', () => {
    sweepOrderReturn();
    expect(localStorage.length).toBe(0);
  });
});

describe('storage that cannot be reached', () => {
  function closed() {
    const original = Object.getOwnPropertyDescriptor(window, 'localStorage')!;
    Object.defineProperty(window, 'localStorage', {
      configurable: true,
      get() { throw new DOMException('denied', 'SecurityError'); },
    });
    return () => Object.defineProperty(window, 'localStorage', original);
  }

  it('stops nothing: no way back is kept and none is answered', () => {
    at('/order?package=full_package');
    const reopen = closed();
    try {
      expect(() => markOrderReturn()).not.toThrow();
      expect(takeOrderReturn()).toBeNull();
      expect(() => sweepOrderReturn()).not.toThrow();
      expect(() => forgetOrderReturn()).not.toThrow();
    } finally {
      reopen();
    }
  });

  it('does not use what it could not remove', () => {
    plant(FRESH);
    const remove = vi.spyOn(window.localStorage, 'removeItem').mockImplementation(() => {
      throw new DOMException('denied', 'SecurityError');
    });
    expect(takeOrderReturn()).toBeNull();
    remove.mockRestore();
  });

  it('keeps the link when the tab\'s own storage cannot be read', () => {
    at('/order?package=full_package');
    const original = Object.getOwnPropertyDescriptor(window, 'sessionStorage')!;
    Object.defineProperty(window, 'sessionStorage', {
      configurable: true,
      get() { throw new DOMException('denied', 'SecurityError'); },
    });
    try {
      markOrderReturn();
    } finally {
      Object.defineProperty(window, 'sessionStorage', original);
    }
    expect(takeOrderReturn()).toBe('/order?package=full_package');
  });
});

describe('the two rules this module shares with the order page', () => {
  const page = readFileSync(resolve('src/app/order/OrderClient.tsx'), 'utf8');
  const here = readFileSync(resolve('src/lib/order-return.ts'), 'utf8');

  it('checks a lab id by the order page\'s own pattern', () => {
    const theirs = page.match(/const OPPORTUNITY_ID = (\/.+\/);/)?.[1];
    const ours = here.match(/const OPPORTUNITY = (\/.+\/);/)?.[1];
    expect(theirs).toBeTruthy();
    expect(ours).toBe(theirs);
  });

  it('reads the two parameters the order page reads', () => {
    expect(page).toContain("for (const name of ['package', 'opportunity'])");
  });
});
