'use client';

import { useEffect, useRef } from 'react';
import { CheckCircle2, Cloud, CloudOff, Sparkles } from 'lucide-react';
import type { HomeProfileRefreshStatus, HydrationState, SaveStatus, TFunc } from './types';

/** Where the bar's "Review" link leads: the full message and its controls. */
const PROBLEM_ID = 'profile-save-problem';

/** The save outcomes the page explains above the bar, with their controls. */
const PROBLEMS = new Set<SaveStatus>([
  'cloud-failed', 'device-failed', 'error', 'stale',
  'conflict-stale', 'conflict-gone', 'conflict-several-typed', 'conflict-newer-build',
]);

/**
 * Keeps the page clear of the fixed bar, whatever height its text gives it:
 * the page ends above it, and a field that takes focus, or that a phone
 * keyboard pushes down, scrolls to where it can be seen.
 */
function useRoomForBar() {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const bar = ref.current;
    if (!bar) return;
    const root = document.documentElement;
    const fit = () => {
      const height = `${bar.offsetHeight}px`;
      document.body.style.paddingBottom = height;
      root.style.scrollPaddingBottom = `calc(${height} + 1rem)`;
    };
    const keepFieldVisible = () => {
      const field = document.activeElement;
      if (!(field instanceof HTMLInputElement || field instanceof HTMLTextAreaElement)) return;
      if (field.getBoundingClientRect().bottom > bar.getBoundingClientRect().top) {
        field.scrollIntoView({ block: 'nearest' });
      }
    };
    fit();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(fit);
    observer?.observe(bar);
    window.addEventListener('resize', keepFieldVisible);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', keepFieldVisible);
      document.body.style.paddingBottom = '';
      root.style.scrollPaddingBottom = '';
    };
  }, []);
  return ref;
}

/**
 * The bar fixed to the bottom of the window, with Generate and one line of
 * status, and the place in the page where a save or load problem is explained
 * and answered.
 */
