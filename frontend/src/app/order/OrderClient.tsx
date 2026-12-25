'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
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

export const MAX_ORDER_NOTE_CHARACTERS = 1000;

const OPPORTUNITY_ID = /^[A-Za-z0-9:_-]{1,80}$/;

/** The lab a student arrived from, as the first line of the note. */
function noteFor(opportunityId: string | null): string {
  return opportunityId && OPPORTUNITY_ID.test(opportunityId)
    ? `${SITE_URL}/opportunities/${opportunityId}`
    : '';
}

function errorKey(error: unknown): string {
  if (!(error instanceof ApiError)) return 'order.errorGeneric';
  if (error.code === 'OPEN_ORDER_EXISTS') return 'order.errorOpenOrder';
  if (error.code === 'EMAIL_NOT_CONFIRMED') return 'order.errorEmail';
  if (error.code === 'ORDER_LIMIT_REACHED') return 'order.errorTooMany';
  if (error.code === 'PAYMENT_NOT_OPEN') return 'order.notOpen';
  // Any other 409: the order moved on in another tab or on the operator's side.
  if (error.status === 409) return 'order.errorChanged';
  return 'order.errorGeneric';
}

export default function OrderClient() {
  const { t } = useT();
  const { openModal } = useAuthModal();
  const [auth, setAuth] = useState<AuthState | null>(null);

  useEffect(() => {
    let cancelled = false;
    // A live event is newer than the snapshot taken at mount, whichever
    // arrives first.
    void getAuthState().then((state) => {
      if (!cancelled) setAuth((live) => live ?? state);
    });
    const unsubscribe = onAuthChange((state) => {
      if (!cancelled) setAuth(state);
    });
    return () => { cancelled = true; unsubscribe(); };
  }, []);

  const uid = auth?.user && !auth.isAnonymous ? auth.user.id : null;

  return (
    <div className="max-w-3xl mx-auto px-4 sm:px-6 lg:px-8 py-10 sm:py-16">
      <div className="mb-8">
        <h1 className="text-2xl sm:text-3xl font-bold text-gray-900">{t('order.title')}</h1>
        <p className="text-sm text-gray-600 mt-1">{t('order.subtitle')}</p>
        <Link
          href="/pricing"
          className="inline-block mt-2 text-[13px] text-indigo-600 hover:text-indigo-700 underline underline-offset-2"
        >
          {t('order.backToPricing')}
        </Link>
      </div>

      {auth === null ? (
        <p className="text-sm text-gray-600">{t('order.loading')}</p>
      ) : uid === null ? (
        <Card>
          <h2 className="text-lg font-bold text-gray-900">{t('order.signInTitle')}</h2>
          <p className="text-sm text-gray-600 mt-2">{t('order.signInDesc')}</p>
          <button
            type="button"
            onClick={() => openModal()}
            className="mt-5 px-4 py-2.5 rounded-full text-sm font-semibold text-white bg-indigo-600 hover:bg-indigo-700 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-400 focus-visible:ring-offset-2"
          >
            {t('order.signInCta')}
          </button>
        </Card>
      ) : (
        // Keyed by account: everything below belongs to one identity and is
        // thrown away, not carried over, when another signs in.
        <OrderFlow key={uid} />
      )}
    </div>
  );
}

