'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Check } from 'lucide-react';
import Card from '@/components/Card';
import { useT } from '@/i18n/client';
import {
  ApiError,
  cancelOrder,
  claimOrderPaid,
  createOrder,
  getMyOrders,
  type OrderRow,
} from '@/lib/api';
import { useAuthModal } from '@/lib/auth-modal-context';
import {
  formatPrice,
  FULFILLMENT_BUSINESS_DAYS,
  PACKAGES,
  packageById,
  REFUND_WINDOW_DAYS,
  type PackageId,
} from '@/lib/pricing';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { SITE_URL } from '@/lib/site';
import { STORAGE_KEYS } from '@/lib/storage-keys';
import { getAuthState, onAuthChange, type AuthState } from '@/lib/supabase';

/** The same limit as MAX_ORDER_NOTE_CHARACTERS in backend/routes/orders.py. */
export const MAX_ORDER_NOTE_CHARACTERS = 1000;

const OPPORTUNITY_ID = /^[A-Za-z0-9:_-]{1,80}$/;
const INCLUDES = ['pricing.includes1', 'pricing.includes2', 'pricing.includes3'] as const;
const STATUSES = ['pending', 'awaiting_confirm', 'paid', 'cancelled', 'refunded'];

const PRIMARY_BUTTON = 'px-4 py-2.5 rounded-full text-sm font-semibold text-white bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-400 focus-visible:ring-offset-2';
const QUIET_BUTTON = 'px-3 py-1.5 rounded-full text-[13px] font-medium text-gray-700 border border-gray-200 hover:bg-gray-50 disabled:opacity-50 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-400';
const TEXT_LINK = 'text-indigo-600 hover:text-indigo-700 underline underline-offset-2';

// What the server refuses in a note (_NOTE_CONTROL_RE in backend/routes/
// orders.py; tests/test_pricing_parity.py holds the two together). Text pasted
// from a word processor carries a vertical tab or a form feed for a manual
// line break: those become line breaks, and the rest are dropped.
const NOTE_BREAKS = /[\u000B\u000C]/g;
const NOTE_CONTROLS = /[\u0000-\u0008\u000E-\u001F\u007F]/g;
// The server asks the same: a letter or a digit, in any script.
const NAMES_SOMETHING = /[\p{L}\p{N}]/u;

function cleanNote(note: string): string {
  return note.replace(NOTE_BREAKS, '\n').replace(NOTE_CONTROLS, '').trim();
}

/** The lab a student arrived from, as the first line of the note. */
function noteFor(opportunityId: string | null): string {
  return opportunityId && OPPORTUNITY_ID.test(opportunityId)
    ? `${SITE_URL}/opportunities/${opportunityId}`
    : '';
}

/** The first eight characters: what the operator's list and digest show too. */
function reference(orderId: string): string {
  return orderId.slice(0, 8);
}

/**
 * The browser's name for the entry of its history the page is shown under. A
 * reload and Back keep it; following a link, the same link included, makes
 * another. null in a browser without the Navigation API.
 */
function visitKey(): string | null {
  const key = (window as { navigation?: { currentEntry?: { key?: unknown } | null } })
    .navigation?.currentEntry?.key;
  return typeof key === 'string' ? key : null;
}

// One order, the links that led to it and the history entries that saw it.
// An order is reached by more than one link (the pricing page has one for
// each package, and while an order is open every link shows it) and under
// more than one entry (the skip link files the same stay under another, and
// a link followed again is another entry). Each list keeps its newest
// eight: past that the oldest goes, and a reload there shows the form again.
const KEPT_OF_EACH = 8;

interface UsedLinks { order: string; links: string[]; visits: string[] | null }

const isText = (value: unknown): value is string => typeof value === 'string';
const withNewest = (list: string[], item: string) => [...list.filter((one) => one !== item), item].slice(-KEPT_OF_EACH);