export function SubmitRow({
  isValid,
  missingSeekingTypes = false,
  saveStatus,
  hydrationState,
  profileRefreshStatus = 'ready',
  onRetryProfileRefresh,
  guestRestoreHeld = false,
  isSubmitting,
  hasConflict,
  conflictHeldForNewerBuild = false,
  canRetrySync,
  onRetrySync,
  onRetryProfileLoad,
  signedInElsewhere = false,
  onKeepMyChanges,
  onUseCloudVersion,
  onSubmit,
  t,
}: {
  isValid: boolean;
  missingSeekingTypes?: boolean;
  saveStatus: SaveStatus;
  hydrationState: HydrationState;
  profileRefreshStatus?: HomeProfileRefreshStatus;
  onRetryProfileRefresh?: () => void;
  /** A guest-profile restore's outcome is not known yet, so nothing is
   *  saved until it is (see useProfileForm's restoreHoldRef). */
  guestRestoreHeld?: boolean;
  isSubmitting: boolean;
  /** Whether a disagreement is still open. Independent of `saveStatus`: an
   *  unrelated clean save, or a rejected answer, moves the wording on while
   *  the question itself is exactly where it was. */
  hasConflict: boolean;
  /** Whether that question is one this build does not answer: a newer
   *  version of the page, open in another tab, changed its fields. It draws
   *  the reload message instead of the two buttons. */
  conflictHeldForNewerBuild?: boolean;
  /** Whether `onRetrySync` has a write to replay. False draws no button. */
  canRetrySync: boolean;
  onRetrySync: () => void;
  onRetryProfileLoad?: () => void;
  /** The failed read is waiting on a sign-in another tab made; see
   *  useProfileForm's `signedInElsewhere`. */
  signedInElsewhere?: boolean;
  onKeepMyChanges: () => void;
  onUseCloudVersion: () => void;
  onSubmit: () => void;
  t: TFunc;
}) {
  // Generating matches writes the whole profile row. Until this identity's
  // stored row has been read, that write would replace fields the form has
  // never seen — so the action is unavailable, with the reason spelled out
  // rather than a button that silently does nothing. The same while a
  // guest-profile restore's outcome is not known: nothing is saved then.
  const refreshReady = profileRefreshStatus === 'ready' && !guestRestoreHeld;
  const canSubmit = isValid && hydrationState === 'ready' && refreshReady && !isSubmitting;
  // A generic Retry cannot unlock a conflicted key (see the coordinator's
  // lock rule), so while a question is open it is not a way out — it is a
  // second button next to the real one that would replay the same locked
  // write. A conflict result arms a retryable, so without this a rejected
  // answer's 'cloud-failed' drew exactly that.
  const showRetry = canRetrySync && !hasConflict && refreshReady;
  const refreshFailed = profileRefreshStatus === 'failed' || profileRefreshStatus === 'deleted';
  // What the bar says when something needs reading above it. One short line,
  // and the one that is announced: the whole message and its controls are in
  // the page.
  const problem = hydrationState === 'failed' ? 'home.bar.loadFailed'
    : hydrationState !== 'ready' ? null
    : refreshFailed ? 'home.bar.paused'
    : profileRefreshStatus === 'ready' && guestRestoreHeld ? 'home.bar.paused'
    : hasConflict ? 'home.bar.conflict'
    : saveStatus === 'cloud-failed' ? 'home.bar.cloudFailed'
    : saveStatus === 'device-failed' ? 'home.bar.deviceFailed'
    : saveStatus === 'error' || saveStatus === 'stale' ? 'home.bar.notSaved'
    : saveStatus === 'conflict-stale' || saveStatus === 'conflict-gone' ? 'home.bar.settled'
    : null;
  const room = useRoomForBar();

  const barLine = () => {
    if (problem) {
      return (
        <span className="text-amber-700">
          {t(problem)}{' '}
          <a href={`#${PROBLEM_ID}`} className="whitespace-nowrap font-medium underline underline-offset-2">{t('home.bar.review')}</a>
        </span>
      );
    }
    if (hydrationState === 'loading') return <span data-testid="hydration-note">{t('home.actions.profileLoading')}</span>;
    if (profileRefreshStatus === 'checking') {
      return <span data-testid="home-profile-refresh-status">{t('home.actions.profileRefreshing')}</span>;
    }
    if (missingSeekingTypes) return <span id="match-validation" className="text-amber-700">{t('home.validation.seekingRequired')}</span>;
    // Nothing failed: a first save cannot be sent until these three are
    // chosen, and then it is.
    if (saveStatus === 'awaiting-required') {
      return <span data-testid="awaiting-required">{t('home.actions.profileAwaitingRequired')}</span>;
    }
    if (!isValid) return <span id="match-validation">{t('home.validation.requiredFields')}</span>;
    if (saveStatus === 'saving') {
      return <span className="inline-flex items-center gap-1.5"><Cloud className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />{t('common.saving')}</span>;
    }
    if (saveStatus === 'saved') {
      return (
        <span className="inline-flex items-center gap-1.5 text-emerald-700">
          <CheckCircle2 className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />{t('home.actions.profileSaved')}
        </span>
      );
    }
    if (saveStatus === 'device-only') {
      return <span className="inline-flex items-center gap-1.5"><Cloud className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />{t('home.actions.profileDeviceOnly')}</span>;
    }
    return null;
  };

  return (
    <>
      <div id={PROBLEM_ID} tabIndex={-1} className="scroll-mt-24 outline-none">
        {hydrationState === 'failed' && (
          <div className="mt-8 text-center text-[13px]" role="alert">
            <p data-testid="hydration-note" className="text-amber-700">
              {t(signedInElsewhere ? 'home.actions.profileSignedInElsewhere' : 'home.actions.profileLoadFailed')}
            </p>
            {onRetryProfileLoad && (
              <button type="button" data-testid="retry-profile-load" onClick={() => onRetryProfileLoad()}
                className="mt-2 min-h-11 rounded-lg px-4 py-2 font-medium text-indigo-700 underline underline-offset-2 hover:bg-indigo-50">
                {t(signedInElsewhere ? 'home.actions.loadAccountProfile' : 'home.actions.retryProfileLoad')}
              </button>
            )}
          </div>
        )}
        {hydrationState === 'ready' && profileRefreshStatus === 'ready' && guestRestoreHeld && (
          <p data-testid="guest-restore-hold" className="mt-8 text-center text-[13px] text-gray-600">
            {t('home.actions.guestRestoreHold')}
          </p>
        )}
        {hydrationState === 'ready' && refreshFailed && (
          <div data-testid="home-profile-refresh-status" className="mt-8 text-center text-[13px] text-amber-700" role="alert">
            <p>{t(profileRefreshStatus === 'deleted' ? 'home.actions.profileRefreshDeleted' : 'home.actions.profileRefreshFailed')}</p>
            {onRetryProfileRefresh && (
              <button type="button" data-testid="retry-profile-refresh" onClick={() => onRetryProfileRefresh()}
                className="mt-2 min-h-11 rounded-lg px-4 py-2 font-medium text-indigo-700 underline underline-offset-2 hover:bg-indigo-50">
                {t('home.actions.retryProfileRefresh')}
              </button>
            )}
          </div>
        )}
        {/* Save/sync state is never hidden behind form validity: a failed
            cloud sync is exactly as true (and as retriable) on an incomplete
            profile as on a complete one. */}
        <div data-testid="profile-save-problem"
          className={`flex flex-wrap justify-center items-center gap-2 ${hasConflict || PROBLEMS.has(saveStatus) ? 'mt-8' : ''}`}>
          {saveStatus === 'cloud-failed' && (
            <span className="inline-flex items-center gap-1.5 text-[12px] text-amber-700">
              <CloudOff className="w-3.5 h-3.5" aria-hidden="true" />
              {t('home.actions.profileCloudFailed')}
              {showRetry && (
                <button
                  type="button"
                  data-testid="retry-sync"
                  onClick={onRetrySync}
                  className="underline underline-offset-2 hover:text-amber-800"
                >
                  {t('home.actions.retrySync')}
                </button>
              )}
            </span>
          )}
          {saveStatus === 'device-failed' && (
            <span className="inline-flex items-center gap-1.5 text-[12px] text-amber-700">
              <CloudOff className="w-3.5 h-3.5" aria-hidden="true" />
              {t('home.actions.profileDeviceFailed')}
              {showRetry && (
                <button
                  type="button"
                  data-testid="retry-sync"
                  onClick={onRetrySync}
                  className="underline underline-offset-2 hover:text-amber-800"
                >
                  {t('home.actions.retrySync')}
                </button>
              )}
            </span>
          )}
          {/* The question is gone — answered in another tab ('conflict-stale'),
              or settled without an answer, by the row coming to agree or a
              load ('conflict-gone'). Nothing was sent and there is nothing to
              retry; what the form shows IS the version that stands, and saying
              so is the difference between "your click did nothing" and "your
              click was about something that had already been decided". */}
          {saveStatus === 'conflict-stale' && (
            <span
              className="inline-flex items-center gap-1.5 text-[12px] text-slate-600"
              data-testid="conflict-stale"
            >
              <CloudOff className="w-3.5 h-3.5" aria-hidden="true" />
              {t('home.actions.profileConflictStale')}
            </span>
          )}
          {saveStatus === 'conflict-gone' && (
            <span
              className="inline-flex items-center gap-1.5 text-[12px] text-slate-600"
              data-testid="conflict-gone"
            >
              <CloudOff className="w-3.5 h-3.5" aria-hidden="true" />
              {t('home.actions.profileConflictGone')}
            </span>
          )}
          {/* The question stays open, with its controls below: it can be
              answered with the other version, or in a tab where it was typed. */}
          {saveStatus === 'conflict-several-typed' && (
            <span
              className="inline-flex items-center gap-1.5 text-[12px] text-amber-700"
              data-testid="conflict-several-typed"
            >
              <CloudOff className="w-3.5 h-3.5" aria-hidden="true" />
              {t('home.actions.profileConflictSeveralTyped')}
            </span>
          )}
          {saveStatus === 'conflict-newer-build' && (
            <span
              className="inline-flex items-center gap-1.5 text-[12px] text-amber-700"
              data-testid="conflict-newer-build"
            >
              <CloudOff className="w-3.5 h-3.5" aria-hidden="true" />
              {t('home.actions.profileConflictNewerBuild')}
            </span>
          )}
          {/* No Retry: the row is gone, and re-sending would recreate a profile
              the account no longer has. */}
          {saveStatus === 'stale' && (
            <span className="inline-flex items-center gap-1.5 text-[12px] text-red-700">
              <CloudOff className="w-3.5 h-3.5" aria-hidden="true" />
              {t('home.actions.profileStale')}
            </span>
          )}
          {saveStatus === 'error' && (
            <span className="inline-flex items-center gap-1.5 text-[12px] text-red-700">
              <CloudOff className="w-3.5 h-3.5" aria-hidden="true" />
              {t('home.actions.profileSaveFailed')}
              {showRetry && (
                <button
                  type="button"
                  data-testid="retry-sync"
                  onClick={onRetrySync}
                  className="underline underline-offset-2 hover:text-red-800"
                >
                  {t('home.actions.retrySync')}
                </button>
              )}
            </span>
          )}
          {/* A conflict is a CHOICE, not a retry: the other device's value is
              just as real as this one's, so the two paths are spelled out. A
              plain Retry is deliberately absent — it cannot unlock these keys
              (see the coordinator's lock rule) and offering it would look like
              a way out that silently does nothing.

              Driven by the QUESTION, never by the wording. `saveStatus` says
              what the last save did, and plenty of things move it while the
              disagreement stands: an unrelated clean save says 'saved' (and
              two seconds later 'idle'), a rejected answer says 'cloud-failed'.
              Every one of those used to take the only way out of the question
              off the screen and leave it unanswerable. The two can be true at
              once, and are shown at once.

              A question this build does not answer has no buttons: the
              message asks for a reload, here too when the status line has
              moved on to something else. */}
          {hasConflict && conflictHeldForNewerBuild && saveStatus !== 'conflict-newer-build' && (
            <span className="inline-flex items-center gap-1.5 text-[12px] text-amber-700" data-testid="conflict-newer-build">
              <CloudOff className="w-3.5 h-3.5" aria-hidden="true" />
              {t('home.actions.profileConflictNewerBuild')}
            </span>
          )}
          {hasConflict && !conflictHeldForNewerBuild && saveStatus !== 'conflict-several-typed' && (
            <span className="inline-flex items-center gap-1.5 text-[12px] text-amber-700">
              <CloudOff className="w-3.5 h-3.5" aria-hidden="true" />
              {t('home.actions.profileConflict')}
            </span>
          )}
          {hasConflict && !conflictHeldForNewerBuild && (
            <span className="inline-flex items-center gap-1.5 text-[12px] text-amber-700">
              <button
                type="button"
                data-testid="conflict-keep-mine"
                disabled={!refreshReady}
                onClick={() => onKeepMyChanges()}
                className="underline underline-offset-2 hover:text-amber-800"
              >
                {t('home.actions.conflictKeepMine')}
              </button>
              <button
                type="button"
                data-testid="conflict-use-cloud"
                disabled={!refreshReady}
                onClick={() => onUseCloudVersion()}
                className="underline underline-offset-2 hover:text-amber-800"
              >
                {t('home.actions.conflictUseCloud')}
              </button>
            </span>
          )}
        </div>
      </div>

      <div ref={room} data-testid="generate-bar"
        className="fixed inset-x-0 bottom-0 z-40 border-t border-black/[0.06] bg-white safe-bottom pt-2.5">
        <div className="mx-auto flex max-w-7xl flex-col items-stretch gap-1.5 px-4 sm:flex-row sm:items-center sm:justify-between sm:gap-6 sm:px-6 lg:px-8 [@media(max-height:30rem)]:flex-row [@media(max-height:30rem)]:items-center">
          <div className="min-w-0 flex-1 text-xs text-gray-600">
            <p id="profile-save-status" role="status" aria-live="polite" tabIndex={-1} className="rounded outline-none focus:ring-2 focus:ring-indigo-500/40">
              {barLine()}
            </p>
          </div>
          <button
            type="button"
            disabled={!canSubmit}
            data-testid="generate-matches"
            aria-describedby={canSubmit ? undefined : 'profile-save-status'}
            onClick={onSubmit}
            className="group inline-flex min-h-12 shrink-0 items-center justify-center gap-2.5 px-8 text-[15px] font-semibold text-white bg-indigo-600 rounded-full hover:bg-indigo-700 transition-all duration-300 disabled:opacity-40 disabled:cursor-not-allowed shadow-[0_2px_12px_rgba(79,70,229,0.25)] hover:shadow-[0_4px_20px_rgba(79,70,229,0.35)]"
          >
            <Sparkles className="w-4 h-4 group-hover:rotate-12 transition-transform duration-300" />
            {t(isSubmitting ? 'home.actions.generating' : 'home.actions.generate')}
          </button>
        </div>
      </div>
    </>
  );
}
