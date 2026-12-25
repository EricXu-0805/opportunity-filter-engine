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
  // How often the session has changed since the page loaded. A message that
  // says "sign in again" is about the session that was there when it appeared.
  const [authEvents, setAuthEvents] = useState(0);

  useEffect(() => {
    let cancelled = false;
    // A live event is newer than the snapshot taken at mount, whichever
    // arrives first.
    void getAuthState().then((state) => {
      if (!cancelled) setAuth((live) => live ?? state);
    });
    const unsubscribe = onAuthChange((state) => {
      if (cancelled) return;
      setAuth(state);
      setAuthEvents((count) => count + 1);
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
        <OrderFlow key={uid} authEvents={authEvents} />
      )}
    </div>
  );
}

function OrderFlow({ authEvents }: { authEvents: number }) {
  const { t, locale } = useT();
  const { openModal } = useAuthModal();
  const params = useSearchParams();
  const [orders, setOrders] = useState<OrderRow[] | null>(null);
  const [loadFailure, setLoadFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The session changed after the server refused it: the student signed in
  // again, here or in another tab. The message about the old session goes;
  // the button that was refused is still there to press.
  const [seenAuthEvents, setSeenAuthEvents] = useState(authEvents);
  if (seenAuthEvents !== authEvents) {
    setSeenAuthEvents(authEvents);
    if (error === 'order.errorSignIn') setError(null);
  }
  // A link that names a package or a lab is a student who came to order.
  const [orderingAgain, setOrderingAgain] = useState(
    () => params.get('package') !== null || params.get('opportunity') !== null,
  );
  const [packageId, setPackageId] = useState<PackageId>(
    () => packageById(params.get('package'))?.id ?? PACKAGES[0].id,
  );
  const [note, setNote] = useState(() => noteFor(params.get('opportunity')));
  const [noteMissing, setNoteMissing] = useState(false);
  // The browser still holds a session, so the panel would open on "you are
  // signed in". The server refused that session: the form is what is needed.
  const signInAgain = () => openModal({ phase: 'signin' });
  const alive = useRef(true);
  const noteField = useRef<HTMLTextAreaElement>(null);
  const alertLine = useRef<HTMLDivElement>(null);
  const stepHeading = useRef<HTMLHeadingElement>(null);
  const stepChanged = useRef(false);

  // A link that names a package or a lab is used once. After that the address
  // no longer carries it, so a reload shows what the account holds and not
  // the form the link asked for.
  const forgetLink = useCallback(() => {
    setOrderingAgain(false);
    if (window.location.search) {
      // null, not the state already there: that object is the router's own,
      // and a call that hands it back is taken for one of the router's. The
      // address bar would change and the router would go on holding the link,
      // then write it back on its next update (a language switch is one).
      window.history.replaceState(null, '', window.location.pathname);
    }
  }, []);

  /** Every read ends here: the first one, the one after an action, a retry. */
  const show = useCallback((read: OrdersRead) => {
    if (!alive.current) return;
    if ('rows' in read) {
      setOrders(read.rows);
      setLoadFailure(null);
      // An order is already open: a link has nothing to start.
      if (read.rows.some((o) => o.status === 'pending' || o.status === 'awaiting_confirm')) {
        forgetLink();
      }
    } else {
      setLoadFailure(read.failure);
    }
  }, [forgetLink]);

  const load = useCallback(async () => {
    show(await readOrders());
  }, [show]);

  useEffect(() => {
    alive.current = true;
    void readOrders().then(show);
    return () => { alive.current = false; };
  }, [show]);

  const run = useCallback(async (action: () => Promise<unknown>) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
      if (!alive.current) return;
      forgetLink();
      stepChanged.current = true;
      await load();
    } catch (caught) {
      if (!alive.current) return;
      setError(errorKey(caught));
      if (orderMoved(caught)) {
        // The page goes back to what the server holds, not to the form.
        forgetLink();
        await load();
      }
    } finally {
      if (alive.current) setBusy(false);
    }
  }, [busy, forgetLink, load]);

  // The card a button sat in is gone after the action: keyboard and screen
  // reader users are taken to the card that replaced it, or to what went wrong.
  useEffect(() => {
    if (error) alertLine.current?.focus();
  }, [error]);
  useEffect(() => {
    if (busy || !stepChanged.current) return;
    stepChanged.current = false;
    stepHeading.current?.focus();
  }, [busy, orders, orderingAgain]);

  if (orders === null) {
    return loadFailure ? (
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
    ) : (
      <p className="text-sm text-gray-600">{t('order.loading')}</p>
    );
  }

  // What is on screen was not read again after the last action: no button
  // acts on it until it is.
  const stale = loadFailure !== null;
  const locked = busy || stale;
  const open = orders.find((o) => o.status === 'awaiting_confirm')
    ?? orders.find((o) => o.status === 'pending')
    ?? null;
  // Only the newest order: a payment confirmed for an earlier one is history.
  const paid = !open && orders[0]?.status === 'paid' ? orders[0] : null;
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
    <div className="space-y-6">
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

      {paid && !orderingAgain && (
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

      {!open && (!paid || orderingAgain) && (
        <Card>
          <form
            noValidate
            onSubmit={(event) => {
              event.preventDefault();
              if (!NAMES_SOMETHING.test(cleanedNote)) {
                setNoteMissing(true);
                noteField.current?.focus();
                return;
              }
              void run(() => createOrder(selected.id, cleanedNote));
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
