import {
  createClient,
  type Session,
  type SupabaseClient,
  type User,
} from '@supabase/supabase-js';

import {
  advanceOwnerEpoch,
  advanceOwnerEpochIfUnchanged,
  bumpAuthObservationRevision,
  captureOwnerToken,
  enqueuePrivateWrite,
  enterLocalOnlyMode,
  getAuthObservationRevision,
  isOwnerTokenValid,
  isTokenOwnerStillCurrent,
  isOwnerScopedLoadError,
  OwnerNotReadyError,
  OwnerScopedLoadError,
  OwnerMismatchError,
  readUserScopedEntry,
  readUserScopedRaw,
  syncLocalIdentityOwner,
  writeUserScopedRaw,
  type OwnerToken,
} from './identity-owner';
import { reportedFetch, timeOut } from './error-reporting';
import { RELEASE_SCOPE } from './release-scope';
import { runAttachmentRequest, assertAttachmentOwner, AttachmentRequestError, type AttachmentRequestOptions, type AttachmentRequestContext } from './attachment-request';
import { assertProfileReadActive, awaitProfileRead } from './profile-read-abort';
import type { ProfileReadObserver } from './profile-read-diagnostics';
import { forgetAiSignInDraft } from './ai-sign-in-draft';
import { forgetOrderReturn } from './order-return';
import { STORAGE_KEYS } from './storage-keys';
import { ContactEventError, ContactHistoryLoadError, contactRecord, contactTimestamp,
  snapshotContactEventInput, parseContactEvent, contactEventMatches, validContactTarget,
  snapshotContactCursor, contactEventBefore,
  type ContactEvent, type ContactEventInput, type ContactEventsCursor, type ContactEventsPage,
} from './contact-ledger';

import { ApplicationEventError, ApplicationHistoryLoadError, APPLICATION_EVENT_UUID,
  snapshotApplicationEventInput, parseApplicationEvent, applicationEventMatches, snapshotApplicationCursor, applicationEventBefore,
  type ApplicationEvent, type ApplicationEventInput, type ApplicationEventCursor, type ApplicationEventsPage,
} from './application-ledger';
import { readPendingApplicationAttempts } from './application-attempt-storage';
import { OUTCOME_NOTE_OUTCOMES, OutcomeNoteError, outcomeNoteBodyProblem,
  type OutcomeNote, type OutcomeNoteOutcome } from './outcome-notes';

export { OwnerMismatchError, OwnerNotReadyError } from './identity-owner';
export type { OwnerToken } from './identity-owner';

const SUPABASE_URL = process.env.NEXT_PUBLIC_SUPABASE_URL ?? '';
const SUPABASE_ANON_KEY = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? '';

// In production these MUST be set via Vercel env vars. We don't ship
// hardcoded fallbacks because (a) anyone cloning the repo would otherwise
// silently write to production, and (b) anon keys can be hammered with
// signInAnonymously() to flood the auth.users table.
//
// If the env vars are missing we still need a callable client so the rest
// of the app's optional-chained Supabase usage doesn't crash at import
// time — every method call is then a no-op that surfaces as 'local-only'
// storage status, which the StorageStatusBanner picks up.
const SUPABASE_CONFIGURED = Boolean(SUPABASE_URL && SUPABASE_ANON_KEY);

if (!SUPABASE_CONFIGURED && typeof window !== 'undefined') {
  console.warn(
    '[ofe] NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_ANON_KEY are not set; ' +
    'profile/favorites/interactions will only persist in localStorage.',
  );
}

// Nobody sees an analytics insert fail, nor the saved searches that every page
// reads. Any other request that fails leaves the visitor an error, or something
// that was not saved.
const reportingFetch: typeof fetch = (input, init) => {
  const isRead = ['GET', 'HEAD'].includes(init?.method ?? 'GET');
  const url = String(input);
  if (url.includes('/rest/v1/analytics_events') || (isRead && url.includes('/rest/v1/saved_searches'))) return fetch(input, init);
  // auth-js repeats a refresh for minutes while the page says "Loading", so its
  // first 5xx is reported; a connection lost there is usually a computer waking up.
  if (url.includes('/auth/v1/')) return reportedFetch(input, init, (status) => status === 0 && url.includes('refresh_token'));
  // postgrest-js repeats a read up to three times after a lost connection, a 503
  // or a 520, and numbers the repeats; only the last failure reaches the page.
  const isRepeated = isRead && url.includes('/rest/v1/') && new Headers(init?.headers).get('X-Retry-Count') !== '3';
  return reportedFetch(input, init, (status) => isRepeated && [0, 503, 520].includes(status));
};

export const supabase: SupabaseClient = createClient(
  SUPABASE_URL || 'http://localhost:54321',
  SUPABASE_ANON_KEY || 'public-anon-key-not-set',
  {
    auth: {
      persistSession: true,
      autoRefreshToken: true,
      storageKey: 'ofe_auth',
      // R65 P1 Flow A: flip on so the /auth/callback page can complete
      // the PKCE OTP exchange via exchangeCodeForSession(). The callback
      // page is the *only* place a magic-link URL is ever loaded — every
      // other page boots with no ?code= in the URL, so this flag is a
      // no-op there and won't trample the existing anon-session flow.
      detectSessionInUrl: true,
      // Explicit PKCE — supabase-js v2 default, but we lock it so a
      // future dependency bump can't silently swap us to implicit and
      // break the callback handler.
      flowType: 'pkce',
    },
    global: { fetch: reportingFetch },
  },
);

const FAV_FALLBACK_KEY = STORAGE_KEYS.FAVORITES_FALLBACK;

export type StorageStatus = 'synced' | 'local-only' | 'unknown';

let lastStorageStatus: StorageStatus = 'unknown';
let lastStorageError: string | null = null;
const storageListeners = new Set<() => void>();

function setStorageStatus(next: StorageStatus, error?: string | null) {
  if (lastStorageStatus === next && lastStorageError === (error ?? null)) return;
  lastStorageStatus = next;
  lastStorageError = error ?? null;
  storageListeners.forEach(fn => { try { fn(); } catch { /* ignore */ } });
}

export function getStorageStatus(): { status: StorageStatus; error: string | null } {
  return { status: lastStorageStatus, error: lastStorageError };
}

export function onStorageStatusChange(cb: () => void): () => void {
  storageListeners.add(cb);
  return () => { storageListeners.delete(cb); };
}

// Token-less, like readUserScopedRaw itself: every call site below already
// re-validated (or is explicitly asking "what does the CURRENT owner's
// fallback show", e.g. after its own token went stale) before reaching
// this — it reflects whichever identity is genuinely ready right now, not
// a specific captured token.
interface FavoriteSnapshot { ids: Set<string>; complete: boolean }

function readFavoriteQueue(): FavoriteSnapshot {
  const entry = readUserScopedEntry(FAV_FALLBACK_KEY);
  if (entry.status !== 'present') return { ids: new Set(), complete: entry.status === 'absent' };
  try {
    const ids: unknown = JSON.parse(entry.value);
    if (Array.isArray(ids) && ids.every(id => typeof id === 'string' && id.length > 0)) {
      return { ids: new Set(ids), complete: true };
    }
  } catch { /* An unreadable queue cannot establish a count. */ }
  return { ids: new Set(), complete: false };
}

function readFavFallback(): Set<string> { return readFavoriteQueue().ids; }

// `token` MUST be the SAME already-validated token the caller just checked
// via isOwnerTokenValid immediately before calling this — defense in depth
// so a future call site that forgets that check still cannot attribute a
// write to the wrong identity.
function writeFavFallback(set: Set<string>, token: OwnerToken): boolean {
  if (typeof window === 'undefined') return false;
  return writeUserScopedRaw(FAV_FALLBACK_KEY, JSON.stringify(Array.from(set)), token);
}

let anonSignInPromise: Promise<string | null> | null = null;

/**
 * Establishes (or confirms) the confirmed-local-only degrade: a real
 * null-owner window FIRST (advanceOwnerEpoch — a no-op if already null),
 * then the explicit local-only realm (enterLocalOnlyMode, which itself
 * refuses to clear a real prior account's data — see its own doc
 * comment). Status is marked 'local-only' ONLY when the realm is
 * CONFIRMED established, never merely attempted: an unconfirmed realm
 * (a real prior account's marker is sitting here, or storage threw) must
 * surface as 'unknown', not falsely announce local data as safe.
 */
/**
 * `sinceEpoch`, when given, gates the transition on `advanceOwnerEpochIfUnchanged`
 * instead of an unconditional `advanceOwnerEpoch(null)` — required at any call
 * site reached after an await (a late anon-sign-in failure): without it, a
 * live sign-in that completed WHILE this attempt was in flight would be
 * silently rolled back to a null owner by an abandoned attempt's own error
 * handling. Returns false (and touches nothing) when the epoch moved on
 * since `sinceEpoch` was captured — the caller must trust whatever that
 * live event already established instead.
 */
function establishLocalOnlyDegrade(reason: string, sinceEpoch?: number): boolean {
  if (sinceEpoch !== undefined) {
    if (!advanceOwnerEpochIfUnchanged(null, sinceEpoch)) return false;
  } else {
    advanceOwnerEpoch(null);
  }
  const localOnlyOk = enterLocalOnlyMode();
  setStorageStatus(
    localOnlyOk ? 'local-only' : 'unknown',
    localOnlyOk ? reason : 'a prior account\'s local data could not be verified — storage stays blocked until it can be',
  );
  return true;
}

async function ensureAnonSession(observe?: ProfileReadObserver): Promise<string | null> {
  if (typeof window === 'undefined') return null;
  if (!SUPABASE_CONFIGURED) {
    // The dummy client points at localhost:54321 — signInAnonymously would
    // fire a doomed network call (and its late console.warn crashes vitest
    // worker teardown in CI). Unconfigured means local-only, full stop.
    establishLocalOnlyDegrade('Supabase is not configured');
    return null;
  }
  // Captured BEFORE either await below. getSession()/signInAnonymously() are
  // not ordered relative to the live onAuthChange event stream — a slow
  // resolution can arrive after that authoritative stream has already
  // advanced past it. advanceOwnerEpochIfUnchanged applies this
  // observation only if nothing did; see identity-owner.ts. sinceRevision
  // is the belt-and-suspenders companion: a same-uid TOKEN_REFRESHED/
  // INITIAL_SESSION live event bumps the revision but NOT the epoch (see
  // advanceOwnerEpoch's own doc comment on same-uid re-observations), and
  // that event may be the FIRST successful sync for this uid (blocked ->
  // ready) — this resolution must not treat "epoch unchanged" as license
  // to re-run its own stale-but-matching-uid sync over it.
  const sinceEpoch = captureOwnerToken().epoch;
  const sinceRevision = getAuthObservationRevision();
  const { data: { session } } = await supabase.auth.getSession();
  observe?.('session-resolved');
  if (session?.user?.id) {
    // syncLocalIdentityOwner has no epoch awareness of its own — it must
    // only run when this observation is actually accepted, never for a
    // stale result the guard drops (a late-arriving U1 after a live switch
    // to U2 must not clear/reclaim U2's local storage as U1).
    if (
      getAuthObservationRevision() === sinceRevision
      && advanceOwnerEpochIfUnchanged(session.user.id, sinceEpoch)
    ) {
      // The uid IS current (the epoch CAS above just confirmed it), but
      // sync itself can still fail closed (an unverified clear/marker
      // write) — that means local USER_SCOPED data is NOT yet confirmed
      // usable for this uid, even though the account resolution is real.
      // Marking 'synced' anyway would tell the storage-status banner
      // "your data is safely synced" while isLocalOwnerReady is still
      // 'blocked' underneath it — a truthfulness bug, not a data-safety
      // one (every actual read/write still re-checks readiness itself).
      observe?.('owner-sync-wait');
      const synced = await syncLocalIdentityOwner(session.user.id);
      observe?.('owner-sync-completed');
      setStorageStatus(
        synced ? 'synced' : 'unknown',
        synced ? null : 'local data ownership could not be verified',
      );
      return session.user.id;
    }
    // B1: dropped as stale — a live event already advanced the shared
    // owner past this observation before we got here. That live event's
    // OWN processing (onAuthChange's wrapper) already ran
    // syncLocalIdentityOwner and set whatever status follows from IT —
    // returning our own stale session.user.id (or re-marking 'synced' for
    // an observation that was just rejected) would let a caller trust an
    // identity that is no longer current. The CURRENT global owner
    // (already established by that live event) is the only trustworthy
    // answer.
    return captureOwnerToken().uid;
  }
  if (anonSignInPromise) return anonSignInPromise;
  anonSignInPromise = (async () => {
    const { data, error } = await supabase.auth.signInAnonymously();
    if (error) {
      const hint = error.message?.toLowerCase().includes('anonymous')
        ? 'Anonymous sign-ins are disabled for this Supabase project.'
        : error.message;
      console.warn('[ofe] anonymous sign-in failed:', error.message);
      // B2: a confirmed anon-sign-in failure is ALSO a confirmed
      // local-only degrade — same realm-establishment discipline as the
      // unconfigured branch above. Gated on sinceEpoch: this runs after
      // TWO awaits, so a live sign-in could have already superseded this
      // attempt entirely.
      anonSignInPromise = null;
      if (
        getAuthObservationRevision() !== sinceRevision
        || !establishLocalOnlyDegrade(hint || error.message, sinceEpoch)
      ) {
        // Stale — a live event already established a more current outcome
        // (e.g. a real sign-in completed while this was in flight). Trust
        // the CURRENT global owner, not this abandoned attempt's null.
        return captureOwnerToken().uid;
      }
      return null;
    }
    if (
      getAuthObservationRevision() === sinceRevision
      && advanceOwnerEpochIfUnchanged(data.user?.id ?? null, sinceEpoch)
    ) {
      observe?.('owner-sync-wait');
      const synced = await syncLocalIdentityOwner(data.user?.id ?? null);
      observe?.('owner-sync-completed');
      setStorageStatus(
        synced ? 'synced' : 'unknown',
        synced ? null : 'local data ownership could not be verified',
      );
      return data.user?.id ?? null;
    }
    // B1: same stale-drop as above — a live event already superseded
    // this resolution.
    return captureOwnerToken().uid;
  })();
  const result = await anonSignInPromise;
  anonSignInPromise = null;
  return result;
}

export async function getDeviceId(): Promise<string | null> {
  return ensureAnonSession();
}

/**
 * Read counts of the user's persisted data (favorites + interactions
 * + profile presence). Used by the post-sign-in callback page to render
 * a real "we kept your N favorites, profile, and M applications"
 * inventory — turning the success screen from a flash redirect into a
 * moment of recognition.
 *
 * Returns zeros (never errors) if RLS or network fails. UX is the
 * primary consumer; a wrong count is OK, a thrown error is not.
 */
export interface DataInventory {
  favorites: number;
  interactions: number;
  hasProfile: boolean;
  savedSearches: number;
}

export async function getDataInventory(): Promise<DataInventory> {
  const empty: DataInventory = {
    favorites: 0,
    interactions: 0,
    hasProfile: false,
    savedSearches: 0,
  };
  if (typeof window === 'undefined') return empty;
  const deviceId = await ensureAnonSession();
  if (!deviceId) return empty;

  // count: 'exact', head: true → no rows transferred, just the count
  const [fav, ints, prof, ss] = await Promise.all([
    supabase
      .from('favorites')
      .select('*', { count: 'exact', head: true })
      .eq('device_id', deviceId),
    supabase
      .from('interactions')
      .select('*', { count: 'exact', head: true })
      .eq('device_id', deviceId),
    supabase
      .from('profiles')
      .select('id', { count: 'exact', head: true })
      .eq('id', deviceId),
    supabase
      .from('saved_searches')
      .select('id', { count: 'exact', head: true })
      .eq('device_id', deviceId),
  ]);

  return {
    favorites: fav.count ?? 0,
    interactions: ints.count ?? 0,
    hasProfile: (prof.count ?? 0) > 0,
    savedSearches: ss.count ?? 0,
  };
}

// =====================================================================
// R65 P1 Flow A: magic-link auth (anon → permanent, in-place)
// =====================================================================
//
// Design:
//   - All RLS policies key off `device_id = auth.uid()::text`. Because
//     `updateUser({ email })` converts an anonymous user to a permanent
//     user *in place* (same auth.uid()), every existing row stays owned
//     by the same UUID and zero data migration is needed.
//   - Cross-device merge (Flow B) is a separate future PR. It requires
//     a SECURITY DEFINER Postgres function and is the only data-loss
//     surface, so it deserves its own review.
//
// Branching: `signInOrLinkEmail` reads the current session and picks
// the right Supabase API based on whether we're sitting on an anonymous
// session (in-place conversion), no session at all (`signInWithOtp`),
// or already a permanent user (no-op).
//
// All three paths trigger a magic-link email; the user clicks it and
// lands on `/auth/callback` which calls `exchangeCodeForSession`. The
// PKCE code_verifier lives in `ofe_auth` localStorage, which means the
// link MUST be opened in the same browser/profile that initiated the
// request — a known PKCE limitation we surface in the UI copy.

/**
 * Returns true when the session belongs to an anonymous user (created
 * via `signInAnonymously`). Reads from the JWT claim set by Supabase;
 * falls back to the user object field for older SDK shapes.
 */
export function isAnonymousUser(session: Session | null): boolean {
  if (!session?.user) return false;
  const userIsAnon = (session.user as unknown as { is_anonymous?: boolean })
    .is_anonymous;
  if (typeof userIsAnon === 'boolean') return userIsAnon;
  // Older shape: claim only on the JWT; trust the user-level field above
  // when present, otherwise assume non-anon to avoid false positives.
  return false;
}

export interface AuthState {
  session: Session | null;
  user: User | null;
  isAnonymous: boolean;
  email: string | null;
}

/**
 * Snapshot of the current auth state. Used by `<AuthButton />` to
 * render label + click target without re-implementing the same Session
 * → label pipeline in three places.
 */
export async function getAuthState(options: { throwOnError?: boolean } = {}): Promise<AuthState> {
  if (typeof window === 'undefined') {
    return { session: null, user: null, isAnonymous: false, email: null };
  }
  if (options.throwOnError && !SUPABASE_CONFIGURED) throw new Error('Sign-in is unavailable. Please try again later.');
  try {
    const { data: { session }, error } = await supabase.auth.getSession();
    if (options.throwOnError && error) throw new Error('Sign-in check failed');
    return {
      session,
      user: session?.user ?? null,
      isAnonymous: isAnonymousUser(session),
      email: session?.user?.email ?? null,
    };
  } catch (error) {
    if (options.throwOnError) throw new Error('Your sign-in could not be checked. Please try again.');
    throw error;
  }
}

/**
 * W10b contact reveal: the access token to send the backend, or null when the
 * caller is not a signed-in account. Anonymous sessions hold real tokens but
 * can never unlock the reveal (the backend enforces the same), so sending
 * theirs would only buy a wasted GoTrue round-trip.
 */
export async function getRevealAccessToken(options: { throwOnError?: boolean } = {}): Promise<string | null> {
  if (typeof window === 'undefined') return null;
  if (!SUPABASE_CONFIGURED) {
    if (options.throwOnError) throw new Error('Sign-in is unavailable. Please try again later.');
    return null;
  }
  try {
    const { data: { session }, error } = await supabase.auth.getSession();
    if (options.throwOnError && error) throw new Error('Sign-in check failed');
    if (!session?.access_token || isAnonymousUser(session)) return null;
    return session.access_token;
  } catch {
    if (options.throwOnError) throw new Error('Your sign-in could not be checked. Please try again.');
    return null;
  }
}

/**
 * W10b degrade-retry: when the backend answers `sign_in_required` to a token
 * we believed valid, refresh the session once and hand back the new token —
 * or null, in which case the UI shows the sign-in affordance instead of an
 * error. Strict detail reads opt in to errors so a failed check is not
 * presented as a confirmed signed-out state. Other callers keep degrading.
 */
export async function refreshRevealAccessToken(options: { throwOnError?: boolean } = {}): Promise<string | null> {
  if (typeof window === 'undefined') return null;
  if (!SUPABASE_CONFIGURED) {
    if (options.throwOnError) throw new Error('Sign-in is unavailable. Please try again later.');
    return null;
  }
  try {
    const { data, error } = await supabase.auth.refreshSession();
    if (error) {
      if (options.throwOnError) throw new Error('Sign-in refresh failed');
      return null;
    }
    const session = data.session;
    if (!session?.access_token || isAnonymousUser(session)) return null;
    return session.access_token;
  } catch {
    if (options.throwOnError) throw new Error('Your sign-in could not be refreshed. Please try again.');
    return null;
  }
}

