'use client';

import { profileInputMessage } from '@/lib/profile-input';

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  ApiError,
  getMatchView,
  type MatchViewRequestState,
} from '@/lib/api';
import { trackOnce } from '@/lib/analytics';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { captureOwnerToken, isOwnerTokenValid, type OwnerToken } from '@/lib/identity-owner';
import { resultRequestKey, sessionBelongsToOwner, type ResultCursorState, type ResultSession } from '@/lib/result-session';
import {
  clearMatchCache,
  isTrustedMatchViewPage,
  writeMatchCache,
} from '@/lib/match-cache';
import { hashProfile } from '@/lib/match-utils';
import type { MatchesResponse, ProfileData } from '@/lib/types';
import type { TFunc } from './types';

const MATCH_VIEW_PAGE_SIZE = 50;
/** How long the refine gets to answer before a rule-ranked list is fetched to
 *  fill the wait: long enough that a warm server snapshot never triggers the
 *  extra ranking. */
const INTERIM_PAINT_AFTER_MS = 600;
/** The same for a profile this page has had no refined list for. The model has
 *  very likely not read it, so the student would only wait. */
const FIRST_INTERIM_PAINT_AFTER_MS = 150;
/** Deepest page a return ticket may walk back to when its saved cursors were
 *  bound to star/dismiss sets that have since changed. Each hop is a full
 *  request on a route limited to 60 a minute; past this the student gets
 *  page one and the notice instead. */
const MAX_REBUILT_PAGE = 10;
/** How long a cross-school first page loads before the page says why it is
 *  slow. A warm snapshot answers well inside this, so it never flashes. */
const CROSS_SCHOOL_HINT_AFTER_MS = 1500;

interface UseResultsDataResult {
  data: MatchesResponse | null;
  setData: React.Dispatch<React.SetStateAction<MatchesResponse | null>>;
  loading: boolean;
  error: string | null;
  /** Retain the structured failure for recovery actions; never render the code. */
  errorCode: string | null;
  showSlowHint: boolean;
  /** A cross-school first page has been loading past CROSS_SCHOOL_HINT_AFTER_MS. */
  showCrossSchoolHint: boolean;
  paginationReady: boolean;
  /** A rule-ranked list is on screen and the model is still reading. */
  refining: boolean;
  /** The refined list is here and waits: the student was already using the
   *  list on screen. showRefined puts it there. */
  refinedWaiting: boolean;
  showRefined: () => void;
  /** The list on screen came back from a refine that succeeded. Not the same
   *  question as "the student asked for one": the interim rule list and a
   *  failed refine both leave this false, and the AI badge is a claim about
   *  the list, not about the toggle. */
  refined: boolean;
  /** The refine failed but a rule-ranked list is on screen. Deliberately not
   *  `error`: the page hides the list whenever `error` is set, and hiding a
   *  list that loaded because an enhancement to it did not is worse than what
   *  the student had before the enhancement existed. */
  refineFailed: boolean;
}

interface CursorState {
  requestKey: string;
  ownerKey: string;
  byPage: Map<number, string | null>;
  /** The refine failed, so this list and its later pages are the rules' own. */
  rulesOnly?: boolean;
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}

/** Scrolled this far, the student is reading the list. */
const READING_PX = 80;

/** Same rows under the same labels: nothing would move. */
function sameList(a: MatchesResponse, b: MatchesResponse): boolean {
  const rows = (list: MatchesResponse) => list.results.map((row) => `${row.opportunity_id} ${row.bucket}`).join('\n');
  return rows(a) === rows(b);
}

function isCompleteView(result: MatchesResponse): boolean {
  // One shared validator — see isTrustedMatchViewPage. The view-specific
  // fields below are the only thing this surface adds.
  return isTrustedMatchViewPage(result)
    && typeof result.filtered_total === 'number'
    && !!result.view_counts
    && typeof result.view_start === 'number';
}

