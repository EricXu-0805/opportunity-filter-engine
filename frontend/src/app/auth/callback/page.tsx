'use client';

/*
 * Magic-link landing page.
 *
 * Handles BOTH shapes Supabase can send:
 *   1. PKCE:      `/auth/callback?code=<pkce-code>`
 *      → exchangeCodeForSession(code)
 *   2. verifyOtp: `/auth/callback?token_hash=<hash>&type=<email|magiclink|email_change>`
 *      The Supabase DEFAULT email template uses this shape.
 *      → verifyOtp({ token_hash, type })
 *
 * R66 redesign goals (per Oracle's diagnosis):
 *   - 900ms dwell was sub-perception → bumped to 2500ms.
 *   - Auto-redirect with a visible countdown so it feels intentional,
 *     not a flash.
 *   - "Welcome eric@illinois.edu" line — names the actual outcome.
 *   - Real data inventory line ("we kept your N favorites, profile,
 *     M tracked applications") — this is the moment of recognition.
 *   - Always-clickable "Go home" so the user controls the redirect.
 *
 * Why client-side: app uses localStorage session store (not @supabase/ssr
 * cookies); PKCE code_verifier is in the same localStorage, so the
 * exchange must happen here, not in a route handler.
 */

import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle, Sparkles } from 'lucide-react';
import type { EmailOtpType } from '@supabase/supabase-js';
import {
  findLatestProfileArchive,
  getAuthState,
  getDataInventory,
  clearMergeGrantSlot,
  redeemPendingMerge,
  signInExistingOAuth,
  supabase,
  type DataInventory,
  type MergeSummary,
  type OAuthProvider,
} from '@/lib/supabase';
import { carryAiSignInDraft } from '@/lib/ai-sign-in-draft';
import { advanceOwnerEpochIfUnchanged, captureOwnerToken, syncLocalIdentityOwner } from '@/lib/identity-owner';
import { recordMergedGuestProfile } from '@/lib/merged-guest-profile';
import { takeOrderReturn } from '@/lib/order-return';
import { forgetMergedGuestRevision, hydrateProfile } from '@/lib/profile-sync';
import { synchronizePushOwner } from '@/lib/push';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { STORAGE_KEYS } from '@/lib/storage-keys';
import { useT } from '@/i18n/client';

type Status = 'pending' | 'success' | 'error' | 'identity-conflict' | 'merge-failed';

const DWELL_MS = 2500;
const TICK_MS = 100;

