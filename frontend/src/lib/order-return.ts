import { RELEASE_SCOPE } from './release-scope';
import { STORAGE_KEYS } from './storage-keys';

// The way back to the order page for a visitor who signs in there. A sign-in
// leaves the page: by a provider in the same tab, or by an emailed link that
// opens in another one. What is kept is never an address. It is the package
// and the lab the page's own address named, and the address is built here
// from the parts that pass. While `payments` is off nothing is kept and
// nothing is answered.

// An emailed link is opened within this, or the visitor lands on Home as
// before. The same hour a stashed merge grant counts as fresh.
export const ORDER_RETURN_MAX_AGE_MS = 60 * 60 * 1000;
// A clock set back between the start and the landing.
const CLOCK_SLACK_MS = 60 * 1000;

const ORDER_PAGE = '/order';
// Shape only: the order page matches a package against its own list and
// starts on the first one for a name it does not know.
const PACKAGE = /^[a-z][a-z0-9_]{0,39}$/;
// The order page's own pattern for a lab; order-return.test.ts holds the two together.
const OPPORTUNITY = /^[A-Za-z0-9:_-]{1,80}$/;

interface Kept {
  package: string | null;
  opportunity: string | null;
}

function part(value: unknown, shape: RegExp): string | null {
  return typeof value === 'string' && shape.test(value) ? value : null;
}

/** What was kept, when every part of it is in shape and it is not too old; null otherwise. */
function read(raw: string, now: number): Kept | null {
  let kept: unknown;
  try {
    kept = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof kept !== 'object' || kept === null) return null;
  const { v, package: packageId, opportunity, at } = kept as Record<string, unknown>;
  if (v !== 1 || typeof at !== 'number') return null;
  const age = now - at;
  if (age < -CLOCK_SLACK_MS || age > ORDER_RETURN_MAX_AGE_MS) return null;
  if (packageId !== null && part(packageId, PACKAGE) === null) return null;
  if (opportunity !== null && part(opportunity, OPPORTUNITY) === null) return null;
  return { package: packageId as string | null, opportunity: opportunity as string | null };
}

/** The order page keeps, for the tab, the order a link led to. */
function tabKeptAnOrder(): boolean {
  try {
    const kept: unknown = JSON.parse(window.sessionStorage.getItem(STORAGE_KEYS.ORDER_USED_LINK) ?? 'null');
    return typeof kept === 'object' && kept !== null && typeof (kept as { order?: unknown }).order === 'string';
  } catch {
    return false;
  }
}

/**
 * Called where a sign-in starts. Whatever an earlier sign-in kept goes first,
 * so that it cannot decide where this one ends. On the open order page the
 * package and the lab in the address are then kept. In a tab where a link has
 * already led to an order, neither is: the way back is the page alone, which
 * shows what the account holds, and not the form for that link again.
 */
export function markOrderReturn(): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.removeItem(STORAGE_KEYS.ORDER_RETURN);
    if (!RELEASE_SCOPE.payments || window.location.pathname !== ORDER_PAGE) return;
    const query = new URLSearchParams(window.location.search);
    const used = tabKeptAnOrder();
    window.localStorage.setItem(STORAGE_KEYS.ORDER_RETURN, JSON.stringify({
      v: 1,
      package: used ? null : part(query.get('package'), PACKAGE),
      opportunity: used ? null : part(query.get('opportunity'), OPPORTUNITY),
      at: Date.now(),
    }));
  } catch { /* storage is closed: the sign-in ends on Home, as before */ }
}

/**
 * Called once when a sign-in has succeeded. Removes what was kept, whatever
 * it is, and answers the address of the order page, built here; null is Home.
 */
export function takeOrderReturn(): string | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEYS.ORDER_RETURN);
    if (raw === null) return null;
    // Before any check: what cannot be removed is not used, or it would be used again.
    window.localStorage.removeItem(STORAGE_KEYS.ORDER_RETURN);
    if (!RELEASE_SCOPE.payments) return null;
    const kept = read(raw, Date.now());
    if (kept === null) return null;
    // The tab the sign-in lands in is not always the one it started in (an
    // emailed link opens where the mail client puts it). The same rule here.
    if (tabKeptAnOrder()) return ORDER_PAGE;
    // Package first: the order the order page reads them in.
    const query = new URLSearchParams();
    if (kept.package !== null) query.set('package', kept.package);
    if (kept.opportunity !== null) query.set('opportunity', kept.opportunity);
    const text = query.toString();
    return text ? `${ORDER_PAGE}?${text}` : ORDER_PAGE;
  } catch {
    return null;
  }
}

/** Called as a page loads: what no sign-in can use any more does not stay on the device. */
export function sweepOrderReturn(): void {
  if (typeof window === 'undefined') return;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEYS.ORDER_RETURN);
    if (raw === null) return;
    if (!RELEASE_SCOPE.payments || read(raw, Date.now()) === null) {
      window.localStorage.removeItem(STORAGE_KEYS.ORDER_RETURN);
    }
  } catch { /* storage is closed */ }
}

/** Sign-out: the next person on this browser inherits no way back. */
export function forgetOrderReturn(): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.removeItem(STORAGE_KEYS.ORDER_RETURN);
  } catch { /* storage is closed */ }
}