/** One exact server-side results page.
 *
 * The cursor map is page-local and generation-bound. Changing any profile or
 * view predicate creates a fresh request key, drops every old cursor and starts
 * at page one. AbortController stops obsolete browser requests instead of only
 * suppressing their React state updates.
 */
export function useResultsData(
  profile: ProfileData | null,
  semanticRerank: boolean,
  view: MatchViewRequestState,
  page: number,
  t: TFunc,
  /** False while the AI-refine preference is still unreadable. See requestKey. */
  preferenceSettled: boolean,
  /**
   * Called once when a dead cursor is dropped, so the page owner can return to
   * page 1. Optional: a caller that never paginates has nothing to reset.
   */
  onCursorReset?: () => void,
  navigation?: { owner?: OwnerToken | null; restore: ResultSession | null; onValidated: (state: ResultCursorState, owner: OwnerToken) => void },
): UseResultsDataResult {
  // The real host supplies the owner of its accepted profile view. A new
  // generation cannot authorize an old profile just by re-capturing identity.
  // Legacy standalone callers retain their current-token behaviour.
  const acceptedOwner = navigation?.owner === undefined ? captureOwnerToken() : navigation.owner;
  const acceptedOwnerKey = acceptedOwner ? JSON.stringify([acceptedOwner.uid, acceptedOwner.epoch, acceptedOwner.generation]) : '';
  const acceptedOwnerRef = useRef(acceptedOwner);
  useLayoutEffect(() => { acceptedOwnerRef.current = acceptedOwner; }, [acceptedOwner]);
  const [data, setData] = useState<MatchesResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [showSlowHint, setShowSlowHint] = useState(false);
  const [showCrossSchoolHint, setShowCrossSchoolHint] = useState(false);
  const [paginationReady, setPaginationReady] = useState(false);
  const [refining, setRefining] = useState(false);
  const [refined, setRefined] = useState(false);
  const [refineFailed, setRefineFailed] = useState(false);
  const [refinedWaiting, setRefinedWaiting] = useState(false);
  const waitingRef = useRef<(() => void) | null>(null);
  const showRefined = useCallback(() => {
    const show = waitingRef.current;
    waitingRef.current = null;
    setRefinedWaiting(false);
    show?.();
  }, []);
  const refinedProfileRef = useRef('');
  // Whether the student has touched the page since the quick list painted.
  const touchedRef = useRef(false);
  useEffect(() => {
    if (!refining) return;
    touchedRef.current = false;
    const from = window.scrollY;
    const touch = () => { touchedRef.current = true; };
    const scroll = () => { if (Math.abs(window.scrollY - from) > READING_PX) touch(); };
    window.addEventListener('pointerdown', touch);
    window.addEventListener('keydown', touch);
    window.addEventListener('scroll', scroll, { passive: true });
    return () => {
      window.removeEventListener('pointerdown', touch);
      window.removeEventListener('keydown', touch);
      window.removeEventListener('scroll', scroll);
    };
  }, [refining]);
  // Empty until the AI-refine preference is readable, which suppresses the
  // fetch below. `semanticRerank` is part of this key, and local ownership is
  // established asynchronously, so firing before it settles sends one request
  // under the wrong answer and a second one the moment the right answer
  // arrives — two full rankings per page load, server-side, for one page.
  const requestKey = useMemo(
    () => profile && preferenceSettled
      ? resultRequestKey(profile, semanticRerank, view)
      : '',
    [profile, preferenceSettled, semanticRerank, view],
  );
  // Network validation can finish before React commits the cards. Keep its
  // receipt attached to the exact response, then publish after the loading
  // layout has been replaced; animation frames alone are not a commit fence.
  const pendingCommitRef = useRef<{
    response: MatchesResponse;
    state: ResultCursorState;
    owner: ReturnType<typeof captureOwnerToken>;
    interim?: boolean;
  } | null>(null);
  const navigationRef = useRef(navigation);
  useLayoutEffect(() => { navigationRef.current = navigation; }, [navigation]);
  const cursorsRef = useRef<CursorState>({
    requestKey: '', ownerKey: '',
    byPage: new Map([[1, null]]),
  });
  useLayoutEffect(() => {
    const pending = pendingCommitRef.current;
    if (!pending || loading || error || (!paginationReady && !pending.interim) || pending.response !== data
      || pending.state.requestKey !== requestKey || pending.state.page !== page
      || !isOwnerTokenValid(pending.owner, pending.owner.uid)) return;
    pendingCommitRef.current = null;
    navigationRef.current?.onValidated(pending.state, pending.owner);
  }, [data, error, loading, page, paginationReady, requestKey]);
  // What the request is BUILT from, held at latest and never reacted to.
  // requestKey above is the content identity of these two, so listing them as
  // deps of the fetch below adds only their object identity — and that churns
  // while the page hydrates. Measured on production 2026-08-30, every /results
  // load sent five byte-identical POST /api/matches/view, four aborted within
  // 200ms. The abort is client-side: the server had begun ranking the full
  // corpus for each one.
  //
  // This makes hashProfile's coverage load-bearing, which it was not while the
  // object itself was a dep: a scored field the hash omits now means editing it
  // silently keeps the old ranking. Audited 2026-08-30 — toProfileRequest also
  // sends name, the three profile URLs and each skill's source/confirmed, none
  // of which the hash covers and none of which src/matcher reads (source and
  // confirmed reach only cold_email, via claimable_skill_levels).
  const payloadRef = useRef({ profile, view });
  useLayoutEffect(() => { payloadRef.current = { profile, view }; }, [profile, view]);

  useEffect(() => {
    if (!loading) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- reset the slow hint as soon as the active request finishes
      setShowSlowHint(false);
      return;
    }
    const timer = setTimeout(() => setShowSlowHint(true), 8000);
    return () => clearTimeout(timer);
  }, [loading]);

  // The same switch toProfileRequest reads, so the hint names only a request
  // that really searches every school. A new request restarts the delay.
  const crossSchoolFirstPage = page === 1 && !!requestKey
    && RELEASE_SCOPE.crossSchoolMatching && !!profile?.include_cross_school;
  useEffect(() => {
    if (!loading || !crossSchoolFirstPage) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- drop the hint as soon as the cross-school request settles
      setShowCrossSchoolHint(false);
      return;
    }
    const timer = setTimeout(() => setShowCrossSchoolHint(true), CROSS_SCHOOL_HINT_AFTER_MS);
    return () => clearTimeout(timer);
  }, [loading, crossSchoolFirstPage, requestKey]);

  useEffect(() => {
    // requestKey is '' whenever profile is null, so this covers both.
    const requestOwner = acceptedOwnerRef.current;
    if (!requestKey || !requestOwner || !isOwnerTokenValid(requestOwner, requestOwner.uid)) return;
    const { profile: reqProfile, view: reqView } = payloadRef.current;
    if (!reqProfile) return;
    if (cursorsRef.current.requestKey !== requestKey || cursorsRef.current.ownerKey !== acceptedOwnerKey) {
      const saved = navigationRef.current?.restore;
      const mayRestore = saved && saved.requestKey === requestKey
        && sessionBelongsToOwner(saved, requestOwner);
      cursorsRef.current = {
        requestKey, ownerKey: acceptedOwnerKey,
        byPage: new Map(mayRestore ? saved.cursors : [[1, null]]),
      };
    }
    const cursor = cursorsRef.current.byPage.get(page);
    const ticket = navigationRef.current?.restore;
    const rebuild = page > 1 && !cursor && page <= MAX_REBUILT_PAGE && !!ticket
      && ticket.requestKey === requestKey && ticket.page === page && sessionBelongsToOwner(ticket, requestOwner);
    if (page > 1 && !cursor && !rebuild) {
      // Every reachable page must have been minted by the preceding response.
      // Showing the previous page under a new page number would be a silent
      // duplicate, so fail closed if parent state ever gets ahead of the
      // cursor chain.
      setData(null);
      setLoading(false);
      if (navigationRef.current && onCursorReset) {
        onCursorReset();
        return;
      }
      setError(t('results.loadFailed'));
      setErrorCode(null);
      setPaginationReady(false);
      return;
    }

    // With no interests, or for a student who wants a wide mix, the server has
    // nothing to ask the model and answers with the rules' own list.
    const refine = semanticRerank && !cursorsRef.current.rulesOnly
      && !!reqProfile.research_interests?.trim() && !reqProfile.exploring;
    const controller = new AbortController();
    let active = true;
    const cacheKey = requestKey;
    // Captured at the moment this request STARTS, not re-captured just
    // before the write below — a stale caller (identity moved on during
    // the network round-trip) must not write this response into a
    // different account's cache slot.
    const cacheToken = requestOwner;
    // Painting is gated on the same token: `active` flips only in this
    // effect's cleanup, one commit after the account changed, so a response
    // landing in that gap would put the previous account's ranked list on
    // the next account's screen. The cache write below is NOT gated here:
    // the cache layer itself refuses a write whose token's epoch has moved
    // on, so a late response never reaches another account's slot, and a
    // second gate would only hide that contract.
    const painting = () => active && isOwnerTokenValid(cacheToken, cacheToken.uid);

    /* eslint-disable react-hooks/set-state-in-effect -- page/profile/view changes intentionally enter a new request state */
    setLoading(true);
    setError(null);
    setErrorCode(null);
    setPaginationReady(false);
    setRefining(false);
    setRefined(false);
    setRefineFailed(false);
    setRefinedWaiting(false);
    waitingRef.current = null;
    // Nothing reaches the page until THIS request cycle produces it. The
    // stored page is good for seven days; a listing closes in one. Painting it
    // first put a live Apply link, a pay badge, a deadline countdown and the
    // Draft/Tailor actions on rows the server may already be refusing — and
    // Apply is a raw external link with no server action in front of it to
    // catch the difference, so the student learns about it from the dead form.
    //
    // The cache is still WRITTEN below, and still read elsewhere: Header asks
    // whether one exists to decide where "Find Matches" goes, and Compare
    // reads its matcher_version to keep two generations off one screen. What
    // is gone is only the paint — this hook no longer reads it.
    if (page === 1) setData(null);
    /* eslint-enable react-hooks/set-state-in-effect */
    // A refine that fails AFTER the interim rule list painted keeps that list
    // rather than replacing it with an error: the interim came from this same
    // request cycle, so unlike the cache it cannot be a stale generation.
    let interim: MatchesResponse | null = null;

    (async () => {
      // The funnel event below fires after the request settles; it belongs to
      // the account this request was issued for.
      const owner = requestOwner;
      let requestSettled = false;

      try {
        // Mint this view's cursors page by page; nothing walked through is
        // painted. A list that no longer reaches the saved page resets to
        // page one with notice, the same as a dead cursor.
        for (let hop = 1; rebuild && hop < page; hop += 1) {
          const walked = await getMatchView(reqProfile, reqView, {
            cursor: cursorsRef.current.byPage.get(hop) ?? null,
            pageSize: MATCH_VIEW_PAGE_SIZE,
            llm: refine,
            signal: controller.signal,
          });
          if (!painting()) return;
          if (!isCompleteView(walked)) {
            clearMatchCache(cacheToken);
            throw new ApiError(502, 'MATCH_CONTRACT_MISMATCH', 'Match results need to be refreshed. Please retry.', true);
          }
          if (!walked.has_more || !walked.next_cursor) {
            cursorsRef.current.byPage = new Map([[1, null]]);
            onCursorReset?.();
            return;
          }
          cursorsRef.current.byPage.set(hop + 1, walked.next_cursor);
        }
        const request = getMatchView(reqProfile, reqView, {
          cursor: cursorsRef.current.byPage.get(page) ?? null,
          pageSize: MATCH_VIEW_PAGE_SIZE,
          llm: refine,
          signal: controller.signal,
        });
        const markSettled = () => { requestSettled = true; };
        request.then(markSettled, markSettled);

        // A first-ever refined page waits seven to nine seconds for the model.
        // Ask for the rule ranking on its own as well: it is a real, complete
        // answer, and it puts a list on screen in the meantime.
        //
        // Only when the refine is actually slow, though. A warm server snapshot
        // answers in a fraction of INTERIM_PAINT_AFTER_MS, and firing a second
        // full ranking behind a request that already returned would spend real
        // server time to save nothing — the failure mode that once took the E2E
        // job from seven minutes to past its timeout. So the refine goes out
        // first and the interim only follows if it is still outstanding.
        //
        // Skipped past page one, where the refined snapshot owns the cursor
        // chain. Deliberately NOT skipped for a cache hit any more: the cache
        // no longer paints, so a stored page is no longer something the
        // student is waiting in front of — it is nothing on screen, and the
        // interim is the only thing that can fill that wait honestly.
        if (refine && page === 1) {
          // Race, don't sleep. Awaiting the timer outright would delay every
          // warm load by the full interval as well — the timer exists for the
          // cold case only — and would leave a live timer plus this whole
          // closure alive for that long after an unmount, which is enough
          // memory pressure to take a test worker down.
          let timer: ReturnType<typeof setTimeout> | undefined;
          await Promise.race([
            request.then(() => undefined, () => undefined),
            new Promise<void>((resolve) => {
              timer = setTimeout(resolve, refinedProfileRef.current === hashProfile(reqProfile)
                ? INTERIM_PAINT_AFTER_MS : FIRST_INTERIM_PAINT_AFTER_MS);
            }),
          ]);
          clearTimeout(timer);
          if (!painting()) return;
          if (!requestSettled) {
            try {
              const ruleOnly = await getMatchView(reqProfile, reqView, {
                cursor: null,
                pageSize: MATCH_VIEW_PAGE_SIZE,
                llm: false,
                signal: controller.signal,
              });
              // Re-check: the refine can land while the interim is in flight,
              // and the refined list must never be overwritten by the rule one.
              if (painting() && !requestSettled && isCompleteView(ruleOnly)) {
                setData(ruleOnly);
                setLoading(false);
                setRefining(true);
                interim = ruleOnly;
                // A complete page of this request cycle, so its cards' writing
                // actions are live. Its cursor belongs to the rule snapshot,
                // not the refined chain, so none is published.
                pendingCommitRef.current = {
                  response: ruleOnly,
                  state: { requestKey, page, cursors: [[1, null]] },
                  owner: cacheToken,
                  interim: true,
                };
              }
            } catch {
              // An optimization the student never asked for. Say nothing and
              // let the real request below report whatever is actually wrong.
            }
          }
        }

        const result = await request;
        if (!active) return;
        if (!isCompleteView(result)) {
          // Drop any stored page too: whatever made this response unshowable
          // (an old contract, a row without truth) is at least as likely to be
          // sitting in the cache written by an earlier response.
          clearMatchCache(cacheToken);
          throw new ApiError(
            502,
            'MATCH_CONTRACT_MISMATCH',
            'Match results need to be refreshed. Please retry.',
            true,
          );
        }
        if (page === 1) {
          writeMatchCache(cacheKey, semanticRerank, result, cacheToken);
        }
        // A generation switch can keep uid/epoch unchanged. The original
        // capability must authorize ALL visible state and cursor metadata,
        // not just the cache primitive or the response's card array.
        if (!painting()) return;
        if (refine) refinedProfileRef.current = hashProfile(reqProfile);
        const show = () => {
          if (!painting()) return;
          setData(result);
          // What the server says happened, not what this request asked for. The
          // two differ whenever the provider was unconfigured, the day's calls
          // were used up or the answer was unusable — and each of those still
          // returns a complete rule ranking, so nothing else in the response
          // distinguishes them.
          setRefined(result.ai_refined === true);
          if (result.has_more && result.next_cursor) {
            cursorsRef.current.byPage.set(page + 1, result.next_cursor);
          } else {
            cursorsRef.current.byPage.delete(page + 1);
          }
          setPaginationReady(true);
          pendingCommitRef.current = {
            response: result,
            state: { requestKey, page, cursors: [...cursorsRef.current.byPage.entries()] },
            owner: cacheToken,
          };
        };
        if (interim && touchedRef.current && !sameList(interim, result)) {
          // Rows must not move under a student who is reading them.
          waitingRef.current = show;
          setRefinedWaiting(true);
        } else {
          show();
        }
        trackOnce('matches_generated', {
          llm: semanticRerank,
          page,
          validated: true,
        }, owner);
      } catch (caught) {
        if (!painting() || isAbort(caught)) return;
        // A dead cursor is recoverable exactly once, and only from a later
        // page: the snapshot it points at is gone, so the fix is to drop it
        // and start over rather than surface an error the user cannot act on.
        // Guarded against looping — a page-1 request carries no cursor, so the
        // same code arriving there means something else is wrong and the
        // error is shown.
        if (
          caught instanceof ApiError
          && (caught.code === 'MATCH_CURSOR_INVALID' || caught.code === 'MATCH_CURSOR_EXPIRED')
          && page > 1
        ) {
          cursorsRef.current.byPage = new Map([[1, null]]);
          clearMatchCache(cacheToken);
          onCursorReset?.();
          return;
        }
        if (interim) {
          setRefineFailed(true);
          // The list on screen is the whole answer now, its next page included.
          const cursors = cursorsRef.current;
          cursors.rulesOnly = true;
          if (interim.has_more && interim.next_cursor) cursors.byPage.set(2, interim.next_cursor);
          setPaginationReady(true);
          pendingCommitRef.current = {
            response: interim,
            state: { requestKey, page, cursors: [...cursors.byPage.entries()] },
            owner: cacheToken,
          };
        } else {
          const code = caught instanceof ApiError || caught && typeof caught === 'object' && 'code' in caught && (caught.code === 'PROFILE_INPUT_LIMIT_EXCEEDED' || caught.code === 'PROFILE_INPUT_INVALID') ? caught.code : null;
          setErrorCode(typeof code === 'string' ? code : null);
          setError(
            profileInputMessage(caught, t) ?? (code === 'MATCH_TYPE_REQUIRED'
              ? t('home.validation.seekingRequired')
              : caught instanceof ApiError
                ? caught.message
                : t('results.loadFailed')),
          );
        }
      } finally {
        if (painting()) {
          setLoading(false);
          setRefining(false);
        }
      }
    })();

    return () => {
      active = false;
      if (pendingCommitRef.current?.owner === cacheToken) pendingCommitRef.current = null;
      controller.abort();
    };
    // onCursorReset is in the deps because the effect calls it: leaving it out
    // captures whichever instance existed at mount, which is the classic stale
    // closure. Callers pass a stable (useCallback) reference, so listing it
    // does not cause a refetch.
  }, [semanticRerank, page, requestKey, acceptedOwnerKey, t, onCursorReset]);

  return {
    data, setData, loading, error, errorCode, showSlowHint,
    // Not the bare state: it is reset in an effect, one render after the
    // request settles or stops being cross-school.
    showCrossSchoolHint: showCrossSchoolHint && loading && crossSchoolFirstPage,
    paginationReady, refining, refinedWaiting, showRefined, refined, refineFailed,
  };
}