/**
 * Subscribe to auth state changes. Returns an unsubscribe function.
 * Wraps `onAuthStateChange` so callers don't have to deal with the
 * Supabase subscription object shape directly.
 */
export function onAuthChange(cb: (state: AuthState) => void): () => void {
  // Async because the owner transition now runs inside the same exclusive
  // lock every private mutation takes. The two synchronous fences below —
  // the observation revision and the owner epoch — still land before this
  // function first yields, so a hook that reacts to ANY of this still finds
  // the previous identity's local data already blocked.
  const { data } = supabase.auth.onAuthStateChange(async (_event, session) => {
    // Bumped FIRST, unconditionally, even for a same-uid re-observation —
    // this is THE authoritative choke point every async resolution
    // elsewhere (ensureAnonSession) checks to detect "something landed
    // while I was in flight," and a same-uid TOKEN_REFRESHED/
    // INITIAL_SESSION event carries no epoch bump of its own to signal that.
    bumpAuthObservationRevision();
    // Advance the shared owner epoch next (the authoritative source
    // private-write helpers check), then syncLocalIdentityOwner's
    // clear/claim, then notify subscribers — so any hook reacting to this
    // event (capturing a fresh owner token, reading local storage) always
    // sees post-transition state on both.
    advanceOwnerEpoch(session?.user?.id ?? null);
    // W6: every uid observed here passes through the owner sync, so an
    // account switch from ANY flow clears the previous identity's local
    // data before subscribers render against the new session. A failed
    // (fail-closed) sync must not be papered over as 'synced' — the
    // storage-status banner would tell U2 their data is safe while
    // isLocalOwnerReady is still 'blocked' underneath it.
    const uid = session?.user?.id ?? null;
    if (uid) {
      const synced = await syncLocalIdentityOwner(uid);
      setStorageStatus(
        synced ? 'synced' : 'unknown',
        synced ? null : 'local data ownership could not be verified',
      );
    } else {
      // A null-uid event (sign-out, or the transient window before a
      // replacement session exists) must not leave a PREVIOUS identity's
      // 'synced' status lingering — the banner would keep claiming data is
      // safely synced for an account that just signed out. 'unknown', not
      // 'local-only': that confirmed status requires enterLocalOnlyMode's
      // own explicit realm-establishment (see ensureAnonSession), not
      // merely the fact that no uid is known at this instant.
      setStorageStatus('unknown', null);
    }
    cb({
      session,
      user: session?.user ?? null,
      isAnonymous: isAnonymousUser(session),
      email: session?.user?.email ?? null,
    });
  });
  return () => { data.subscription.unsubscribe(); };
}

export type SignInOutcome =
  | { ok: true; mode: 'link-anon' | 'sign-in'; message: string }
  | { ok: false; reason: 'not-configured' | 'feature-disabled' | 'invalid-email' | 'rate-limited' | 'email-taken' | 'identity-taken' | 'unknown'; message: string };

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/**
 * Single entry point for the sign-in UI.
 *
 * Branches on the current session:
 *   - anon session present  → `updateUser({ email })` (in-place conversion,
 *     same auth.uid() preserved → zero data migration)
 *   - no session            → `signInWithOtp({ email })` (creates or signs
 *     into a permanent user)
 *   - permanent user signed in → no-op success (UI shouldn't have shown
 *     the form, but this guards against double-submits)
 *
 * `redirectTo` should be the absolute URL of `/auth/callback` on the
 * current origin; the caller is responsible for computing it because
 * this helper is window-agnostic.
 */
export async function signInOrLinkEmail(
  email: string,
  redirectTo: string,
): Promise<SignInOutcome> {
  if (!SUPABASE_CONFIGURED) {
    return {
      ok: false,
      reason: 'not-configured',
      message: 'Sign-in is unavailable: Supabase is not configured.',
    };
  }
  const cleaned = email.trim().toLowerCase();
  if (!EMAIL_RE.test(cleaned)) {
    return {
      ok: false,
      reason: 'invalid-email',
      message: 'Please enter a valid email address.',
    };
  }

  const { data: { session } } = await supabase.auth.getSession();
  const anon = isAnonymousUser(session);

  if (session?.user && !anon) {
    return {
      ok: true,
      mode: 'sign-in',
      message: 'You are already signed in.',
    };
  }
  dropOtherGuestsGrant(session);

  if (session?.user && anon) {
    const { error } = await supabase.auth.updateUser(
      { email: cleaned },
      { emailRedirectTo: redirectTo },
    );
    if (error) return mapAuthError(error.message);
    return {
      ok: true,
      mode: 'link-anon',
      message: `Check ${cleaned} for a confirmation link. Your saved data will move with you.`,
    };
  }

  const { error } = await supabase.auth.signInWithOtp({
    email: cleaned,
    options: { emailRedirectTo: redirectTo, shouldCreateUser: true },
  });
  if (error) return mapAuthError(error.message);
  return {
    ok: true,
    mode: 'sign-in',
    message: `Check ${cleaned} for your sign-in link.`,
  };
}

/**
 * R67 problem #2: dedicated "sign in to existing account" path.
 *
 * `signInOrLinkEmail` branches on the current session and tries to LINK
 * an anon account first; if Supabase rejects ("email already registered")
 * the user is stuck with no in-modal recovery action.
 *
 * This helper forces the OTP sign-in path with `shouldCreateUser: false`,
 * so it ALWAYS tries to sign the user into the existing permanent account
 * regardless of the current session state. Used by AuthModal when it sees
 * the `email-taken` outcome from `signInOrLinkEmail` — it surfaces a
 * button that calls this directly.
 *
 * Note: the anon-session's data stays under its own auth.uid() (not
 * destroyed, but not visible to the permanent user until Flow B cross-
 * device merge ships). This is the caveat the email-taken message warns
 * about.
 */
export async function signInExistingEmail(
  email: string,
  redirectTo: string,
): Promise<SignInOutcome> {
  if (!SUPABASE_CONFIGURED) {
    return {
      ok: false,
      reason: 'not-configured',
      message: 'Sign-in is unavailable: Supabase is not configured.',
    };
  }
  const cleaned = email.trim().toLowerCase();
  if (!EMAIL_RE.test(cleaned)) {
    return {
      ok: false,
      reason: 'invalid-email',
      message: 'Please enter a valid email address.',
    };
  }
  // Flow B: capture this anon session's data (bound to the target email)
  // before the redirect so it can be merged into the account on callback.
  await mintMergeGrant(cleaned);

  const { error } = await supabase.auth.signInWithOtp({
    email: cleaned,
    options: { emailRedirectTo: redirectTo, shouldCreateUser: false },
  });
  if (error) return mapAuthError(error.message);
  return {
    ok: true,
    mode: 'sign-in',
    message: `Check ${cleaned} for your sign-in link.`,
  };
}

// =====================================================================
// R65 P1 Flow B: cross-device anonymous-data merge (migrations 017/018).
// =====================================================================
//
// When a device built its OWN data while still anonymous and then signs
// into an EXISTING account (the signInExisting* paths below), that data
// lives under the throwaway anon uid and is invisible under RLS to the
// permanent account. A mint runs on the still-anon session just before
// the sign-in redirect and stashes a single-use, 15-minute grant —
// email-bound on the email path (`mintMergeGrant`), device-secret-bound
// on the OAuth path (`mintSecretMergeGrant`, the email is unknowable
// pre-consent); `redeemPendingMerge` runs once on /auth/callback after
// sign-in and merges the source rows into the now-permanent account
// (SECURITY DEFINER functions do the actual cross-uid move — see
// 017_cross_device_merge.sql + 0181_oauth_merge_secret.sql for the
// takeover-proof model).

export interface MergeSummary {
  merged: boolean;
  favorites: number;
  interactions: number;
  savedSearches: number;
  attachmentsNotMoved: number;
  /** What the server did with the two profiles: 'adopted' (the account had
   *  none and took this browser's row), 'kept_target' or
   *  'kept_target_saved_other_as_version' (the account kept its own), 'none'. */
  profile?: string;
}

/**
 * `redeemPendingMerge`'s result. `MergeSummary | null` used to collapse two
 * different situations into the same `null` — "there was nothing to merge"
 * and "there WAS a grant but we could not confirm what happened to it" (a
 * network drop mid-RPC) — and /auth/callback treated both as a green light
 * to show success. `'failed'` is the second case: retryable, and MUST leave
 * the caller unable to silently proceed as if the merge had been resolved.
 */
export type MergeRedemptionOutcome =
  | { kind: 'none' }
  /** `guestUid`: who minted the grant. Absent when a tab on an older build did. */
  | { kind: 'success'; summary: MergeSummary; guestUid?: string }
  | { kind: 'failed' };

function asCount(v: unknown): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : 0;
}

/**
 * Called where a sign-in starts. Any account can redeem a grant bound to this
 * browser's secret, so the sign-in that ends next would take one an earlier
 * guest left, and one that mints nothing of its own (a link to the current
 * guest, a failed mint, no session to mint from) does not replace it. The
 * sign-in it was minted for cannot finish here any more: the one starting now
 * overwrites its PKCE verifier. A grant bound to an email stays. Only that
 * account can redeem it, and its link may yet be opened.
 *
 * With no session there is no telling who is here, so the grant counts as
 * another guest's. With an account signed in, it is that account's merge, in
 * another tab or waiting for a retry.
 */
function dropOtherGuestsGrant(session: Session | null): void {
  if (session && !isAnonymousUser(session)) return;
  try {
    const stashed = localStorage.getItem(STORAGE_KEYS.MERGE_GRANT);
    if (!stashed?.startsWith('{')) return;
    const { uid, secret } = JSON.parse(stashed) as { uid?: unknown; secret?: unknown };
    if (typeof secret === 'string' && typeof uid === 'string' && uid !== session?.user.id) clearMergeGrantSlot();
  } catch { /* unreadable: redeemPendingMerge answers for it */ }
}

/** The guest a grant minted now speaks for. A session that cannot be read
 *  counts as none, and does not stop the sign-in. */
async function mintingGuest(): Promise<string | undefined> {
  const session = await supabase.auth.getSession().then(({ data }) => data.session, () => null);
  dropOtherGuestsGrant(session);
  return session?.user.id;
}

/** Whether the session every tab shares is still `uid`'s. Another tab can
 *  replace it while this one waits on the network. */
async function sessionIsStill(uid: string | undefined): Promise<boolean> {
  const { data: { session } } = await supabase.auth.getSession();
  return uid !== undefined && session?.user.id === uid;
}

/**
 * Mint a merge grant for the CURRENT (anonymous) session, to be redeemed
 * after signing into an existing account. `targetEmail` binds the grant to
 * the account being signed into (email path; the OAuth path uses
 * `mintSecretMergeGrant` instead).
 *
 * Best-effort and MUST NOT throw: minting is a nice-to-have on top of
 * sign-in, so any failure (RPC error, offline, private-mode storage) is
 * swallowed and the sign-in proceeds without a merge. We mint
 * unconditionally rather than gating on a data inventory — one RPC is
 * cheaper than the four count-queries an inventory read costs, and the
 * redeem side no-ops cheaply when there's nothing (or nothing new) to move.
 */
async function mintMergeGrant(targetEmail: string | null): Promise<void> {
  if (!SUPABASE_CONFIGURED || typeof window === 'undefined') return;
  try {
    const uid = await mintingGuest();
    const { data, error } = await supabase.rpc('mint_merge_grant', {
      p_target_email: targetEmail,
    });
    if (error || typeof data !== 'string') {
      if (error) console.warn('[ofe] merge mint skipped:', error.message);
      return;
    }
    // The grant speaks for the session the RPC was sent with. If that changed
    // around it, whose it is cannot be told, and no account may claim by it.
    if (!await sessionIsStill(uid)) return;
    // minted_at lets identity-owner expire an abandoned stash (W14): a grant
    // older than its deferral window stops suppressing user-scoped clears.
    try {
      localStorage.setItem(
        STORAGE_KEYS.MERGE_GRANT,
        JSON.stringify({ token: data, uid, minted_at: Date.now() }),
      );
    } catch { /* private mode */ }
  } catch (e) {
    console.warn('[ofe] merge mint error:', e);
  }
}

function bytesToHex(bytes: Uint8Array): string {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

async function sha256Hex(input: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(input));
  return bytesToHex(new Uint8Array(digest));
}

/**
 * OAuth twin of `mintMergeGrant`: the target email is unknowable before
 * provider consent, so the grant is bound to a random secret instead. The
 * secret never leaves this browser except as its SHA-256 hash at mint;
 * redemption always lands back in this browser (the PKCE callback reads the
 * same localStorage), which presents the raw secret as proof of possession.
 * A stolen token is useless without it. Same best-effort/never-throw
 * contract as `mintMergeGrant`.
 */
async function mintSecretMergeGrant(): Promise<void> {
  if (!SUPABASE_CONFIGURED || typeof window === 'undefined') return;
  try {
    const uid = await mintingGuest();
    const secret = bytesToHex(crypto.getRandomValues(new Uint8Array(32)));
    const { data, error } = await supabase.rpc('mint_merge_grant', {
      p_target_email: null,
      p_secret_hash: await sha256Hex(secret),
    });
    if (error || typeof data !== 'string') {
      if (error) console.warn('[ofe] merge mint skipped:', error.message);
      return;
    }
    if (!await sessionIsStill(uid)) return; // as in mintMergeGrant
    try {
      // minted_at: same abandoned-stash expiry contract as mintMergeGrant.
      localStorage.setItem(
        STORAGE_KEYS.MERGE_GRANT,
        JSON.stringify({ token: data, secret, uid, minted_at: Date.now() }),
      );
    } catch { /* private mode */ }
  } catch (e) {
    console.warn('[ofe] merge mint error:', e);
  }
}

/**
 * W14: definitive server verdicts — the grant is dead and can NEVER be
 * redeemed, so keeping the token buys nothing. Enumerated from the RAISE
 * strings in the redeem_merge_grant bodies (supabase/migrations/017 →
 * 0181 → 021 → 023, all four keep the same wording):
 *   'redeem_merge_grant: invalid grant'                  (token unknown/not found)
 *   'redeem_merge_grant: grant already used'
 *   'redeem_merge_grant: grant expired'
 *   'redeem_merge_grant: unbound grant is not redeemable'
 * Deliberately NOT definitive (token kept, retryable):
 *   'redeem_merge_grant: no authenticated session'       (transient client state)
 *   'redeem_merge_grant: grant not bound to this session/account' — the grant
 *     is still alive server-side; a sign-in to the RIGHT account in this
 *     browser (within the server's 15-min TTL) can still redeem it.
 * 'not found' / 'already merged' don't occur in the current redeem bodies
 * ('invalid grant' covers unknown tokens; 'device already merged' is
 * mint-side) but are matched defensively against future rewording.
 */
const DEFINITIVE_GRANT_ERRORS = [
  'invalid grant',
  'already used',
  'expired',
  'unbound grant',
  'not found',
  'already merged',
] as const;

function isDefinitiveGrantError(message: string): boolean {
  const lower = message.toLowerCase();
  return DEFINITIVE_GRANT_ERRORS.some((marker) => lower.includes(marker));
}

/** Call once the browser's local data has its new owner; see redeemPendingMerge. */
export function clearMergeGrantSlot(): void {
  try { localStorage.removeItem(STORAGE_KEYS.MERGE_GRANT); } catch { /* private mode */ }
}

/**
 * Redeem a pending merge grant (if any) after sign-in. Safe to call
 * unconditionally: returns `{kind:'none'}` when there's no token.
 *
 * W14 contract: the token is kept until a DEFINITIVE server verdict —
 * RPC success (merged or no-op) or a dead-grant error (see
 * DEFINITIVE_GRANT_ERRORS). A transport failure gets ONE immediate retry;
 * if that also fails (or the RPC returns a non-definitive error) the token
 * stays stashed and `{kind:'failed'}` is returned so the next
 * /auth/callback land can retry instead of permanently orphaning the
 * anonymous data. Double-redeem after a kept token is safe: migration 026
 * makes redeeming the SAME token idempotent (replays the stored result),
 * and a genuinely dead grant answers with a definitive error that clears
 * the slot. Abandoned stashes expire via identity-owner's minted_at check
 * and are dropped on sign-out.
 *
 * On success the token is still in its slot, and the caller clears it after
 * the claim: while it is there, every other tab that has seen the sign-in
 * leaves the guest's local data alone. Cleared first, such a tab could take
 * the change of uid for a new person and sweep the data before the claim.
 *
 * The slot holds JSON `{token, uid, minted_at}` (email path), JSON
 * `{token, secret, uid, minted_at}` (OAuth path — the secret proves possession
 * against the hash stored at mint), or a legacy pre-W14 bare token string.
 * `uid` is the guest who minted it, handed back for the claim: the browser's
 * local data may by now be somebody else's. A tab on an older build omits it.
 *
 * A throw reading the slot itself (private-mode storage) is reported as
 * `'failed'`, not `'none'` — a genuinely-absent grant and an unreadable one
 * are indistinguishable here, and collapsing them into "nothing to merge"
 * would silently drop a real pending merge with no way for the user to
 * even learn it happened, let alone retry.
 */
export async function redeemPendingMerge(): Promise<MergeRedemptionOutcome> {
  if (!SUPABASE_CONFIGURED || typeof window === 'undefined') return { kind: 'none' };
  let stashed: string | null = null;
  try { stashed = localStorage.getItem(STORAGE_KEYS.MERGE_GRANT); } catch { return { kind: 'failed' }; }
  if (!stashed) return { kind: 'none' };

  let token = stashed;
  let secret: string | null = null;
  let guestUid: string | undefined;
  if (stashed.startsWith('{')) {
    let parsed: { token?: unknown; secret?: unknown; uid?: unknown } | null = null;
    try {
      parsed = JSON.parse(stashed) as { token?: unknown; secret?: unknown; uid?: unknown };
    } catch { parsed = null; }
    if (
      !parsed
      || typeof parsed.token !== 'string'
      || (parsed.secret !== undefined && typeof parsed.secret !== 'string')
    ) {
      // Garbage can never be redeemed — clearing is safe (client-side
      // definitive verdict).
      clearMergeGrantSlot();
      return { kind: 'none' };
    }
    token = parsed.token;
    secret = typeof parsed.secret === 'string' ? parsed.secret : null;
    guestUid = typeof parsed.uid === 'string' ? parsed.uid : undefined;
  }

  const args = secret === null ? { p_token: token } : { p_token: token, p_secret: secret };
  let rpcResult;
  try {
    rpcResult = await supabase.rpc('redeem_merge_grant', args);
  } catch (e) {
    // Transport/network failure — not a verdict. Retry once immediately
    // (transient blips are common right after the OAuth/PKCE redirect).
    console.warn('[ofe] merge redeem transport failure, retrying once:', e);
    try {
      rpcResult = await supabase.rpc('redeem_merge_grant', args);
    } catch (e2) {
      // Still no verdict: KEEP the token so the next /auth/callback land
      // can retry — sign-in still succeeded, we just don't show a merge
      // line this time.
      console.warn('[ofe] merge redeem retry failed, keeping token:', e2);
      return { kind: 'failed' };
    }
  }
  const { data, error } = rpcResult;
  if (error) {
    if (isDefinitiveGrantError(error.message ?? '')) {
      // Expired / already-used / invalid / unbound: the grant is dead —
      // consume the token. Non-fatal: sign-in still succeeded.
      clearMergeGrantSlot();
      console.warn('[ofe] merge redeem skipped (grant dead):', error.message);
      return { kind: 'none' };
    }
    // Server/gateway error or transient state — no verdict, keep the
    // token for the next land.
    console.warn('[ofe] merge redeem failed, keeping token:', error.message);
    return { kind: 'failed' };
  }
  const res = data as { merged?: boolean; summary?: Record<string, unknown> } | null;
  if (!res?.merged) {
    return {
      kind: 'success',
      summary: { merged: false, favorites: 0, interactions: 0, savedSearches: 0, attachmentsNotMoved: 0 },
      guestUid,
    };
  }
  const s = res.summary ?? {};
  return {
    kind: 'success',
    summary: {
      merged: true,
      favorites: asCount(s.favorites),
      interactions: asCount(s.interactions),
      savedSearches: asCount(s.saved_searches),
      attachmentsNotMoved: asCount(s.attachments_not_moved),
      profile: typeof s.profile === 'string' ? s.profile : undefined,
    },
    guestUid,
  };
}