/** What the tab kept; null when it kept nothing that can be read. */
function usedLinks(): UsedLinks | null {
  try {
    const kept: unknown = JSON.parse(window.sessionStorage.getItem(STORAGE_KEYS.ORDER_USED_LINK) ?? 'null');
    if (typeof kept !== 'object' || kept === null) return null;
    const { links, order, visits } = kept as { links?: unknown; order?: unknown; visits?: unknown };
    if (!Array.isArray(links) || typeof order !== 'string') return null;
    return { order, links: links.filter(isText), visits: Array.isArray(visits) ? visits.filter(isText) : null };
  } catch {
    return null; // storage is closed, or holds something else
  }
}

/** The order a link already led to on this visit, as its reference; null for a link not used yet. */
function orderOfUsedLink(link: string): string | null {
  const used = link ? usedLinks() : null;
  if (!used || !used.links.includes(link)) return null;
  // The pricing page makes the same link every time. Followed again, it is
  // a student who came to order again. A browser that names no visits kept
  // none, and cannot tell that from a reload: there the link counts as used.
  const visit = visitKey();
  return used.visits === null || (visit !== null && used.visits.includes(visit)) ? used.order : null;
}

function keepUsedLink(link: string, order: string): void {
  try {
    const visit = visitKey();
    const kept = usedLinks();
    const same = kept?.order === order ? kept : null;
    const visits = visit === null ? same?.visits ?? null : withNewest(same?.visits ?? [], visit);
    window.sessionStorage.setItem(STORAGE_KEYS.ORDER_USED_LINK, JSON.stringify({
      links: withNewest(same?.links ?? [], link),
      order,
      ...(visits === null ? {} : { visits }),
    }));
  } catch { /* storage is closed: a reload shows the form the link asks for */ }
}

/** The package and the lab of a query: what this page reads of an address, and nothing else of it. */
function linkOf(query: URLSearchParams): string {
  const read = new URLSearchParams();
  for (const name of ['package', 'opportunity']) {
    const value = query.get(name);
    if (value !== null) read.set(name, value);
  }
  return read.toString();
}

/** The server says the order moved on, in another tab or on the operator's side. */
function orderMoved(error: unknown): boolean {
  // Two 409s are about something else: the browser's own refusal when the
  // identity changes, and an account whose address is not confirmed.
  return error instanceof ApiError && error.status === 409
    && error.code !== 'WRITING_OWNER_CHANGED' && error.code !== 'EMAIL_NOT_CONFIRMED';
}

function errorKey(error: unknown): string {
  if (!(error instanceof ApiError)) return 'order.errorGeneric';
  if (error.code === 'OPEN_ORDER_EXISTS') return 'order.errorOpenOrder';
  if (error.code === 'EMAIL_NOT_CONFIRMED') return 'order.errorEmail';
  if (error.code === 'ORDER_LIMIT_REACHED') return 'order.errorTooMany';
  if (error.code === 'PAYMENT_NOT_OPEN') return 'order.notOpen';
  if (error.code === 'NOTE_REQUIRED') return 'order.noteRequired';
  if (error.status === 401) return 'order.errorSignIn';
  if (orderMoved(error)) return 'order.errorChanged';
  return 'order.errorGeneric';
}

type OrdersRead = { rows: OrderRow[] } | { failure: string };

/** The order to pay or wait for: the one being confirmed first, then an unpaid one. */
function openOrder(orders: OrderRow[]): OrderRow | null {
  return orders.find((o) => o.status === 'awaiting_confirm')
    ?? orders.find((o) => o.status === 'pending')
    ?? null;
}

/** The account's orders, or the line that says why they are not on screen. */
async function readOrders(): Promise<OrdersRead> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return { rows: await getMyOrders() };
    } catch (caught) {
      const refusal = caught instanceof ApiError ? caught : null;
      // The identity was still settling when the read began: once more.
      if (attempt === 0 && refusal?.code === 'WRITING_OWNER_CHANGED') continue;
      return { failure: refusal?.status === 401 ? 'order.errorSignIn' : 'order.loadError' };
    }
  }
}

