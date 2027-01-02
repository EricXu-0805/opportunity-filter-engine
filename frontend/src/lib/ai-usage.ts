// What the backend says about an account's AI allowance: every request field,
// answer shape and refusal code of backend/lib/ai_ledger.py is read here and
// nowhere else. While its switch is off none of this reaches a page or a request.

export type AiKind = 'email' | 'resume';
type AiSource = 'gift' | 'package' | 'balance' | 'included';

/** Named on a writing call, so a repeat of it is the same action and never a second charge. */
export interface AiUsageRequest {
  actionId: string;
  parentActionId?: string;
  onReceipt: (receipt: AiReceipt) => void;
}

export interface AiReceipt {
  actionId: string;
  /** `free`: a later step or a repeat of an action already counted. `unsettled`: the count is not known yet. */
  outcome: 'charged' | 'released' | 'free' | 'unsettled';
  source: AiSource;
  cents: number;
}

export interface AiAction {
  id: string;
  kind: AiKind | 'edit';
  parentId: string | null;
  opportunityId: string | null;
  state: 'held' | 'charged' | 'released';
  source: AiSource;
  cents: number;
  createdAt: string;
  settledAt: string | null;
  editsUsed: number;
  /** Requests this id still gets without using anything; until when, for a résumé. */
  freeLeft: number;
  freeUntil: string | null;
}

export interface AiUsage {
  gift: Record<AiKind, number> & { resetsAt: string };
  package: Record<AiKind, number> & { nextExpiresAt: string | null };
  balanceCents: number;
  includedEdits: number;
  prices: Record<AiKind | 'edit', number>;
  /** How often the request of one action can be repeated for free, all told. */
  freeRepeats: Record<AiKind | 'edit', number>;
  /** Newest first, at most the last 50. */
  actions: AiAction[];
}

const REFUSALS = [
  'SIGN_IN_REQUIRED', 'AI_ALLOWANCE_USED', 'AI_EDIT_PARENT_REQUIRED', 'AI_ACTION_IN_PROGRESS', 'AI_ACTION_FINISHED',
  'AI_ACTION_CONFLICT', 'AI_ACTION_ID_REQUIRED', 'AI_EDIT_NEEDS_DRAFT', 'AI_STEPS_LIMIT', 'SIGN_IN_UNCHECKED', 'AI_LEDGER_UNAVAILABLE',
] as const;
export type AiRefusal = typeof REFUSALS[number];

/** The ledger's own refusal behind a failed request, if that is what it was. */
export function aiRefusal(error: unknown): AiRefusal | null {
  const code = error && typeof error === 'object' && 'code' in error ? error.code : null;
  return REFUSALS.find((known) => known === code) ?? null;
}

/** False when our server refused the request or failed it by name, which counts nothing, and for an answer this page would not use. */
export function answerMayBeLost(error: unknown): boolean {
  const { status, code, named } = (error && typeof error === 'object' ? error : {}) as { status?: unknown; code?: unknown; named?: unknown };
  if (typeof status !== 'number') return code !== undefined;
  // A proxy's error, or a crash, says nothing about what the server behind it did.
  const unnamed = code === undefined || code === `HTTP_${status}` || (code === 'http_error' && named !== true);
  return code === 'INVALID_RESPONSE' || [0, 200, 408].includes(status) || (status >= 500 && unnamed);
}

export function actionFields(usage: AiUsageRequest): Record<string, string> {
  return { action_id: usage.actionId, ...(usage.parentActionId ? { parent_action_id: usage.parentActionId } : {}) };
}

type Json = Record<string, unknown>;
const object = (value: unknown): value is Json => !!value && typeof value === 'object' && !Array.isArray(value);
const count = (value: unknown): value is number => Number.isSafeInteger(value);
const SOURCES: readonly unknown[] = ['gift', 'package', 'balance', 'included'];

/** Hands the receipt over and returns the answer as it is without the ledger. */
export function takeReceipt<T extends object>(answer: T, usage: AiUsageRequest): T {
  if (!('ai_usage' in answer)) return answer;
  const { ai_usage: raw, ...rest } = answer as T & { ai_usage: unknown };
  if (object(raw) && ['charged', 'released', 'free', 'unsettled'].includes(String(raw.outcome)) && SOURCES.includes(raw.source)) {
    usage.onReceipt({ actionId: usage.actionId, outcome: raw.outcome as AiReceipt['outcome'],
      source: raw.source as AiSource, cents: count(raw.cents) ? raw.cents : 0 });
  }
  return rest as unknown as T;
}

function readAction(value: unknown): AiAction[] {
  if (!object(value) || typeof value.action_id !== 'string' || !['email', 'resume', 'edit'].includes(String(value.kind))
    || !['held', 'charged', 'released'].includes(String(value.state)) || !SOURCES.includes(value.source)
    || typeof value.created_at !== 'string') return [];
  const text = (field: unknown) => typeof field === 'string' ? field : null;
  return [{
    id: value.action_id, kind: value.kind as AiAction['kind'], parentId: text(value.parent_action_id),
    opportunityId: text(value.opportunity_id), state: value.state as AiAction['state'], source: value.source as AiSource,
    cents: count(value.cents) ? value.cents : 0, createdAt: value.created_at, settledAt: text(value.settled_at),
    editsUsed: count(value.included_edits_used) ? value.included_edits_used : 0,
    freeLeft: count(value.free_requests_left) ? value.free_requests_left : 0, freeUntil: text(value.free_until),
  }];
}