function CallbackInner() {
  const router = useRouter();
  const params = useSearchParams();
  const { t } = useT();
  const [status, setStatus] = useState<Status>('pending');
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [signedInEmail, setSignedInEmail] = useState<string | null>(null);
  const [inventory, setInventory] = useState<DataInventory | null>(null);
  const [mergeSummary, setMergeSummary] = useState<MergeSummary | null>(null);
  const [remainingMs, setRemainingMs] = useState<number>(DWELL_MS);
  const [linkProvider, setLinkProvider] = useState<OAuthProvider | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [mergeRetrying, setMergeRetrying] = useState(false);
  // Where the success screen sends the visitor: the order page a sign-in was
  // started on, or null for Home. Read once for a page load, by the first
  // pass that reaches success: the read uses up what was kept.
  const [backTo, setBackTo] = useState<string | null>(null);
  const backToRead = useRef(false);
  const cancelledRef = useRef(false);

  // Shared success path for all three entry points (preflight short-circuit,
  // post-exchange re-check, and the normal exchange), and for the
  // merge-failed screen's own Retry button. Redeems a pending Flow B merge
  // grant BEFORE loading the inventory so the counts reflect the merged
  // data, then flips to the success screen.
  const finishSignedIn = useCallback(async (email: string | null, uid: string | null) => {
    // Captured BEFORE the redeem await: this page reaches `uid` via a
    // one-shot getAuthState() poll, not the live onAuthChange stream, so a
    // live event elsewhere (a sign-out, a DIFFERENT sign-in racing this one)
    // could advance the shared owner past this resolution while the RPC is
    // in flight. advanceOwnerEpochIfUnchanged below drops it as stale in
    // that case instead of forcing the browser's identity back to this
    // now-stale uid — see identity-owner.ts's own doc comment on the CAS.
    const sinceEpoch = captureOwnerToken().epoch;
    const outcome = await redeemPendingMerge();
    // push.ts keeps a guest's reminder subscription muted while the grant is
    // pending. The merge has now moved its row to this account or will not;
    // nothing else looks again before the next page load.
    const release = () => {
      if (outcome.kind === 'success') clearMergeGrantSlot();
      void synchronizePushOwner().catch(() => {});
    };
    if (cancelledRef.current) { release(); return; }
    if (outcome.kind === 'failed') {
      // Grant existed but its outcome could not be confirmed (network drop
      // mid-RPC) — the grant token itself is still intact in localStorage
      // (redeemPendingMerge only clears it on a CONFIRMED terminal
      // outcome), so Retry can safely re-present the same token; migration
      // 026 makes that idempotent even if the first attempt actually landed.
      release();
      setStatus('merge-failed');
      return;
    }
    const merge = outcome.kind === 'success' ? outcome.summary : null;

    // W6: any non-null summary — even a "nothing to move" one — means the
    // grant was validated and consumed by the account it was bound to, i.e.
    // the same human controlled both the anon session and this account.
    // Claim the browser-local data for the new uid instead of clearing it
    // (custom imports live ONLY in localStorage — a clear would destroy
    // them), provided it is still that guest's. An earlier guest's, like
    // everything when there is no summary, is cleared on the uid change.
    const accepted = advanceOwnerEpochIfUnchanged(uid, sinceEpoch);
    if (accepted) {
      // syncLocalIdentityOwner's return must not be treated as "safe to
      // proceed as this uid" when false — its own doc comment says exactly
      // that. hydrateProfile below writes through the SAME readiness gate,
      // so skipping it when sync isn't confirmed avoids a doomed write, not
      // just a redundant one.
      let claimed = false;
      const synced = await syncLocalIdentityOwner(uid, {
        claim: merge !== null,
        guestUid: outcome.kind === 'success' ? outcome.guestUid : undefined,
        onClaimed: () => { claimed = true; },
      }).finally(release);
      if (!synced) {
        console.warn('[ofe] local identity sync could not be verified after sign-in');
      }
      await carryAiSignInDraft(claimed);
      if (merge !== null && synced) {
        // The merge moved rows server-side, and when the TARGET already had
        // a profile the server KEPT that one — so the guest's local mirror,
        // which the claim above just handed to this account, is no longer
        // canonical. Re-read the row and refresh the sync envelope + mirror
        // before anything reads them, or /results would keep matching
        // against a profile this account does not actually have.
        // The claimed envelope's revision counts the guest row's saves, so
        // unless the account adopted that very row it must be forgotten
        // first, or the re-read is refused whenever the two counters meet.
        const owner = captureOwnerToken();
        if (merge.merged && merge.profile !== 'adopted' && owner.uid === uid) {
          if (claimed) await forgetMergedGuestRevision(owner).catch(() => false);
          // The guest's profile was saved in the account's history rather
          // than dropped. Home offers to restore it from there: that row and
          // no other, so its id is read now, straight after the merge that
          // wrote it. Without the id there is nothing safe to offer.
          if (merge.profile === 'kept_target_saved_other_as_version') {
            const archive = await findLatestProfileArchive(owner).catch(() => null);
            if (archive) recordMergedGuestProfile(owner, archive);
          }
        }
        await hydrateProfile().catch(() => {});
      }
    } else release();
    // A live event already advanced the shared owner past this
    // resolution before we got here — that event's own onAuthChange
    // handling already ran its own sync. Forcing THIS stale uid back over
    // it would be wrong; every read below (getDataInventory) goes through
    // the same readiness-gated primitives and will correctly reflect
    // whichever identity actually IS current now.
    const inv = await getDataInventory().catch(() => null);
    if (cancelledRef.current) return;
    if (!backToRead.current) {
      backToRead.current = true;
      setBackTo(takeOrderReturn());
    }
    setSignedInEmail(email);
    setInventory(inv);
    setMergeSummary(merge && merge.merged ? merge : null);
    setStatus('success');
    try {
      sessionStorage.removeItem(STORAGE_KEYS.JUST_SIGNED_OUT);
      sessionStorage.removeItem(STORAGE_KEYS.GUEST_BANNER_DISMISSED);
      sessionStorage.removeItem(STORAGE_KEYS.OAUTH_LINK_PROVIDER);
    } catch { /* private mode */ }
  }, []);

  const retryMerge = useCallback(async () => {
    if (mergeRetrying) return;
    setMergeRetrying(true);
    const state = await getAuthState();
    if (cancelledRef.current) return;
    setMergeRetrying(false);
    if (!state.user || state.isAnonymous) {
      // Signed out somehow between the failure and the retry click — the
      // generic error screen is the honest outcome, not another silent
      // "success".
      setStatus('error');
      setErrorMsg(t('auth.callback.errGeneric'));
      return;
    }
    await finishSignedIn(state.email, state.user.id);
  }, [mergeRetrying, finishSignedIn, t]);

  // ============ exchange + load inventory ============
  useEffect(() => {
    cancelledRef.current = false;

    (async () => {
      // Surface OAuth-style errors before attempting the exchange.
      const queryError = params.get('error_description') || params.get('error');
      const hashRaw = typeof window !== 'undefined' && window.location.hash.includes('error')
        ? window.location.hash.replace(/^#/, '')
        : null;
      const hashError = hashRaw ? decodeURIComponent(hashRaw) : null;
      if (queryError || hashError) {
        if (!cancelledRef.current) {
          // linkIdentity conflict: the account the user just consented
          // with already belongs to someone else. GoTrue only detects
          // this AFTER the provider consent, so it arrives here as error
          // params rather than as a rejected linkIdentity() call in the
          // modal. Two flavors: error_code=identity_already_exists (the
          // OAuth identity is linked to another user) and
          // error_code=email_exists (the provider email belongs to an
          // existing email-based account). Both get the dedicated
          // recovery screen instead of the generic magic-link error
          // copy; email_exists only when an OAuth provider was stashed,
          // since that code can also arise outside the OAuth flow.
          const errorCode = params.get('error_code')
            ?? (hashRaw ? new URLSearchParams(hashRaw).get('error_code') : null);
          const description = queryError || hashError || '';
          const stashedProvider = readStashedOAuthProvider();
          const identityConflict =
            errorCode === 'identity_already_exists'
            || /already linked/i.test(description)
            || (stashedProvider !== null
              && (errorCode === 'email_exists' || /already been registered/i.test(description)));
          if (identityConflict) {
            setLinkProvider(stashedProvider);
            setStatus('identity-conflict');
          } else {
            setStatus('error');
            setErrorMsg(queryError || hashError);
          }
        }
        return;
      }

      // R68: idempotency guard. PKCE code_verifier is single-use — the
      // successful first exchange consumes and clears it from
      // localStorage. If the user hits back/forward, reloads the page,
      // re-clicks the email link, or otherwise re-lands on /auth/callback
      // with the same `code=` after a successful exchange, the second
      // exchange call fails with "PKCE code verifier not found in
      // storage" even though the session is already established. The
      // user (correctly) sees the error page but ALSO sees themselves as
      // signed in everywhere else in the app — confusing and
      // contradictory. Detect "already signed in" before exchanging and
      // skip straight to the success path.
      //
      // We only short-circuit on PERMANENT sessions, not anonymous ones,
      // so a guest who happens to have an anon session still goes
      // through the conversion path. (signInOrLinkEmail already prevents
      // a permanent-user re-request from ever sending a magic link, so
      // a permanent session at callback time means: this user already
      // completed THIS link's conversion in an earlier tick.)
      const preflight = await getAuthState();
      if (preflight.user && !preflight.isAnonymous) {
        await finishSignedIn(preflight.email, preflight.user.id);
        return;
      }

      // PKCE wins if both shapes are present; otherwise we use verifyOtp
      // for Supabase's default email template format.
      const code = params.get('code');
      const tokenHash = params.get('token_hash');
      const otpType = params.get('type') as EmailOtpType | null;

      if (!code && !tokenHash) {
        if (!cancelledRef.current) {
          setStatus('error');
          setErrorMsg(t('auth.callback.errMissingCode'));
        }
        return;
      }

      let exchangeError: { message: string } | null = null;
      if (code) {
        const { error } = await supabase.auth.exchangeCodeForSession(code);
        exchangeError = error ?? null;
      } else if (tokenHash && otpType) {
        const { error } = await supabase.auth.verifyOtp({
          token_hash: tokenHash,
          type: otpType,
        });
        exchangeError = error ?? null;
      } else {
        exchangeError = { message: t('auth.callback.errMissingType') };
      }
      if (cancelledRef.current) return;
      if (exchangeError) {
        // R68 second-chance: a "code verifier not found" error after we
        // already passed the preflight check above is rare but possible
        // — e.g., if a parallel onAuthStateChange tick wrote the session
        // between preflight and exchange. Re-check session state; if
        // we're now signed in, treat the exchange's stale-verifier
        // error as a no-op and show success.
        let postCheck = await getAuthState();
        // An anonymous guest adding an email can never complete the exchange:
        // supabase-js updateUser({ email }) saves the session and with it drops
        // the PKCE verifier it had just created. GoTrue has already confirmed
        // the change by the time the link redirects here, so this browser's own
        // account may be permanent now; only a refreshed session says so.
        if (!cancelledRef.current && postCheck.user && postCheck.isAnonymous) {
          const { error: refreshError } = await supabase.auth.refreshSession();
          if (cancelledRef.current) return;
          if (!refreshError) postCheck = await getAuthState();
        }
        if (!cancelledRef.current && postCheck.user && !postCheck.isAnonymous) {
          await finishSignedIn(postCheck.email, postCheck.user.id);
          return;
        }
        setStatus('error');
        setErrorMsg(exchangeError.message);
        return;
      }

      // Load email AFTER exchange so RLS lets us read the user's rows; the
      // shared helper redeems any pending merge, then loads the inventory.
      const state = await getAuthState();
      if (cancelledRef.current) return;
      await finishSignedIn(state.email, state.user?.id ?? null);
    })();

    return () => { cancelledRef.current = true; };
  }, [params, t, finishSignedIn]);

  // ============ countdown + auto-redirect on success ============
  useEffect(() => {
    if (status !== 'success') return;
    // No explicit reset here — useState's lazy initial DWELL_MS is
    // already correct, and `status` only transitions pending→success
    // once per page load (no re-entry), so we don't need to reset.
    const start = performance.now();
    const interval = window.setInterval(() => {
      const elapsed = performance.now() - start;
      const left = Math.max(0, DWELL_MS - elapsed);
      setRemainingMs(left);
      if (left <= 0) {
        window.clearInterval(interval);
        router.replace(backTo ?? '/');
      }
    }, TICK_MS);
    return () => window.clearInterval(interval);
  }, [status, router, backTo]);

  // ============ identity-conflict recovery ============
  // Plain sign-in to the account that already owns the OAuth identity.
  // On success the browser navigates to the provider's consent page, so
  // `retrying` only ever resets on failure.
  const signInToExistingAccount = useCallback(async () => {
    if (
      !linkProvider
      || retrying
      || (linkProvider === 'azure' && !RELEASE_SCOPE.microsoftSchoolAuth)
    ) return;
    setRetrying(true);
    const result = await signInExistingOAuth(
      linkProvider,
      `${window.location.origin}/auth/callback`,
    );
    if (!result.ok) {
      setRetrying(false);
      setStatus('error');
      setErrorMsg(result.message);
    }
  }, [linkProvider, retrying]);

  const secondsLeft = Math.ceil(remainingMs / 1000);
  const inventoryLine = buildInventoryLine(inventory, t);
  const mergeLine = buildMergeLine(mergeSummary, t);

  return (
    <div className="max-w-md mx-auto px-4 py-16">
      {status === 'pending' && (
        <div className="text-center">
          <div className="inline-flex items-center justify-center w-14 h-14 rounded-2xl bg-indigo-50 mb-4">
            <Sparkles className="w-7 h-7 text-indigo-600 animate-pulse" aria-hidden="true" />
          </div>
          <h1 className="text-[18px] font-semibold text-gray-900">
            {t('auth.callback.verifying')}
          </h1>
          <p className="mt-2 text-sm text-gray-600">
            {t('auth.callback.verifyingHint')}
          </p>
        </div>
      )}

      {status === 'success' && (
        <div className="text-center">
          <div className="inline-flex items-center justify-center w-14 h-14 rounded-2xl bg-emerald-50 mb-4">
            <CheckCircle className="w-7 h-7 text-emerald-600" aria-hidden="true" />
          </div>
          <h1 className="text-[20px] font-semibold text-gray-900">
            {t('auth.callback.successTitle')}
          </h1>
          {signedInEmail && (
            <p className="mt-1 text-sm text-gray-600">
              {t('auth.callback.signedInAs', { email: signedInEmail })}
            </p>
          )}
          {inventoryLine && (
            <p className="mt-4 text-sm text-gray-700 leading-relaxed">
              {inventoryLine}
            </p>
          )}
          {mergeLine && (
            <p className="mt-2 text-sm text-emerald-700 leading-relaxed" data-testid="callback-merge-line">
              {mergeLine}
            </p>
          )}
          <p className="mt-5 text-xs text-gray-600" aria-live="polite">
            {t(backTo ? 'auth.callback.autoRedirectOrder' : 'auth.callback.autoRedirect', { seconds: secondsLeft })}
          </p>
          <div className="mt-3 flex items-center justify-center gap-3">
            <Link
              href={backTo ?? '/'}
              replace
              className="px-4 py-2 rounded-full bg-gray-900 text-white text-sm font-medium hover:bg-black transition-colors"
            >
              {t(backTo ? 'auth.callback.goToOrderNow' : 'auth.callback.goHomeNow')}
            </Link>
          </div>
        </div>
      )}

      {status === 'identity-conflict' && (
        <div className="text-center">
          <h1 className="text-lg font-semibold text-gray-900">
            {t('auth.callback.identityTakenTitle')}
          </h1>
          <p className="mt-2 text-sm text-gray-600">
            {t('auth.callback.identityTakenBody')}
          </p>
          <p className="mt-3 text-xs text-gray-600">
            {t('auth.callback.identityTakenHint')}
          </p>
          <p className="mt-2 text-xs text-amber-700">
            {t('auth.modal.signin.guestFilesStay')}
          </p>
          <div className="mt-6 flex items-center justify-center gap-3">
            {linkProvider && (
              <button
                type="button"
                onClick={signInToExistingAccount}
                disabled={retrying}
                data-testid="callback-oauth-signin-existing"
                className="px-4 py-2 rounded-full bg-indigo-600 text-white text-sm font-medium hover:bg-indigo-700 disabled:opacity-60 transition-colors"
              >
                {t('auth.callback.identityTakenCta')}
              </button>
            )}
            <Link
              href="/"
              className="px-4 py-2 rounded-full text-gray-600 text-sm font-medium hover:bg-black/[0.04] transition-colors"
            >
              {t('auth.callback.goHome')}
            </Link>
          </div>
        </div>
      )}

      {status === 'merge-failed' && (
        <div className="text-center">
          <h1 className="text-lg font-semibold text-gray-900">
            {t('auth.callback.mergeFailedTitle')}
          </h1>
          <p className="mt-2 text-sm text-gray-600">
            {t('auth.callback.mergeFailedBody')}
          </p>
          <div className="mt-6 flex items-center justify-center gap-3">
            <button
              type="button"
              onClick={retryMerge}
              disabled={mergeRetrying}
              data-testid="callback-merge-retry"
              className="px-4 py-2 rounded-full bg-indigo-600 text-white text-sm font-medium hover:bg-indigo-700 disabled:opacity-60 transition-colors"
            >
              {t('common.retry')}
            </button>
            <Link
              href="/"
              className="px-4 py-2 rounded-full text-gray-600 text-sm font-medium hover:bg-black/[0.04] transition-colors"
            >
              {t('auth.callback.goHome')}
            </Link>
          </div>
        </div>
      )}

      {status === 'error' && (
        <div className="text-center">
          <h1 className="text-lg font-semibold text-gray-900">
            {t('auth.callback.errTitle')}
          </h1>
          <p className="mt-2 text-sm text-gray-600">
            {errorMsg || t('auth.callback.errGeneric')}
          </p>
          <p className="mt-3 text-xs text-gray-600">
            {t('auth.callback.sameBrowserHint')}
          </p>
          <div className="mt-6 flex items-center justify-center gap-3">
            <Link
              href="/auth/sign-in"
              className="px-4 py-2 rounded-full bg-indigo-600 text-white text-sm font-medium hover:bg-indigo-700 transition-colors"
            >
              {t('auth.callback.tryAgain')}
            </Link>
            <Link
              href="/"
              className="px-4 py-2 rounded-full text-gray-600 text-sm font-medium hover:bg-black/[0.04] transition-colors"
            >
              {t('auth.callback.goHome')}
            </Link>
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * Builds a "we kept your N favorites, profile, and M tracked applications"
 * string from whatever fields are non-zero. Returns null if there's
 * nothing to brag about (zero of everything) — in that case the success
 * screen still shows the welcome, just without the inventory line. We
 * intentionally do NOT show "0 favorites" — naming the empty state
 * undermines the moment.
 */
function buildInventoryLine(
  inv: DataInventory | null,
  t: (key: string, vars?: Record<string, string | number>) => string,
): string | null {
  if (!inv) return null;
  const parts: string[] = [];
  if (inv.favorites > 0) parts.push(t('auth.callback.invFavorites', { count: inv.favorites }));
  if (inv.hasProfile) parts.push(t('auth.callback.invProfile'));
  if (inv.interactions > 0) parts.push(t('auth.callback.invInteractions', { count: inv.interactions }));
  if (inv.savedSearches > 0) parts.push(t('auth.callback.invSavedSearches', { count: inv.savedSearches }));
  if (parts.length === 0) return null;
  return t('auth.callback.inventoryPrefix') + ' ' + joinHuman(parts, t);
}

/**
 * "We also brought over from your other device: N favorites and M tracked
 * applications." Built only when a Flow B merge actually moved user-visible
 * rows. Appends an honest caveat when attachments stayed behind (v1 doesn't
 * re-home storage files). Returns null when nothing worth showing moved.
 */
function buildMergeLine(
  merge: MergeSummary | null,
  t: (key: string, vars?: Record<string, string | number>) => string,
): string | null {
  if (!merge || !merge.merged) return null;
  const parts: string[] = [];
  if (merge.favorites > 0) parts.push(t('auth.callback.invFavorites', { count: merge.favorites }));
  if (merge.interactions > 0) parts.push(t('auth.callback.invInteractions', { count: merge.interactions }));
  if (merge.savedSearches > 0) parts.push(t('auth.callback.invSavedSearches', { count: merge.savedSearches }));
  let line = parts.length > 0
    ? t('auth.callback.mergePrefix') + ' ' + joinHuman(parts, t)
    : null;
  if (merge.attachmentsNotMoved > 0) {
    const caveat = t('auth.callback.mergeAttachmentsCaveat', { count: merge.attachmentsNotMoved });
    line = line ? `${line} ${caveat}` : caveat;
  }
  return line;
}

/** Provider stashed by signInWithOAuthProvider just before the
 *  linkIdentity redirect — lets the identity-conflict screen offer a
 *  one-click "sign in to that account instead" without re-asking which
 *  provider the user picked. */
function readStashedOAuthProvider(): OAuthProvider | null {
  try {
    const v = sessionStorage.getItem(STORAGE_KEYS.OAUTH_LINK_PROVIDER);
    // Single-use, like the PKCE verifier it shadows: consume on read so a
    // stash from an abandoned OAuth attempt can't survive to misroute a
    // later non-OAuth email_exists conflict into the OAuth recovery screen.
    sessionStorage.removeItem(STORAGE_KEYS.OAUTH_LINK_PROVIDER);
    if (v === 'google') return v;
    if (v === 'azure' && RELEASE_SCOPE.microsoftSchoolAuth) return v;
    return null;
  } catch { return null; }
}

/** "a, b, and c" / "a 和 b" — defers list joining to i18n where the
 *  conjunction word differs (English "and" / Chinese "和"). */
function joinHuman(parts: string[], t: (key: string) => string): string {
  if (parts.length === 0) return '';
  if (parts.length === 1) return parts[0];
  if (parts.length === 2) return `${parts[0]} ${t('common.and')} ${parts[1]}`;
  return `${parts.slice(0, -1).join(', ')}, ${t('common.and')} ${parts[parts.length - 1]}`;
}

export default function AuthCallbackPage() {
  return (
    <Suspense fallback={null}>
      <CallbackInner />
    </Suspense>
  );
}
