'use client';

import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { translate, type Locale } from '@/i18n/translate';
import { getAiUsage } from './api';
import { forgetAiSignInDraft, markAiSignInDraft } from './ai-sign-in-draft';
import {
  aiRefusal, answerMayBeLost, applyReceipt, countedAction, nextDailyReset, quoteDraft, quoteEdit, quoteRepeat,
  type AiAction, type AiKind, type AiQuote, type AiReceipt, type AiUsage, type AiUsageRequest,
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
let reading: { revision: number; owner: string; done: Promise<boolean> } | null = null;
let readFor: string | null = null;
let revision = 0;
const listeners = new Set<() => void>();
// The id of each draft or edit still without an answer, so that asking again
// repeats it. Outlives the window: a draft can finish after it was closed.
const unanswered = new Map<string, string>();
// Requests made under each id, never fewer than there were: what a repeat
// costs when the server cannot be asked.
const sent = new Map<string, number>();
const countRequest = (id: string) => sent.set(id, (sent.get(id) ?? 0) + 1);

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

/** Read the allowance again; true once the server has said what is left. Never throws; a failed read keeps what is known. */
export function refreshAiUsage(): Promise<boolean> {
  const { uid } = captureOwnerToken();
  const owner = ownerKey();
  readFor = owner;
  if (uid !== stateUid) {
    stateUid = uid;
    if (state.status !== 'off') set({ status: 'checking' });
  }
  if (reading?.revision === revision && reading.owner === owner) return reading.done;
  const read = { revision, owner, done: Promise.resolve(false) };
  reading = read;
  read.done = (async () => {
    let next: AiUsageState;
    let latest = true, answered = false;
    try {
      const answer = await getAiUsage();
      next = answer === 'off' ? OFF : answer ? { status: 'on', usage: answer } : { status: 'unavailable' };
      answered = next.status === 'on';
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
    const fresh = latest && revision === read.revision && stateUid === uid;
    if (fresh) set(next);
    return fresh && answered;
  })();
  return read.done;
}

/** Like refreshAiUsage, but never an answer from before this moment. */
function readAgain(): Promise<boolean> {
  revision += 1;
  return refreshAiUsage();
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
export function useAiWriting({ active, kind, opportunityId, locale, slot = '', slotTaken = false, guestLine = 'guest' }: {
  active: boolean; kind: AiKind; opportunityId: string; locale: Locale; slot?: string;
  /** The button of this slot shows the AI draft it already has: a new one takes another slot. */
  slotTaken?: boolean;
  /** 'guestSave' where a sign-in brings along only what was saved. */
  guestLine?: 'guest' | 'guestSave';
}) {
  const value = useAiUsage(active);
  const { openModal, open: signInOpen, phase: signInPhase } = useAuthModal();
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
    // Closed once the link is on its way, the sign-in still goes on in the mail.
    if (signInPhase !== 'sent') forgetAiSignInDraft();
    returnFocus.current.focus();
    returnFocus.current = null;
  }, [signInOpen, signInPhase]);

  const t = (key: string, vars?: Record<string, string | number>) => translate(locale, `aiUsage.${key}`, vars);
  const draftKey = [captureOwnerToken().uid, kind, opportunityId, slot].join('\n');

  const editKey = (parent: AiAction, edit: string) => `${draftKey}\n${parent.id}\n${edit}`;
  const keptRow = (usage: AiUsage, key: string) => usage.actions.find((row) => row.id === unanswered.get(key));
  /** The action the next draft would go on with, if there is one that costs nothing more. */
  const openDraft = (usage: AiUsage): AiAction | undefined => {
    const kept = keptRow(usage, draftKey);
    if (quoteRepeat(kept)) return kept;
    return kind === 'resume' ? usage.actions.find((row) => row.kind === 'resume' && row.opportunityId === opportunityId && quoteRepeat(row)) : undefined;
  };
  const openEdit = (usage: AiUsage, edit: string): AiAction | undefined => {
    const parent = countedAction(usage, kind, opportunityId);
    const kept = parent && keptRow(usage, editKey(parent, edit));
    return quoteRepeat(kept) ? kept : undefined;
  };
  const draftQuote = (usage: AiUsage): AiQuote => quoteRepeat(openDraft(usage)) ?? quoteDraft(usage, kind);
  const resets = (usage: AiUsage) => formatResetDate(usage.gift.resetsAt, locale);
  const draftText = (usage: AiUsage, quote = draftQuote(usage)): string => {
    if (quote.from === 'gift') return t(quote.left === 1 ? `${kind}.giftLast` : `${kind}.gift`, { n: quote.left });
    if (quote.from === 'package') return t(`${kind}.package`, { n: quote.left });
    if (quote.from === 'balance') return t('balance', { price: formatCents(quote.cents), balance: formatCents(usage.balanceCents) });
    if (quote.from === 'held') return t('inProgress');
    if (quote.from === 'counted') return quote.until === null ? t(`${kind}.counted`) : t('resume.countedUntil', { time: formatMoment(quote.until, locale) });
    return t(`${kind}.usedUp`, { date: resets(usage) });
  };
  // An AI draft made before counting began has no edits either: the line asks for a new one, while one can be had.
  const noDraftText = (usage: AiUsage): string => draftQuote(usage).from === 'none' ? draftText(usage) : t(slotTaken ? 'edit.noDraftOtherTone' : 'edit.noDraft');
  const editText = (usage: AiUsage, quote = quoteEdit(usage, kind, opportunityId)): string => {
    const total = usage.includedEdits;
    if (quote.from === 'included') return t('edit.left', { n: quote.left, total });
    if (quote.from === 'balance') return t('edit.price', { total, price: formatCents(quote.cents), balance: formatCents(usage.balanceCents) });
    if (quote.from === 'no-draft') return noDraftText(usage);
    return quoteDraft(usage, kind).from === 'none' ? t('edit.usedUp', { total, date: resets(usage) }) : t(slotTaken ? 'edit.usedOtherTone' : 'edit.usedNewDraft', { total });
  };
  const guestText = (edit: boolean) => t(edit ? 'edit.guest' : guestLine);
  const stateText = (now: AiUsageState, edit = false): string | null =>
    now.status === 'guest' ? guestText(edit) : now.status === 'unavailable' ? t('unavailable') : null;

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
    // Off, or nothing has said yet: the request leaves in the same turn as it always did.
    current().status === 'off' ? uncounted(options) : beginCounted(options);
  const uncounted = ({ edit }: BeginOptions): AiCall => ({
    done: () => {}, stopped: () => {},
    failed: async (error) => {
      if (!aiRefusal(error)) return null;
      // It is on after all, and the server ran nothing for a page that showed no price.
      await readAgain();
      if (activeRef.current && signInFirst()) return guestText(edit !== undefined);
      if (current().status === 'off') set({ status: 'unavailable' });
      const now = current();
      const setNotice = edit === undefined ? setDraftNotice : setEditNotice;
      if (now.status !== 'on') { setNotice({ scope, text: t('unavailable'), alone: true }); return t('unavailable'); }
      const quote = edit === undefined ? draftQuote(now.usage) : quoteEdit(now.usage, kind, opportunityId);
      const price = edit === undefined ? draftText(now.usage, quote) : editText(now.usage, quote);
      if (quote.from === 'none' || quote.from === 'no-draft' || quote.from === 'held') return price;
      setNotice({ scope, text: t('changed'), alone: false });
      return `${t('changed')} ${price}`;
    },
  });
  const beginCounted = async ({ edit, quiet = false, onRefused }: BeginOptions): Promise<AiCall | null> => {
    const setNotice = edit === undefined ? setDraftNotice : setEditNotice;
    const say = (text: string, alone = false) => { setNotice({ scope, text, alone }); return text; };
    const quoteNow = () => {
      const now = current();
      if (now.status !== 'on') return null;
      return edit === undefined ? draftQuote(now.usage) : quoteRepeat(openEdit(now.usage, edit)) ?? quoteEdit(now.usage, kind, opportunityId);
    };
    const shown = quoteNow()?.from;
    setNotice(null);
    // The month or another window may have changed what is left, and nothing is
    // used that the page did not name before the click.
    await refreshAiUsage();
    const now = current();
    if (now.status === 'off') return uncounted({ edit });
    if (!activeRef.current) return null;
    if (now.status !== 'on') {
      if (!signInFirst()) say(t('unavailable'), true);
      onRefused?.(stateText(now, edit !== undefined) ?? t('unavailable'));
      return null;
    }
    const quote = quoteNow()!;
    if (quote.from === 'none' || quote.from === 'no-draft') {
      onRefused?.(edit === undefined ? draftText(now.usage, quote) : editText(now.usage, quote));
      return null;
    }
    const costs = quote.from !== 'counted' && quote.from !== 'held';
    if (!quiet && costs && (!shown || shown === 'counted' || (quote.from === 'balance' && shown !== 'balance'))) {
      const stopped = say(t('changed'));
      onRefused?.(`${stopped} ${edit === undefined ? draftText(now.usage, quote) : editText(now.usage, quote)}`);
      return null;
    }

    const parent = edit === undefined ? undefined : countedAction(now.usage, kind, opportunityId)!;
    const one = edit === undefined ? kind : 'edit';
    const key = edit === undefined ? draftKey : editKey(parent!, edit);
    const open = edit === undefined ? openDraft(now.usage) : openEdit(now.usage, edit);
    // Counted, with no free request left: the next one is new.
    const over = keptRow(now.usage, key)?.state === 'charged';
    const actionId = open?.id ?? (over ? undefined : unanswered.get(key)) ?? crypto.randomUUID();
    unanswered.set(key, actionId);
    countRequest(actionId);
    const freeLeft = () => Math.max(0, now.usage.freeRepeats[one] + 1 - sent.get(actionId)!);
    const forget = () => { if (unanswered.get(key) === actionId) unanswered.delete(key); };
    const receipts: AiReceipt[] = [];

    const usage: AiUsageRequest = {
      actionId, ...(parent ? { parentActionId: parent.id } : {}),
      onReceipt: (receipt) => {
        receipts.push(receipt);
        // The next step of the same click follows an answer.
        countRequest(actionId);
        const latest = current();
        if (latest.status === 'on') set({ status: 'on', usage: applyReceipt(latest.usage, receipt, { kind: one, parentId: parent?.id ?? null, opportunityId, freeLeft: freeLeft() }) });
        void readAgain();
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
    /** Says it from what is known, and again once `reading` has brought what the server says. */
    const sayTwice = (text: (read: boolean) => string, reading: Promise<boolean>) => {
      const first: Notice = { scope, text: text(false), alone: true };
      setNotice(first);
      void reading.then((read) => { if (read) setNotice((said) => said === first ? { ...first, text: text(true) } : said); });
    };
    const lost = () => sayTwice((read) => {
      const latest = current();
      const row = read && latest.status === 'on' ? latest.usage.actions.find(({ id }) => id === actionId) : undefined;
      if (row?.state === 'held') return t('inProgress');
      // Not in the list, or released: it has used nothing yet, and the same id counts once.
      if (row?.state === 'charged' ? row.freeLeft > 0 : read || freeLeft() > 0) return t('lost');
      return [t('lostCounted'), latest.status === 'on' && (edit === undefined ? draftText(latest.usage) : editText(latest.usage))].filter(Boolean).join(' ');
    }, readAgain());
    /** Says what the receipts so far add up to; false when none came. */
    const settle = (): boolean => {
      const charged = receipts.find(({ outcome }) => outcome === 'charged');
      if (charged) {
        if (used(charged)) sayTwice(() => used(charged) ?? '', refreshAiUsage());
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
      stopped: lost,
      failed: async (error) => {
        const refusal = aiRefusal(error);
        if (!refusal) {
          // An earlier step's receipt says nothing about the one that got lost.
          if (!receipts.some(({ outcome }) => outcome === 'charged') && answerMayBeLost(error)) lost();
          else {
            void readAgain();
            if (!settle() && !quiet) say(t('nothing'));
          }
          return null;
        }
        if (refusal === 'AI_ACTION_IN_PROGRESS') return say(t('inProgress'), true);
        if (refusal === 'SIGN_IN_UNCHECKED' || refusal === 'AI_LEDGER_UNAVAILABLE') return say(t('unavailable'), true);
        if (refusal === 'AI_EDIT_NEEDS_DRAFT') return say(t('edit.needsDraft'));
        if (refusal === 'AI_STEPS_LIMIT') return say(t('resume.stepsLimit', { time: formatMoment(nextDailyReset(), locale) }), true);
        if (refusal === 'AI_ACTION_FINISHED' || refusal === 'AI_ACTION_CONFLICT') {
          forget();
          // The next click must not take this id again when the read below fails.
          const known = current();
          if (known.status === 'on') set({ status: 'on', usage: { ...known.usage, actions: known.usage.actions.map((row) => (row.id === actionId ? { ...row, freeLeft: 0 } : row)) } });
          void readAgain();
          return say(t(refusal === 'AI_ACTION_FINISHED' ? 'finished' : 'conflict'));
        }
        await refreshAiUsage();
        const after = current();
        if (refusal === 'SIGN_IN_REQUIRED') {
          if (after.status === 'guest' && activeRef.current) signInFirst();
          return after.status === 'guest' ? guestText(edit !== undefined) : say(t('again'));
        }
        if (after.status !== 'on') return say(t('unavailable'), true);
        if (refusal === 'AI_EDIT_PARENT_REQUIRED') return say(noDraftText(after.usage), true);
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
    quietLine: line(draftNotice, !on ? stateText(value) : ['none', 'held'].includes(draftQuote(on).from) ? draftText(on) : t('resume.planFree')),
    editLine: line(editNotice, on ? editText(on) : stateText(value, true)),
    signInFirst,
    /** A draft already made is shown again. */
    reused: () => { if (current().status === 'on') setDraftNotice({ scope, text: t('reused'), alone: true }); },
    begin,
  };
}
