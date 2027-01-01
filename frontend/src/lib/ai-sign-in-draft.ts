import { adoptColdEmailDraft } from './cold-email-draft';
import { captureOwnerToken, isOwnerTokenValid, readUserScopedEntry, writeUserScopedRaw } from './identity-owner';
import { STORAGE_KEYS } from './storage-keys';
import { decodeDraft, encodeDraft, tailorDraftKey } from './tailor-draft';

// A guest who signs in to use AI writing was in the middle of a draft. With a
// new address the account keeps the guest's id and the draft with it. An
// account that already exists has another id: once the merge has proved both
// belong to the same person, the one draft named here moves to it.

// The same hour a stashed merge grant counts as fresh.
const MAX_AGE_MS = 60 * 60 * 1000;

/** Called where a sign-in for AI writing starts. */
export function markAiSignInDraft(opportunityId: string): void {
  const { uid } = captureOwnerToken();
  try {
    window.localStorage.setItem(STORAGE_KEYS.AI_SIGN_IN_DRAFT, JSON.stringify({ uid, opportunityId, at: Date.now() }));
  } catch { /* storage is closed: the draft stays with the guest session */ }
}

/** Called once after a sign-in. `claimed`: the guest's local data now belongs to this account. */
export async function carryAiSignInDraft(claimed: boolean): Promise<void> {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEYS.AI_SIGN_IN_DRAFT);
    if (raw === null) return;
    window.localStorage.removeItem(STORAGE_KEYS.AI_SIGN_IN_DRAFT);
    const { uid, opportunityId, at } = JSON.parse(raw) as Record<string, unknown>;
    const owner = captureOwnerToken();
    if (!claimed || typeof uid !== 'string' || typeof opportunityId !== 'string' || typeof at !== 'number'
      || Date.now() - at > MAX_AGE_MS || !owner.uid || owner.uid === uid || !isOwnerTokenValid(owner, owner.uid)) return;
    await adoptColdEmailDraft(owner, uid, opportunityId).catch(() => {});
    const own = readUserScopedEntry(tailorDraftKey(owner.uid, opportunityId));
    const guest = readUserScopedEntry(tailorDraftKey(uid, opportunityId));
    if (own.status !== 'absent' || guest.status !== 'present') return;
    const decoded = decodeDraft(guest.value, uid, opportunityId);
    if (decoded.status === 'stored' || decoded.status === 'legacy') {
      writeUserScopedRaw(tailorDraftKey(owner.uid, opportunityId), encodeDraft({ ...decoded.draft, owner_id: owner.uid }), owner);
    }
  } catch { /* unreadable: nothing moves */ }
}