export type OAuthProvider = 'google' | 'azure';

function oauthProviderReleaseRejection(
  provider: OAuthProvider,
): SignInOutcome | null {
  if (provider !== 'azure' || RELEASE_SCOPE.microsoftSchoolAuth) return null;
  return {
    ok: false,
    reason: 'feature-disabled',
    message: 'Microsoft school sign-in is not available in this release.',
  };
}

function oauthOptions(provider: OAuthProvider, redirectTo: string) {
  return {
    redirectTo,
    // Entra ID multi-tenant apps don't assert email by default; the
    // school auto-detect (Phase A2) needs it.
    scopes: provider === 'azure' ? 'email' : undefined,
  };
}

/**
 * Remember which provider initiated a linkIdentity redirect. The
 * identity-already-linked-to-ANOTHER-account conflict
 * (`identity_already_exists`) is detected by GoTrue AFTER the provider
 * consent, so it lands on /auth/callback as error query params — at
 * that point the callback page needs to know the provider to offer
 * "sign in to that account instead" (plain signInWithOAuth).
 */
function stashOAuthLinkProvider(provider: OAuthProvider): void {
  if (typeof window === 'undefined') return;
  try { sessionStorage.setItem(STORAGE_KEYS.OAUTH_LINK_PROVIDER, provider); } catch { /* private mode */ }
}

/** Drop the link-provider stash so it can't outlive its flow. A stash that
 *  survives an abandoned/errored OAuth attempt would defeat the callback's
 *  gate and misroute a LATER non-OAuth email_exists conflict into the
 *  "sign in with Google/Microsoft" recovery screen. Cleared on sign-out and
 *  whenever a link attempt fails before the redirect. */
function clearOAuthLinkProvider(): void {
  if (typeof window === 'undefined') return;
  try { sessionStorage.removeItem(STORAGE_KEYS.OAUTH_LINK_PROVIDER); } catch { /* private mode */ }
}

/**
 * OAuth sign-in (Google / Microsoft Entra via the `azure` provider).
 *
 * Branches on the current session, mirroring signInOrLinkEmail:
 *   - anon session present → `linkIdentity()` — attaches the OAuth
 *     identity to the CURRENT anonymous user. Same auth.uid() before
 *     and after, so every RLS-owned row (profiles / favorites /
 *     interactions / saved_searches / match_feedback) stays owned by
 *     the same UUID — zero data migration, exactly like the magic-link
 *     flow's updateUser conversion. Requires "manual linking" enabled
 *     in the Supabase dashboard (Auth settings) — same config milestone
 *     as enabling the providers themselves.
 *   - no session / already permanent → plain `signInWithOAuth()`
 *     (sign-in to an existing or new permanent account).
 *
 * On success Supabase navigates the browser to the provider's consent
 * page, so the resolved outcome is only ever observed on failure (or
 * in tests). `redirectTo` is the same `/auth/callback` URL the magic-
 * link flow uses — the callback's exchangeCodeForSession path handles
 * both. Dark in production until NEXT_PUBLIC_AUTH_PROVIDERS lists the
 * provider (AuthModal gates the buttons), but the code path is real.
 */
export async function signInWithOAuthProvider(
  provider: OAuthProvider,
  redirectTo: string,
): Promise<SignInOutcome> {
  const releaseRejection = oauthProviderReleaseRejection(provider);
  if (releaseRejection) return releaseRejection;

  if (!SUPABASE_CONFIGURED) {
    return {
      ok: false,
      reason: 'not-configured',
      message: 'Sign-in is unavailable: Supabase is not configured.',
    };
  }

  const { data: { session } } = await supabase.auth.getSession();
  dropOtherGuestsGrant(session);
  if (session?.user && isAnonymousUser(session)) {
    stashOAuthLinkProvider(provider);
    const { error } = await supabase.auth.linkIdentity({
      provider,
      options: oauthOptions(provider, redirectTo),
    });
    // The redirect never happened — drop the stash we just set so it can't
    // leak into a later flow's callback (see clearOAuthLinkProvider).
    if (error) { clearOAuthLinkProvider(); return mapAuthError(error.message, error.code); }
    return { ok: true, mode: 'link-anon', message: 'Redirecting to provider…' };
  }

  const { error } = await supabase.auth.signInWithOAuth({
    provider,
    options: oauthOptions(provider, redirectTo),
  });
  if (error) return mapAuthError(error.message, error.code);
  return { ok: true, mode: 'sign-in', message: 'Redirecting to provider…' };
}

/**
 * OAuth twin of `signInExistingEmail`: forces a PLAIN signInWithOAuth
 * regardless of the current session. Used after an
 * `identity_already_exists` conflict — the Google/Microsoft identity
 * already belongs to ANOTHER account, so linking is impossible and the
 * only way forward is signing into that account. The anon session's
 * data follows via the Flow B merge grant minted below.
 */
export async function signInExistingOAuth(
  provider: OAuthProvider,
  redirectTo: string,
): Promise<SignInOutcome> {
  const releaseRejection = oauthProviderReleaseRejection(provider);
  if (releaseRejection) return releaseRejection;

  if (!SUPABASE_CONFIGURED) {
    return {
      ok: false,
      reason: 'not-configured',
      message: 'Sign-in is unavailable: Supabase is not configured.',
    };
  }
  // Flow B: the target email isn't known until after provider consent, so the
  // grant can't be email-bound here. It's bound to a device secret instead —
  // redemption lands back in THIS browser (PKCE callback + localStorage), which
  // alone holds the raw secret, so a leaked token stays unredeemable.
  await mintSecretMergeGrant();

  const { error } = await supabase.auth.signInWithOAuth({
    provider,
    options: oauthOptions(provider, redirectTo),
  });
  if (error) return mapAuthError(error.message, error.code);
  return { ok: true, mode: 'sign-in', message: 'Redirecting to provider…' };
}

function mapAuthError(raw: string, code?: string): SignInOutcome {
  const msg = raw || 'Unknown error';
  const lower = msg.toLowerCase();
  // GoTrue's identity_already_exists: the OAuth identity is already
  // linked to a DIFFERENT user, so linkIdentity can't proceed (message
  // form: "Identity is already linked to another user"). The caller
  // offers signInExistingOAuth as the recovery path.
  if (code === 'identity_already_exists' || lower.includes('already linked')) {
    return {
      ok: false,
      reason: 'identity-taken',
      message: 'This Google/Microsoft account already belongs to another account. Sign in to that account instead — your current guest data stays on this device.',
    };
  }
  // GoTrue's email_address_invalid is a VALIDATION rejection (malformed /
  // disposable / blocked domain), unrelated to account existence. Keep it
  // out of the email-taken branch below — misclassifying it told the user
  // "this email already has an account, sign in instead" and rendered a
  // sign-in CTA that re-submits the same bad address in a dead loop. The
  // 'invalid-email' reason renders as a plain message with no CTA.
  if (
    lower.includes('email_address_invalid') ||
    lower.includes('email address is invalid')
  ) {
    return {
      ok: false,
      reason: 'invalid-email',
      message: 'That email address looks invalid. Please check it and try again.',
    };
  }
  // Supabase returns these strings for an email that's already registered
  // when we try to convert an anon user. We surface a friendlier path:
  // "use the sign-in link instead" (caller can offer to redo signInWithOtp).
  if (
    lower.includes('already registered') ||
    lower.includes('already been registered') ||
    lower.includes('user already registered')
  ) {
    return {
      ok: false,
      reason: 'email-taken',
      message: 'This email already has an account. Sign in instead — your current device data stays on this device for now.',
    };
  }
  if (lower.includes('rate') || lower.includes('too many')) {
    return {
      ok: false,
      reason: 'rate-limited',
      message: 'Too many attempts. Please wait a minute and try again.',
    };
  }
  return { ok: false, reason: 'unknown', message: msg };
}

/**
 * 401/403/404 from the logout call: the server no longer has this session,
 * and supabase-js drops the local copy on exactly these.
 */
function signOutFoundSessionGone(error: { status?: number }): boolean {
  return error.status === 401 || error.status === 403 || error.status === 404;
}

/**
 * Sign out and immediately re-establish an anonymous session so the
 * rest of the app keeps working (saveProfile / favorites / etc. all
 * assume `ensureAnonSession` will succeed). Without the re-anon, the
 * user would be on a "no session" state until they reload.
 *
 * Resolves false when supabase-js reports an error. It keeps the account
 * session stored when the logout request itself fails (a network error, a
 * 5xx), so nothing else is touched then: a re-anon would only read that
 * account back, and the pending sign-in stashes still belong to it. An expired
 * session whose refresh is refused is the exception: supabase-js drops it and
 * still returns the error, so false does not always mean still signed in.
 */
export async function signOutOfAccount(expectedUid?: string | null): Promise<boolean> {
  // scope:'local' — signing out THIS device must not revoke the account's
  // sessions on every other device (the default 'global' does).
  let error: { status?: number; message: string } | null = null;
  try {
    let alreadySignedOut = false;
    if (expectedUid !== undefined) {
      // Push cleanup and the cross-tab action lock can outlive the original
      // session. A late read must never authorize logging a different user out.
      let revision = getAuthObservationRevision();
      let observation = await supabase.auth.getSession();
      if (getAuthObservationRevision() !== revision) {
        revision = getAuthObservationRevision();
        observation = await supabase.auth.getSession();
        if (getAuthObservationRevision() !== revision) throw new OwnerMismatchError();
      }
      if (observation.error && !signOutFoundSessionGone(observation.error)) return false;
      const session = observation.data.session;
      alreadySignedOut = !session || isAnonymousUser(session);
      if (session && !alreadySignedOut && session.user.id !== expectedUid) throw new OwnerMismatchError();
    }
    if (!alreadySignedOut) ({ error } = await supabase.auth.signOut({ scope: 'local' }));
  } catch (thrown) {
    if (thrown instanceof OwnerMismatchError) throw thrown;
    // A throw (a lock timeout, say) comes before supabase-js removes anything.
    console.warn('[ofe] signOut failed:', thrown);
    return false;
  }
  if (error && !signOutFoundSessionGone(error)) {
    console.warn('[ofe] signOut failed:', error.message);
    return false;
  }
  clearOAuthLinkProvider(); // don't let a stale link-provider stash cross sessions
  // W14: signing out abandons any pending Flow B merge — drop the stashed
  // grant BEFORE the re-anon so it can't defer identity-owner's clear below
  // (the server-side grant dies on its own 15-min TTL regardless).
  clearMergeGrantSlot();
  forgetOrderReturn(); // nor the order page a sign-in was started on
  forgetAiSignInDraft(); // nor the draft one was started from
  // W6: no bespoke clear here — the re-anon below lands in ensureAnonSession's
  // owner sync, where the fresh anon uid differs from the marker and the
  // signed-out account's local data is cleared.
  await ensureAnonSession();
  return true;
}

/**
 * `originToken` MUST be captured (via captureOwnerToken()) at the moment
 * the caller's own save intent began — a debounced autosave timer's
 * creation, a toggle's click handler — never re-captured just before this
 * call. Re-verified before EVERY network round-trip's own await boundary
 * (preflight, post-ensure, pre-version-insert): a stale caller (identity
 * moved on while this was in flight) must never write ANY of these three
 * things under the wrong account. The main upsert's error is thrown, not
 * swallowed — callers need to know a save failed to surface it, matching
 * every other private-write helper in this file.
 */
// Returns whether the profile actually reached the server (the main
// upsert committed) — false for EVERY no-op path (stale/blocked origin
// token, no cloud backend available). A caller must check this: `void`
// made "saved" and "silently rejected because the identity moved on"
// indistinguishable, the exact false-success shape this whole file's
// other private-write helpers were hardened against. The version-insert's
// own outcome does NOT affect this return — it stays best-effort in
// OUTCOME per its own comment below, only its SCHEDULING is no longer
// fire-and-forget.
// One serialization domain for the whole profile row, at the single
// exported entry point rather than at each caller: the home form's
// autosave/unmount-flush/submit AND the results page's cross-school toggle
// all write this same row, so a per-caller queue would still let a slow
// write from one screen commit after a faster one from another and roll the
// row back on every other device. Keyed by (owner uid, owner epoch) via
// enqueuePrivateWrite, so a genuine identity change starts a fresh queue.
//
// Client-side ordering is NOT the durability story, though — it cannot see
// the user's other devices at all. The revision check inside
// commit_profile_patch_cas (migration 027) is what actually makes a save
// safe; this queue only keeps ONE browser's own writes from interleaving.
const PROFILE_ROW_WRITE_ID = 'profile-row';

/** What the caller believes it is editing, captured when the edit intent
 *  began. Every field is part of the CAS contract:
 *   - expectedRevision  the revision this edit was made against (0 = create)
 *   - patch             ONLY the keys this intent actually changed. Never the
 *                       whole document: the server shallow-merges it, so a
 *                       key that is not here cannot be cleared by a caller
 *                       holding a stale snapshot.
 *   - token             the owner active at intent time (see OwnerToken)
 *   - mutationId        the client's own id for this attempt, used ONLY by the
 *                       coordinator's outbox to match a late response to the
 *                       pending write it belongs to. Deliberately not sent:
 *                       the server derives idempotency from the revision plus
 *                       the patch itself (see 027's header), so a mutation-id
 *                       table would be a second, weaker source of truth.
 */
export interface ProfilePatchIntent {
  expectedRevision: number;
  patch: Record<string, unknown>;
  token: OwnerToken;
  mutationId: string;
}

export type ProfilePatchOutcome =
  /** The patch was applied; `revision`/`profile` are the new canonical row. */
  | { status: 'saved'; revision: number; profile: Record<string, unknown> }
  /** Already stored — a redundant save, or a retry of a lost response. */
  | { status: 'already-saved'; revision: number; profile: Record<string, unknown> }
  /** Another device got there first. NOTHING was written; `profile` is the
   *  current row so the caller can rebase onto it. */
  | { status: 'conflict'; revision: number; profile: Record<string, unknown> }
  /** No row to patch (deleted), or this account was merged into another.
   *  Fail closed: the caller must reload, never recreate. */
  | { status: 'missing'; reason: 'absent' | 'merged_away' }
  /** No cloud backend at all — the confirmed local-only degrade. */
  | { status: 'local-only' }
  /** The identity moved on before or during the call. Nothing was written
   *  and nothing about it is news to whoever is signed in now. */
  | { status: 'abandoned' }
  /** The request itself failed (network, RLS, permission). Retriable. */
  | { status: 'transport-error'; message: string }
  /** The RPC returned something this client cannot interpret. Treated as a
   *  failure, never as success — an unknown status must not clear a pending
   *  write the way a confirmed one does. */
  | { status: 'malformed'; message: string };

function readCasRow(value: unknown): { revision: number; profile: Record<string, unknown> } | null {
  if (!value || typeof value !== 'object') return null;
  const row = value as Record<string, unknown>;
  const revision = row.revision;
  const profile = row.profile;
  // A stored row is revision >= 1 by construction (027's CHECK). Anything
  // else — a float, 0, a string, a missing field — means this response cannot
  // be used as the base for the next save, so it is not accepted as one.
  if (typeof revision !== 'number' || !Number.isInteger(revision) || revision < 1) return null;
  // An array or a JSON null is not a profile. Accepting either would hand the
  // coordinator something it would then merge patches into.
  if (!profile || typeof profile !== 'object' || Array.isArray(profile)) return null;
  return { revision, profile: profile as Record<string, unknown> };
}

/**
 * The ONE way this app writes a profile row. There is no upsert path and no
 * separate history insert: migration 027 does both inside a single
 * transaction, and revokes the direct table privileges that made the old
 * two-statement client possible.
 */
export async function commitProfilePatch(intent: ProfilePatchIntent): Promise<ProfilePatchOutcome> {
  return enqueuePrivateWrite(
    intent.token,
    PROFILE_ROW_WRITE_ID,
    () => commitProfilePatchRow(intent),
  );
}

async function commitProfilePatchRow(intent: ProfilePatchIntent): Promise<ProfilePatchOutcome> {
  const { token, expectedRevision, patch, mutationId } = intent;
  // Preflight — before any network call at all.
  //
  // "Abandoned" means the identity MOVED ON, and only that. A token whose
  // owner is still the current one but is not yet CONFIRMED for local
  // storage is a different situation entirely: nothing has been resolved
  // yet, and it is ensureAnonSession below — not this check — that decides
  // whether there is a cloud backend at all. Rejecting here would report a
  // browser with no backend as somebody else's write.
  if (!isOwnerTokenValid(token, token.uid) && !isTokenOwnerStillCurrent(token)) {
    return { status: 'abandoned' };
  }
  if (!Number.isInteger(expectedRevision) || expectedRevision < 0) {
    return { status: 'malformed', message: 'expectedRevision must be a non-negative integer' };
  }
  if (Object.keys(patch).length === 0) {
    return { status: 'malformed', message: 'refusing to send an empty patch' };
  }

  const id = await ensureAnonSession();
  if (!id) return { status: 'local-only' }; // no cloud backend available
  // Re-verified after ensureAnonSession's own await, BEFORE the request is
  // built: the uid sent as p_expected_device_id has to be the one the edit
  // intent was captured under, not whoever resolved in the meantime.
  if (!isOwnerTokenValid(token, id)) return { status: 'abandoned' };

  const { data, error } = await supabase.rpc('commit_profile_patch_cas', {
    p_expected_device_id: id,
    p_expected_revision: expectedRevision,
    p_patch: patch,
  });

  // Origin BEFORE outcome: if the identity moved on while this was in
  // flight, neither the success nor the failure is the current identity's
  // news — reporting either would let a form now rendering U2 act on U1's
  // result.
  if (!isOwnerTokenValid(token, id)) return { status: 'abandoned' };
  if (error) return { status: 'transport-error', message: error.message };

  const envelope = data as Record<string, unknown> | null;
  const status = envelope && typeof envelope === 'object' ? envelope.status : null;
  if (status === 'applied' || status === 'unchanged') {
    const row = readCasRow(envelope);
    if (!row) return { status: 'malformed', message: `no row in ${String(status)} response` };
    return {
      status: status === 'applied' ? 'saved' : 'already-saved',
      revision: row.revision,
      profile: row.profile,
    };
  }
  if (status === 'conflict') {
    const row = readCasRow(envelope);
    if (!row) return { status: 'malformed', message: 'no row in conflict response' };
    return { status: 'conflict', revision: row.revision, profile: row.profile };
  }
  if (status === 'missing') {
    const reason = (envelope as Record<string, unknown>).reason;
    // A reason this client does not know is NOT "absent". Defaulting it that
    // way would let a future server-side state (a lock, a legal hold, a
    // quarantine) be reported to the user as "your profile does not exist",
    // and the caller acts differently on the two.
    if (reason !== 'absent' && reason !== 'merged_away') {
      return { status: 'malformed', message: `unknown missing reason: ${String(reason)}` };
    }
    return { status: 'missing', reason };
  }
  // Anything else — an older deployed function, a proxy rewriting the body —
  // is unknown, and unknown is a failure. Never treat it as saved.
  return { status: 'malformed', message: `unexpected CAS status: ${String(status)}` };
}


function readLocalProfile(): Record<string, unknown> | null {
  const raw = readUserScopedRaw(STORAGE_KEYS.PROFILE);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed : null;
  } catch { return null; }
}

// R69-D: in-flight promise dedup, keyed by (uid, epoch) — NOT a single
// global slot. A bare global would dedupe a NEW identity's loadProfile()
// call against an OLD identity's still-in-flight promise (including a
// U1->null->U1 cycle, which is a DIFFERENT epoch despite the same uid —
// see identity-owner.ts's own "full cycle" test for why uid alone can't
// tell these apart). Pre-R69-D, mount + onAuthChange (see
// app/home/use-profile-form.ts) both called loadProfile shortly after
// each other on page entry, producing 3-4 concurrent SELECT requests per
// visit for the SAME identity — this cache still collapses those, since
// they share the same (uid, epoch) key, while never collapsing across a
// genuine identity transition.
/**
 * A read's full result, not just its row. Under CAS a profile without the
 * revision it was read at is unusable — the next save has nothing to compare
 * against — and "the cloud says you have no row" has to stay distinguishable
 * from "there is no cloud", because only one of them may be created into.
 */
