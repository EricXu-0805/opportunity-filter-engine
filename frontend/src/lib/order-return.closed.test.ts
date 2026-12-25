import { beforeEach, describe, expect, it } from 'vitest';

import * as orderReturn from './order-return';
import { markOrderReturn, sweepOrderReturn, takeOrderReturn } from './order-return';
import { RELEASE_SCOPE } from './release-scope';
import { STORAGE_KEYS } from './storage-keys';

// The flag as it ships, not a stand-in. This module rides on every page (the
// sign-in panel and /auth/callback import it) and spells the order page's
// address, so what it does with `payments` off is held here against the real
// switch. The change that opens the page replaces this file.
describe('the way back to the order page, with the flags as shipped', () => {
  const KEY = STORAGE_KEYS.ORDER_RETURN;
  const fresh = () => JSON.stringify({ v: 1, package: 'full_package', opportunity: 'lab:abc-1', at: Date.now() });

  beforeEach(() => {
    window.history.replaceState(null, '', '/');
  });

  it('ships closed', () => {
    expect(RELEASE_SCOPE.payments).toBe(false);
  });

  // Accepted code imports this module (release-scope.test.ts pins which
  // files). What it can take from it is these five names: none is the
  // address, and the one that answers an address answers null below.
  it('exports the four calls and the hour, and nothing else', () => {
    expect(Object.keys(orderReturn).sort()).toEqual([
      'ORDER_RETURN_MAX_AGE_MS', 'forgetOrderReturn', 'markOrderReturn', 'sweepOrderReturn', 'takeOrderReturn',
    ]);
    expect(Object.values(orderReturn).filter((value) => typeof value === 'string')).toEqual([]);
  });

  it.each(['/order?package=full_package&opportunity=lab:abc-1', '/order'])(
    'keeps nothing when a sign-in starts at %s',
    (address) => {
      window.history.replaceState(null, '', address);
      markOrderReturn();
      expect(localStorage.length).toBe(0);
      window.history.replaceState(null, '', '/');
    },
  );

  it.each([
    ['in shape and fresh', fresh],
    ['for the page alone', () => JSON.stringify({ v: 1, package: null, opportunity: null, at: Date.now() })],
  ])('answers no address for a record that is %s, and removes it', (_what, record) => {
    localStorage.setItem(KEY, record());
    expect(takeOrderReturn()).toBeNull();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it('answers no address in a tab that has kept an order', () => {
    sessionStorage.setItem(
      STORAGE_KEYS.ORDER_USED_LINK,
      JSON.stringify({ links: ['package=full_package'], order: '11111111' }),
    );
    try {
      localStorage.setItem(KEY, fresh());
      expect(takeOrderReturn()).toBeNull();
      expect(localStorage.getItem(KEY)).toBeNull();
    } finally {
      sessionStorage.removeItem(STORAGE_KEYS.ORDER_USED_LINK);
    }
  });

  it('removes such a record when a sign-in starts and when a page loads', () => {
    localStorage.setItem(KEY, fresh());
    markOrderReturn();
    expect(localStorage.getItem(KEY)).toBeNull();
    localStorage.setItem(KEY, fresh());
    sweepOrderReturn();
    expect(localStorage.getItem(KEY)).toBeNull();
  });
});
