'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { usePathname } from 'next/navigation';
import UniversitySwitcherModal from '@/components/UniversitySwitcherModal';
import { useT } from '@/i18n/client';
import { track } from '@/lib/analytics';
import { captureOwnerToken, isOwnerTokenValid, onLocalOwnerStateChange, isTokenOwnerStillCurrent } from '@/lib/identity-owner';
import { hydrateProfile, makeProfileViewSnapshot, readProfileView, type ProfileViewSnapshot } from '@/lib/profile-sync';
import { isSchoolConfirmed, persistHomeSchool } from '@/lib/school-confirmation';
import { HOME_SCHOOL_EVENT, STORAGE_KEYS } from '@/lib/storage-keys';
import type { ProfileData } from '@/lib/types';

// Session-scoped soft-gate dismissal: closing the prompt parks it until the
// next browser session instead of nagging every navigation. Deliberately NOT
// the confirmation itself — matching keeps running on the unconfirmed school
// meanwhile (honest, not hostage-taking).
const SESSION_DEFER_KEY = 'ofe_school_confirm_deferred';

// A first read usually fails only because ownership is not confirmed yet,
// which resolves on its own moments later, sometimes after the owner-state
// notification that would have retried it has already fired.
const READ_RETRIES = 4;
const READ_RETRY_MS = 400;

/** Pages where the question is never put: the home page has the school as the
 *  first field of its form, and /auth opens a dialog of its own. */
const neverAskedOn = (pathname: string | null) => pathname === '/' || !!pathname?.startsWith('/auth/');

/** A browser that finished the first-visit tour this site used to open with.
 *  Nothing writes the mark any more. */
const sawTour = () => localStorage.getItem(STORAGE_KEYS.ONBOARDING_SEEN) === '1';

/**
 * One-time school confirmation, away from the home page. Anyone whose school
 * carries no confirmation receipt sees the picker ONCE, pre-selected on their
 * current campus: one click confirms (or changes) it and writes the receipt,
 * and so does every other way of choosing a school (the home form's Change and
 * Generate), so nobody is asked twice.
 *
 * Never on the home page, where the school is the first field of the form. A
 * visit that started there is not asked on the next page either: they have
 * seen the field. A browser that did the old tour is asked as before, only
 * when a stored profile has no receipt.
 */
interface PendingConfirmation {
  slug: string;
  // The row this modal's `slug` was read out of, the revision that row is,
  // and the owner it was read for — ONE capture from ONE read, made at the
  // moment evaluate() decided to show this campus.
  //
  // The token half is why a click can never be laundered: it can land after
  // a live identity switch has ALREADY advanced the shared owner
  // (advanceOwnerEpoch runs synchronously) but BEFORE React commits the
  // re-render that would close this modal. Capturing a token at click time
  // would hand a stale U1-derived campus a FRESH, currently-valid U2 token
  // and every downstream preflight would wave it through.
  //
  // The revision half is why it cannot silently overwrite: the pair is
  // whatever was on screen, so another tab's newer row is a conflict rather
  // than a base this modal gets to claim it was choosing against.
  view: ProfileViewSnapshot;
}

