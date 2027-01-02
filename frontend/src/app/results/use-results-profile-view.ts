'use client';

import { useCallback, useReducer, useRef, useState } from 'react';
import { captureOwnerToken, isOwnerTokenValid, readUserScopedRaw } from '@/lib/identity-owner';
import {
  commitProfileAction,
  makeProfileViewSnapshot,
  withRenderedProfile,
  type ProfileHydration,
  type ProfileKey,
  readProfileView,
  RESULTS_WRITER,
  type ProfileViewSnapshot,
} from '@/lib/profile-sync';
import { migrateProfile, type LegacyProfileShape } from '@/lib/profile-compat';
import type { ProfileData } from '@/lib/types';
import { STORAGE_KEYS } from '@/lib/storage-keys';
import { profileActionKey } from '@/lib/use-profile-action';

/** The document this page renders and the snapshot a write from it carries,
 *  accepted together in one step. Kept as one value on purpose: a separately
 *  refreshed ref beside a separately derived profile is two states that
 *  drift, and the drift is invisible — the toggle would then send a flip the
 *  person made against values they were never shown. */
export interface AcceptedProfileView {
  profile: ProfileData | null;
  view: ProfileViewSnapshot | null;
}

const EMPTY: AcceptedProfileView = { profile: null, view: null };

export function useAcceptedProfileView(): {
  accepted: AcceptedProfileView;
  /** Re-read storage and publish both halves together. */
  accept: () => void;
  acceptHydration: (loaded: ProfileHydration) => void;
  /** Publish nothing, synchronously. Call this IN the identity transition,
   *  not from an effect keyed on the generation: an effect runs after paint
   *  and leaves the previous account's document on screen — and its view
   *  actionable — for a full render. */
  clear: () => void;
} {
  const [accepted, dispatch] = useReducer(
    (_prev: AcceptedProfileView, next: AcceptedProfileView) => next,
    EMPTY,
  );
  const hydrated = useRef<{ key: string | null; token: ProfileHydration['token'] } | null>(null);
  const acceptHydration = useCallback((loaded: ProfileHydration) => {
    if (loaded.quarantineFailed || loaded.conflictKeys.length || loaded.conflicts.length
      || !isOwnerTokenValid(loaded.token, loaded.token.uid)) return;
    const profile = migrateProfile(loaded.profile);
    const view = profile ? makeProfileViewSnapshot({ baseProfile: loaded.baseProfile,
      renderedProfile: profile, revision: loaded.revision, token: loaded.token,
      identityGeneration: loaded.token.epoch, source: 'hydration' }) : null;
    hydrated.current = { key: profileActionKey(profile), token: loaded.token };
    dispatch({ profile: view?.renderedProfile ?? null, view });
  }, []);
  const accept = useCallback(() => {
    // Hydrate already accepted the candidate AND baseline atomically. Its raw
    // mirror notification must not replace that candidate with an envelope-only
    // view that omits not-yet-staged journal edits.
    const current = hydrated.current;
    if (current && isOwnerTokenValid(current.token, current.token.uid)) {
      try {
        const raw = readUserScopedRaw(STORAGE_KEYS.PROFILE);
        if (profileActionKey(migrateProfile(raw ? JSON.parse(raw) as LegacyProfileShape : null)) === current.key) return;
      } catch { /* fall through to the coordinator's safe view */ }
    }
    hydrated.current = null;
    // ONE read; both halves come out of it.
    const view = readProfileView(captureOwnerToken());
    const profile = view ? migrateProfile(view.renderedProfile) : null;
    const projected = view && profile ? withRenderedProfile(view, profile) : null;
    dispatch({ profile: projected?.renderedProfile ?? null, view: projected });
  }, []);
  const clear = useCallback(() => { hydrated.current = null; dispatch(EMPTY); }, []);
  return { accepted, accept, acceptHydration, clear };
}

/** An edit that did not take effect, kept WITH the view it was made against.
 *  Storing only the new value would let Retry re-run one identity's click
 *  against whatever view has been accepted since — including another's. */
