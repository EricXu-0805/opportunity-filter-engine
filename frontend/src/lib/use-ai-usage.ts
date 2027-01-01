'use client';

import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { translate, type Locale } from '@/i18n/translate';
import { getAiUsage } from './api';
import { markAiSignInDraft } from './ai-sign-in-draft';
import {
  aiRefusal, answerMayBeLost, applyReceipt, countedAction, nextDailyReset, quoteDraft, quoteEdit, resumeOpenUntil,
  type AiKind, type AiQuote, type AiReceipt, type AiUsage, type AiUsageRequest,
} from './ai-usage';
import { useAuthModal } from './auth-modal-context';
import { captureOwnerToken, onLocalOwnerStateChange } from './identity-owner';
import { onAuthChange } from './supabase';

export type AiUsageState =
  /** The switch is off, or nothing has ever said it is on: the page is as it was without the ledger. */
  | { status: 'off' }
  | { status: 'checking' | 'guest' | 'unavailable' }
  | { status: 'on'; usage: AiUsage };

const OFF: AiUsageState = { status: 'off' };
// One account's allowance, shared by every window that shows or uses it.
let state: AiUsageState = OFF;
let stateUid: string | null = null;
let reading: { revision: number; owner: string; done: Promise<void> } | null = null;
let readFor: string | null = null;
let revision = 0;
const listeners = new Set<() => void>();
// The id of each draft or edit still without an answer, so that asking again
// repeats it. Outlives the window: a draft can finish after it was closed.
const unanswered = new Map<string, string>();
// Ids the server will not take again.
const spent = new Set<string>();

const subscribe = (changed: () => void) => { listeners.add(changed); return () => { listeners.delete(changed); }; };
const current = () => state;
const server = () => OFF;
function set(next: AiUsageState): void {
  revision += 1;
  if (next.status === 'off' && state.status === 'off') return;
  state = next;
  listeners.forEach((changed) => changed());
}

const ownerKey = () => {
  const { uid, epoch, generation } = captureOwnerToken();
  return `${uid}:${epoch}:${generation}`;
};

/** Read the allowance again. Never throws; a failed read keeps what is known. */
export function refreshAiUsage(): Promise<void> {
  const { uid } = captureOwnerToken();
  const owner = ownerKey();
  readFor = owner;
  if (uid !== stateUid) {
    stateUid = uid;
    if (state.status !== 'off') set({ status: 'checking' });
  }
  if (reading?.revision === revision && reading.owner === owner) return reading.done;
  const read = { revision, owner, done: Promise.resolve() };
  reading = read;
  read.done = (async () => {
    let next: AiUsageState;
    let latest = true;
    try {
      const answer = await getAiUsage();
      next = answer === 'off' ? OFF : answer ? { status: 'on', usage: answer } : { status: 'unavailable' };
    } catch (error) {
      const refusal = aiRefusal(error);
      // These two answers exist only while the switch is on.
      if (refusal === 'SIGN_IN_REQUIRED') next = { status: 'guest' };
      else if (state.status === 'on' || state.status === 'guest') next = state;
      else next = refusal || state.status !== 'off' ? { status: 'unavailable' } : OFF;
    } finally {
      latest = reading === read;
      if (latest) reading = null;
    }
    // A receipt or another account that came in meanwhile is newer than this answer.
    if (latest && revision === read.revision && stateUid === uid) set(next);
  })();
  return read.done;
}

/** The allowance while `active`; read on opening and after every sign-in or sign-out. */
export function useAiUsage(active = true): AiUsageState {
  const value = useSyncExternalStore(subscribe, current, server);
  useEffect(() => {
    if (!active) return;
    void refreshAiUsage();
    // On a page load the session is settled a moment later, and a read from before that is refused.
    return onLocalOwnerStateChange(() => { if (ownerKey() !== readFor) void refreshAiUsage(); });
  }, [active]);
  const on = value.status !== 'off';
  useEffect(() => {
    if (!active || !on) return;
    let account: string | null | undefined;
    return onAuthChange(({ user, isAnonymous }) => {
      const next = user && !isAnonymous ? user.id : null;
      const changed = account === undefined ? (state.status === 'guest') === (next !== null) : account !== next;
      account = next;
      if (!changed) return;
      // A guest keeps the same id when it becomes an account.
      set({ status: 'checking' });
      void refreshAiUsage();
    });
  }, [active, on]);
  return value;
}