export default function OrderClient() {
  const { t } = useT();
  const { openModal } = useAuthModal();
  const [auth, setAuth] = useState<AuthState | null>(null);
  // How often the session has become another one since the page loaded. A
  // message that says "sign in again" is about the session that was there
  // when it appeared. Events are not what is counted: the auth library sends
  // one for the session it already holds each time the tab comes back into
  // view.
  const [sessions, setSessions] = useState(0);
  const token = useRef<string | null | undefined>(undefined);

  useEffect(() => {
    let cancelled = false;
    // A live event is newer than the snapshot taken at mount, whichever
    // arrives first.
    void getAuthState().then((state) => {
      if (cancelled) return;
      setAuth((live) => live ?? state);
      if (token.current === undefined) token.current = state.session?.access_token ?? null;
    });
    const unsubscribe = onAuthChange((state) => {
      if (cancelled) return;
      setAuth(state);
      const next = state.session?.access_token ?? null;
      if (token.current !== next) setSessions((count) => count + 1);
      token.current = next;
    });
    return () => { cancelled = true; unsubscribe(); };
  }, []);

  const uid = auth?.user && !auth.isAnonymous ? auth.user.id : null;

  return (
    <div className="max-w-3xl mx-auto px-4 sm:px-6 lg:px-8 py-10 sm:py-16">
      <div className="mb-8">
        <h1 className="text-2xl sm:text-3xl font-bold text-gray-900">{t('order.title')}</h1>
        <p className="text-sm text-gray-600 mt-1">{t('order.subtitle')}</p>
        <Link href="/pricing" className={`inline-block mt-2 text-[13px] ${TEXT_LINK}`}>
          {t('order.backToPricing')}
        </Link>
      </div>

      {auth === null ? (
        <p className="text-sm text-gray-600">{t('order.loading')}</p>
      ) : uid === null ? (
        <Card>
          <h2 className="text-lg font-bold text-gray-900">{t('order.signInTitle')}</h2>
          <p className="text-sm text-gray-600 mt-2">{t('order.signInDesc')}</p>
          <button type="button" onClick={() => openModal()} className={`mt-5 ${PRIMARY_BUTTON}`}>
            {t('order.signInCta')}
          </button>
        </Card>
      ) : (
        // Keyed by account: everything below belongs to one identity and is
        // thrown away, not carried over, when another signs in.
        <OrderFlow key={uid} sessions={sessions} />
      )}
    </div>
  );
}

