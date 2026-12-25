import { beforeEach, describe, expect, it } from 'vitest';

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

  it('keeps nothing when a sign-in starts at the order address', () => {
    window.history.replaceState(null, '', '/order?package=full_package&opportunity=lab:abc-1');
    markOrderReturn();
    expect(localStorage.length).toBe(0);
    window.history.replaceState(null, '', '/');
  });

  it('answers no address for a record that is in shape and fresh, and removes it', () => {
    localStorage.setItem(KEY, fresh());
    expect(takeOrderReturn()).toBeNull();
    expect(localStorage.getItem(KEY)).toBeNull();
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