export interface LoadedProfile {
  /** 'cloud'        — a stored row came back; `revision` is its revision.
   *  'cloud-absent' — the backend CONFIRMED there is no row (revision 0).
   *  'local-only'   — there is no cloud backend at all; `profile` is this
   *                   browser's mirror, and nothing may be written remotely. */
  source: 'cloud' | 'cloud-absent' | 'local-only';
  profile: Record<string, unknown> | null;
  revision: number;
  /** The token this read finally validated under — the one a follow-up write
   *  derived from this load must be attributed to. */
  token: OwnerToken;
}

const inflightLoadProfile = new Map<string, Promise<LoadedProfile>>();

function loadProfileKey(token: OwnerToken): string {
  return JSON.stringify([token.uid, token.epoch]);
}

/**
 * Whose failure a not-ready owner check is.
 *
 * The same triangle everywhere in loadProfile, so the answer cannot drift
 * between the check before the SELECT and the one after it: a candidate that
 * IS the ensured identity and is still exactly the current owner has simply
 * lost the proof that this browser's data is theirs — their own failure, and
 * reportable, or the screen they are looking at waits forever. Anything else
 * — a uid that does not match, a takeover, a superseded epoch — belongs to
 * nobody and must never hand a screen a capability.
 */
function notReadyFor(candidate: OwnerToken, ensuredId: string | null): Error {
  if (candidate.uid === ensuredId && isTokenOwnerStillCurrent(candidate)) {
    return new OwnerScopedLoadError(candidate, new OwnerNotReadyError());
  }
  return new OwnerNotReadyError();
}

export async function loadProfile(signal?: AbortSignal, observe?: ProfileReadObserver): Promise<LoadedProfile> {
  assertProfileReadActive(signal);
  // Dedup key is the pre-ensure "start-attempt" token: concurrent calls
  // captured at (near-)identical moments — including two concurrent
  // FIRST-ever calls, both uid: null — correctly collapse onto one
  // in-flight promise (R69-D's original mount+onAuthChange double-fire).
  const startAttempt = captureOwnerToken();
  const key = loadProfileKey(startAttempt);
  // An independently cancellable read must not inherit a hung legacy read,
  // nor cancel another consumer's request. Legacy callers retain burst dedup.
  const existing = signal ? undefined : inflightLoadProfile.get(key);
  if (existing) return existing;

  const promise = (async (): Promise<LoadedProfile> => {
    observe?.('session-wait');
    const id = await awaitProfileRead(ensureAnonSession(observe), signal);
    assertProfileReadActive(signal);
    observe?.('session-ready');
    let token = startAttempt;
    if (!isOwnerTokenValid(token, id)) {
      if (token.uid !== null) {
        // A KNOWN identity moved on mid-flight, OR this browser's local
        // data is not confirmed for it (a blocked/unverified clear). Both
        // are "we could not read your profile", NOT "you do not have one":
        // returning null here let the caller hydrate defaults and then
        // save them over a row it never read. Never retried here; a fresh
        // loadProfile() call captures the current state.
        //
        // Which of the two it is decides whose failure it is — see above.
        throw notReadyFor(token, id);
      }
      // token.uid === null: nothing had resolved yet at capture time, so
      // this is the browser's first-ever resolution, not an abandonment —
      // the ORIGINAL bug: a pre-ensure null-uid token can never validate
      // against a real first-ever uid, so first-ever loadProfile() always
      // returned null. Mirror getFavorites: re-check against the CURRENT
      // state: only continue if nothing raced further since ensureAnonSession
      // resolved (including a same-uid-but-new-epoch U1->null->U1 cycle,
      // which the epoch comparison inside isOwnerTokenValid still rejects).
      const freshToken = captureOwnerToken();
      if (!isOwnerTokenValid(freshToken, id)) throw notReadyFor(freshToken, id);
      token = freshToken;
    }

    // FROM HERE ON the identity this read belongs to is fixed. Everything
    // below either succeeds for `token` or fails for `token` — and the
    // difference between "this person's read failed" and "this read was
    // abandoned because somebody else took the browser over" is one the
    // caller cannot reconstruct, so it is carried out with the failure.
    try {
      // Only now — ensure+ready confirmed for THIS token — is it safe to
      // read the local fallback (readLocalProfile is itself readiness-gated,
      // this is belt-and-suspenders against a stale caller reaching it at
      // all).
      const local = readLocalProfile();
      // Confirmed local-only degrade: revision 0 and NOT 'cloud-absent' — the
      // caller must not read this as "the server says you have no profile" and
      // create one, because no server was asked.
      if (!id) return { source: 'local-only', profile: local, revision: 0, token };

      // R69-D: maybeSingle (not single). single() returns HTTP 406 when
      // the profile row doesn't exist yet — every cold visit produced
      // a console error even though the empty-row case is expected.
      // maybeSingle() returns { data: null, error: null } for missing rows.
      observe?.('select-started');
      const query = supabase
        .from('profiles')
        .select('profile_data, revision')
        .eq('id', id);
      const result = await awaitProfileRead((signal ? query.abortSignal(signal) : query).maybeSingle(), signal);
      assertProfileReadActive(signal);
      observe?.('select-completed');

      // Re-verify after the SELECT's own await — same reasoning as above: a
      // read we can no longer attribute is an error, not an empty profile.
      // BEFORE the query's own error is even looked at: a takeover is not
      // this identity's failure to report, whatever the query said.
      //
      if (!isOwnerTokenValid(token, id)) throw notReadyFor(token, id);

      // A real query error (network, RLS misconfiguration) is NOT the same
      // as a confirmed-absent row — collapsing both into "fall back to
      // local" let a transient backend failure masquerade as "you have no
      // cloud profile yet," which downstream first-visit logic could act on
      // incorrectly. Throw (like every other private-write helper in this
      // file) so the caller can tell the difference; maybeSingle's
      // confirmed `data === null` is the ONLY case that legitimately falls
      // back to the local mirror.
      if (result.error) {
        console.warn('[ofe] loadProfile SELECT failed:', result.error.message);
        throw new Error(`Failed to load profile: ${result.error.message}`);
      }
      const data = result.data as { profile_data?: unknown; revision?: unknown } | null;
      // CONFIRMED absent. Deliberately does NOT fall back to the local mirror
      // any more: under CAS the caller has to know the row is absent (so it may
      // create it at revision 0) as opposed to present-but-unread. The mirror
      // is still reconciled — by the coordinator, which can compare it against
      // this answer instead of having it silently substituted here.
      if (!data) return { source: 'cloud-absent', profile: null, revision: 0, token };
      const revision = data.revision;
      if (typeof revision !== 'number' || !Number.isInteger(revision) || revision < 1) {
        // A row without a usable revision cannot be saved over: every write
        // would have to guess what it is overwriting, which is the exact
        // failure CAS exists to remove. Fail closed rather than fall back to a
        // blind write. (Reachable only against a backend that has not applied
        // migration 027.)
        throw new Error('Failed to load profile: stored row has no usable revision');
      }
      const profile = (data.profile_data as Record<string, unknown>) ?? {};
      return { source: 'cloud', profile, revision, token };
    } catch (err) {
      assertProfileReadActive(signal);
      // Ownership is decided FIRST, then the error is interpreted.
      //
      // An already-scoped failure — including everything notReadyFor decided
      // above — is passed through with the token it was raised with.
      // Re-wrapping would replace whoever actually owned it.
      if (isOwnerScopedLoadError(err)) throw err;
      // OWNER-CURRENTNESS decides, not realm validity. A read abandoned
      // because somebody else took the browser over belongs to nobody, and
      // tagging it with this token would hand a superseded screen a
      // capability it must never get. But an owner who is still exactly
      // current and has merely lost the proof that this browser's data is
      // theirs has a failure of their OWN — reported, or the screen they are
      // looking at waits on a spinner forever.
      if (!isTokenOwnerStillCurrent(token)) throw new OwnerNotReadyError();
      throw new OwnerScopedLoadError(token, err);
    }
  })();

  if (signal) return promise;
  inflightLoadProfile.set(key, promise);
  try {
    return await promise;
  } catch (err) {
    // A FAILED read is dropped from the dedup map immediately, not a
    // macrotask later: a same-uid re-observation (TOKEN_REFRESHED after a
    // grant is redeemed, a readiness recovery) does not advance the epoch,
    // so the retry it triggers hashes to this very key — and would be
    // handed back the rejection it is retrying.
    if (inflightLoadProfile.get(key) === promise) inflightLoadProfile.delete(key);
    throw err;
  } finally {
    // Clear after the current burst settles so a future explicit
    // re-fetch (e.g. after auth.uid() changes on this tab) goes to
    // the network again instead of getting a stale result.
    setTimeout(() => {
      if (inflightLoadProfile.get(key) === promise) inflightLoadProfile.delete(key);
    }, 0);
  }
}

/**
 * The id of the guest profile a Flow B merge has just archived in this
 * account's history. When the account already had a profile, the merge keeps
 * it and inserts the guest's as a revision-less profile_versions row stamped
 * with the merge's own time (034). The RPC does not return that row, so
 * /auth/callback asks for it here, right after the merge, in the same session.
 *
 * Why the newest revision-less row is that archive: browsers cannot insert
 * into profile_versions (029 revoked it) and every CAS save stamps its
 * revision, so the only revision-less rows are pre-029 history and what
 * merges write: the archive, plus the guest's own older history moved across
 * with its original times. A guest save that landed while the merge waited
 * for its lock can carry a later time than the archive, but it holds the same
 * profile the archive copied. The only way to get a different guest's profile
 * is another merge into this account committing between this merge and this
 * read (a second guest browser signing in to the same account at the same
 * moment, or a Retry that replays this grant after such a merge).
 *
 * Read-only, under the caller's own row-level security. Null when there is no
 * revision-less row; throws when the read failed or can no longer be
 * attributed to `token`.
 */
export async function findLatestProfileArchive(token: OwnerToken): Promise<string | null> {
  const id = await ensureAnonSession();
  if (!id || !isOwnerTokenValid(token, id)) throw new OwnerNotReadyError();
  const { data, error } = await supabase
    .from('profile_versions')
    .select('id')
    .eq('device_id', id)
    .is('profile_revision', null)
    .order('created_at', { ascending: false })
    .limit(1)
    .maybeSingle();
  if (!isOwnerTokenValid(token, id)) throw new OwnerNotReadyError();
  if (error) throw new Error(`Failed to find the archived guest profile: ${error.message}`);
  const archive = (data as { id?: unknown } | null)?.id;
  return typeof archive === 'string' && archive ? archive : null;
}

/**
 * The profile in the archived row `archiveId` (see findLatestProfileArchive),
 * read by its id under the caller's own row-level security. Null when that
 * row is gone, or when a later merge into this account archived another
 * revision-less row after it: then nothing may be restored in its place.
 *
 * Read-only. Restoring it is one revision-checked save of the whole profile
 * (saveWholeProfile in profile-sync); nothing here writes the table. Throws when a read
 * failed or can no longer be attributed to `token` — never "you have none".
 */
export async function loadArchivedGuestProfile(
  token: OwnerToken,
  archiveId: string,
): Promise<Record<string, unknown> | null> {
  const id = await ensureAnonSession();
  if (!id || !isOwnerTokenValid(token, id)) throw new OwnerNotReadyError();
  const { data, error } = await supabase
    .from('profile_versions')
    .select('id, profile_data, created_at')
    .eq('device_id', id)
    .eq('id', archiveId)
    .is('profile_revision', null)
    .maybeSingle();
  if (!isOwnerTokenValid(token, id)) throw new OwnerNotReadyError();
  if (error) throw new Error(`Failed to load the archived guest profile: ${error.message}`);
  if (!data) return null;
  const row = data as { profile_data?: unknown; created_at?: unknown };
  const profile = row.profile_data;
  if (!profile || typeof profile !== 'object' || Array.isArray(profile) || typeof row.created_at !== 'string') {
    throw new Error('Failed to load the archived guest profile: the stored copy is not a profile');
  }
  const { data: later, error: laterError } = await supabase
    .from('profile_versions')
    .select('id')
    .eq('device_id', id)
    .is('profile_revision', null)
    .gt('created_at', row.created_at)
    .limit(1);
  if (!isOwnerTokenValid(token, id)) throw new OwnerNotReadyError();
  if (laterError) throw new Error(`Failed to load the archived guest profile: ${laterError.message}`);
  if (!Array.isArray(later)) throw new Error('Failed to load the archived guest profile: unreadable history');
  return later.length > 0 ? null : profile as Record<string, unknown>;
}

// getFavorites is not a pure read: on success it backfills local-only ids up
// to the remote table and mirrors the merged result back into the local
// fallback. Both are private-write side effects (RLS protects the remote
// table but nothing protects the browser fallback), so this function
// captures its OWN owner token at invocation and re-validates it — using
// isOwnerTokenValid directly, not a throw, since a read degrading to
// "local-only for now" is the honest answer to "I can no longer trust this
// in-flight read for the current identity" — immediately before every
// side-effecting step, exactly like a write helper.
export async function getFavorites(): Promise<Set<string>> {
  return (await getFavoritesSnapshot()).ids;
}

async function readCloudFavoriteIds(deviceId: string, token: OwnerToken) {
  const query = () => supabase.from('favorites')
    .select('opportunity_id', { count: 'exact' })
    .order('opportunity_id', { ascending: true })
    .eq('device_id', deviceId);
  const remote = new Set<string>();
  let pagesWithRows = 0;
  const invalid = 'The full saved list could not be checked.';
  let page = await query();
  const total = page.count;
  for (;;) {
    if (!isOwnerTokenValid(token, deviceId)) return { ids: new Set<string>(), pagesWithRows, error: invalid };
    const { data, error, count } = page;
    if (error || !Array.isArray(data) || data.some(row => !row?.opportunity_id || typeof row.opportunity_id !== 'string')
      || (typeof total === 'number' && count !== total - remote.size)) {
      return { ids: remote, pagesWithRows, error: error?.message || invalid };
    }

    if (data.length > 0) pagesWithRows += 1;
    const previousSize = remote.size;
    for (const row of data) remote.add(row.opportunity_id);
    if (remote.size - previousSize !== data.length || (typeof total === 'number' && remote.size > total)) {
      return { ids: remote, pagesWithRows, error: invalid };
    }
    // Without an exact count even a short page can be capped by the server.
    if (total == null ? data.length === 0 : remote.size === total) break;
    if (!data.length) return { ids: remote, pagesWithRows, error: invalid };
    page = await query().gt('opportunity_id', data[data.length - 1].opportunity_id);
  }
  return { ids: remote, pagesWithRows, error: null };
}

/** A readable queue can supply individual favorites when the cloud read fails.
 * Only this request's confirmed union can establish a total or an empty state. */
export async function getFavoritesSnapshot(): Promise<FavoriteSnapshot> {
  let token = captureOwnerToken();

  const deviceId = await ensureAnonSession();
  if (!isOwnerTokenValid(token, deviceId)) {
    if (token.uid !== null) {
      // Do not return another owner's fallback to an abandoned account read.
      setStorageStatus('local-only', 'this browser could not confirm which account it belongs to');
      return { ids: new Set(), complete: false };
    }
    // token.uid === null: nothing had been resolved yet at capture time,
    // so this isn't abandoning a known identity — it's the browser's
    // first-ever resolution, which ensureAnonSession above just completed.
    // A null token is never a wildcard for a WRITE, but for a READ there
    // is no cross-account corruption risk in continuing under the
    // freshly-established identity — refusing to would silently omit
    // every server-side favorite on the very first load. Only continue if
    // the shared primitive's CURRENT state still exactly matches what was
    // just resolved (no further race since) — no retry loop beyond this
    // one immediate re-check.
    const freshToken = captureOwnerToken();
    if (!isOwnerTokenValid(freshToken, deviceId)) {
      setStorageStatus('local-only', 'this browser could not confirm which account it belongs to');
      return { ids: new Set(), complete: false };
    }
    token = freshToken;
  }
  const queue = readFavoriteQueue();
  const local = queue.ids;
  if (!deviceId) {
    // No session, so no cloud read happened. Same reason as above: the caller
    // must not read this as a confirmed empty shortlist.
    setStorageStatus('local-only', 'signed out of sync — showing what is saved on this device');
    return { ids: local, complete: !SUPABASE_CONFIGURED && queue.complete };
  }

  const first = await readCloudFavoriteIds(deviceId, token);
  let remote = first.ids;
  let readError = first.error;
  if (readError === null && first.pagesWithRows > 1 && isOwnerTokenValid(token, deviceId)) {
    // Counts after a cursor exclude rows already read. A second ordered scan
    // also detects an earlier deletion offset by a different newly saved ID.
    const verified = await readCloudFavoriteIds(deviceId, token);
    remote = verified.ids;
    readError = verified.error;
    if (readError === null && (first.ids.size !== remote.size || [...first.ids].some(id => !remote.has(id)))) {
      readError = 'The saved list changed while it was being read.';
    }
  }
  if (!isOwnerTokenValid(token, deviceId)) return { ids: new Set(), complete: false };
  if (readError !== null) {
    setStorageStatus('local-only', readError);
    return { ids: new Set([...remote, ...local]), complete: false };
  }

  const toPush = Array.from(local).filter(id => !remote.has(id));
  if (toPush.length > 0) {
    const rows = toPush.map(opportunity_id => ({ device_id: deviceId, opportunity_id }));
    const { error: insErr } = await supabase.from('favorites').insert(rows);
    if (!isOwnerTokenValid(token, deviceId)) return { ids: new Set(), complete: false };
    if (!insErr) {
      toPush.forEach(id => remote.add(id));
      writeFavFallback(new Set(), token);
    } else {
      // These are the student's saved labs and they still have not reached the
      // cloud, so they stay in the queue and stay in what this returns. Falling
      // through used to overwrite the queue with `remote` — which is exactly
      // the set that does not contain them — and then report 'synced'.
      console.warn('[ofe] favorites backfill failed:', insErr.message);
      toPush.forEach(id => remote.add(id));
      writeFavFallback(new Set(toPush), token);
      setStorageStatus('local-only', insErr.message);
      return { ids: remote, complete: queue.complete };
    }
  } else if (local.size > 0) {
    writeFavFallback(new Set(), token);
  }

  // The mirror is the queue of favorites that have NOT reached the cloud, not a
  // copy of the cloud — a synced favorite lives in its cloud row. Writing the
  // whole remote set here made every id look like a pending local-only write,
  // so the next load pushed deleted favorites back: un-star a lab, navigate,
  // and it was re-INSERTed and starred again on every device.
  setStorageStatus('synced');
  return { ids: remote, complete: queue.complete };
}

export async function toggleFavorite(
  opportunityId: string,
  isFaved: boolean,
  token: OwnerToken,
): Promise<boolean> {
  const deviceId = await ensureAnonSession();
  if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();

  if (!deviceId) {
    // Unconfigured Supabase / no session at all — local-only is the only
    // possible storage, and the token is already confirmed valid for it.
    const local = readFavFallback();
    if (isFaved) local.delete(opportunityId); else local.add(opportunityId);
    writeFavFallback(local, token);
    return !isFaved;
  }

  if (isFaved) {
    const { error } = await supabase
      .from('favorites')
      .delete()
      .eq('device_id', deviceId)
      .eq('opportunity_id', opportunityId);
    // Re-validate AFTER the remote round-trip, before resolving EITHER
    // outcome: if identity changed while this request was in flight, the
    // remote write may have genuinely landed for the OLD identity, but a
    // caller now rendering a different account/target must never be told
    // "removed" or "here is your persistence error" (which a caller could
    // act on with a stale-context degrade write) for a result that no
    // longer belongs to it. A caller's own generation guard is
    // defense-in-depth, not the only proof.
    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (error) {
      console.warn('[ofe] favorite delete failed:', error.message);
      const local = readFavFallback();
      local.delete(opportunityId);
      writeFavFallback(local, token);
      setStorageStatus('local-only', error.message);
    } else {
      setStorageStatus('synced');
    }
    return false;
  }

  const { error } = await supabase
    .from('favorites')
    .insert({ device_id: deviceId, opportunity_id: opportunityId });
  if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
  // 23505 = unique_violation: the favorite row already exists (double-click,
  // or a retry of a request that actually landed) — an idempotent success,
  // exactly like followProfessor. The cloud row and local mirror already
  // agree, so downgrading to 'local-only' here would be a false signal.
  if (error && error.code !== '23505') {
    console.warn('[ofe] favorite insert failed:', error.message);
    const local = readFavFallback();
    local.add(opportunityId);
    writeFavFallback(local, token);
    setStorageStatus('local-only', error.message);
  } else {
    setStorageStatus('synced');
  }
  return true;
}