interface FailedEdit {
  view: ProfileViewSnapshot;
  changes: Partial<ProfileData>;
  conflict: boolean;
}

/** Saves a profile field or two from this page. One hook per control, so a
 *  failure shows beside the control it belongs to. */
export function useResultsProfileEdit(
  view: ProfileViewSnapshot | null,
  /** Runs only when the change actually took effect. */
  onApplied?: () => void,
): {
  busy: boolean;
  failed: boolean;
  /** Another device changed the same fields. Trying again cannot help: the
   *  profile form asks which version to keep. */
  conflict: boolean;
  save: (changes: Partial<ProfileData>) => void;
  retry: () => void;
  clear: () => void;
} {
  const [failure, setFailure] = useState<FailedEdit | null>(null);
  const [busy, setBusy] = useState(false);
  // Every attempt gets an id, and only the CURRENT one may touch state.
  //
  // A plain in-flight boolean is not enough. When the identity switches
  // mid-flight, the old attempt is still running: without an id it would come
  // back and set a failure the new owner never caused, call onApplied and
  // throw away their match set, and release the busy guard the new owner's
  // own attempt is holding — while the boolean, still true, locked the new
  // owner out until the old request finished. Bumping the sequence abandons
  // the old attempt outright and frees the control immediately.
  const opSeqRef = useRef(0);
  const activeOpRef = useRef<number | null>(null);

  const apply = useCallback(async (against: ProfileViewSnapshot | null, changes: Partial<ProfileData>) => {
    // No accepted view means this page cannot say what the change was made
    // against. Fail closed rather than borrow the current revision.
    // A second click while one is in flight is the same click twice.
    if (!against || activeOpRef.current !== null) return;
    opSeqRef.current += 1;
    const op = opSeqRef.current;
    activeOpRef.current = op;
    setBusy(true);
    setFailure(null);
    try {
      // ONLY the changed keys. This page holds a snapshot that may be older
      // than the profile the user edited on another device — under the old
      // blind full-row write, flipping the cross-school toggle re-uploaded
      // that whole stale snapshot and undid, among other things, a résumé
      // they had removed.
      //
      // AWAITED. Durability is NOT success: a durably recorded operation still
      // comes back conflict / abandoned / device-failed, and the control says
      // so beside it.
      const outcome = await commitProfileAction({
        keys: Object.keys(changes) as ProfileKey[],
        view: against,
        desiredAfter: { ...against.renderedProfile, ...changes } as ProfileData,
        writer: RESULTS_WRITER,
      }).catch(() => null);
      if (activeOpRef.current !== op) return; // abandoned; someone else owns the UI
      const status = outcome?.durable ? outcome.result?.status : undefined;
      const landed = status === 'saved' || status === 'already-saved'
        || status === 'local-only' || status === 'staged-local';
      if (!landed) {
        setFailure({ view: against, changes, conflict: status === 'conflict' });
        return;
      }
      onApplied?.();
    } finally {
      // Only this attempt's own guard. An abandoned attempt releasing the
      // flag would unlock a control the CURRENT attempt is still using.
      if (activeOpRef.current === op) {
        activeOpRef.current = null;
        setBusy(false);
      }
    }
  }, [onApplied]);

  const save = useCallback((changes: Partial<ProfileData>) => { void apply(view, changes); }, [apply, view]);
  const retry = useCallback(() => {
    // The ORIGINAL view, never whatever is current: a retry is the same click
    // again. If its owner has moved on the coordinator refuses it outright
    // instead of re-aiming it at the new one.
    if (failure) void apply(failure.view, failure.changes);
  }, [apply, failure]);
  const clear = useCallback(() => {
    opSeqRef.current += 1;   // every outstanding attempt is now abandoned
    activeOpRef.current = null; // and the control is free for the new owner
    setFailure(null);
    setBusy(false);
  }, []);

  return { busy, failed: failure !== null, conflict: failure?.conflict ?? false, save, retry, clear };
}