export const formatCents = (cents: number) => `$${(cents / 100).toFixed(2)}`;
const intl = (locale: string) => (locale === 'zh' ? 'zh-CN' : 'en-US');
/** The gift returns at midnight UTC: the UTC date is a day it is back everywhere. */
export const formatResetDate = (iso: string, locale: string) =>
  new Date(iso).toLocaleDateString(intl(locale), { month: 'long', day: 'numeric', timeZone: 'UTC' });
export const formatMoment = (at: string | number, locale: string) =>
  new Date(at).toLocaleString(intl(locale), { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

type Notice = { scope: string; text: string; /** Says all there is to say about the next click. */ alone: boolean };

export interface AiCall {
  /** Absent while the ledger is off: the request is then the one it always was. */
  usage?: AiUsageRequest;
  /** The answer arrived and is shown. `quiet` for a step that is never counted. */
  done: (options?: { quiet?: boolean }) => void;
  /** What to tell the student when the ledger refused; null when the page's own message stands. */
  failed: (error: unknown) => Promise<string | null>;
  /** Stopped waiting for the answer. */
  stopped: () => void;
}

interface BeginOptions {
  /** The text of the edit: the same one asked again is the same edit. */
  edit?: string;
  quiet?: boolean;
  onRefused?: (text: string) => void;
}

/**
 * One writing window's side of the ledger: what the next click uses, and the
 * action id each request carries. `slot` tells apart drafts that count apart.
 */
export function useAiWriting({ active, kind, opportunityId, locale, slot = '' }: {
  active: boolean; kind: AiKind; opportunityId: string; locale: Locale; slot?: string;
}) {
  const value = useAiUsage(active);
  const { openModal, open: signInOpen } = useAuthModal();
  const scope = `${opportunityId}\n${slot}`;
  const [draftNotice, setDraftNotice] = useState<Notice | null>(null);
  const [editNotice, setEditNotice] = useState<Notice | null>(null);
  // Nor does a count come back that other drafts have since changed.
  if (draftNotice && (!active || draftNotice.scope !== scope)) setDraftNotice(null);
  if (editNotice && (!active || editNotice.scope !== scope)) setEditNotice(null);
  const activeRef = useRef(active);
  useEffect(() => { activeRef.current = active; return () => { activeRef.current = false; }; }, [active]);
  const returnFocus = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (signInOpen || !returnFocus.current) return;
    returnFocus.current.focus();
    returnFocus.current = null;
  }, [signInOpen]);

  const t = (key: string, vars?: Record<string, string | number>) => translate(locale, `aiUsage.${key}`, vars);
  const draftKey = [captureOwnerToken().uid, kind, opportunityId, slot].join('\n');

  const draftQuote = (usage: AiUsage): AiQuote => {
    if (kind === 'resume') {
      const open = countedAction(usage, kind, opportunityId);
      if (open && !spent.has(open.id) && resumeOpenUntil(open) > usage.readAt) return { from: 'counted', until: resumeOpenUntil(open) };
    } else if (usage.actions.some((row) => row.state === 'charged' && row.id === unanswered.get(draftKey))) {
      return { from: 'counted', until: null };
    }
    return quoteDraft(usage, kind);
  };
  const resets = (usage: AiUsage) => formatResetDate(usage.gift.resetsAt, locale);
  const draftText = (usage: AiUsage, quote = draftQuote(usage)): string => {
    if (quote.from === 'gift') return t(quote.left === 1 ? `${kind}.giftLast` : `${kind}.gift`, { n: quote.left });
    if (quote.from === 'package') return t(`${kind}.package`, { n: quote.left });
    if (quote.from === 'balance') return t('balance', { price: formatCents(quote.cents), balance: formatCents(usage.balanceCents) });
    if (quote.from === 'counted') return quote.until === null ? t('email.counted') : t('resume.counted', { time: formatMoment(quote.until, locale) });
    return t(`${kind}.usedUp`, { date: resets(usage) });
  };
  const editText = (usage: AiUsage, quote = quoteEdit(usage, kind, opportunityId)): string => {
    const total = usage.includedEdits;
    if (quote.from === 'included') return t('edit.left', { n: quote.left, total });
    if (quote.from === 'balance') return t('edit.price', { total, price: formatCents(quote.cents), balance: formatCents(usage.balanceCents) });
    if (quote.from === 'no-draft') return t('edit.noDraft');
    return quoteDraft(usage, kind).from === 'none' ? t('edit.usedUp', { total, date: resets(usage) }) : t('edit.usedNewDraft', { total });
  };
  const stateText = (now: AiUsageState): string | null =>
    now.status === 'guest' ? t('guest') : now.status === 'unavailable' ? t('unavailable') : null;

  /** True when a guest was sent to sign in; nothing is asked for before that. */
  const signInFirst = (): boolean => {
    if (current().status !== 'guest') return false;
    returnFocus.current = document.activeElement as HTMLElement | null;
    markAiSignInDraft(opportunityId);
    // Also when the page still shows an account whose session has ended.
    openModal({ reason: 'ai-writing', phase: 'signin' });
    return true;
  };

  /**
   * Call before the request, once per click. Null when it must not be sent;
   * the reason is in the line already, and `onRefused` gets it too.
   */
  const begin = (options: BeginOptions = {}): AiCall | null | Promise<AiCall | null> =>
    // Off: the request leaves in the same turn as it always did.
    current().status === 'off' && !reading ? uncounted() : beginCounted(options);
  const uncounted = (): AiCall => ({
    done: () => {}, stopped: () => {},
    failed: async (error) => {
      if (!aiRefusal(error)) return null;
      // Switched on while this page was open.
      await refreshAiUsage();
      if (activeRef.current && signInFirst()) return t('guest');
      return t('again');
    },
  });
  const beginCounted = async ({ edit, quiet = false, onRefused }: BeginOptions): Promise<AiCall | null> => {
    const setNotice = edit === undefined ? setDraftNotice : setEditNotice;
    const say = (text: string, alone = false) => { setNotice({ scope, text, alone }); return text; };
    const quoteNow = () => {
      const now = current();
      return now.status === 'on' ? (edit === undefined ? draftQuote(now.usage) : quoteEdit(now.usage, kind, opportunityId)) : null;
    };
    const shown = quoteNow()?.from;
    setNotice(null);
    // The month or another window may have changed what is left, and a price
    // is never charged that was not on the page before the click.
    await refreshAiUsage();
    const now = current();
    if (now.status === 'off') return uncounted();
    if (!activeRef.current) return null;
    if (now.status !== 'on') {
      if (!signInFirst()) say(t('unavailable'), true);
      onRefused?.(stateText(now) ?? t('unavailable'));
      return null;
    }
    const quote = quoteNow()!;
    if (quote.from === 'none' || quote.from === 'no-draft') {
      onRefused?.(edit === undefined ? draftText(now.usage, quote) : editText(now.usage, quote));
      return null;
    }
    if (quote.from === 'balance' && shown !== 'balance' && !quiet) {
      const stopped = say(t('changed'));
      onRefused?.(`${stopped} ${edit === undefined ? draftText(now.usage, quote) : editText(now.usage, quote)}`);
      return null;
    }

    const parent = edit === undefined ? undefined : countedAction(now.usage, kind, opportunityId)!;
    const one = edit === undefined ? kind : 'edit';
    const key = edit === undefined ? draftKey : `${draftKey}\n${parent!.id}\n${edit}`;
    const open = kind === 'resume' && edit === undefined && quote.from === 'counted' ? countedAction(now.usage, kind, opportunityId) : undefined;
    const kept = unanswered.get(key);
    // A résumé counted too long ago to go on is a new one.
    const over = one === 'resume' && !open && now.usage.actions.some((row) => row.id === kept && row.state === 'charged');
    const actionId = open?.id ?? (over ? undefined : kept) ?? crypto.randomUUID();
    unanswered.set(key, actionId);
    const forget = () => { if (unanswered.get(key) === actionId) unanswered.delete(key); };
    const receipts: AiReceipt[] = [];

    const usage: AiUsageRequest = {
      actionId, ...(parent ? { parentActionId: parent.id } : {}),
      onReceipt: (receipt) => {
        receipts.push(receipt);
        const latest = current();
        if (receipt.outcome === 'unsettled' || latest.status !== 'on') void refreshAiUsage();
        else set({ status: 'on', usage: applyReceipt(latest.usage, receipt, { kind: one, parentId: parent?.id ?? null, opportunityId }) });
      },
    };
    const used = (receipt: AiReceipt): string | null => {
      const latest = current();
      if (latest.status !== 'on') return null;
      const left = receipt.source === 'gift' || receipt.source === 'package' ? latest.usage[receipt.source][kind] : 0;
      if (receipt.source === 'balance') return t('usedBalance', { price: formatCents(receipt.cents), balance: formatCents(latest.usage.balanceCents) });
      if (receipt.source === 'package') return t(`${kind}.usedPackage`, { n: left });
      if (receipt.source === 'gift') return left > 0 ? t(`${kind}.used`, { n: left }) : t(`${kind}.usedLast`, { date: resets(latest.usage) });
      return null;
    };
    /** Says what the receipts so far add up to; false when none came. */
    const settle = (): boolean => {
      const charged = receipts.find(({ outcome }) => outcome === 'charged');
      if (charged) {
        const text = used(charged);
        if (text) say(text, true);
        return true;
      }
      if (receipts.some(({ outcome }) => outcome === 'unsettled')) say(t('unsettled'), true);
      else if (receipts.some(({ outcome }) => outcome === 'free')) setNotice(null);
      else if (receipts.length) say(t(`${one}.nothing`));
      return receipts.length > 0;
    };

    return {
      usage,
      done: ({ quiet: silent = quiet } = {}) => {
        if (one !== 'resume') forget();
        if (!silent) settle();
      },
      stopped: () => { say(t('lost'), true); void refreshAiUsage(); },
      failed: async (error) => {
        const refusal = aiRefusal(error);
        if (!refusal) {
          // An earlier step's receipt says nothing about the one that got lost.
          if (!receipts.some(({ outcome }) => outcome === 'charged') && answerMayBeLost(error)) {
            say(t('lost'), true);
            void refreshAiUsage();
          } else if (!settle() && !quiet) say(t('nothing'));
          return null;
        }
        if (refusal === 'AI_ACTION_IN_PROGRESS') return say(t('inProgress'), true);
        if (refusal === 'SIGN_IN_UNCHECKED' || refusal === 'AI_LEDGER_UNAVAILABLE') return say(t('unavailable'), true);
        if (refusal === 'AI_EDIT_NEEDS_DRAFT') return say(t('edit.needsDraft'));
        if (refusal === 'AI_STEPS_LIMIT') {
          // The limit can be this action's own, which no reset lifts: after it, a new one.
          spent.add(actionId);
          forget();
          return say(t('resume.stepsLimit', { time: formatMoment(nextDailyReset(), locale) }), true);
        }
        if (refusal === 'AI_ACTION_FINISHED' || refusal === 'AI_ACTION_CONFLICT') {
          spent.add(actionId);
          forget();
          return say(t(refusal === 'AI_ACTION_FINISHED' ? 'finished' : 'conflict'));
        }
        await refreshAiUsage();
        const after = current();
        if (refusal === 'SIGN_IN_REQUIRED') {
          if (after.status === 'guest' && activeRef.current) signInFirst();
          return after.status === 'guest' ? t('guest') : say(t('again'));
        }
        if (after.status !== 'on') return say(t('unavailable'), true);
        if (refusal === 'AI_EDIT_PARENT_REQUIRED') return say(t('edit.noDraft'), true);
        return edit === undefined ? draftText(after.usage) : editText(after.usage);
      },
    };
  };

  const on = value.status === 'on' ? value.usage : null;
  const line = (notice: Notice | null, text: string | null) => {
    const said = notice?.scope === scope ? notice : null;
    return said?.alone ? said.text : [said?.text, text].filter(Boolean).join(' ');
  };
  return {
    enabled: value.status !== 'off',
    /** The line by the button. `idle` when the button would not start a new draft. */
    draftLine: (idle = false) => line(draftNotice, idle ? null : on ? draftText(on) : stateText(value)),
    /** For a step that is never counted but cannot run with nothing left. */
    quietLine: line(draftNotice, !on ? stateText(value) : draftQuote(on).from === 'none' ? draftText(on) : t('resume.planFree')),
    editLine: line(editNotice, on ? editText(on) : stateText(value)),
    signInFirst,
    /** A draft already made is shown again. */
    reused: () => { if (current().status === 'on') setDraftNotice({ scope, text: t('reused'), alone: true }); },
    begin,
  };
}