function OrderFlow() {
  const { t, locale } = useT();
  const params = useSearchParams();
  const [orders, setOrders] = useState<OrderRow[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [orderingAgain, setOrderingAgain] = useState(false);
  const [packageId, setPackageId] = useState<PackageId>(
    () => packageById(params.get('package'))?.id ?? PACKAGES[0].id,
  );
  const [note, setNote] = useState(() => noteFor(params.get('opportunity')));
  const alive = useRef(true);

  const load = useCallback(async () => {
    try {
      const rows = await getMyOrders();
      if (!alive.current) return;
      setOrders(rows);
      setLoadError(false);
    } catch {
      if (!alive.current) return;
      setLoadError(true);
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    getMyOrders().then(
      (rows) => {
        if (!alive.current) return;
        setOrders(rows);
        setLoadError(false);
      },
      () => { if (alive.current) setLoadError(true); },
    );
    return () => { alive.current = false; };
  }, []);

  const run = useCallback(async (action: () => Promise<unknown>) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
      if (!alive.current) return;
      setOrderingAgain(false);
      await load();
    } catch (caught) {
      if (!alive.current) return;
      setError(errorKey(caught));
      // The server's refusal says the list on screen is out of date.
      if (caught instanceof ApiError && caught.status === 409) await load();
    } finally {
      if (alive.current) setBusy(false);
    }
  }, [busy, load]);

  if (orders === null) {
    return loadError ? (
      <Card>
        <p role="alert" className="text-sm text-red-700">{t('order.loadError')}</p>
        <button
          type="button"
          onClick={() => { setLoadError(false); void load(); }}
          className="mt-4 px-3 py-1.5 rounded-full text-[13px] font-medium text-gray-700 border border-gray-200 hover:bg-gray-50 transition-colors"
        >
          {t('order.retry')}
        </button>
      </Card>
    ) : (
      <p className="text-sm text-gray-600">{t('order.loading')}</p>
    );
  }

  const open = orders.find((o) => o.status === 'awaiting_confirm')
    ?? orders.find((o) => o.status === 'pending')
    ?? null;
  const paid = orders.find((o) => o.status === 'paid') ?? null;
  const history = orders.filter((o) => o !== open);
  const selected = packageById(packageId) ?? PACKAGES[0];
  const trimmedNote = note.trim();

  const packageName = (id: string) => (
    packageById(id) ? t(`pricing.packages.${id}.name`) : id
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

  return (
    <div className="space-y-6">
      {error && (
        <p role="alert" className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-xl px-4 py-3">
          {t(error)}
        </p>
      )}

      {open?.status === 'awaiting_confirm' && (
        <Card>
          <h2 className="text-lg font-bold text-gray-900">{t('order.awaitingTitle')}</h2>
          <p className="text-sm text-gray-600 mt-2">{t('order.awaitingDesc')}</p>
          <p className="text-[13px] text-gray-500 mt-4">
            {packageName(open.package)} · {formatPrice(open.amount_cents)}
          </p>
          <p className="text-[12px] text-gray-500 mt-1 break-all">{t('order.orderId')}: {open.id}</p>
        </Card>
      )}

      {open?.status === 'pending' && (
        <Card>
          <h2 className="text-lg font-bold text-gray-900">
            {t('order.payTitle', { price: formatPrice(open.amount_cents) })}
          </h2>
          <p className="text-[13px] text-gray-500 mt-1">{packageName(open.package)}</p>
          {RELEASE_SCOPE.conciergePayQr ? (
            <>
              <p className="text-sm text-gray-600 mt-4">{t('order.payHint')}</p>
              <div className="flex flex-wrap gap-6 mt-4">
                {/* The two codes name the receiving account. They are added in
                    the change that accepts conciergePayQr, not before. */}
                {(['wechat', 'alipay'] as const).map((channel) => (
                  <figure key={channel}>
                    <img
                      src={`/pay/${channel}.png`}
                      alt={t(channel === 'wechat' ? 'order.payWechat' : 'order.payAlipay')}
                      className="w-40 h-40 rounded-xl border border-gray-200 bg-white"
                    />
                    <figcaption className="text-[12px] text-gray-500 mt-1 text-center">
                      {t(channel === 'wechat' ? 'order.payWechat' : 'order.payAlipay')}
                    </figcaption>
                  </figure>
                ))}
              </div>
            </>
          ) : (
            <p className="text-sm text-gray-600 mt-4">{t('order.notOpen')}</p>
          )}
          <p className="text-[12px] text-gray-500 mt-4 break-all">{t('order.orderId')}: {open.id}</p>
          <div className="flex flex-wrap gap-3 mt-5">
            {RELEASE_SCOPE.conciergePayQr && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void run(() => claimOrderPaid(open.id))}
                className="px-4 py-2.5 rounded-full text-sm font-semibold text-white bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-400 focus-visible:ring-offset-2"
              >
                {t('order.iHavePaid')}
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={() => void run(() => cancelOrder(open.id))}
              className="px-4 py-2.5 rounded-full text-sm font-medium text-gray-700 border border-gray-200 hover:bg-gray-50 disabled:opacity-50 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-400"
            >
              {t('order.cancel')}
            </button>
          </div>
        </Card>
      )}

      {!open && paid && !orderingAgain && (
        <Card>
          <h2 className="text-lg font-bold text-gray-900">{t('order.paidTitle')}</h2>
          <p className="text-sm text-gray-600 mt-2">
            {t('order.paidDesc', { days: FULFILLMENT_BUSINESS_DAYS })}
          </p>
          <button
            type="button"
            onClick={() => setOrderingAgain(true)}
            className="mt-5 px-3 py-1.5 rounded-full text-[13px] font-medium text-gray-700 border border-gray-200 hover:bg-gray-50 transition-colors"
          >
            {t('order.orderAgain')}
          </button>
        </Card>
      )}

      {!open && (!paid || orderingAgain) && (
        <Card>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              if (!trimmedNote) { setError('order.noteRequired'); return; }
              void run(() => createOrder(selected.id, trimmedNote));
            }}
          >
            <fieldset>
              <legend className="text-lg font-bold text-gray-900">{t('order.choosePackage')}</legend>
              <div className="grid gap-3 sm:grid-cols-2 mt-4">
                {PACKAGES.map((pkg) => (
                  <label
                    key={pkg.id}
                    className={`block rounded-2xl border p-4 cursor-pointer transition-colors focus-within:ring-2 focus-within:ring-indigo-300 ${
                      pkg.id === selected.id
                        ? 'border-indigo-400 bg-indigo-50/40'
                        : 'border-gray-200 hover:border-indigo-200'
                    }`}
                  >
                    <input
                      type="radio"
                      name="package"
                      value={pkg.id}
                      checked={pkg.id === selected.id}
                      onChange={() => setPackageId(pkg.id)}
                      className="sr-only"
                    />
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
                ))}
              </div>
            </fieldset>

            <label htmlFor="order-note" className="block text-sm font-semibold text-gray-900 mt-6">
              {t('order.noteLabel')}
            </label>
            <p id="order-note-help" className="text-[13px] text-gray-500 mt-1">{t('order.noteHelp')}</p>
            <textarea
              id="order-note"
              aria-describedby="order-note-help"
              value={note}
              onChange={(event) => setNote(event.target.value)}
              maxLength={MAX_ORDER_NOTE_CHARACTERS}
              rows={selected.labs > 1 ? 5 : 3}
              className="mt-2 w-full px-3 py-2 rounded-xl border border-gray-200 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-200"
            />

            {/* What the Terms (section 7) say is shown before any purchase. */}
            <ul className="mt-5 space-y-2 text-[13px] text-gray-600 leading-relaxed">
              <li>{t('pricing.termsDelivery', { days: FULFILLMENT_BUSINESS_DAYS })}</li>
              <li>{t('pricing.termsCancel')}</li>
              <li>{t('pricing.termsRefund', { days: REFUND_WINDOW_DAYS })}</li>
              <li>{t('pricing.termsLimits')}</li>
            </ul>
            <p className="mt-3 text-[13px] text-gray-600">
              {t('order.agree')}{' '}
              <Link href="/terms" className="text-indigo-600 hover:text-indigo-700 underline underline-offset-2">
                {t('pricing.termsLink')}
              </Link>
            </p>

            {RELEASE_SCOPE.conciergePayQr ? (
              <button
                type="submit"
                disabled={busy}
                className="mt-5 px-4 py-2.5 rounded-full text-sm font-semibold text-white bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-400 focus-visible:ring-offset-2"
              >
                {t('order.continue')} · {formatPrice(selected.amountCents)}
              </button>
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
              <li key={order.id} className="py-3 flex items-center justify-between gap-4">
                <div className="min-w-0">
                  <p className="text-sm font-medium text-gray-900">
                    {packageName(order.package)} · {formatPrice(order.amount_cents)}
                  </p>
                  <p className="text-[12px] text-gray-500 mt-0.5">{day(order.paid_at ?? order.created_at)}</p>
                </div>
                <span className="px-2.5 py-1 rounded-full text-[11px] font-medium shrink-0 bg-gray-100 text-gray-600">
                  {t(`order.status.${order.status}`)}
                </span>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}