// Concierge paid-intent capture: the user asked us to tailor + send their
// outreach for them ("apply for me"). Writes one row to the waitlist table under
// the same per-user RLS as favorites; `email` is how we reach them (their
// account email, or one they type if anonymous). Returns false on failure so the
// caller can keep the UI honest. See supabase/migrations/015_analytics_waitlist.sql.
export async function joinWaitlist(
  email: string | null,
  props: Record<string, unknown> = {},
  token: OwnerToken,
): Promise<boolean> {
  const deviceId = await ensureAnonSession();
  if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
  if (!deviceId) return false;

  const { error } = await supabase.from('waitlist').insert({
    device_id: deviceId,
    email: email || null,
    intent: 'apply_for_me',
    props,
  });
  if (error) {
    console.warn('[ofe] waitlist insert failed:', error.message);
    return false;
  }
  return true;
}

/**
 * "Apply to THIS one for me" — the same concierge intent as joinWaitlist, with
 * the target attached.
 *
 * The work a student is asking for is per-professor, so a request that does not
 * name the professor is not actionable by the person who has to do it. The
 * unique index from migration 033 makes a repeat ask idempotent rather than a
 * second job in the queue, so a duplicate is reported as success: the student's
 * request IS on file, which is the only thing the button claims.
 */
export async function requestConciergeApply(
  opportunityId: string,
  email: string | null,
  props: Record<string, unknown> = {},
  token: OwnerToken,
): Promise<boolean> {
  const deviceId = await ensureAnonSession();
  if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
  if (!deviceId) return false;

  const { error } = await supabase.from('waitlist').insert({
    device_id: deviceId,
    email: email || null,
    intent: 'apply_for_me',
    opportunity_id: opportunityId,
    props,
  });
  // 23505 = unique_violation: this student already asked for this target.
  if (error && error.code !== '23505') {
    console.warn('[ofe] concierge request insert failed:', error.message);
    return false;
  }
  return true;
}

/**
 * The targets this student has already asked us to handle.
 *
 * Returns null — not an empty set — when the answer is unknown, so a caller can
 * tell "you have asked for nothing" apart from "we could not find out". Drawing
 * a fresh button in the second case invites a student to ask for something they
 * already asked for.
 */
export async function loadConciergeRequests(): Promise<Set<string> | null> {
  const deviceId = await ensureAnonSession();
  if (!deviceId) return null;

  const { data, error } = await supabase
    .from('waitlist')
    .select('opportunity_id')
    .eq('device_id', deviceId)
    .not('opportunity_id', 'is', null);
  if (error) {
    console.warn('[ofe] concierge request load failed:', error.message);
    return null;
  }
  return new Set(
    (data ?? [])
      .map((row) => (row as { opportunity_id: string | null }).opportunity_id)
      .filter((id): id is string => !!id),
  );
}

export type FeedbackCategory = 'bug' | 'idea' | 'data_issue' | 'account' | 'other';

export interface FeedbackSubmission {
  message: string;
  /** Optional — only if the submitter wants a reply. */
  email?: string | null;
  /** Optional — null means the submitter didn't classify it (never guess). */
  category?: FeedbackCategory | null;
  subject?: string | null;
  /**
   * Per-composed-message idempotency token, reused verbatim across retries of
   * the SAME message and regenerated only after a confirmed send. Without it
   * an ambiguous failure (row committed, response lost) makes a retry open a
   * second ticket. Omit it and the partial unique index simply doesn't apply.
   */
  clientToken?: string | null;
  props?: Record<string, unknown>;
}

/**
 * Outcome of one submit attempt.
 *
 * A duplicate receipt confirms the submitted fields as well as the token.
 * An earlier version keeps the user's edited draft available to send separately.
 */
export type FeedbackResult =
  | { ok: true; reason: 'created'; id: string }
  | { ok: true; reason: 'duplicate'; id: string | null }
  | { ok: false; reason: 'no-session' | 'error' | 'earlier-version' };

/**
 * In-app feedback: a free-text comment / bug report / suggestion the user
 * sends via the feedback widget, stored under the same per-user RLS as
 * favorites.
 *
 * W15 (migration 026) turned these rows into TICKETS: they carry a category,
 * a subject, a handling status, and a client-minted idempotency token, and
 * the submitter may now read their own rows back (`feedback_select_own`).
 * That read policy is what makes `.select('id').single()` here return the
 * ticket UUID, which the widget shows the user as their reference — a claim
 * we can only make because the insert was confirmed.
 *
 * A retry reads the original submission under the same owner. Compare only
 * user-entered fields: the page path can change when a saved draft is reopened.
 * If the read fails, retain the token so the next retry can recover the receipt.
 *
 * Never throws; the widget branches on the discriminated result.
 * See supabase/migrations/016_feedback.sql + 026_feedback_tickets.sql.
 */
export async function submitFeedback(
  input: FeedbackSubmission,
  token: OwnerToken,
): Promise<FeedbackResult> {
  if (!isTokenOwnerStillCurrent(token)) return { ok: false, reason: 'no-session' };
  const deviceId = await ensureAnonSession();
  if (!isOwnerTokenValid(token, deviceId)) return { ok: false, reason: 'no-session' };
  if (!deviceId) return { ok: false, reason: 'no-session' };

  const clientToken = input.clientToken || null;
  const fields = {
    message: input.message,
    email: input.email || null,
    category: input.category || null,
    subject: input.subject || null,
  };
  const { data, error } = await supabase
    .from('feedback')
    .insert({
      device_id: deviceId,
      ...fields,
      client_token: clientToken,
      props: input.props ?? {},
    })
    .select('id')
    .single();

  if (!isOwnerTokenValid(token, deviceId)) return { ok: false, reason: 'no-session' };
  if (!error && data?.id) return { ok: true, reason: 'created', id: data.id as string };

  if (error?.code === '23505' && clientToken) {
    const { data: existing, error: readError } = await supabase
      .from('feedback')
      .select('id,message,email,category,subject')
      .eq('device_id', deviceId)
      .eq('client_token', clientToken)
      .maybeSingle();
    if (!isOwnerTokenValid(token, deviceId)) return { ok: false, reason: 'no-session' };
    if (readError) {
      console.warn('[ofe] feedback duplicate re-read failed:', readError.message);
    }
    if (readError || !existing?.id) return { ok: false, reason: 'error' };
    if (existing.message !== fields.message || existing.email !== fields.email
        || existing.category !== fields.category || existing.subject !== fields.subject) {
      return { ok: false, reason: 'earlier-version' };
    }
    return { ok: true, reason: 'duplicate', id: existing.id as string };
  }

  console.warn('[ofe] feedback insert failed:', error?.message ?? 'no row returned');
  return { ok: false, reason: 'error' };
}

export type InteractionType = 'contacted' | 'applied' | 'replied' | 'rejected' | 'interviewing' | 'dismissed';

export interface InteractionRecord {
  type: InteractionType;
  notes?: string;
  remind_at?: string;
  last_contacted_at?: string;
  updated_at?: string;
}

// Thrown by every Tracker helper on a resolvable-but-unusable identity
// (Supabase unconfigured, anon sign-in failed): Tracker has no local
// fallback, so unlike favorites this must never degrade to a silent no-op.
class TrackerStorageUnavailableError extends Error {
  constructor() {
    super('interaction persistence is unavailable');
    this.name = 'TrackerStorageUnavailableError';
  }
}

export async function trackInteraction(
  opportunityId: string,
  type: InteractionType,
  token: OwnerToken,
): Promise<void> {
  return enqueuePrivateWrite(token, opportunityId, async () => {
    const deviceId = await ensureAnonSession();
    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (!deviceId) throw new TrackerStorageUnavailableError();

    const { error } = await supabase.from('interactions').upsert(
      {
        device_id: deviceId,
        opportunity_id: opportunityId,
        interaction_type: type,
        updated_at: new Date().toISOString(),
      },
      { onConflict: 'device_id,opportunity_id' },
    );
    // Re-validate AFTER the remote round-trip, before treating either
    // outcome as final: if identity changed while this request was in
    // flight, the write may have genuinely landed for the OLD identity,
    // but the current caller (now rendering a different account/target)
    // must never be told "success" or "here is your persistence error" —
    // both would be acted on by a context this result no longer belongs
    // to. A caller's own generation guard is defense-in-depth, not the
    // only proof.
    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (error) throw new Error(error.message);
  });
}

/**
 * Atomic Tracker "dismiss": sets interaction_type='dismissed' and
 * (optionally, in the SAME statement) the final notes text, in exactly
 * ONE enqueuePrivateWrite call.
 *
 * This exists because chaining two separately-awaited helpers —
 * updateInteractionDetails(notes) then trackInteraction('dismissed') — has
 * a real race: the second call is not even INVOKED (let alone enqueued)
 * until the first one's promise resolves, leaving a window between them
 * where a DIFFERENT surface acting on the SAME (owner, opportunityId) —
 * e.g. the user hits Back to /results mid-flush and clicks a different
 * status there — can enqueue its own write and land BETWEEN the two,
 * ending up overridden by the stale dismiss's second call once it finally
 * gets its turn. Worse, trackInteraction UPSERTs: if that intervening
 * action was a REMOVE (a real DELETE), the stale dismiss's late upsert
 * would silently resurrect the row.
 *
 * A single atomic call closes both holes: it reserves its ONE queue slot
 * the instant it's invoked (nothing can be interleaved inside it), and it
 * uses UPDATE, not upsert — so if the row is gone by the time this runs
 * (a REMOVE beat it into the queue), it fails closed on the exact-one
 * check below instead of inserting a fresh row.
 *
 * Requires an EXACT one-row, matching-id match (like
 * updateInteractionDetails, unlike removeInteraction's DELETE-is-
 * idempotent stance) — a Tracker row being dismissed is known to already
 * exist; zero rows means something else (a concurrent REMOVE) beat this
 * to the row, and resurrecting it via upsert would be exactly the bug
 * this helper exists to prevent.
 */
export async function dismissInteraction(
  opportunityId: string,
  /** undefined = leave notes untouched; string | null = set it in the
   *  SAME statement as the status change. */
  notes: string | null | undefined,
  token: OwnerToken,
): Promise<void> {
  return enqueuePrivateWrite(token, opportunityId, async () => {
    const deviceId = await ensureAnonSession();
    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (!deviceId) throw new TrackerStorageUnavailableError();

    const patch: { interaction_type: InteractionType; updated_at: string; notes?: string | null } = {
      interaction_type: 'dismissed',
      updated_at: new Date().toISOString(),
    };
    if (notes !== undefined) patch.notes = notes;

    const { data, error } = await supabase
      .from('interactions')
      .update(patch)
      .eq('device_id', deviceId)
      .eq('opportunity_id', opportunityId)
      .select('opportunity_id');

    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (error) throw new Error(error.message);
    if (!data || data.length !== 1 || data[0].opportunity_id !== opportunityId) {
      throw new Error('dismissInteraction: expected exactly one matching interaction row');
    }
  });
}

/**
 * Patch notes/reminder/contact-date on an existing interaction row.
 *
 * W14 truthful-write contract: returns true ONLY when the UPDATE succeeded
 * without error; false when the session is unavailable or the write failed.
 * Callers own the failure UX — show a failed-save state / revert optimistic
 * edits on false instead of pretending the save landed.
 */
export async function updateInteractionDetails(
  opportunityId: string,
  patch: { notes?: string | null; remind_at?: string | null; last_contacted_at?: string | null },
  token: OwnerToken,
): Promise<void> {
  return enqueuePrivateWrite(token, opportunityId, async () => {
    const deviceId = await ensureAnonSession();
    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (!deviceId) throw new TrackerStorageUnavailableError();

    // .select() turns the UPDATE into a RETURNING query — without it, an
    // UPDATE that matches ZERO rows (the interaction was deleted, or the
    // device_id/opportunity_id pair never existed) succeeds with
    // {error: null}, indistinguishable from a real update. A caller
    // treating that as success would show "Saved" for a write that never
    // touched anything.
    const { data, error } = await supabase
      .from('interactions')
      .update({ ...patch, updated_at: new Date().toISOString() })
      .eq('device_id', deviceId)
      .eq('opportunity_id', opportunityId)
      .select('opportunity_id');

    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (error) throw new Error(error.message);
    // Exactly one row, matching the requested id — not merely "at least
    // one". (device_id, opportunity_id) is a unique key, so a correct
    // update can only ever affect one row; anything else (zero, more than
    // one, or a returned id that doesn't match what was asked for) is a
    // contract violation on the anomaly path, never the normal one, and
    // must fail closed rather than be waved through as "some rows came
    // back so it must be fine." Unlike removeInteraction, this is NOT
    // idempotent-safe to treat a mismatch as success: new data with
    // nowhere confirmed to have landed is a real failure.
    if (!data || data.length !== 1 || data[0].opportunity_id !== opportunityId) {
      throw new Error('updateInteractionDetails: expected exactly one matching interaction row');
    }
  });
}

const INTERACTION_STATUS_FIELDS = 'opportunity_id, interaction_type';
const INTERACTION_DETAIL_FIELDS = 'opportunity_id, interaction_type, notes, remind_at, last_contacted_at, updated_at';

// !deviceId (Supabase unconfigured / anon sign-in permanently failed) is a
// confirmed local-only degrade: there is no device_id a server row could be
// scoped to, so "no interactions" is true, not a guess. A query error is
// the opposite — a row may well exist and we simply failed to read it — so
// it throws rather than silently degrading to the same empty result. A
// caller that swallowed this into "no interactions" would let a mutation
// built on that map (track/remove) blindly overwrite a real status it
// simply failed to see (see use-opportunity-detail.ts's interactionError).
export async function getInteractions(): Promise<Map<string, InteractionType>> {
  const deviceId = await ensureAnonSession();
  if (!deviceId) return new Map();

  return readInteractionMap(deviceId, INTERACTION_STATUS_FIELDS, row => row.interaction_type);
}

/**
 * Full interaction records (status + notes + reminders) for the current
 * identity.
 *
 * W14 truthful zero-state contract: an empty Map MEANS the user has zero
 * tracked interactions — never a swallowed failure. When no session can be
 * established this throws 'session-unavailable'; when the query fails it
 * flips the storage banner to 'local-only' and throws with the Supabase
 * error message. Callers own the failure UX (dashboard/tracker render error
 * states instead of confident zeros).
 */
export async function getInteractionsFull(): Promise<Map<string, InteractionRecord>> {
  const deviceId = await ensureAnonSession();
  if (!deviceId) {
    // Unconfigured Supabase is the DESIGNED local-only mode (disclosed by
    // the storage banner, which ensureAnonSession just flipped): there are
    // genuinely zero synced interactions, so an empty Map is the truthful
    // answer. Only a CONFIGURED environment failing to produce a session is
    // an error (W14) — that's the false-zero case the throw exists for.
    if (!SUPABASE_CONFIGURED) return new Map();
    throw new Error('session-unavailable');
  }

  return readInteractionMap(deviceId, INTERACTION_DETAIL_FIELDS, row => ({
    type: row.interaction_type,
    notes: row.notes ?? undefined,
    remind_at: row.remind_at ?? undefined,
    last_contacted_at: row.last_contacted_at ?? undefined,
    updated_at: row.updated_at ?? undefined,
  }));
}

async function readInteractionMap<T>(
  deviceId: string,
  columns: typeof INTERACTION_STATUS_FIELDS | typeof INTERACTION_DETAIL_FIELDS,
  project: (row: {
    interaction_type: InteractionType; notes?: string | null; remind_at?: string | null;
    last_contacted_at?: string | null; updated_at?: string | null;
  }) => T,
): Promise<Map<string, T>> {
  const owner = captureOwnerToken();
  const query = () => {
    const table = supabase.from('interactions');
    const selected = columns === INTERACTION_STATUS_FIELDS
      ? table.select(INTERACTION_STATUS_FIELDS, { count: 'exact' })
      : table.select(INTERACTION_DETAIL_FIELDS, { count: 'exact' });
    return selected.eq('device_id', deviceId).order('opportunity_id', { ascending: true });
  };

  let page = await query();
  const total = page.count;
  const result = new Map<string, T>();
  for (;;) {
    if (!isOwnerTokenValid(owner, deviceId)) throw new Error('session-unavailable');
    if (page.error) throw new Error(page.error.message);
    const data = page.data;
    // On a continuation PostgREST counts only IDs beyond the cursor.
    if (!Array.isArray(data) || (typeof total === 'number' && page.count !== total - result.size)) {
      throw new Error('The full tracker could not be read.');
    }
    for (const row of data) {
      if (!row || typeof row.opportunity_id !== 'string' || !row.opportunity_id || !row.interaction_type
        || result.has(row.opportunity_id)) throw new Error('The full tracker could not be read.');
      result.set(row.opportunity_id, project(row));
    }
    if (total == null ? data.length === 0 : result.size === total) return result;
    if (!data.length || (total != null && result.size > total)) throw new Error('The full tracker could not be read.');
    page = await query().gt('opportunity_id', data[data.length - 1].opportunity_id);
  }
}

export async function getInteractionDetail(
  opportunityId: string,
): Promise<InteractionRecord | null> {
  const deviceId = await ensureAnonSession();
  if (!deviceId) return null;

  const { data, error } = await supabase
    .from('interactions')
    .select('interaction_type, notes, remind_at, last_contacted_at, updated_at')
    .eq('device_id', deviceId)
    .eq('opportunity_id', opportunityId)
    .maybeSingle();

  if (error) throw new Error(error.message);
  if (!data) return null; // confirmed absence — maybeSingle found no row, not a failure to look
  return {
    type: data.interaction_type,
    notes: data.notes ?? undefined,
    remind_at: data.remind_at ?? undefined,
    last_contacted_at: data.last_contacted_at ?? undefined,
    updated_at: data.updated_at ?? undefined,
  };
}

export async function removeInteraction(opportunityId: string, token: OwnerToken): Promise<void> {
  return enqueuePrivateWrite(token, opportunityId, async () => {
    const deviceId = await ensureAnonSession();
    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (!deviceId) throw new TrackerStorageUnavailableError();
    const { error } = await supabase
      .from('interactions')
      .delete()
      .eq('device_id', deviceId)
      .eq('opportunity_id', opportunityId);
    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (error) throw new Error(error.message);
    // Deliberately NOT checking for a zero-row match the way
    // updateInteractionDetails does — deletion is idempotent, and a
    // zero-row DELETE (query succeeded, nothing matched) most likely means
    // an EARLIER attempt's request already landed but its response was
    // lost (a network timeout, say) before the caller ever learned it
    // succeeded. The target state — this row absent — is already true
    // either way. Treating it as a failure would strand a Retry on a row
    // that can never reappear, looping forever on a delete that already
    // happened. An UPDATE has no such idempotent reading: a zero-row match
    // there means the caller's new data was silently dropped nowhere, a
    // real failure, not a no-op.
  });
}