function OrderFlow({ sessions }: { sessions: number }) {
  const { t, locale } = useT();
  const { openModal } = useAuthModal();
  const params = useSearchParams();
  const [orders, setOrders] = useState<OrderRow[] | null>(null);
  const [loadFailure, setLoadFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The session became another one after the server refused it: the student
  // signed in again, here or in another tab. The message about the old
  // session goes; the button that was refused is still there to press.
  const [seenSessions, setSeenSessions] = useState(sessions);
  if (seenSessions !== sessions) {
    setSeenSessions(sessions);
    if (error === 'order.errorSignIn') setError(null);
  }
  // A link that names a package or a lab is a student who came to order. The
  // address is left as it is. Taking the link out of it from here is a
  // navigation of the router's, and that takes the place of one the student
  // has just started. What is kept instead, for this tab, is the order the
  // link led to: a reload, or Back, shows that order and not the form again.
  // The link is the two parameters this page reads, and nothing else of the
  // query: the rest is not the page's to keep.
  const [link] = useState(() => linkOf(params));
  const [usedFor, setUsedFor] = useState(() => orderOfUsedLink(link));
  const [fromLink, setFromLink] = useState(link !== '');
  const [orderingAgain, setOrderingAgain] = useState(false);
  const [packageId, setPackageId] = useState<PackageId>(
    () => packageById(params.get('package'))?.id ?? PACKAGES[0].id,
  );
  const [note, setNote] = useState(() => noteFor(params.get('opportunity')));
  const [noteMissing, setNoteMissing] = useState(false);
  // The browser still holds a session, so the panel would open on "you are
  // signed in". The server refused that session: the form is what is needed.
  const signInAgain = () => openModal({ phase: 'signin' });
  const alive = useRef(true);
  const reads = useRef(0);
  const settleOwed = useRef(false);
  const flow = useRef<HTMLDivElement>(null);
  const alertHeld = useRef(false);
  const noteField = useRef<HTMLTextAreaElement>(null);
  const alertLine = useRef<HTMLDivElement>(null);
  const stepHeading = useRef<HTMLHeadingElement>(null);
  const stepChanged = useRef(false);

  // The router moves the address to the next page before it takes this one
  // down. Until then a read can still answer and the browser can still report
  // a move: the entry it is on by then is not this page's, and is not kept.
  const mountedAt = useRef<string | null>(null);
  useEffect(() => { mountedAt.current = window.location.pathname; }, []);
  const stillHere = useCallback(() => (
    window.location.pathname === mountedAt.current
    && linkOf(new URLSearchParams(window.location.search)) === link
  ), [link]);

  // `usedFor` as it is now, for the listener below, which is put up once and
  // is there before any read answers.
  const usedForNow = useRef(usedFor);

  /** The link led to this order: kept for a reload, and known to this page at once. */
  const linkLedTo = useCallback((orderId: string) => {
    if (!link) return;
    if (stillHere()) keepUsedLink(link, reference(orderId));
    usedForNow.current = reference(orderId);
    setUsedFor(reference(orderId));
  }, [link, stillHere]);

  // The browser files this stay under another entry while the page is up: the
  // skip link, or Back from it. The order is kept for that entry too.
  useEffect(() => {
    if (!link) return undefined;
    const navigation = (window as { navigation?: EventTarget }).navigation;
    if (!navigation) return undefined;
    const moved = () => {
      const order = usedForNow.current;
      if (order !== null && stillHere()) keepUsedLink(link, order);
    };
    navigation.addEventListener('currententrychange', moved);
    return () => navigation.removeEventListener('currententrychange', moved);
  }, [link, stillHere]);

  /**
   * Every read ends here: the first one, the one after an action, a retry.
   * Only a read that came back decides what takes the form's place. A settle
   * is owed once the server has said the order moved on: the form goes
   * whatever the next read that comes back finds.
   */
  const show = useCallback((read: OrdersRead) => {
    if (!alive.current) return;
    if (!('rows' in read)) {
      setLoadFailure(read.failure);
      return;
    }
    setOrders(read.rows);
    setLoadFailure(null);
    const open = openOrder(read.rows);
    // An order is already open: a link has nothing to start.
    if (open) linkLedTo(open.id);
    if (open || settleOwed.current) {
      setFromLink(false);
      setOrderingAgain(false);
    }
    settleOwed.current = false;
  }, [linkLedTo]);

  /** The newest read is the one shown: an older answer that arrives after it is dropped. */
  const load = useCallback((settle = false) => {
    if (settle) settleOwed.current = true;
    reads.current += 1;
    const mine = reads.current;
    return readOrders().then((read) => {
      if (mine === reads.current) show(read);
    });
  }, [show]);

  useEffect(() => {
    alive.current = true;
    void load();
    return () => { alive.current = false; };
  }, [load]);

  // The read was what the old session was refused: with another session it
  // is made again, without waiting for "Try again". Once for a session,
  // whichever of the two arrives first, the refusal or the session.
  const rereadFor = useRef(sessions);
  useEffect(() => {
    if (rereadFor.current === sessions || loadFailure !== 'order.errorSignIn') return;
    rereadFor.current = sessions;
    // No press of the student's started this read. Focus goes with it only
    // when it was in what the read replaces.
    stepChanged.current = flow.current?.contains(document.activeElement) ?? false;
    void load();
  }, [sessions, loadFailure, load]);

  const run = useCallback(async (action: () => Promise<unknown>) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
      if (!alive.current) return;
      stepChanged.current = true;
      await load();
    } catch (caught) {
      if (!alive.current) return;
      setError(errorKey(caught));
      // The page goes back to what the server holds, not to the form.
      if (orderMoved(caught)) await load(true);
    } finally {
      if (alive.current) setBusy(false);
    }
  }, [busy, load]);

  // The card a button sat in is gone after the action: keyboard and screen
  // reader users are taken to the card that replaced it, or to what went wrong.
  useEffect(() => {
    if (error) {
      alertLine.current?.focus();
    } else if (alertHeld.current) {
      // The message went while focus was in it: the session it was about is
      // replaced. A removed element does not blur, so nothing else says so.
      alertHeld.current = false;
      stepHeading.current?.focus();
    }
  }, [error]);
  useEffect(() => {
    if (busy || !stepChanged.current) return;
    stepChanged.current = false;
    stepHeading.current?.focus();
  }, [busy, orders, orderingAgain, fromLink]);

  if (orders === null) {
    return loadFailure ? (
      <div ref={flow}>
        <Card>
          <p role="alert" className="text-sm text-red-700">{t(loadFailure)}</p>
          <div className="flex flex-wrap gap-3 mt-4">
            {loadFailure === 'order.errorSignIn' && (
              <button type="button" onClick={signInAgain} className={PRIMARY_BUTTON}>
                {t('order.signInCta')}
              </button>
            )}
            <button
              type="button"
              onClick={() => { setLoadFailure(null); stepChanged.current = true; void load(); }}
              className={QUIET_BUTTON}
            >
              {t('order.retry')}
            </button>
          </div>
        </Card>
      </div>
    ) : (
      <p className="text-sm text-gray-600">{t('order.loading')}</p>
    );
  }

  // What is on screen was not read again after the last action: no button
  // acts on it until it is.
  const stale = loadFailure !== null;
  const locked = busy || stale;
  const open = openOrder(orders);
  // Only the newest order: a payment confirmed for an earlier one is history.
  const paid = !open && orders[0]?.status === 'paid' ? orders[0] : null;
  // A link opens the form over a confirmed payment, except the payment for
  // the order that link itself led to.
  const ordering = orderingAgain || (fromLink && (!paid || reference(paid.id) !== usedFor));
  const history = orders.filter((o) => o !== open);
  const selected = packageById(packageId) ?? PACKAGES[0];
  const cleanedNote = cleanNote(note);

  const packageName = (id: string) => (
    packageById(id) ? t(`pricing.packages.${id}.name`) : id
  );
  const statusName = (status: string) => (
    STATUSES.includes(status) ? t(`order.status.${status}`) : status
  );
  const day = (iso: string | null) => {
    if (!iso) return '';
    const date = new Date(iso);
    return Number.isNaN(date.getTime())
      ? ''
      : date.toLocaleDateString(locale === 'zh' ? 'zh-CN' : 'en-US', {
        year: 'numeric', month: 'short', day: 'numeric',
      });
  };
  const termsLink = (sentence: string) => {
    const [before, after = ''] = sentence.split('{link}');
    return (
      <>
        {before}
        <Link href="/terms" className={TEXT_LINK}>{t('pricing.termsLink')}</Link>
        {after}
      </>
    );
  };

  return (
    <div ref={flow} className="space-y-6">
      {stale && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 text-sm text-amber-900 bg-amber-50 border border-amber-200 rounded-xl px-4 py-3"
        >
          <p>{t(loadFailure === 'order.errorSignIn' ? 'order.errorSignIn' : 'order.refreshError')}</p>
          <div className="flex flex-wrap gap-3">
            {loadFailure === 'order.errorSignIn' && (
              <button type="button" onClick={signInAgain} className={QUIET_BUTTON}>
                {t('order.signInCta')}
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={() => { stepChanged.current = true; void load(); }}
              className={QUIET_BUTTON}
            >
              {t('order.retry')}
            </button>
          </div>
        </div>
      )}

      {error && (
        <div
          ref={alertLine}
          tabIndex={-1}
          role="alert"
          onFocus={() => { alertHeld.current = true; }}
          onBlur={() => { alertHeld.current = false; }}
          className="flex flex-wrap items-center justify-between gap-3 text-sm text-red-700 bg-red-50 border border-red-200 rounded-xl px-4 py-3 focus:outline-none focus-visible:ring-2 focus-visible:ring-red-300"
        >
          <p>{t(error)}</p>
          {error === 'order.errorSignIn' && (
            <button type="button" onClick={signInAgain} className={QUIET_BUTTON}>
              {t('order.signInCta')}
            </button>
          )}
        </div>
      )}

      {open?.status === 'awaiting_confirm' && (
        <Card>
          <h2 ref={stepHeading} tabIndex={-1} className="text-lg font-bold text-gray-900 focus:outline-none">
            {t('order.awaitingTitle')}
          </h2>
          <p className="text-sm text-gray-600 mt-2">
            {t('order.awaitingDesc', { days: FULFILLMENT_BUSINESS_DAYS })}
          </p>
          <p className="text-[13px] text-gray-600 mt-2">{termsLink(t('order.awaitingHelp'))}</p>
          <p className="text-[13px] text-gray-500 mt-4">
            {packageName(open.package)} · {formatPrice(open.amount_cents)}
          </p>
          <p className="text-[12px] text-gray-500 mt-1">{t('order.orderId', { id: reference(open.id) })}</p>
        </Card>
      )}

      {open?.status === 'pending' && (
        <Card>
          <h2 ref={stepHeading} tabIndex={-1} className="text-lg font-bold text-gray-900 focus:outline-none">
            {t('order.payTitle', { price: formatPrice(open.amount_cents) })}
          </h2>
          <p className="text-[13px] text-gray-500 mt-1">{packageName(open.package)}</p>
          <p className="text-sm font-medium text-gray-900 mt-4">
            {t('order.orderId', { id: reference(open.id) })}
          </p>
          {RELEASE_SCOPE.conciergePayQr ? (
            <>
              <p className="text-sm text-gray-600 mt-2">{t('order.payHint')}</p>
              <div className="flex flex-wrap gap-6 mt-4">
                {/* The two codes name the receiving account. They are added in
                    the change that accepts conciergePayQr, not before. */}
                {(['wechat', 'alipay'] as const).map((channel) => {
                  const name = t(channel === 'wechat' ? 'order.payWechat' : 'order.payAlipay');
                  return (
                    <figure key={channel}>
                      <img
                        src={`/pay/${channel}.png`}
                        alt={t('order.payCodeAlt', { channel: name })}
                        className="w-40 h-40 rounded-xl border border-gray-200 bg-white"
                      />
                      <figcaption className="text-[12px] text-gray-500 mt-1 text-center">{name}</figcaption>
                    </figure>
                  );
                })}
              </div>
            </>
          ) : (
            <p className="text-sm text-gray-600 mt-2">{t('order.notOpen')}</p>
          )}
          <div className="flex flex-wrap gap-3 mt-5">
            {RELEASE_SCOPE.conciergePayQr && (
              <button
                type="button"
                disabled={locked}
                onClick={() => void run(() => claimOrderPaid(open.id))}
                className={PRIMARY_BUTTON}
              >
                {t('order.iHavePaid')}
              </button>
            )}
            <button
              type="button"
              disabled={locked}
              onClick={() => void run(() => cancelOrder(open.id))}
              className="px-4 py-2.5 rounded-full text-sm font-medium text-gray-700 border border-gray-200 hover:bg-gray-50 disabled:opacity-50 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-400"
            >
              {t('order.cancel')}
            </button>
          </div>
        </Card>
      )}

      {paid && !ordering && (
        <Card>
          <h2 ref={stepHeading} tabIndex={-1} className="text-lg font-bold text-gray-900 focus:outline-none">
            {t('order.paidTitle')}
          </h2>
          <p className="text-sm text-gray-600 mt-2">
            {t('order.paidDesc', {
              date: day(paid.paid_at ?? paid.created_at),
              days: FULFILLMENT_BUSINESS_DAYS,
            })}
          </p>
          <p className="text-[13px] text-gray-500 mt-4">
            {packageName(paid.package)} · {formatPrice(paid.amount_cents)}
          </p>
          <p className="text-[12px] text-gray-500 mt-1">{t('order.orderId', { id: reference(paid.id) })}</p>
          <button
            type="button"
            onClick={() => { setError(null); stepChanged.current = true; setOrderingAgain(true); }}
            className={`mt-5 ${QUIET_BUTTON}`}
          >
            {t('order.orderAgain')}
          </button>
        </Card>
      )}

      {!open && (!paid || ordering) && (
        <Card>
          <form
            noValidate
            onSubmit={(event) => {
              event.preventDefault();
              // Enter in a field submits a form whose button is disabled or absent.
              if (locked || !RELEASE_SCOPE.conciergePayQr) return;
              if (!NAMES_SOMETHING.test(cleanedNote)) {
                setNoteMissing(true);
                noteField.current?.focus();
                return;
              }
              void run(async () => {
                const opened = await createOrder(selected.id, cleanedNote);
                // Known from the answer, in case the read that follows is not
                // the one that finds this order still open.
                if (alive.current && typeof opened?.id === 'string' && opened.id) linkLedTo(opened.id);
              });
            }}
          >
            <fieldset>
              <legend>
                <h2 ref={stepHeading} tabIndex={-1} className="text-lg font-bold text-gray-900 focus:outline-none">
                  {t('order.choosePackage')}
                </h2>
              </legend>
              <div className="grid gap-3 sm:grid-cols-2 mt-4">
                {PACKAGES.map((pkg) => {
                  const chosen = pkg.id === selected.id;
                  return (
                    <label
                      key={pkg.id}
                      className={`block rounded-2xl border p-4 cursor-pointer transition-colors focus-within:ring-2 focus-within:ring-indigo-300 ${
                        chosen ? 'border-indigo-500 bg-indigo-50/40' : 'border-gray-200 hover:border-indigo-200'
                      }`}
                    >
                      <input
                        type="radio"
                        name="package"
                        value={pkg.id}
                        checked={chosen}
                        onChange={() => setPackageId(pkg.id)}
                        className="sr-only"
                      />
                      {/* The choice is not told by colour alone. */}
                      <span
                        aria-hidden="true"
                        className={`float-right flex items-center justify-center w-5 h-5 rounded-full border ${
                          chosen ? 'border-indigo-600 bg-indigo-600 text-white' : 'border-gray-300 bg-white'
                        }`}
                      >
                        {chosen && <Check className="w-3.5 h-3.5" />}
                      </span>
                      <span className="block text-sm font-semibold text-gray-900">
                        {t(`pricing.packages.${pkg.id}.name`)}
                      </span>
                      <span className="block text-2xl font-bold text-gray-900 mt-1">
                        {formatPrice(pkg.amountCents)}
                      </span>
                      <span className="block text-[13px] text-gray-500 mt-1">
                        {t(`pricing.packages.${pkg.id}.desc`)}
                      </span>
                    </label>
                  );
                })}
              </div>
            </fieldset>

            {/* Before the button, the five things the Terms (section 7) say
                are shown before any purchase: the price above, the included
                service here, then delivery, cancelling and refunds. */}
            <p className="mt-5 text-[12px] font-semibold text-gray-500 uppercase tracking-wide">
              {t('pricing.includesTitle')}
            </p>
            <ul className="mt-2 space-y-1.5">
              {INCLUDES.map((key) => (
                <li key={key} className="flex items-start gap-2 text-[13px] text-gray-700">
                  <Check className="w-4 h-4 mt-0.5 text-indigo-600 shrink-0" aria-hidden="true" />
                  <span>{t(key)}</span>
                </li>
              ))}
            </ul>

            <label htmlFor="order-note" className="block text-sm font-semibold text-gray-900 mt-6">
              {t('order.noteLabel')}
            </label>
            <p id="order-note-help" className="text-[13px] text-gray-500 mt-1">{t('order.noteHelp')}</p>
            <textarea
              ref={noteField}
              id="order-note"
              aria-required="true"
              aria-invalid={noteMissing || undefined}
              aria-describedby={noteMissing ? 'order-note-help order-note-error' : 'order-note-help'}
              value={note}
              onChange={(event) => { setNote(event.target.value); setNoteMissing(false); }}
              maxLength={MAX_ORDER_NOTE_CHARACTERS}
              rows={selected.labs > 1 ? 5 : 3}
              className={`mt-2 w-full px-3 py-2 rounded-xl border text-sm focus:outline-none focus:ring-2 focus:ring-indigo-200 ${
                noteMissing ? 'border-red-400' : 'border-gray-200'
              }`}
            />
            {noteMissing && (
              <p id="order-note-error" role="alert" className="text-[13px] text-red-700 mt-1">
                {t('order.noteRequired')}
              </p>
            )}

            <ul className="mt-5 space-y-2 text-[13px] text-gray-600 leading-relaxed">
              <li>{t('pricing.termsDelivery', { days: FULFILLMENT_BUSINESS_DAYS })}</li>
              <li>{t('pricing.termsCancel')}</li>
              <li>{t('pricing.termsRefund', { days: REFUND_WINDOW_DAYS })}</li>
              <li>{t('pricing.termsLimits')}</li>
            </ul>

            {RELEASE_SCOPE.conciergePayQr ? (
              <>
                <p className="mt-3 text-[13px] text-gray-600">{termsLink(t('order.agree'))}</p>
                <button type="submit" disabled={locked} className={`mt-5 ${PRIMARY_BUTTON}`}>
                  {t('order.continue')} · {formatPrice(selected.amountCents)}
                </button>
              </>
            ) : (
              <p className="mt-5 text-sm font-medium text-gray-700">{t('order.notOpen')}</p>
            )}
          </form>
        </Card>
      )}

      {history.length > 0 && (
        <Card>
          <h2 className="text-lg font-bold text-gray-900">{t('order.historyTitle')}</h2>
          <ul className="mt-4 divide-y divide-gray-100">
            {history.map((order) => (
              <li key={order.id} className="py-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
                <div className="min-w-0">
                  <p className="text-sm font-medium text-gray-900">
                    {packageName(order.package)} · {formatPrice(order.amount_cents)}
                  </p>
                  <p className="text-[12px] text-gray-500 mt-0.5">
                    {day(order.paid_at ?? order.created_at)} · {t('order.orderId', { id: reference(order.id) })}
                  </p>
                </div>
                <div className="flex items-center gap-3 shrink-0">
                  {/* Two requests at once can leave a second unpaid order. */}
                  {order.status === 'pending' && (
                    <button
                      type="button"
                      disabled={locked}
                      onClick={() => void run(() => cancelOrder(order.id))}
                      className={QUIET_BUTTON}
                    >
                      {t('order.cancel')}
                    </button>
                  )}
                  <span className="px-2.5 py-1 rounded-full text-[11px] font-medium bg-gray-100 text-gray-600">
                    {statusName(order.status)}
                  </span>
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}
