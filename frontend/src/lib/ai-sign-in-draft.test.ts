import { beforeEach, describe, expect, it } from 'vitest';
import { webcrypto } from 'node:crypto';
import { carryAiSignInDraft, markAiSignInDraft } from './ai-sign-in-draft';
import { readColdEmailDraft, saveColdEmailDraft, type ColdEmailDraftPayload } from './cold-email-draft';
import { defaultEmailContactContext } from './email-contact-context';
import { advanceOwnerEpoch, captureOwnerToken, readUserScopedEntry, syncLocalIdentityOwner, writeUserScopedRaw } from './identity-owner';
import { STORAGE_KEYS } from './storage-keys';
import { createDraft, encodeDraft, tailorDraftKey } from './tailor-draft';

const draft = (body: string): ColdEmailDraftPayload => ({ subject: 'S', body, selectedStyle: 'warm', pendingEdit: '', context: defaultEmailContactContext(),
  sources: { profile_sig: null, target_version: null, contact_sig: null }, history: [], editScope: 'full' });
const become = async (uid: string, claim = false) => { advanceOwnerEpoch(uid); expect(await syncLocalIdentityOwner(uid, { claim })).toBe(true); };
const body = (opportunityId: string) => {
  const saved = readColdEmailDraft(captureOwnerToken(), opportunityId);
  return saved.status === 'present' ? saved.draft.body : null;
};

beforeEach(async () => {
  if (!globalThis.crypto?.subtle) Object.defineProperty(globalThis, 'crypto', { value: webcrypto, configurable: true });
  localStorage.clear();
  await become('guest');
  await saveColdEmailDraft(captureOwnerToken(), 'opp', null, draft('guest text'));
  await saveColdEmailDraft(captureOwnerToken(), 'other', null, draft('another'));
  writeUserScopedRaw(tailorDraftKey('guest', 'opp'), encodeDraft(createDraft('guest', 'opp', 'guest lines', 'manual', null)), captureOwnerToken());
});

describe('the draft a guest was writing when AI writing sent them to sign in', () => {
  it('moves to the existing account after a proven merge, and no other draft does', async () => {
    markAiSignInDraft('opp');
    await become('account', true);
    await carryAiSignInDraft(true);
    expect(body('opp')).toBe('guest text');
    expect(body('other')).toBeNull();
    const lines = readUserScopedEntry(tailorDraftKey('account', 'opp'));
    expect(lines.status === 'present' && lines.value).toContain('guest lines');
    expect(localStorage.getItem(STORAGE_KEYS.AI_SIGN_IN_DRAFT)).toBeNull();
  });
  it('never replaces the account\'s own draft', async () => {
    markAiSignInDraft('opp');
    await become('account', true);
    await saveColdEmailDraft(captureOwnerToken(), 'opp', null, draft('account text'));
    await carryAiSignInDraft(true);
    expect(body('opp')).toBe('account text');
  });
  it('stays where it is without a merge, and after any other sign-in', async () => {
    markAiSignInDraft('opp');
    await become('account', true);
    await carryAiSignInDraft(false);
    expect(body('opp')).toBeNull();
    await carryAiSignInDraft(true);
    expect(body('opp')).toBeNull();
  });
});