// Atomic replacement for the old client read (getInteractionDetail) ->
// conditional upsert (trackInteraction) -> metadata update
// (updateInteractionDetails) Cold Email confirm flow, which was TOCTOU: two
// concurrent confirms (or a confirm racing a manual status change) could
// interleave their reads and writes and silently downgrade an advanced
// status back to 'applied'. See supabase/migrations/027_confirm_interaction_
// contact.sql — one INSERT ... ON CONFLICT DO UPDATE that only ever creates
// the row as 'contacted' (NOT 'applied': a confirmed cold-email send is an
// outreach contact, never an application claim made on the user's behalf) or
// refreshes last_contacted_at (+ an explicitly supplied remind_at); it can
// never touch interaction_type or notes, so an existing further-along status
// and any notes survive byte-for-byte.
//
// That preservation is why callers must read the RETURNED status rather than
// assume 'contacted': a row already marked rejected or dismissed comes back
// unchanged, and the reminders cron selects neither.
export async function confirmInteractionContact(
  opportunityId: string,
  token: OwnerToken,
  remindAt?: string | null,
): Promise<InteractionRecord> {
  return enqueuePrivateWrite(token, opportunityId, async () => {
    const deviceId = await ensureAnonSession();
    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (!deviceId) throw new TrackerStorageUnavailableError();

    const { data, error } = await supabase.rpc('confirm_interaction_contact', {
      p_expected_device_id: deviceId,
      p_opportunity_id: opportunityId,
      p_remind_at: remindAt ?? null,
    });
    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (error) throw new Error(error.message);
    const row = (Array.isArray(data) ? data[0] : data) as {
      interaction_type: InteractionType;
      notes: string | null;
      remind_at: string | null;
      last_contacted_at: string | null;
      updated_at: string | null;
    } | undefined;
    if (!row) throw new Error('confirm_interaction_contact returned no row');
    return {
      type: row.interaction_type,
      notes: row.notes ?? undefined,
      remind_at: row.remind_at ?? undefined,
      last_contacted_at: row.last_contacted_at ?? undefined,
      updated_at: row.updated_at ?? undefined,
    };
  });
}

export interface ConfirmContactEventResult {
  event: ContactEvent;
  /** A replay after the user removed their tracker entry preserves its absence. */
  interaction: InteractionRecord | null;
  replayed: boolean;
}
function contactOwner(origin: OwnerToken): void {
  if (!isOwnerTokenValid(origin, origin.uid)) throw new OwnerMismatchError();
}
function contactInteraction(value: unknown, owner: string, opportunityId: string, replayed: boolean): InteractionRecord {
  const statuses = new Set(['contacted', 'applied', 'replied', 'rejected', 'interviewing', 'dismissed']);
  if (!contactRecord(value) || value.device_id !== owner || value.opportunity_id !== opportunityId || !statuses.has(value.interaction_type as string)
    || (value.notes !== null && typeof value.notes !== 'string')
    || (value.remind_at !== null && (typeof value.remind_at !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value.remind_at) || contactTimestamp(`${value.remind_at}T00:00:00Z`) === null))
    || (value.last_contacted_at === null ? !replayed : contactTimestamp(value.last_contacted_at) === null)
    || (value.updated_at === null ? !replayed : contactTimestamp(value.updated_at) === null)) {
    throw new ContactEventError('invalid_receipt');
  }
  return { type: value.interaction_type as InteractionType, notes: value.notes as string | undefined ?? undefined,
    remind_at: value.remind_at as string | undefined ?? undefined,
    last_contacted_at: value.last_contacted_at as string | undefined ?? undefined, updated_at: value.updated_at as string | undefined ?? undefined };
}
/** Saves an exact immutable snapshot and updates the tracker atomically. An
 * uncertain result is never retried with a new ID or downgraded to the legacy
 * summary-only RPC. Reusing the same ID with different content is a conflict. */
export async function confirmContactEvent(opportunityId: string, input: ContactEventInput,
  token: OwnerToken): Promise<ConfirmContactEventResult> {
  const origin = { ...token };
  contactOwner(origin);
  if (!validContactTarget(opportunityId)) throw new ContactEventError('invalid_input');
  const snapshot = snapshotContactEventInput(input);
  return enqueuePrivateWrite(origin, opportunityId, async () => {
    try {
      contactOwner(origin);
      const deviceId = await ensureAnonSession();
      contactOwner(origin);
      if (!isOwnerTokenValid(origin, deviceId)) throw new OwnerMismatchError();
      if (!deviceId) throw new ContactEventError('unavailable');
      const { data, error } = await supabase.rpc('confirm_contact_event', {
        p_expected_device_id: deviceId, p_event_id: snapshot.id, p_opportunity_id: opportunityId,
        p_recipient: snapshot.recipient, p_subject: snapshot.subject, p_body: snapshot.body,
        p_materials: snapshot.materialRefs, p_actual_sent_at: snapshot.actualSentAt,
      });
      contactOwner(origin);
      if (error) {
        if (error.code === '23505' && error.message === 'contact_event_conflict') throw new ContactEventError('conflict');
        if (error.code === '42501' && error.message === 'identity_changed') throw new OwnerMismatchError();
        if (error.code === '22023' && error.message === 'invalid_contact_event') throw new ContactEventError('invalid_input');
        if (error.code === 'P0002' && error.message === 'private_target_unavailable') throw new ContactEventError('target_unavailable');
        throw new ContactEventError('unavailable');
      }
      if (!contactRecord(data) || typeof data.replayed !== 'boolean') throw new ContactEventError('invalid_receipt');
      const event = parseContactEvent(data.event, deviceId, opportunityId);
      if (!contactEventMatches(event, snapshot)) throw new ContactEventError('invalid_receipt');
      if (data.interaction === null && !data.replayed) throw new ContactEventError('invalid_receipt');
      const interaction = data.interaction === null ? null : contactInteraction(data.interaction, deviceId, opportunityId, data.replayed);
      return { event, interaction, replayed: data.replayed };
    } catch (error) {
      contactOwner(origin);
      if (error instanceof OwnerMismatchError || error instanceof ContactEventError) throw error;
      throw new ContactEventError('unavailable');
    }
  });
}
/** Only successful [] means no recorded events. Page boundaries preserve
 * PostgreSQL microseconds and the event UUID, including tied timestamps. */
export async function getContactEvents(opportunityId: string,
  options: { cursor?: ContactEventsCursor; limit?: number } = {}): Promise<ContactEventsPage> {
  const origin = { ...captureOwnerToken() };
  try {
    contactOwner(origin);
    const limit = options.limit ?? 20;
    if (!validContactTarget(opportunityId) || !Number.isInteger(limit) || limit < 1 || limit > 100) throw new ContactHistoryLoadError();
    const cursor = options.cursor === undefined ? null : snapshotContactCursor(options.cursor);
    const deviceId = await ensureAnonSession();
    contactOwner(origin);
    if (!isOwnerTokenValid(origin, deviceId)) throw new OwnerMismatchError();
    if (!deviceId) throw new ContactHistoryLoadError();
    let query = supabase.from('contact_events')
      .select('event_id, device_id, opportunity_id, recipient, subject, body, materials, actual_sent_at, confirmed_at, confirmation_source')
      .eq('device_id', deviceId).eq('opportunity_id', opportunityId)
      .order('confirmed_at', { ascending: false }).order('event_id', { ascending: false });
    if (cursor) query = query.or(`confirmed_at.lt.${cursor.confirmedAt},and(confirmed_at.eq.${cursor.confirmedAt},event_id.lt.${cursor.id})`);
    const { data, error } = await query.limit(limit + 1);
    contactOwner(origin);
    if (error || !Array.isArray(data) || data.length > limit + 1) throw new ContactHistoryLoadError();
    const events = data.map(row => parseContactEvent(row, deviceId, opportunityId));
    if (new Set(events.map(event => event.id)).size !== events.length
      || events.some((event, index) => (cursor && !contactEventBefore(event, cursor))
        || (index > 0 && !contactEventBefore(event, events[index - 1])))) throw new ContactHistoryLoadError();
    const hasMore = events.length > limit;
    const page = events.slice(0, limit);
    const last = page.at(-1);
    return { events: page, hasMore, nextCursor: hasMore && last ? { confirmedAt: last.confirmedAt, id: last.id } : null };
  } catch (error) {
    contactOwner(origin);
    if (error instanceof OwnerMismatchError) throw error;
    throw new ContactHistoryLoadError();
  }
}

export interface ConfirmApplicationEventResult {
  event: ApplicationEvent;
  interaction: InteractionRecord | null;
  replayed: boolean;
}
function applicationInteraction(value: unknown, owner: string, opportunityId: string, replayed: boolean): InteractionRecord {
  const statuses = new Set(['contacted', 'applied', 'replied', 'rejected', 'interviewing', 'dismissed']);
  if (!contactRecord(value) || value.device_id !== owner || value.opportunity_id !== opportunityId || !statuses.has(value.interaction_type as string)
    || (!replayed && value.interaction_type === 'contacted')
    || (value.notes !== null && typeof value.notes !== 'string')
    || (value.remind_at !== null && (typeof value.remind_at !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value.remind_at) || contactTimestamp(`${value.remind_at}T00:00:00Z`) === null))
    || (value.last_contacted_at !== null && contactTimestamp(value.last_contacted_at) === null)
    || (value.updated_at === null ? !replayed : contactTimestamp(value.updated_at) === null)) throw new ApplicationEventError('invalid_receipt');
  return { type: value.interaction_type as InteractionType, notes: value.notes as string | undefined ?? undefined,
    remind_at: value.remind_at as string | undefined ?? undefined, last_contacted_at: value.last_contacted_at as string | undefined ?? undefined,
    updated_at: value.updated_at as string | undefined ?? undefined };
}
async function assertPreparedOrRecordedApplication(origin: OwnerToken, opportunityId: string, snapshot: ApplicationEventInput): Promise<void> {
  const pending = readPendingApplicationAttempts(origin, opportunityId);
  if (pending.some(attempt => applicationEventMatches(attempt.input, snapshot))) return;
  // Another tab may have settled this exact request already. A successful
  // immutable event lookup permits replay, never a new unprepared insert.
  const recorded = await getApplicationEvent(opportunityId, snapshot.id, origin);
  contactOwner(origin);
  if (!recorded) throw new ApplicationEventError('unavailable');
  if (!applicationEventMatches(recorded, snapshot)) throw new ApplicationEventError('conflict');
}
/** A durably prepared attempt or an exact independently verified existing
 * event may reach the RPC. Uncertain requests keep their ID and snapshot,
 * with no fallback to a status-only write or an unprepared new insertion. */
export async function confirmApplicationEvent(opportunityId: string, input: ApplicationEventInput,
  token: OwnerToken): Promise<ConfirmApplicationEventResult> {
  const origin = { ...token }; contactOwner(origin);
  if (!validContactTarget(opportunityId)) throw new ApplicationEventError('invalid_input');
  const snapshot = snapshotApplicationEventInput(input);
  return enqueuePrivateWrite(origin, opportunityId, async () => {
    try {
      contactOwner(origin); readPendingApplicationAttempts(origin, opportunityId);
      const deviceId = await ensureAnonSession();
      contactOwner(origin);
      if (!isOwnerTokenValid(origin, deviceId)) throw new OwnerMismatchError();
      if (!deviceId) throw new ApplicationEventError('unavailable');
      await assertPreparedOrRecordedApplication(origin, opportunityId, snapshot);
      contactOwner(origin);
      const { data, error } = await supabase.rpc('confirm_application_event', {
        p_expected_device_id: deviceId, p_event_id: snapshot.id, p_opportunity_id: opportunityId,
        p_channel: snapshot.channel, p_destination: snapshot.destination, p_actual_submitted_at: snapshot.submittedAt,
        p_notes: snapshot.notes, p_result_note: snapshot.resultNote, p_next_step: snapshot.nextStep,
      });
      contactOwner(origin);
      if (error) {
        if (error.code === '23505' && error.message === 'application_event_conflict') throw new ApplicationEventError('conflict');
        if (error.code === '42501' && error.message === 'identity_changed') throw new OwnerMismatchError();
        if (error.code === '22023' && error.message === 'invalid_application_event') throw new ApplicationEventError('invalid_input');
        if (error.code === 'P0002' && error.message === 'private_target_unavailable') throw new ApplicationEventError('target_unavailable');
        throw new ApplicationEventError('unavailable');
      }
      if (!contactRecord(data) || typeof data.replayed !== 'boolean') throw new ApplicationEventError('invalid_receipt');
      const event = parseApplicationEvent(data.event, deviceId, opportunityId);
      if (!applicationEventMatches(event, snapshot) || (data.interaction === null && !data.replayed)) throw new ApplicationEventError('invalid_receipt');
      const interaction = data.interaction === null ? null : applicationInteraction(data.interaction, deviceId, opportunityId, data.replayed);
      return { event, interaction, replayed: data.replayed };
    } catch (error) {
      contactOwner(origin);
      if (error instanceof OwnerMismatchError || error instanceof ApplicationEventError) throw error;
      throw new ApplicationEventError('unavailable');
    }
  });
}
const APPLICATION_EVENT_COLUMNS = 'event_id, device_id, opportunity_id, channel, destination, actual_submitted_at, notes, result_note, next_step, confirmed_at, confirmation_source';
/** Successful empty pages are distinct from failed or malformed reads. */
export async function getApplicationEvents(opportunityId: string,
  options: { cursor?: ApplicationEventCursor; limit?: number } = {}): Promise<ApplicationEventsPage> {
  const origin = { ...captureOwnerToken() };
  try {
    contactOwner(origin);
    const limit = options.limit ?? 20;
    if (!validContactTarget(opportunityId) || !Number.isInteger(limit) || limit < 1 || limit > 100) throw new ApplicationHistoryLoadError();
    const cursor = options.cursor === undefined ? null : snapshotApplicationCursor(options.cursor);
    const deviceId = await ensureAnonSession();
    contactOwner(origin);
    if (!isOwnerTokenValid(origin, deviceId)) throw new OwnerMismatchError();
    if (!deviceId) throw new ApplicationHistoryLoadError();
    let query = supabase.from('application_events').select(APPLICATION_EVENT_COLUMNS)
      .eq('device_id', deviceId).eq('opportunity_id', opportunityId)
      .order('confirmed_at', { ascending: false }).order('event_id', { ascending: false });
    if (cursor) query = query.or(`confirmed_at.lt.${cursor.confirmedAt},and(confirmed_at.eq.${cursor.confirmedAt},event_id.lt.${cursor.id})`);
    const { data, error } = await query.limit(limit + 1);
    contactOwner(origin);
    if (error || !Array.isArray(data) || data.length > limit + 1) throw new ApplicationHistoryLoadError();
    const events = data.map(row => parseApplicationEvent(row, deviceId, opportunityId));
    if (new Set(events.map(event => event.id)).size !== events.length
      || events.some((event, index) => (cursor && !applicationEventBefore(event, cursor))
        || (index > 0 && !applicationEventBefore(event, events[index - 1])))) throw new ApplicationHistoryLoadError();
    const hasMore = events.length > limit; const page = events.slice(0, limit); const last = page.at(-1);
    return { events: page, hasMore, nextCursor: hasMore && last ? { confirmedAt: last.confirmedAt, id: last.id } : null };
  } catch (error) {
    contactOwner(origin);
    if (error instanceof OwnerMismatchError) throw error;
    throw new ApplicationHistoryLoadError();
  }
}
/** Reconcile an uncertain attempt by its ID; absence is authoritative only
 * after a successful owner/target-scoped lookup. This never sends or writes. */
export async function getApplicationEvent(opportunityId: string, id: string,
  token: OwnerToken = captureOwnerToken()): Promise<ApplicationEvent | null> {
  const origin = { ...token };
  try {
    contactOwner(origin);
    if (!validContactTarget(opportunityId) || typeof id !== 'string' || !APPLICATION_EVENT_UUID.test(id)) throw new ApplicationHistoryLoadError();
    const deviceId = await ensureAnonSession();
    contactOwner(origin);
    if (!isOwnerTokenValid(origin, deviceId)) throw new OwnerMismatchError();
    if (!deviceId) throw new ApplicationHistoryLoadError();
    const { data, error } = await supabase.from('application_events').select(APPLICATION_EVENT_COLUMNS)
      .eq('device_id', deviceId).eq('opportunity_id', opportunityId).eq('event_id', id).limit(2);
    contactOwner(origin);
    if (error || !Array.isArray(data) || data.length > 1) throw new ApplicationHistoryLoadError();
    if (!data.length) return null;
    const event = parseApplicationEvent(data[0], deviceId, opportunityId);
    if (event.id !== id) throw new ApplicationHistoryLoadError();
    return event;
  } catch (error) {
    contactOwner(origin);
    if (error instanceof OwnerMismatchError) throw error;
    throw new ApplicationHistoryLoadError();
  }
}

function parseOutcomeNote(value: unknown, owner: string): OutcomeNote {
  if (!contactRecord(value) || value.device_id !== owner || typeof value.note_id !== 'string'
    || !APPLICATION_EVENT_UUID.test(value.note_id) || !validContactTarget(value.opportunity_id)
    || typeof value.body !== 'string' || outcomeNoteBodyProblem(value.body) !== null
    || (value.outcome !== null && !OUTCOME_NOTE_OUTCOMES.includes(value.outcome as OutcomeNoteOutcome))
    || contactTimestamp(value.recorded_at) === null) throw new OutcomeNoteError('unavailable');
  return { id: value.note_id, opportunityId: value.opportunity_id, body: value.body,
    outcome: value.outcome as OutcomeNoteOutcome | null, recordedAt: value.recorded_at as string };
}
/** Appends one note. The same noteId with the same text replays the saved
 *  note (no duplicate, outcome not applied again); `status` is the summary
 *  status the server holds afterwards, null when there is no summary row. */
export async function appendOutcomeNote(opportunityId: string,
  input: { noteId: string; body: string; outcome: OutcomeNoteOutcome | null },
  token: OwnerToken): Promise<{ note: OutcomeNote; status: InteractionType | null; replayed: boolean }> {
  const origin = { ...token }; contactOwner(origin);
  const snapshot = { ...input };
  if (!validContactTarget(opportunityId) || !APPLICATION_EVENT_UUID.test(snapshot.noteId)
    || outcomeNoteBodyProblem(snapshot.body) !== null
    || (snapshot.outcome !== null && !OUTCOME_NOTE_OUTCOMES.includes(snapshot.outcome))) throw new OutcomeNoteError('invalid_input');
  return enqueuePrivateWrite(origin, opportunityId, async () => {
    try {
      const deviceId = await ensureAnonSession();
      contactOwner(origin);
      if (!isOwnerTokenValid(origin, deviceId)) throw new OwnerMismatchError();
      if (!deviceId) throw new OutcomeNoteError('unavailable');
      const { data, error } = await supabase.rpc('append_outcome_note', {
        p_expected_device_id: deviceId, p_note_id: snapshot.noteId, p_opportunity_id: opportunityId,
        p_body: snapshot.body, p_outcome: snapshot.outcome,
      });
      contactOwner(origin);
      if (error) {
        if (error.code === '23505' && error.message === 'outcome_note_conflict') throw new OutcomeNoteError('conflict');
        if (error.code === '42501' && error.message === 'identity_changed') throw new OwnerMismatchError();
        if (error.code === '22023' && error.message === 'invalid_outcome_note') throw new OutcomeNoteError('invalid_input');
        if (error.code === 'P0002' && error.message === 'private_target_unavailable') throw new OutcomeNoteError('target_unavailable');
        throw new OutcomeNoteError('unavailable');
      }
      if (!contactRecord(data) || typeof data.replayed !== 'boolean') throw new OutcomeNoteError('unavailable');
      const note = parseOutcomeNote(data.note, deviceId);
      if (note.id !== snapshot.noteId || note.opportunityId !== opportunityId || note.body !== snapshot.body
        || note.outcome !== snapshot.outcome) throw new OutcomeNoteError('unavailable');
      const summary = data.interaction;
      const statuses = new Set(['contacted', 'applied', 'replied', 'rejected', 'interviewing', 'dismissed']);
      if (summary !== null && (!contactRecord(summary) || summary.device_id !== deviceId
        || summary.opportunity_id !== opportunityId || !statuses.has(summary.interaction_type as string))) throw new OutcomeNoteError('unavailable');
      const status = summary === null ? null : summary.interaction_type as InteractionType;
      if (!data.replayed && snapshot.outcome !== null && status !== snapshot.outcome) throw new OutcomeNoteError('unavailable');
      return { note, status, replayed: data.replayed };
    } catch (error) {
      contactOwner(origin);
      if (error instanceof OwnerMismatchError || error instanceof OutcomeNoteError) throw error;
      throw new OutcomeNoteError('unavailable');
    }
  });
}
const OUTCOME_NOTE_PAGE_SIZE = 1000;

