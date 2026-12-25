'use client';

import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { captureOwnerToken, isOwnerTokenValid, onLocalOwnerStateChange, type OwnerToken } from './identity-owner';
import { hydrateProfile, makeProfileViewSnapshot, type ProfileHydration } from './profile-sync';
import type { LoadedProfile } from './supabase';
import type { ProfileData } from './types';
import { migrateProfile } from './profile-compat';
import { timeOut } from './error-reporting';

/** A read/reconcile receipt, not an assertion of continuously current cloud data. */
export type ProfileActionReceipt = {
  checkId: number;
  owner: OwnerToken;
  revision: number;
  source: LoadedProfile['source'];
  profile: ProfileData | null;
};
export type ProfileRefreshState = {
  status: 'checking' | 'ready' | 'failed' | 'local-only' | 'conflict' | 'offline';
  refresh: () => Promise<boolean>;
  checkForAction?: () => Promise<ProfileActionReceipt | null>;
};
export const PROFILE_REFRESH_DEADLINE_MS = 15_000;
export const PROFILE_REFRESH_INTERVAL_MS = 60_000;

// Browser-reported offline is a hard pause; online still requires a fresh read.
function connectionSnapshot(): boolean {
  return typeof navigator === 'undefined' || navigator.onLine !== false;
}
function subscribeConnection(changed: () => void): () => void {
  window.addEventListener('online', changed);
  window.addEventListener('offline', changed);
  return () => { window.removeEventListener('online', changed); window.removeEventListener('offline', changed); };
}
const serverConnection = () => true;

function ownerSnapshot(): string {
  const token = captureOwnerToken();
  return JSON.stringify([token.uid, token.epoch, token.generation, isOwnerTokenValid(token, token.uid)]);
}
function subscribeOwner(changed: () => void): () => void {
  const unsubscribe = onLocalOwnerStateChange(changed);
  window.addEventListener('storage', changed);
  return () => { unsubscribe(); window.removeEventListener('storage', changed); };
}
const serverOwner = () => 'server';

/** Read/reconcile only: local pending edits/conflicts stay owned by the existing
 * coordinator. A host shares this status with its children, rather than mounting
 * a second refresher. Disabled is unverified (checking), never a fresh receipt. */