export default function SchoolConfirmGate() {
  const { t } = useT();
  const pathname = usePathname();
  // Mounted once in the root layout, so this is the page the visit started on.
  const [startedAtHome] = useState(pathname === '/');
  // A first visit has no stored profile to read a view from. This is the view
  // of its own read: "nothing stored here" does not mean there is no row, so a
  // school is never confirmed against a guess.
  const firstReadRef = useRef<ProfileViewSnapshot | null>(null);
  const [pending, setPending] = useState<PendingConfirmation | null>(null);
  const [confirming, setConfirming] = useState(false);
  const confirmInFlightRef = useRef(false);
  // Who the open decision was asked of; the failure text is theirs.
  const askedUidRef = useRef<string | null>(null);
  // The reason the last confirm did not land. Rendered rather than swallowed:
  // a gate that closes on failure is how a user ends up matched against a
  // campus they never confirmed.
  const [error, setError] = useState<string | null>(null);

  const evaluate = useCallback((): PendingConfirmation | null => {
    try {
      if (neverAskedOn(pathname)) return null;
      if (startedAtHome && !sawTour()) return null;
      if (sessionStorage.getItem(SESSION_DEFER_KEY) === '1') return null;
      // ONE read decides BOTH what this gate displays and what it will later
      // confirm against. Reading the campus here and the revision at click
      // time would let the two disagree — the person answering about the row
      // they can see, the write claiming a row they never saw.
      //
      // It is also ownership-gated all the way down (readUserScopedRaw):
      // while local ownership is BLOCKED (mid account-switch, identity not
      // yet confirmed) this reads as "no profile yet" rather than surfacing
      // the previous identity's still-sitting-in-storage home_school, which
      // would pre-select the gate on a campus that isn't this owner's.
      const first = firstReadRef.current;
      const view = readProfileView(captureOwnerToken())
        ?? (first && isOwnerTokenValid(first.token, first.token.uid) ? first : null);
      if (!view) return null; // no profile yet, or ownership not yet confirmed
      const stored = view.renderedProfile.home_school;
      // Pre-school-gate profiles have no home_school; they have been matched
      // as UIUC all along (the api-layer default), so that is what the user
      // is asked to confirm or correct.
      const slug = typeof stored === 'string' && stored ? stored : 'uiuc';
      if (isSchoolConfirmed(slug, view.token)) return null;
      return { slug, view };
    } catch {
      return null;
    }
  }, [pathname, startedAtHome]);

  useEffect(() => {
    const decide = () => {
      const next = evaluate();
      askedUidRef.current = next?.view.token.uid ?? null;
      return next;
    };
    // The gate decision reads localStorage (window-only), so it must run
    // after mount to avoid an SSR/hydration mismatch.
    setPending(decide());
    // The failure text is cleared only when the decision changes hands (the
    // gate re-opens for a different account, or closes). Every other
    // re-evaluation — this tab's own user-scoped writes dispatch synthetic
    // 'storage' events too — keeps it: the same person still needs to see
    // that their click did nothing.
    const reevaluate = () => {
      const before = askedUidRef.current;
      const next = decide();
      if (next === null || next.view.token.uid !== before) setError(null);
      setPending(next);
    };
    // HOME_SCHOOL_EVENT: the home form just confirmed, or the school changed live.
    // 'storage': an account switch cleared SCHOOL_CONFIRMED (identity-owner
    // dispatches a synthetic StorageEvent per cleared key) or another tab
    // confirmed — both must re-run the decision.
    window.addEventListener(HOME_SCHOOL_EVENT, reevaluate);
    window.addEventListener('storage', reevaluate);
    // A pending modal is captured under WHOEVER was current when it opened.
    // The instant identity moves on (advanceOwnerEpoch marks the realm
    // 'blocked' synchronously, before any React re-render), evaluate()'s
    // readUserScopedRaw read starts returning null and this drops
    // `pending` to null — a stale U1-derived campus must never keep
    // showing (or be confirmable) once U2 is the current owner. This is
    // belt-and-suspenders alongside the ORIGIN token below: it closes the
    // modal in the common case, but the token is what still fails closed
    // even in the race window before this listener's setState commits.
    const unsubscribeOwner = onLocalOwnerStateChange(() => { reevaluate(); readFirstVisit(); });
    let cancelled = false;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const readFirstVisit = (attempt = 0) => {
      try {
        if (neverAskedOn(pathname) || startedAtHome || sawTour()) return;
        if (sessionStorage.getItem(SESSION_DEFER_KEY) === '1') return;
        if (readProfileView(captureOwnerToken())) return;
      } catch { return; }
      hydrateProfile().then((h) => {
        // Whose read it is, not whether a later one has started, decides
        // whether it counts: every page load starts more than one.
        if (cancelled || !isOwnerTokenValid(h.token, h.token.uid)) return;
        firstReadRef.current = makeProfileViewSnapshot({
          baseProfile: h.baseProfile,
          renderedProfile: h.profile ?? ({} as ProfileData),
          revision: h.revision,
          token: h.token,
          identityGeneration: h.token.epoch,
          source: 'hydration',
        });
        reevaluate();
      }).catch(() => {
        // A read that failed is not "there is no row": ask nothing yet.
        if (cancelled || attempt >= READ_RETRIES) return;
        clearTimeout(retry);
        retry = setTimeout(() => readFirstVisit(attempt + 1), READ_RETRY_MS * (attempt + 1));
      });
    };
    readFirstVisit();
    return () => {
      cancelled = true;
      clearTimeout(retry);
      window.removeEventListener(HOME_SCHOOL_EVENT, reevaluate);
      window.removeEventListener('storage', reevaluate);
      unsubscribeOwner();
    };
  }, [evaluate, pathname, startedAtHome]);

  if (!pending) return null;

  const confirm = async (slug: string) => {
    // The ref, not the state: two clicks in the same tick both read the old
    // `confirming` and both run.
    if (confirmInFlightRef.current) return;
    confirmInFlightRef.current = true;
    // The ORIGIN snapshot from when this modal decided what to show — never
    // re-read here. A click landing after a live identity switch (but before
    // React unmounts this stale modal) must fail the preflight against the
    // OLD owner, not succeed against whichever owner happens to be current at
    // click time; and the base it claims is the row it displayed, not the one
    // another tab has written since.
    setConfirming(true);
    // ONE ordered helper: it persists home_school through the profile
    // coordinator (a single-key CAS patch), and only if that actually landed
    // does it write the confirmation receipt and broadcast. Everything below
    // is gated on its result — the pre-CAS code called a now-async function
    // synchronously, so `persisted` was a Promise (always truthy) and a
    // cloud conflict still wrote a receipt, fired the analytics event and
    // closed the gate on a campus that was never saved.
    try {
      const result = await persistHomeSchool(slug, pending.view, { confirm: true });
      // A result that arrives after the account changed is nobody's to show:
      // the gate on screen now belongs to the next account.
      if (!isTokenOwnerStillCurrent(pending.view.token)) return;
      if (!result.ok) {
        // Keep the modal open — its Confirm button is the retry.
        setError(result.reason);
        return;
      }
      track('school_confirmed', { school: slug, changed: slug !== pending.slug }, pending.view.token);
      setPending(null);
    } finally {
      confirmInFlightRef.current = false;
      setConfirming(false);
    }
  };

  return (
    <UniversitySwitcherModal
      initialSelectedSlug={pending.slug}
      title={t('schoolConfirm.title')}
      note={t('schoolConfirm.note')}
      confirmLabel={t(confirming ? 'common.saving' : 'schoolConfirm.confirm')}
      errorMessage={error ? t('schoolConfirm.failed') : null}
      busy={confirming}
      onCancel={() => {
        // SESSION_DEFER_KEY is session-wide, not per-identity — writing it
        // for a STALE cancel (U1's modal, dismissed after U2 already took
        // over but before React unmounted it) would suppress U2's own
        // confirm gate for the rest of the session, even though U2 never
        // dismissed anything. Only the current owner's cancel may defer;
        // a stale one just closes the leftover modal.
        if (isOwnerTokenValid(pending.view.token, pending.view.token.uid)) {
          try { sessionStorage.setItem(SESSION_DEFER_KEY, '1'); } catch { /* ignore */ }
        }
        setPending(null);
      }}
      onConfirm={(slug) => { void confirm(slug); }}
    />
  );
}