/** `off`, the allowance, or null for an answer that is neither. */
export function readAiUsage(value: unknown): 'off' | AiUsage | null {
  if (!object(value)) return null;
  if (value.enabled === false) return 'off';
  const { gift, package: bought, balance_cents: balance, included_edits: included, prices_cents: prices, free_repeats: repeats, actions } = value;
  if (value.enabled !== true || !object(gift) || !object(bought) || !object(prices) || !object(repeats) || !Array.isArray(actions)
    || ![gift.emails, gift.resumes, bought.emails, bought.resumes, balance, included, prices.email, prices.resume, prices.edit,
      repeats.email, repeats.resume, repeats.edit].every(count)
    || typeof gift.resets_at !== 'string' || Number.isNaN(Date.parse(gift.resets_at))) return null;
  return {
    gift: { email: gift.emails as number, resume: gift.resumes as number, resetsAt: gift.resets_at },
    package: { email: bought.emails as number, resume: bought.resumes as number,
      nextExpiresAt: typeof bought.next_expires_at === 'string' ? bought.next_expires_at : null },
    balanceCents: balance as number,
    includedEdits: included as number,
    prices: { email: prices.email as number, resume: prices.resume as number, edit: prices.edit as number },
    freeRepeats: { email: repeats.email as number, resume: repeats.resume as number, edit: repeats.edit as number },
    actions: actions.flatMap(readAction),
  };
}

/** The allowance after one receipt, until the server has been asked again. */
export function applyReceipt(usage: AiUsage, receipt: AiReceipt, action: Pick<AiAction, 'kind' | 'parentId' | 'opportunityId' | 'freeLeft'>): AiUsage {
  const { kind, parentId } = action;
  const known = usage.actions.find(({ id }) => id === receipt.actionId);
  // Last read while a later step ran: what was set aside for it comes back.
  if (receipt.outcome === 'released' && known?.state === 'held') {
    const back = (from: 'gift' | 'package') => known.source === from && kind !== 'edit'
      ? { ...usage[from], [kind]: usage[from][kind] + 1 } : usage[from];
    return {
      ...usage, gift: back('gift') as AiUsage['gift'], package: back('package') as AiUsage['package'],
      balanceCents: usage.balanceCents + known.cents,
      actions: usage.actions.map((row) => row === known ? { ...row, state: 'released' }
        : known.source === 'included' && row.id === parentId ? { ...row, editsUsed: Math.max(0, row.editsUsed - 1) } : row),
    };
  }
  if (receipt.outcome !== 'charged') return usage;
  // Read while the action was held: what it uses is already taken off.
  if (known && known.state !== 'released') {
    return { ...usage, actions: usage.actions.map((row) => row === known ? { ...row, state: 'charged', freeLeft: action.freeLeft } : row) };
  }
  const now = new Date().toISOString();
  const less = (from: 'gift' | 'package') => receipt.source === from && kind !== 'edit'
    ? { ...usage[from], [kind]: Math.max(0, usage[from][kind] - 1) } : usage[from];
  return {
    ...usage,
    gift: less('gift') as AiUsage['gift'],
    package: less('package') as AiUsage['package'],
    balanceCents: usage.balanceCents - receipt.cents,
    actions: [
      { ...action, id: receipt.actionId, state: 'charged', source: receipt.source, cents: receipt.cents, createdAt: now, settledAt: now, editsUsed: 0, freeUntil: null },
      ...usage.actions.filter(({ id }) => id !== receipt.actionId)
        .map((row) => receipt.source === 'included' && row.id === parentId ? { ...row, editsUsed: row.editsUsed + 1 } : row),
    ],
  };
}

/** When the server's daily limits start over: the next midnight UTC. */
export const nextDailyReset = (now = Date.now()) => new Date(now).setUTCHours(24, 0, 0, 0);

/** The latest AI draft of this kind for an opportunity: the one its edits belong to. */
export function countedAction(usage: AiUsage, kind: AiKind, opportunityId: string): AiAction | undefined {
  return usage.actions.find((row) => row.kind === kind && row.state === 'charged' && row.opportunityId === opportunityId);
}

export type AiQuote =
  | { from: 'gift' | 'package'; left: number }
  | { from: 'balance'; cents: number }
  /** Already counted; until when, for a résumé. */
  | { from: 'counted'; until: string | null }
  /** Still being written, with its unit set aside. */
  | { from: 'held' }
  | { from: 'included'; left: number }
  | { from: 'no-draft' }
  | { from: 'none' };

/** What asking again under an id already in the list would use; null when it is counted as new. */
export function quoteRepeat(row: AiAction | undefined): AiQuote | null {
  if (row?.state === 'held') return { from: 'held' };
  return row?.state === 'charged' && row.freeLeft > 0 ? { from: 'counted', until: row.freeUntil } : null;
}

/** What the next new draft would use, in the server's own order. */
export function quoteDraft(usage: AiUsage, kind: AiKind): AiQuote {
  if (usage.gift[kind] > 0) return { from: 'gift', left: usage.gift[kind] };
  if (usage.package[kind] > 0) return { from: 'package', left: usage.package[kind] };
  return usage.balanceCents >= usage.prices[kind] ? { from: 'balance', cents: usage.prices[kind] } : { from: 'none' };
}

export function quoteEdit(usage: AiUsage, kind: AiKind, opportunityId: string): AiQuote {
  const parent = countedAction(usage, kind, opportunityId);
  if (!parent) return { from: 'no-draft' };
  const left = usage.includedEdits - parent.editsUsed;
  if (left > 0) return { from: 'included', left };
  return usage.balanceCents >= usage.prices.edit ? { from: 'balance', cents: usage.prices.edit } : { from: 'none' };
}