export function useProfileRefresh(enabled: boolean, onAccepted?: (loaded: ProfileHydration) => void): ProfileRefreshState {
  const acceptedRef = useRef(onAccepted);
  useLayoutEffect(() => { acceptedRef.current = onAccepted; }, [onAccepted]);
  const checkSequence = useRef(0);
  const owner = useSyncExternalStore(subscribeOwner, ownerSnapshot, serverOwner);
  const connected = useSyncExternalStore(subscribeConnection, connectionSnapshot, serverConnection);
  const [state, setState] = useState<{ owner: string; enabled: boolean; status: ProfileRefreshState['status'] }>({ owner, enabled, status: 'checking' });
  // A new enabled period is unverified even before its passive effect runs.
  // Otherwise consumers could observe the previous period's ready receipt.
  if (state.enabled !== enabled) setState({ owner, enabled, status: 'checking' });
  type Attempt = { controller: AbortController; promise: Promise<ProfileActionReceipt | null>; ready: Promise<boolean> };
  const runner = useRef<(() => Attempt | null) | null>(null);
  const refresh = useCallback(() => runner.current?.()?.ready ?? Promise.resolve(false), []);
  const checkForAction = useCallback(() => runner.current?.()?.promise ?? Promise.resolve(null), []);

  useEffect(() => {
    if (!enabled) { runner.current = null; return; }
    let disposed = false;
    let attempt: Attempt | null = null;
    let nextRead: ReturnType<typeof setTimeout> | null = null;
    let status: ProfileRefreshState['status'] = 'checking';
    const current = () => !disposed && ownerSnapshot() === owner;
    const foreground = () => document.visibilityState === 'visible' && connectionSnapshot();
    const canAutoRead = () => {
      const token = captureOwnerToken();
      return current() && foreground() && isOwnerTokenValid(token, token.uid);
    };
    const stopTimer = () => {
      if (nextRead !== null) clearTimeout(nextRead);
      nextRead = null;
    };
    const publish = (next: ProfileRefreshState['status']) => {
      status = next;
      setState({ owner, enabled: true, status: next });
    };
    const pauseOffline = () => {
      stopTimer();
      // Retire before aborting: a cancelled read must not replace offline with
      // failed or accept a late hydration/mirror result after reconnection.
      const previous = attempt; attempt = null;
      previous?.controller.abort();
      if (current()) publish('offline');
    };
    const schedule = () => {
      stopTimer();
      if (!canAutoRead()) return;
      nextRead = setTimeout(() => {
        nextRead = null;
        void run(false);
      }, PROFILE_REFRESH_INTERVAL_MS);
    };
    // Initial/explicit checks block actions. Automatic checks preserve an
    // already usable state until their real result changes or rejects it.
    const run = (blocking = true): Attempt | null => {
      if (!current()) return null;
      if (!connectionSnapshot()) { pauseOffline(); return null; }
      if (!blocking && !canAutoRead()) return null;
      stopTimer();
      if (attempt && !attempt.controller.signal.aborted) {
        // Joining a quiet read must not borrow the previous ready receipt.
        if (blocking && status !== 'checking') publish('checking');
        return attempt;
      }
      const controller = new AbortController();
      const record: Attempt = { controller, promise: Promise.resolve(null), ready: Promise.resolve(false) };
      const checkId = ++checkSequence.current;
      attempt = record;
      if (blocking || (status !== 'ready' && status !== 'local-only')) publish('checking');
      const timer = setTimeout(() => timeOut(controller), PROFILE_REFRESH_DEADLINE_MS);
      record.promise = Promise.resolve().then(async () => {
        try {
          const hydrated = await hydrateProfile(controller.signal);
          // Every consumer and the action receipt must see the same projection.
          // The coordinator owns the exact original baseline and local mirror.
          const loaded: ProfileHydration = { ...hydrated, profile: migrateProfile(hydrated.profile) };
          if (!current() || !connectionSnapshot() || attempt !== record || controller.signal.aborted || !isOwnerTokenValid(loaded.token, loaded.token.uid)) return null;
          const nextStatus: ProfileRefreshState['status'] = loaded.quarantineFailed ? 'failed'
            : loaded.conflictKeys.length || loaded.conflicts.length ? 'conflict'
              : loaded.source === 'local-only' ? 'local-only' : 'ready';
          publish(nextStatus);
          if (nextStatus !== 'ready' && nextStatus !== 'local-only') return null;
          // Freeze an independent copy before a host receives the hydration.
          // The candidate includes local pending edits; a fresh raw/envelope
          // read here could pair a different document with this revision.
          const view = loaded.profile ? makeProfileViewSnapshot({ baseProfile: loaded.baseProfile,
            renderedProfile: loaded.profile, revision: loaded.revision, token: loaded.token,
            identityGeneration: loaded.token.epoch, source: 'hydration' }) : null;
          const receipt: ProfileActionReceipt = Object.freeze({ checkId,
            owner: Object.freeze({ ...loaded.token }), revision: loaded.revision,
            source: loaded.source, profile: view?.renderedProfile ?? null });
          acceptedRef.current?.(loaded);
          if (!current() || !connectionSnapshot() || controller.signal.aborted || !isOwnerTokenValid(receipt.owner, receipt.owner.uid)) return null;
          return receipt;
        } catch {
          if (current() && attempt === record) publish('failed');
          return null;
        } finally {
          clearTimeout(timer);
          if (attempt === record) {
            attempt = null;
            // No interval overlap or catch-up burst: count from completion.
            if (current()) schedule();
          }
        }
      });
      record.ready = record.promise.then((receipt) => receipt !== null);
      return record;
    };
    runner.current = run;
    const recheck = () => {
      if (!connectionSnapshot()) { pauseOffline(); return; }
      // Reconnection is not evidence that the previous source is current.
      if (status === 'offline') publish('checking');
      if (foreground()) void run(status === 'checking');
      else stopTimer();
    };
    window.addEventListener('focus', recheck);
    window.addEventListener('online', recheck);
    window.addEventListener('offline', recheck);
    document.addEventListener('visibilitychange', recheck);
    void run();
    return () => {
      disposed = true;
      if (runner.current === run) runner.current = null;
      stopTimer();
      attempt?.controller.abort();
      window.removeEventListener('focus', recheck);
      window.removeEventListener('online', recheck);
      window.removeEventListener('offline', recheck);
      document.removeEventListener('visibilitychange', recheck);
    };
  }, [enabled, owner]);

  return { status: enabled && !connected ? 'offline'
    : enabled && state.enabled === enabled && state.owner === owner ? state.status : 'checking', refresh, checkForAction };
}