/** Every outcome note of the current owner, newest first per target, paged
 *  past PostgREST's 1000-row default cap. A failed page throws; the read is
 *  never a partial or empty list. A row this browser cannot show is skipped
 *  alone rather than failing the list. */
export async function getOutcomeNotes(token: OwnerToken): Promise<Map<string, OutcomeNote[]>> {
  const origin = { ...token };
  contactOwner(origin);
  const deviceId = await ensureAnonSession();
  contactOwner(origin);
  if (!isOwnerTokenValid(origin, deviceId)) throw new OwnerMismatchError();
  if (!deviceId) throw new OutcomeNoteError('unavailable');
  const byTarget = new Map<string, OutcomeNote[]>();
  const seen = new Set<string>();
  for (let offset = 0; ; offset += OUTCOME_NOTE_PAGE_SIZE) {
    const { data, error } = await supabase.from('outcome_notes')
      .select('note_id, device_id, opportunity_id, body, outcome, recorded_at')
      .eq('device_id', deviceId)
      .order('recorded_at', { ascending: false }).order('note_id', { ascending: false })
      .range(offset, offset + OUTCOME_NOTE_PAGE_SIZE - 1);
    contactOwner(origin);
    if (error || !Array.isArray(data)) throw new OutcomeNoteError('unavailable');
    for (const row of data) {
      let note: OutcomeNote;
      try { note = parseOutcomeNote(row, deviceId); } catch { continue; }
      // A note saved in another tab while paging pushes the rows down one,
      // so the next page repeats the last row of this one.
      if (seen.has(note.id)) continue;
      seen.add(note.id);
      byTarget.set(note.opportunityId, [...(byTarget.get(note.opportunityId) ?? []), note]);
    }
    if (data.length < OUTCOME_NOTE_PAGE_SIZE) return byTarget;
  }
}

export interface StatusChange {
  fromStatus: InteractionType | null;
  toStatus: InteractionType;
  changedAt: string;
}

export class StatusHistoryLoadError extends Error {
  constructor() {
    super('Status history could not be loaded');
    this.name = 'StatusHistoryLoadError';
  }
}

/** A successful [] means no recorded transitions. Missing identity, a failed
 * read, and malformed data are different outcomes, never an empty history. */
export async function getStatusChanges(opportunityId: string): Promise<StatusChange[]> {
  const token = captureOwnerToken();
  try {
    const deviceId = await ensureAnonSession();
    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (!deviceId) throw new StatusHistoryLoadError();
    const { data, error } = await supabase
      .from('interaction_status_changes')
      .select('from_status, to_status, changed_at')
      .eq('device_id', deviceId)
      .eq('opportunity_id', opportunityId)
      .order('changed_at', { ascending: true });
    if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
    if (error || !Array.isArray(data)) throw new StatusHistoryLoadError();
    const types = new Set<unknown>(['contacted', 'applied', 'replied', 'rejected', 'interviewing', 'dismissed']);
    if (data.some(row => !row || typeof row !== 'object'
      || !types.has(row.to_status)
      || (row.from_status !== null && !types.has(row.from_status))
      || typeof row.changed_at !== 'string' || !Number.isFinite(Date.parse(row.changed_at)))) {
      throw new StatusHistoryLoadError();
    }
    return data.map(row => ({ fromStatus: row.from_status as InteractionType | null,
      toStatus: row.to_status as InteractionType, changedAt: row.changed_at }));
  } catch (error) {
    if (error instanceof OwnerMismatchError || !isOwnerTokenValid(token, token.uid)) throw new OwnerMismatchError();
    // Database/auth messages may contain private details; callers receive a
    // stable safe error and decide how to present their explicit retry.
    throw new StatusHistoryLoadError();
  }
}

export const ATTACHMENTS_BUCKET = 'tracker-attachments';
export const ATTACHMENTS_MAX_BYTES = 5 * 1024 * 1024;
export const ATTACHMENTS_ALLOWED_MIME = new Set([
  'application/pdf',
  'image/png',
  'image/jpeg',
  'image/webp',
  'image/gif',
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  'text/plain',
  'text/markdown',
]);

export interface Attachment {
  /** Set only by a reader that verified a usable replacement revision. */
  canReplace?: boolean;
  name: string;
  sizeBytes: number;
  mimeType: string;
  createdAt: string;
  /** Identity for older objects without a replacement revision. */
  storageId?: string;
  revision?: { id: string; etag: string | null; updatedAt: string | null };
}

function attachmentPath(deviceId: string, opportunityId: string, filename: string): string {
  return `${deviceId}/${opportunityId}/${filename}`;
}

function sanitizeFilename(raw: string): string {
  const base = raw.replace(/[\\/:*?"<>|]/g, '_').replace(/^\.+/, '').trim();
  return base.slice(0, 200) || `file-${Date.now()}`;
}

export type AttachmentUploadResult =
  | { ok: true; name: string }
  | { ok: false; reason: 'too_large' | 'wrong_type' | 'duplicate' | 'guest' | 'unauthenticated' | 'unknown'; message?: string };

async function attachmentAuth(token: OwnerToken, request: AttachmentRequestContext) {
  // Reading files must not create an account or silently substitute a later one.
  const auth = await request.wait(getAuthState({ throwOnError: true }));
  const uid = auth.user?.id ?? null;
  assertAttachmentOwner(token, uid);
  return { uid, guest: auth.isAnonymous };
}

async function attachmentOwner(token: OwnerToken, request: AttachmentRequestContext): Promise<string> {
  return (await attachmentAuth(token, request)).uid;
}

function checkAttachmentError(error: { statusCode?: string | number } | null): void {
  if (error) throw new AttachmentRequestError(String(error.statusCode) === '401' ? 'unauthenticated' : 'unavailable');
}

export async function uploadAttachment(
  opportunityId: string,
  file: File,
  token: OwnerToken,
  options: AttachmentRequestOptions = {},
): Promise<AttachmentUploadResult> {
  if (file.size > ATTACHMENTS_MAX_BYTES) return { ok: false, reason: 'too_large' };
  if (!ATTACHMENTS_ALLOWED_MIME.has(file.type)) return { ok: false, reason: 'wrong_type' };
  return runAttachmentRequest(token, options, async request => {
    // Files stay under the guest's uid when it signs in to an existing account,
    // so a guest may not add one. Storage refuses it too (20261011090000).
    const { uid: deviceId, guest } = await attachmentAuth(token, request);
    if (guest) return { ok: false, reason: 'guest' };
    request.check();
    const safeName = sanitizeFilename(file.name);
    const path = attachmentPath(deviceId, opportunityId, safeName);
    const { data, error } = await request.wait(supabase.storage.from(ATTACHMENTS_BUCKET)
      .upload(path, file, { contentType: file.type, upsert: false }));
    assertAttachmentOwner(token, deviceId);
    if (error && /exists|duplicate/i.test(error.message || '')) return { ok: false, reason: 'duplicate' };
    checkAttachmentError(error);
    if (!data || data.path !== path || typeof data.id !== 'string' || !data.id) {
      throw new AttachmentRequestError('unavailable');
    }
    return { ok: true, name: safeName };
  });
}

const attachmentMimeByExtension: Record<string, string> = {
  pdf: 'application/pdf', png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg',
  webp: 'image/webp', gif: 'image/gif', txt: 'text/plain', md: 'text/markdown',
  docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
};

function attachmentFileType(name: string): string | undefined {
  const extension = /\.([a-z0-9]+)$/i.exec(name)?.[1].toLowerCase();
  return extension ? attachmentMimeByExtension[extension] : undefined;
}

export async function replaceAttachment(opportunityId: string, target: Attachment, file: File,
  token: OwnerToken, options: AttachmentRequestOptions = {}): Promise<AttachmentUploadResult |
    { ok: false; reason: 'format' | 'changed' | 'replace_unavailable' }> {
  if (file.size > ATTACHMENTS_MAX_BYTES) return { ok: false, reason: 'too_large' };
  if (!ATTACHMENTS_ALLOWED_MIME.has(file.type) || file.type !== target.mimeType
    || file.type !== attachmentFileType(target.name) || file.type !== attachmentFileType(file.name)) {
    return { ok: false, reason: 'format' };
  }
  const revision = target.revision;
  if (!revision || /[/\\]/.test(target.name)) return { ok: false, reason: 'replace_unavailable' };
  return runAttachmentRequest(token, options, async request => {
    const { uid, guest } = await attachmentAuth(token, request);
    if (guest) return { ok: false, reason: 'guest' };
    const path = attachmentPath(uid, opportunityId, target.name);
    // Missing RPC means the server does not yet guard conditional writes.
    const verified = await request.wait(supabase.rpc('tracker_attachment_replace_version', {
      p_path: path, p_id: revision.id, p_etag: revision.etag,
      p_updated_at: revision.updatedAt, p_mime: target.mimeType,
    }));
    assertAttachmentOwner(token, uid);
    if (verified.error) return { ok: false, reason: 'replace_unavailable' };
    if (typeof verified.data !== 'string' || !verified.data) return { ok: false, reason: 'changed' };
    const { data, error } = await request.wait(supabase.storage.from(ATTACHMENTS_BUCKET).update(path, file, {
      contentType: file.type, metadata: { ofe_replace: { id: revision.id, version: verified.data, mime: file.type } },
    }));
    assertAttachmentOwner(token, uid);
    checkAttachmentError(error);
    if (data?.path !== path || data.id !== revision.id) throw new AttachmentRequestError('unavailable');
    return { ok: true, name: target.name };
  });
}

const ATTACHMENT_LIST_PAGE_SIZE = 100;

export async function listAttachments(opportunityId: string, token = captureOwnerToken(),
  options: AttachmentRequestOptions = {}): Promise<Attachment[]> {
  return runAttachmentRequest(token, options, async request => {
    const deviceId = await attachmentOwner(token, request);
    return readAttachmentList(deviceId, opportunityId, token, request);
  });
}

async function readAttachmentList(deviceId: string, opportunityId: string, token: OwnerToken,
  request: AttachmentRequestContext): Promise<Attachment[]> {
  const bucket = supabase.storage.from(ATTACHMENTS_BUCKET);
  const files: Attachment[] = [];
  let boundary: { name: string; id: string | null } | undefined;
  // Storage's offset can move during a concurrent write. Re-read the last
  // raw entry of each full page so that a shifted result goes through retry.
  for (let offset = 0; ; offset += ATTACHMENT_LIST_PAGE_SIZE - 1) {
    request.check();
    const { data, error } = await request.wait(bucket.list(`${deviceId}/${opportunityId}`,
      { limit: ATTACHMENT_LIST_PAGE_SIZE, offset, sortBy: { column: 'name', order: 'asc' } },
      { signal: request.signal }));
    assertAttachmentOwner(token, deviceId);
    checkAttachmentError(error);
    if (!Array.isArray(data) || (boundary && (boundary.name !== data[0]?.name || boundary.id !== data[0]?.id))) {
      throw new AttachmentRequestError('unavailable');
    }
    for (const item of data.slice(boundary ? 1 : 0)) {
      if (!item || typeof item.name !== 'string') throw new AttachmentRequestError('unavailable');
      // Storage lists virtual directories too; they have neither id nor metadata.
      if (!item.name || item.name.endsWith('/') || item.name === '.emptyFolderPlaceholder'
        || (item.id === null && item.metadata === null)) continue;
      const meta = (item.metadata ?? {}) as { size?: number; mimetype?: string; eTag?: string };
      if (item.name.includes('/') || item.name.includes('\\')
        || (meta.size !== undefined && (!Number.isFinite(meta.size) || meta.size < 0))) {
        throw new AttachmentRequestError('unavailable');
      }
      const etag = typeof meta.eTag === 'string' && meta.eTag ? meta.eTag : null;
      const updatedAt = item.updated_at && Number.isFinite(Date.parse(item.updated_at)) ? item.updated_at : null;
      const id = typeof item.id === 'string' && item.id.trim() ? item.id : undefined;
      const revision = id && (etag || updatedAt) ? { id, etag, updatedAt } : undefined;
      files.push({ name: item.name, sizeBytes: meta.size ?? 0, ...(revision ? { revision } : id && { storageId: id }),
        mimeType: typeof meta.mimetype === 'string' ? meta.mimetype : 'application/octet-stream',
        createdAt: item.created_at ?? item.updated_at ?? '' });
    }
    if (data.length < ATTACHMENT_LIST_PAGE_SIZE) break;
    boundary = data[data.length - 1];
  }
  // The panel shows newest first. Name order makes paging deterministic even
  // for legacy files with identical or missing timestamps.
  const timestamp = (file: Attachment) => Date.parse(file.createdAt) || 0;
  return files.sort((a, b) => timestamp(b) - timestamp(a));
}

function matchesDisplayedAttachment(target: Attachment, current: Attachment): boolean {
  const id = target.revision?.id ?? target.storageId;
  return !!id && id === (current.revision?.id ?? current.storageId)
    && target.revision?.etag === current.revision?.etag
    && target.revision?.updatedAt === current.revision?.updatedAt
    && target.sizeBytes === current.sizeBytes && target.mimeType === current.mimeType
    && target.createdAt === current.createdAt;
}

export async function deleteAttachment(opportunityId: string, target: Attachment, token: OwnerToken,
  options: AttachmentRequestOptions = {}): Promise<boolean> {
  return runAttachmentRequest(token, options, async request => {
    const deviceId = await attachmentOwner(token, request);
    // Storage removes by path. Reject stale panels before writing, including
    // a delete and re-upload with identical bytes. This is not an atomic CAS.
    const files = await readAttachmentList(deviceId, opportunityId, token, request);
    const matches = files.filter(file => file.name === target.name);
    if (matches.length !== 1 || !matchesDisplayedAttachment(target, matches[0])) {
      throw new AttachmentRequestError('changed');
    }
    request.check();
    const path = attachmentPath(deviceId, opportunityId, target.name);
    const { data, error } = await request.wait(supabase.storage.from(ATTACHMENTS_BUCKET).remove([path]));
    assertAttachmentOwner(token, deviceId);
    checkAttachmentError(error);
    // An empty response can be an RLS refusal. It is not a deletion receipt.
    if (!Array.isArray(data) || !data.some(item => item.name === path
      && (item.id == null || item.id === (target.revision?.id ?? target.storageId)))) throw new AttachmentRequestError('unavailable');
    return true;
  });
}

export async function getAttachmentSignedUrl(opportunityId: string, filename: string, expiresInSeconds = 300,
  token = captureOwnerToken(), options: AttachmentRequestOptions = {}): Promise<string | null> {
  return runAttachmentRequest(token, options, async request => {
    const deviceId = await attachmentOwner(token, request);
    request.check();
    const { data, error } = await request.wait(supabase.storage.from(ATTACHMENTS_BUCKET)
      .createSignedUrl(attachmentPath(deviceId, opportunityId, filename), expiresInSeconds));
    assertAttachmentOwner(token, deviceId);
    checkAttachmentError(error);
    if (!data || typeof data.signedUrl !== 'string') throw new AttachmentRequestError('unavailable');
    const url = new URL(data.signedUrl);
    if (url.protocol !== 'https:' && !(url.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname))) {
      throw new AttachmentRequestError('unavailable');
    }
    return url.href;
  });
}

// ── Resume renovation persistence ──────────────────────────────────────
// Legacy bullet documents remain distinct from full target resumes. Private
// table access stays closed: these four RPCs bind owner + target and commit
// the working payload and a complete historical snapshot atomically.

export interface RenovationPayload {
  doc: Record<string, unknown>;
  base_snapshot: Record<string, unknown>;
  method: string | null;
  warnings: string[];
}
export interface StoredRenovation extends RenovationPayload {
  owner_id: string;
  opportunity_id: string;
  revision: number;
  updated_at: string;
}
export type RenovationSaveResult =
  | { status: 'saved'; current: StoredRenovation }
  | { status: 'unchanged'; current: StoredRenovation }
  | { status: 'conflict'; current: StoredRenovation }
  | { status: 'missing' | 'abandoned' | 'unavailable' | 'unknown' };
export interface RenovationHistoryCursor { created_at: string; id: string }
export interface RenovationVersionSummary extends RenovationHistoryCursor {
  revision: number | null;
  snapshot_kind: 'complete' | 'legacy_doc';
  source_revision: number | null;
  source_updated_at: string | null;
}
export interface RenovationVersion extends RenovationVersionSummary {
  owner_id: string;
  opportunity_id: string;
  payload: {
    doc: Record<string, unknown>;
    base_snapshot: Record<string, unknown> | null;
    method: string | null;
    warnings: string[] | null;
  };
}
export interface RenovationVersionPage {
  items: RenovationVersionSummary[];
  next_cursor: RenovationHistoryCursor | null;
}
export class RenovationSaveError extends Error {
  constructor(public readonly code: 'invalid_payload' | 'invalid_revision' | 'invalid_target') {
    super('The résumé changes could not be prepared for saving. Your draft is kept.');
    this.name = 'RenovationSaveError';
  }
}

/** The UI owns its sequential latest-pending queue; this call never rebases or retries. */
export async function saveRenovation(
  opportunityId: string,
  doc: Record<string, unknown>,
  baseSnapshot: Record<string, unknown>,
  method: string | null,
  warnings: string[],
  token: OwnerToken,
  expectedRevision: number,
): Promise<RenovationSaveResult> {
  // Copy and validate before the first await, including the owner capability.
  // Unknown extensions and incomplete old provenance are retained verbatim.
  const origin = { ...token };
  if (!renovationTargetValid(opportunityId)) throw new RenovationSaveError('invalid_target');
  if (!Number.isSafeInteger(expectedRevision) || expectedRevision < 0) throw new RenovationSaveError('invalid_revision');
  let payload: RenovationPayload;
  try { payload = renovationPayloadSnapshot({ doc, base_snapshot: baseSnapshot, method, warnings }); }
  catch { throw new RenovationSaveError('invalid_payload'); }
  try {
    await renovationReady(origin);
    const { data, error } = await supabase.rpc('save_renovation_cas', {
      p_expected_owner: origin.uid, p_opportunity_id: opportunityId,
      p_expected_revision: expectedRevision, p_payload: payload,
    });
    renovationOwner(origin);
    if (error || !renovationRecord(data)) return { status: 'unknown' };
    if (data.status === 'missing' && renovationKeys(data, ['status'])) return { status: 'missing' };
    if (typeof data.status !== 'string' || !['saved', 'unchanged', 'conflict'].includes(data.status) || !renovationKeys(data, ['status', 'current'])) return { status: 'unknown' };
    const current = renovationCurrent(data.current, opportunityId, origin);
    if (data.status === 'conflict') return { status: 'conflict', current };
    const received = { doc: current.doc, base_snapshot: current.base_snapshot, method: current.method, warnings: current.warnings };
    if (renovationCanonical(received) !== renovationCanonical(payload)
      || (data.status === 'saved' && current.revision !== expectedRevision + 1)
      || (data.status === 'unchanged' && current.revision !== expectedRevision && current.revision !== expectedRevision + 1)) return { status: 'unknown' };
    return { status: data.status as 'saved' | 'unchanged', current };
  } catch (error) {
    const failure = renovationReadFailure(error, origin);
    return { status: failure instanceof OwnerMismatchError ? 'abandoned' : failure instanceof OwnerNotReadyError ? 'unavailable' : 'unknown' };
  }
}

export class RenovationLoadError extends Error {
  constructor(public readonly code: 'read_failed' | 'invalid_saved_data') {
    super('The saved résumé could not be restored. Please try again.');
    this.name = 'RenovationLoadError';
  }
}

function renovationRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function renovationStringList(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string');
}

function renovationSectionsValid(value: unknown, renovated: boolean): boolean {
  if (!Array.isArray(value) || (renovated && value.length === 0)) return false;
  const sectionIds = new Set<string>();
  const bulletIds = new Set<string>();
  return value.every((section) => {
    if (!renovationRecord(section) || typeof section.id !== 'string' || !section.id.trim()
      || sectionIds.has(section.id) || typeof section.heading !== 'string'
      || typeof section.kind !== 'string' || !Array.isArray(section.bullets)) return false;
    sectionIds.add(section.id);
    return section.bullets.every((bullet: unknown) => {
      if (!renovationRecord(bullet) || typeof bullet.id !== 'string' || !bullet.id.trim()
        || bulletIds.has(bullet.id)) return false;
      bulletIds.add(bullet.id);
      if (!renovated) return typeof bullet.text === 'string';
      if (typeof bullet.base_text !== 'string' || typeof bullet.action !== 'string'
        || !Array.isArray(bullet.variants) || !Number.isInteger(bullet.current)
        || (bullet.current as number) < -1 || (bullet.current as number) >= bullet.variants.length) return false;
      return bullet.variants.every((variant: unknown) => renovationRecord(variant)
        && typeof variant.source === 'string' && typeof variant.text === 'string'
        && typeof variant.source_evidence === 'string');
    });
  });
}

function renovationProcessingValid(value: unknown): boolean {
  if (!renovationRecord(value) || !Array.isArray(value.chunks)) return false;
  const count = (item: unknown): item is number => Number.isSafeInteger(item) && (item as number) >= 0;
  return count(value.input_characters) && count(value.ai_chunks) && count(value.heuristic_chunks)
    && value.chunks.every((chunk: unknown) => renovationRecord(chunk)
      && count(chunk.start) && count(chunk.end) && chunk.end >= chunk.start
      && chunk.end <= (value.input_characters as number)
      && (chunk.method === 'ai' || chunk.method === 'heuristic')
      && (chunk.reason === undefined || chunk.reason === null || typeof chunk.reason === 'string'));
}

const RENOVATION_MAX_BYTES = 2 * 1024 * 1024;
const RENOVATION_UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
function renovationKeys(value: Record<string, unknown>, keys: string[]): boolean {
  return Object.keys(value).length === keys.length && keys.every((key) => Object.hasOwn(value, key));
}
function renovationTargetValid(value: unknown): value is string {
  return typeof value === 'string' && !!value.trim() && Array.from(value).length <= 200 && renovationTextValid(value);
}
function renovationPositive(value: unknown): value is number {
  return Number.isSafeInteger(value) && (value as number) > 0;
}
function renovationTextValid(value: string): boolean {
  if (value.includes('\0')) return false;
  for (let i = 0; i < value.length; i += 1) {
    const unit = value.charCodeAt(i);
    if (unit >= 0xd800 && unit <= 0xdbff) {
      const low = value.charCodeAt(++i);
      if (!(low >= 0xdc00 && low <= 0xdfff)) return false;
    } else if (unit >= 0xdc00 && unit <= 0xdfff) return false;
  }
  return true;
}
function renovationSnapshot(value: unknown): unknown {
  // JSON-compatible optional undefined fields are omitted, as in the existing
  // wire format. Reject values JSON would otherwise silently turn into null.
  const serialized = JSON.stringify(value, (key, item: unknown) => {
    if (!renovationTextValid(key) || (typeof item === 'string' && !renovationTextValid(item))
      || (typeof item === 'number' && !Number.isFinite(item))
      || ['bigint', 'symbol', 'function'].includes(typeof item)) throw new RenovationLoadError('invalid_saved_data');
    return item;
  });
  if (typeof serialized !== 'string' || new TextEncoder().encode(serialized).byteLength > RENOVATION_MAX_BYTES) throw new RenovationLoadError('invalid_saved_data');
  return JSON.parse(serialized);
}
function renovationDocumentValid(doc: unknown): doc is Record<string, unknown> {
  return renovationRecord(doc) && doc.kind !== 'full_resume'
    && renovationSectionsValid(doc.sections, true) && typeof doc.method === 'string'
    && renovationStringList(doc.warnings)
    // Missing and unknown string signatures remain unknown, never upgraded.
    && (doc.resume_sig === undefined || typeof doc.resume_sig === 'string')
    && (doc.profile_sig === undefined || typeof doc.profile_sig === 'string')
    && (doc.target_sig === undefined || typeof doc.target_sig === 'string')
    && (doc.processing === undefined || renovationProcessingValid(doc.processing));
}
function renovationPayloadSnapshot(value: unknown): RenovationPayload {
  const copy = renovationSnapshot(value);
  if (!renovationRecord(copy) || !renovationKeys(copy, ['doc', 'base_snapshot', 'method', 'warnings'])
    || !renovationDocumentValid(copy.doc) || !renovationRecord(copy.base_snapshot)
    || (copy.method !== null && typeof copy.method !== 'string') || !renovationStringList(copy.warnings)
    || (copy.base_snapshot.sections !== undefined && !renovationSectionsValid(copy.base_snapshot.sections, false))) {
    throw new RenovationLoadError('invalid_saved_data');
  }
  return copy as unknown as RenovationPayload;
}
function renovationCanonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(renovationCanonical).join(',')}]`;
  if (renovationRecord(value)) return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${renovationCanonical(value[key])}`).join(',')}}`;
  return JSON.stringify(value);
}
/** Keep PostgreSQL microseconds for pagination; Date alone truncates them. */
function renovationTime(value: unknown): bigint | null {
  if (typeof value !== 'string') return null;
  const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})$/.exec(value);
  if (!match) return null;
  const millis = Date.parse(match[1] + match[3]);
  return Number.isFinite(millis) ? BigInt(millis) * BigInt(1000) + BigInt((match[2] ?? '').padEnd(6, '0')) : null;
}
function renovationOwner(token: OwnerToken): void {
  if (!isTokenOwnerStillCurrent(token) || captureOwnerToken().generation !== token.generation) throw new OwnerMismatchError();
  if (!token.uid || !isOwnerTokenValid(token, token.uid)) throw new OwnerNotReadyError();
}
async function renovationReady(token: OwnerToken): Promise<void> {
  renovationOwner(token);
  const uid = await ensureAnonSession();
  renovationOwner(token);
  if (!uid) throw new OwnerNotReadyError();
  if (uid !== token.uid) throw new OwnerMismatchError();
}
function renovationReadFailure(error: unknown, token: OwnerToken): Error {
  try { renovationOwner(token); } catch (ownerError) { return ownerError as Error; }
  return error instanceof RenovationLoadError || error instanceof OwnerMismatchError || error instanceof OwnerNotReadyError
    ? error : new RenovationLoadError('read_failed');
}
// The target-résumé reads use the same 30 s (TARGET_RESUME_READ_TIMEOUT_MS).
const RENOVATION_READ_TIMEOUT_MS = 30_000;
type RenovationWait = <V>(value: PromiseLike<V>) => Promise<V>;
/** One deadline covers identity and transport, so a read that never answers
 * rejects into the caller's restore-error/Retry path instead of spinning. A
 * late answer is observed but never resumes its caller. Read-only: a timeout
 * says nothing about any save. Copied from target-resume-storage's readWithin. */
async function renovationReadWithin<T>(origin: OwnerToken,
  read: (signal: AbortSignal, wait: RenovationWait) => Promise<T>): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => timeOut(controller), RENOVATION_READ_TIMEOUT_MS);
  const wait: RenovationWait = value => new Promise((resolve, reject) => {
    const stop = () => reject(new RenovationLoadError('read_failed'));
    if (controller.signal.aborted) { void Promise.resolve(value).catch(() => {}); stop(); return; }
    controller.signal.addEventListener('abort', stop, { once: true });
    Promise.resolve(value).then(result => { controller.signal.removeEventListener('abort', stop); resolve(result); },
      error => { controller.signal.removeEventListener('abort', stop); reject(error); });
  });
  try { return await read(controller.signal, wait); }
  catch (error) { throw renovationReadFailure(error, origin); }
  finally { clearTimeout(timer); controller.abort(); }
}
function renovationCancellable<T>(query: T, signal: AbortSignal): T {
  // PostgREST supports this; small test/legacy adapters may only be thenable.
  const candidate = query as T & { abortSignal?: (signal: AbortSignal) => T };
  return typeof candidate.abortSignal === 'function' ? candidate.abortSignal(signal) : query;
}
function renovationCurrent(value: unknown, opportunityId: string, token: OwnerToken): StoredRenovation {
  if (!renovationRecord(value) || !renovationKeys(value, ['owner_id', 'opportunity_id', 'revision', 'payload', 'updated_at'])
    || value.owner_id !== token.uid || value.opportunity_id !== opportunityId || !renovationPositive(value.revision)
    || renovationTime(value.updated_at) === null) throw new RenovationLoadError('invalid_saved_data');
  return { owner_id: value.owner_id as string, opportunity_id: opportunityId, revision: value.revision,
    ...renovationPayloadSnapshot(value.payload), updated_at: value.updated_at as string };
}

/** Only an explicit successful absent receipt permits creating a new draft. */
export async function loadRenovation(opportunityId: string, token: OwnerToken = captureOwnerToken()): Promise<StoredRenovation | null> {
  const origin = { ...token };
  return renovationReadWithin(origin, async (signal, wait) => {
    if (!renovationTargetValid(opportunityId)) throw new RenovationLoadError('invalid_saved_data');
    await wait(renovationReady(origin));
    const { data, error } = await wait(renovationCancellable(
      supabase.rpc('read_renovation', { p_expected_owner: origin.uid, p_opportunity_id: opportunityId }), signal));
    renovationOwner(origin);
    if (error) throw new RenovationLoadError('read_failed');
    if (renovationRecord(data) && data.status === 'absent' && renovationKeys(data, ['status'])) return null;
    if (!renovationRecord(data) || data.status !== 'found' || !renovationKeys(data, ['status', 'current'])) throw new RenovationLoadError('invalid_saved_data');
    return renovationCurrent(data.current, opportunityId, origin);
  });
}

function renovationCursor(value: unknown): RenovationHistoryCursor {
  if (!renovationRecord(value) || !renovationKeys(value, ['created_at', 'id']) || typeof value.id !== 'string'
    || !RENOVATION_UUID.test(value.id) || renovationTime(value.created_at) === null) throw new RenovationLoadError('invalid_saved_data');
  return { id: value.id, created_at: value.created_at as string };
}
function renovationSummary(value: unknown): RenovationVersionSummary {
  if (!renovationRecord(value) || !renovationKeys(value, ['id', 'created_at', 'revision', 'snapshot_kind', 'source_revision', 'source_updated_at'])
    || typeof value.snapshot_kind !== 'string' || !['complete', 'legacy_doc'].includes(value.snapshot_kind)
    || (value.revision !== null && !renovationPositive(value.revision))
    || (value.source_revision !== null && !renovationPositive(value.source_revision))
    || (value.source_updated_at !== null && renovationTime(value.source_updated_at) === null)
    || (value.snapshot_kind === 'legacy_doc' && value.revision !== null)) throw new RenovationLoadError('invalid_saved_data');
  return { ...renovationCursor({ id: value.id, created_at: value.created_at }), revision: value.revision as number | null,
    snapshot_kind: value.snapshot_kind as RenovationVersionSummary['snapshot_kind'],
    source_revision: value.source_revision as number | null, source_updated_at: value.source_updated_at as string | null };
}
function renovationBefore(left: RenovationHistoryCursor, right: RenovationHistoryCursor): boolean {
  const a = renovationTime(left.created_at)!; const b = renovationTime(right.created_at)!;
  return a < b || (a === b && left.id < right.id);
}
/** Metadata only, with a bounded stable timestamp/UUID cursor. Errors never become an empty history. */
export async function listRenovationVersions(
  opportunityId: string, limit = 20, token: OwnerToken = captureOwnerToken(), cursor?: RenovationHistoryCursor,
): Promise<RenovationVersionPage> {
  const origin = { ...token };
  return renovationReadWithin(origin, async (signal, wait) => {
    if (!renovationTargetValid(opportunityId) || !Number.isInteger(limit) || limit < 1 || limit > 50) throw new RenovationLoadError('invalid_saved_data');
    const before = cursor === undefined ? null : renovationCursor(cursor);
    await wait(renovationReady(origin));
    const { data, error } = await wait(renovationCancellable(supabase.rpc('list_renovation_versions', {
      p_expected_owner: origin.uid, p_opportunity_id: opportunityId, p_limit: limit,
      p_before_created_at: before?.created_at ?? null, p_before_id: before?.id ?? null,
    }), signal));
    renovationOwner(origin);
    if (error) throw new RenovationLoadError('read_failed');
    if (!renovationRecord(data) || !renovationKeys(data, ['items', 'next_cursor']) || !Array.isArray(data.items) || data.items.length > limit) throw new RenovationLoadError('invalid_saved_data');
    const items = data.items.map(renovationSummary);
    if (new Set(items.map((item) => item.id)).size !== items.length
      || items.some((item, i) => (before && !renovationBefore(item, before)) || (i > 0 && !renovationBefore(item, items[i - 1])))) throw new RenovationLoadError('invalid_saved_data');
    const next = data.next_cursor === null ? null : renovationCursor(data.next_cursor);
    const last = items.at(-1);
    if (next && (items.length !== limit || !last || next.id !== last.id || next.created_at !== last.created_at)) throw new RenovationLoadError('invalid_saved_data');
    return { items, next_cursor: next };
  });
}

export async function readRenovationVersion(
  opportunityId: string, versionId: string, token: OwnerToken = captureOwnerToken(),
): Promise<RenovationVersion | null> {
  const origin = { ...token };
  return renovationReadWithin(origin, async (signal, wait) => {
    if (!renovationTargetValid(opportunityId) || typeof versionId !== 'string' || !RENOVATION_UUID.test(versionId)) throw new RenovationLoadError('invalid_saved_data');
    await wait(renovationReady(origin));
    const { data, error } = await wait(renovationCancellable(supabase.rpc('get_renovation_version', {
      p_expected_owner: origin.uid, p_opportunity_id: opportunityId, p_version_id: versionId,
    }), signal));
    renovationOwner(origin);
    if (error) throw new RenovationLoadError('read_failed');
    if (renovationRecord(data) && data.status === 'absent' && renovationKeys(data, ['status'])) return null;
    if (!renovationRecord(data) || data.status !== 'found' || !renovationKeys(data, ['status', 'version']) || !renovationRecord(data.version)) throw new RenovationLoadError('invalid_saved_data');
    const row = data.version;
    if (!renovationKeys(row, ['id', 'created_at', 'revision', 'snapshot_kind', 'source_revision', 'source_updated_at', 'owner_id', 'opportunity_id', 'payload'])
      || row.id !== versionId || row.owner_id !== origin.uid || row.opportunity_id !== opportunityId) throw new RenovationLoadError('invalid_saved_data');
    const meta = renovationSummary({ id: row.id, created_at: row.created_at, revision: row.revision, snapshot_kind: row.snapshot_kind,
      source_revision: row.source_revision, source_updated_at: row.source_updated_at });
    let payload: RenovationVersion['payload'];
    if (meta.snapshot_kind === 'complete') payload = renovationPayloadSnapshot(row.payload);
    else {
      const legacy = renovationSnapshot(row.payload);
      if (!renovationRecord(legacy) || !renovationKeys(legacy, ['doc', 'base_snapshot', 'method', 'warnings'])
        || !renovationDocumentValid(legacy.doc) || legacy.base_snapshot !== null || legacy.method !== null || legacy.warnings !== null) throw new RenovationLoadError('invalid_saved_data');
      payload = { doc: legacy.doc, base_snapshot: null, method: null, warnings: null };
    }
    return { ...meta, owner_id: origin.uid!, opportunity_id: opportunityId, payload };
  });
}

// ── Professor follows + verified-update read cursors (W8) ─────────────────
// Cloud rows only (migrations 022/023) — follows must survive the device and
// merge across devices, so there is deliberately NO localStorage fallback.
// Follow/unfollow THROW on failure instead of pretending success: the toggle
// renders an explicit retry state, mirroring the repo's truthful-UI rule.

// Record-scoped tracking id minted by the backend (src/tracking): validated
// here before any network call so a junk id can never reach a table row.
const PROFESSOR_ID_RE = /^prof:v1:[a-z0-9-]{1,48}:[0-9a-f]{20}$/;
const PROFESSOR_EVENT_ID_RE = /^prof-event:v1:[0-9a-f]{24}$/;

export function isCanonicalProfessorId(value: unknown): value is string {
  return typeof value === 'string' && PROFESSOR_ID_RE.test(value);
}

function assertProfessorId(professorId: string): void {
  if (!isCanonicalProfessorId(professorId)) {
    throw new Error('Not a faculty profile tracking id: ' + professorId);
  }
}

export interface ProfessorFollow {
  professorId: string;
  professorName: string | null;
  school: string | null;
  createdAt: string;
}

const FOLLOW_PAGE_SIZE = 1000;

/**
 * Every follow for the current identity, paged past PostgREST's 1000-row
 * default cap. Throws on any page failure — a partial read must not
 * masquerade as the complete follow list (or worse, an empty one).
 */
export async function listProfessorFollows(): Promise<ProfessorFollow[]> {
  const deviceId = await ensureAnonSession();
  if (!deviceId) return [];

  const follows: ProfessorFollow[] = [];
  for (let offset = 0; ; offset += FOLLOW_PAGE_SIZE) {
    const { data, error } = await supabase
      .from('professor_follows')
      .select('professor_id, professor_name, school, created_at')
      .eq('device_id', deviceId)
      .order('professor_id', { ascending: true })
      .range(offset, offset + FOLLOW_PAGE_SIZE - 1);
    if (error) throw new Error(error.message);
    const rows = data ?? [];
    for (const r of rows) {
      follows.push({
        professorId: String(r.professor_id),
        professorName: r.professor_name == null ? null : String(r.professor_name),
        school: r.school == null ? null : String(r.school),
        createdAt: String(r.created_at ?? ''),
      });
    }
    if (rows.length < FOLLOW_PAGE_SIZE) return follows;
  }
}

export async function followProfessor(
  professorId: string,
  token: OwnerToken,
  professorName?: string | null,
  school?: string | null,
): Promise<void> {
  assertProfessorId(professorId);
  const deviceId = await ensureAnonSession();
  if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
  if (!deviceId) throw new Error('Cloud storage is unavailable');

  const { error } = await supabase.from('professor_follows').insert({
    device_id: deviceId,
    professor_id: professorId,
    professor_name: professorName?.slice(0, 200) || null,
    school: school?.slice(0, 64) || null,
  });
  // 23505 = unique_violation: already following — an idempotent success so
  // a double-tap or retry can never surface as an error.
  if (error && error.code !== '23505') throw new Error(error.message);
}

export async function unfollowProfessor(professorId: string, token: OwnerToken): Promise<void> {
  assertProfessorId(professorId);
  const deviceId = await ensureAnonSession();
  if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
  if (!deviceId) throw new Error('Cloud storage is unavailable');

  const { error } = await supabase
    .from('professor_follows')
    .delete()
    .eq('device_id', deviceId)
    .eq('professor_id', professorId);
  if (error) throw new Error(error.message);
}

/**
 * Per-professor read cursors (professor_id -> last read event id). Read
 * failures degrade to an empty map with a warning: the worst outcome is a
 * seen update briefly showing as unread — never lost or fabricated data.
 */
export async function getProfessorUpdateReads(): Promise<Map<string, string>> {
  const deviceId = await ensureAnonSession();
  if (!deviceId) return new Map();

  const { data, error } = await supabase
    .from('professor_update_reads')
    .select('professor_id, last_read_event_id')
    .eq('device_id', deviceId);
  if (error || !data) {
    if (error) console.warn('[ofe] professor update reads load failed:', error.message);
    return new Map();
  }
  return new Map(
    data.map((r: { professor_id: string; last_read_event_id: string }) => [
      r.professor_id,
      r.last_read_event_id,
    ]),
  );
}

/**
 * Advance read cursors after the user has seen a professor's updates.
 * Best-effort like the other cursor-ish writes (trackInteraction): failure
 * only means the unread badge reappears, so it warns instead of throwing.
 */
export async function markProfessorUpdatesRead(
  entries: { professorId: string; lastReadEventId: string }[],
  token: OwnerToken,
): Promise<void> {
  const rows = entries.filter(
    (e) => isCanonicalProfessorId(e.professorId)
      && PROFESSOR_EVENT_ID_RE.test(e.lastReadEventId),
  );
  if (rows.length === 0) return;
  const deviceId = await ensureAnonSession();
  if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
  if (!deviceId) return;

  const now = new Date().toISOString();
  const { error } = await supabase.from('professor_update_reads').upsert(
    rows.map((e) => ({
      device_id: deviceId,
      professor_id: e.professorId,
      last_read_event_id: e.lastReadEventId,
      updated_at: now,
    })),
    { onConflict: 'device_id,professor_id' },
  );
  if (error) console.warn('[ofe] professor updates mark-read failed:', error.message);
}
