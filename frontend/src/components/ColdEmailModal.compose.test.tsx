import { emailValidationReceipt } from './ColdEmailModal.test-fixtures';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { advanceOwnerEpoch, captureOwnerToken, syncLocalIdentityOwner } from '@/lib/identity-owner';
import { writingTargetKey } from '@/lib/writing-target';
import type { ProfileActionReceipt } from '@/lib/use-profile-refresh';
import type { TargetActionReceipt } from '@/lib/use-writing-target';
import type { ProfileData } from '@/lib/types';

const api = vi.hoisted(() => ({ auth: vi.fn(), variants: vi.fn(), stream: vi.fn(), recipient: vi.fn(), confirm: vi.fn(), validate: vi.fn() }));
vi.mock('@/lib/api', () => ({
  validateEmailDraft: (...args: unknown[]) => api.validate(...args),
  getEmailVariants: (...args: unknown[]) => emailReceipt(api.variants(), args[1] as string),
  generateColdEmailStream: (...args: unknown[]) => emailReceipt(api.stream(), args[1] as string),
  generateColdEmail: vi.fn(), refineEmail: vi.fn(), getVapidPublicKey: vi.fn(),
}));
vi.mock('@/lib/email-compose', () => ({ verifyComposeRecipient: api.recipient }));
vi.mock('@/lib/supabase', () => ({ onAuthChange: api.auth, confirmContactEvent: api.confirm, updateInteractionDetails: vi.fn() }));
vi.mock('@/lib/auth-modal-context', () => ({ useAuthModal: () => ({ openModal: vi.fn() }) }));
vi.mock('@/i18n/client', () => { const t = (key: string) => key; return { useT: () => ({ t, locale: 'en' }), useLocale: () => 'en' }; });
import ColdEmailModal from './ColdEmailModal';
import { emailReceipt, emailTarget } from './ColdEmailModal.test-fixtures';

const profile: ProfileData = { name: 'Alex', institution: 'UIUC', college: 'Grainger', major: 'CS', grade: 'Sophomore', is_international: false, research_interests: 'sensors', skills: [], coursework: [] };
const draft = { id: 'v1', label: 'Template', subject: 'Subject', body: 'My complete draft', recipient_email: 'lab@example.edu', mailto_link: '' };
const target = emailTarget('compose-target');
const popup = () => ({ closed: false, opener: 'original', location: { href: 'about:blank' }, close: vi.fn() });
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(r => { resolve = r; }); return { resolve, promise }; }
const targetReceipt = (): TargetActionReceipt => ({ checkId: 1, owner: captureOwnerToken(), target, key: writingTargetKey(target)! });
const profileReceipt = (): ProfileActionReceipt => ({ checkId: 1, owner: captureOwnerToken(), profile, revision: 1, source: 'cloud' });
let sequence = 0;
beforeEach(async () => {
  localStorage.clear(); advanceOwnerEpoch('compose-' + ++sequence); await syncLocalIdentityOwner('compose-' + sequence);
  api.auth.mockReset().mockReturnValue(() => {});
  api.variants.mockReset().mockResolvedValue({ variants: [draft], pipeline_version: 'test', recipient_status: 'revealed' });
  api.stream.mockReset().mockResolvedValue({ ...draft, method: 'template' }); api.recipient.mockReset().mockResolvedValue(undefined); api.confirm.mockReset(); api.validate.mockReset().mockImplementation(emailValidationReceipt);
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: vi.fn().mockResolvedValue(undefined) } });
});
async function harness() {
  const profileCheck = vi.fn().mockImplementation(() => Promise.resolve(profileReceipt()));
  const targetCheck = vi.fn().mockImplementation(() => Promise.resolve(targetReceipt()));
  const close = vi.fn(); const window = popup(); const open = vi.spyOn(globalThis.window, 'open').mockReturnValue(window as unknown as Window);
  const props = { isOpen: true, onClose: close, profile, opportunityId: target.id, opportunityTitle: 'Lab', target,
    profileRefresh: { status: 'ready' as const, refresh: vi.fn(), checkForAction: profileCheck },
    targetRefresh: { status: 'ready' as const, target, reason: null, refresh: vi.fn(), checkForAction: targetCheck } };
  const view = render(<ColdEmailModal {...props} />); await screen.findByDisplayValue(draft.body);
  await waitFor(() => expect(screen.getByRole('button', { name: 'coldEmail.generateAiDraft' })).toBeEnabled()); await act(async () => {});
  expect(api.stream).not.toHaveBeenCalled();
  profileCheck.mockClear(); targetCheck.mockClear();
  return { ...view, props, profileCheck, targetCheck, close, window, open };
}
const button = (provider = 'openInEmail') => screen.getByRole('button', { name: 'coldEmail.' + provider });

describe('new composer source checks', () => {
  for (const [provider, prefix] of [['openInEmail', 'mailto:'], ['gmail', 'https://mail.google.com/'], ['outlook', 'https://outlook.office365.com/']] as const) {
    it('reserves a blank ' + provider + ' window and navigates only after both fresh checks and recipient verification', async () => {
      const view = await harness(); const held = deferred<TargetActionReceipt | null>(); view.targetCheck.mockReturnValue(held.promise);
      fireEvent.click(button(provider));
      expect(view.open).toHaveBeenCalledWith('about:blank', '_blank'); expect(view.window.opener).toBeNull(); expect(view.window.location.href).toBe('about:blank');
      await waitFor(() => expect(view.targetCheck).toHaveBeenCalledOnce()); expect(view.profileCheck).toHaveBeenCalledOnce();
      expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull(); expect(button(provider)).toBeDisabled();
      await act(async () => held.resolve(targetReceipt()));
      await waitFor(() => expect(view.window.location.href.startsWith(prefix)).toBe(true));
      expect(api.recipient).toHaveBeenCalledWith(target.id, target.writing_target_version, draft.recipient_email, expect.any(AbortSignal));
      expect(view.window.close).not.toHaveBeenCalled(); expect(api.confirm).not.toHaveBeenCalled();
      expect(screen.getByTestId('cold-email-confirm-sent')).toBeVisible();
    });
  }
  it('closes an unused blank window after a failed profile check and retains all text', async () => {
    const view = await harness(); view.profileCheck.mockResolvedValue(null); fireEvent.click(button());
    await waitFor(() => expect(view.window.close).toHaveBeenCalledOnce()); expect(view.window.location.href).toBe('about:blank');
    expect(screen.getByDisplayValue(draft.body)).toBeVisible(); expect(screen.getByTestId('cold-email-compose-status')).toHaveTextContent('no email was opened');
    expect(api.recipient).not.toHaveBeenCalled(); expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull();
  });
  it('does not navigate when the verified server recipient was revoked or replaced', async () => {
    const view = await harness(); api.recipient.mockRejectedValue(new Error('recipient_changed')); fireEvent.click(button());
    await waitFor(() => expect(view.window.close).toHaveBeenCalledOnce()); expect(view.window.location.href).toBe('about:blank');
    expect(screen.getByDisplayValue(draft.recipient_email)).toBeVisible(); expect(screen.getByTestId('cold-email-compose-status')).toHaveTextContent('review the recipient');
    expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull();
  });
  it('preserves a user-entered address while still checking current profile and target', async () => {
    const view = await harness(); fireEvent.change(screen.getByLabelText('coldEmail.to'), { target: { value: 'chosen@example.edu' } }); fireEvent.click(button('gmail'));
    await waitFor(() => expect(view.window.location.href).toContain('chosen%40example.edu'));
    expect(view.profileCheck).toHaveBeenCalledOnce(); expect(view.targetCheck).toHaveBeenCalledOnce(); expect(api.recipient).not.toHaveBeenCalled();
  });
  it.each(['template', 'AI'])('respects a cleared recipient on %s changes and keeps external compose disabled', async kind => {
    const next = { ...draft, id: 'v2', label: 'Alternative', body: 'Another draft' };
    api.variants.mockResolvedValue({ variants: [draft, next], recipient_status: 'revealed' });
    api.stream.mockResolvedValue({ ...next, method: 'ai', recipient_status: 'revealed' });
    const view = await harness();
    const to = screen.getByLabelText('coldEmail.to');
    expect(to).toHaveValue(draft.recipient_email);
    fireEvent.change(to, { target: { value: '' } });
    fireEvent.click(kind === 'AI' ? button('generateAiDraft') : screen.getByRole('button', { name: next.label }));
    await screen.findByDisplayValue(next.body);
    expect(to).toHaveValue('');
    expect(button('openInEmail')).toBeDisabled();
    expect(button('gmail')).toBeDisabled();
    expect(button('outlook')).toBeDisabled();
    expect(view.open).not.toHaveBeenCalled();
    expect(screen.queryByText('coldEmail.emailUnavailableTitle')).toBeNull();
  });
  it.each(['untouched', 'cleared', 'replaced'])('handles a delayed sign-in reveal with the recipient field %s', async edit => {
    api.variants.mockResolvedValueOnce({ variants: [{ ...draft, recipient_email: '' }], recipient_status: 'sign_in_required' });
    const view = await harness();
    const to = screen.getByLabelText('coldEmail.to');
    const reveal = deferred<unknown>();
    api.variants.mockReturnValueOnce(reveal.promise);
    const onChange = api.auth.mock.calls.at(-1)![0];
    act(() => onChange({ session: {}, isAnonymous: false }));
    await waitFor(() => expect(api.variants).toHaveBeenCalledTimes(2));
    if (edit !== 'untouched') fireEvent.change(to, { target: { value: 'manual@example.edu' } });
    if (edit === 'cleared') fireEvent.change(to, { target: { value: '' } });
    await act(async () => reveal.resolve({ variants: [draft], recipient_status: 'revealed' }));
    await waitFor(() => expect(screen.queryByTestId('recipient-sign-in')).toBeNull());
    expect(to).toHaveValue(edit === 'untouched' ? draft.recipient_email : edit === 'cleared' ? '' : 'manual@example.edu');
    if (edit === 'cleared') {
      expect(button('gmail')).toBeDisabled();
      expect(screen.queryByText('coldEmail.emailUnavailableTitle')).toBeNull();
      return;
    }
    fireEvent.click(button('gmail'));
    await waitFor(() => expect(view.window.location.href).toContain(edit === 'untouched' ? 'lab%40example.edu' : 'manual%40example.edu'));
    expect(api.recipient).toHaveBeenCalledTimes(edit === 'untouched' ? 1 : 0);
  });
  it.each([draft.recipient_email, '  LAB@Example.EDU  '])('rechecks a restored server address after editing back to %s', async value => {
    const view = await harness();
    const to = screen.getByLabelText('coldEmail.to');
    fireEvent.change(to, { target: { value: 'lab@example.ed' } });
    fireEvent.change(to, { target: { value } });
    api.recipient.mockRejectedValue(new Error('recipient_changed'));
    fireEvent.click(button());
    await waitFor(() => expect(view.window.close).toHaveBeenCalledOnce());
    expect(api.recipient).toHaveBeenCalledWith(target.id, target.writing_target_version, draft.recipient_email, expect.any(AbortSignal));
    expect(view.window.location.href).toBe('about:blank');
    expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull();
  });
  it('closes and silently cancels after editing during a pending source read, even if the old response succeeds', async () => {
    const view = await harness(); const held = deferred<TargetActionReceipt>(); view.targetCheck.mockReturnValue(held.promise); fireEvent.click(button());
    await waitFor(() => expect(view.targetCheck).toHaveBeenCalledOnce()); fireEvent.change(screen.getByLabelText('coldEmail.body'), { target: { value: 'New manual draft' } });
    await act(async () => held.resolve(targetReceipt())); expect(view.window.close).toHaveBeenCalledOnce(); expect(view.window.location.href).toBe('about:blank');
    expect(screen.queryByTestId('cold-email-compose-status')).toBeNull(); expect(screen.queryByRole('alert')).toBeNull(); expect(api.confirm).not.toHaveBeenCalled();
  });
  it('closes on dialog retirement and ignores a delayed recipient check', async () => {
    const view = await harness(); const held = deferred<void>(); api.recipient.mockReturnValue(held.promise); fireEvent.click(button());
    await waitFor(() => expect(api.recipient).toHaveBeenCalledOnce()); fireEvent.click(screen.getByRole('button', { name: 'coldEmail.closeAria' }));
    await act(async () => held.resolve()); expect(view.window.close).toHaveBeenCalledOnce(); expect(view.window.location.href).toBe('about:blank'); await waitFor(() => expect(view.close).toHaveBeenCalledOnce());
  });
  it('reports popup blocking before any new reads or attestation', async () => {
    const view = await harness(); view.open.mockReturnValue(null); fireEvent.click(button());
    expect(screen.getByTestId('cold-email-compose-status')).toHaveTextContent('browser blocked');
    expect(view.profileCheck).not.toHaveBeenCalled(); expect(view.targetCheck).not.toHaveBeenCalled(); expect(api.recipient).not.toHaveBeenCalled(); expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull();
  });
  // confirm_contact_event stores a subject of 1-1,000 characters, so a longer
  // one must stop here: past this point the email opens and then cannot be recorded.
  it('stops a 1,001-character subject before the mail app opens and keeps the text', async () => {
    const view = await harness(); const subject = 'S'.repeat(1001);
    fireEvent.change(screen.getByLabelText('coldEmail.subject'), { target: { value: subject } }); fireEvent.click(button());
    await waitFor(() => expect(view.window.close).toHaveBeenCalledOnce()); expect(view.window.location.href).toBe('about:blank');
    expect(screen.getByText(/Subject exceeds the checking limit \(1000 text units/)).toBeVisible();
    expect(api.validate).not.toHaveBeenCalled(); expect(api.recipient).not.toHaveBeenCalled();
    expect(screen.getByDisplayValue(subject)).toBeVisible(); expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull();
  });
  it('opens the mail app for a 1,000-character subject', async () => {
    const view = await harness(); const subject = 'S'.repeat(1000);
    fireEvent.change(screen.getByLabelText('coldEmail.subject'), { target: { value: subject } }); fireEvent.click(button());
    await waitFor(() => expect(view.window.location.href).toContain(`subject=${subject}&`));
    expect(view.window.close).not.toHaveBeenCalled(); expect(screen.getByTestId('cold-email-confirm-sent')).toBeVisible();
  });
  it('keeps Copy available after source change but disables new external composition', async () => {
    const view = await harness(); view.rerender(<ColdEmailModal {...view.props} profile={{ ...profile, research_interests: 'new interests' }} />);
    expect(button()).toBeDisabled(); fireEvent.click(screen.getByTestId('copy-draft-only'));
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith('Subject: Subject\n\nMy complete draft'));
    expect(view.open).not.toHaveBeenCalled(); expect(api.confirm).not.toHaveBeenCalled();
  });
  it.each(['openInEmail', 'gmail', 'outlook', 'copy'])('blocks %s on an unsupported attachment claim and preserves the draft', async provider => {
    const view = await harness();
    api.validate.mockImplementation(async (...args) => ({ ...(await emailValidationReceipt(...args) as Record<string, unknown>), outcome: 'review_required', issues: ['unsupported_attachment_claim'] }));
    fireEvent.change(screen.getByLabelText('coldEmail.body'), { target: { value: 'My CV is attached.' } });
    fireEvent.click(button(provider));
    await screen.findByText('The draft claims files are attached. No attachment has been confirmed here.');
    expect(screen.getByDisplayValue('My CV is attached.')).toBeVisible();
    expect(view.window.location.href).toBe('about:blank'); expect(navigator.clipboard.writeText).not.toHaveBeenCalled();
    expect(api.recipient).not.toHaveBeenCalled(); expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull();
    fireEvent.click(screen.getByTestId('copy-draft-only'));
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith('Subject: Subject\n\nMy CV is attached.'));
    expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull(); expect(api.confirm).not.toHaveBeenCalled();
  });
  it('keeps a faculty opening claim editable and allows an explicit backup', async () => {
    const view = await harness();
    api.validate.mockImplementation(async (...args) => ({
      ...(await emailValidationReceipt(...args) as Record<string, unknown>),
      target_conditions: { version: 1, record_kind: 'faculty_contact', conditions: [], template_request: null },
      outcome: 'review_required', issues: ['unsupported_opening_claim'],
    }));
    const body = screen.getByLabelText('coldEmail.body');
    const claim = 'I am writing about your advertised position.';
    fireEvent.change(body, { target: { value: claim } });
    fireEvent.click(button('copy'));
    await screen.findByText('This faculty profile does not confirm the opening named in your draft. You can ask whether one is available.');
    expect(body).toHaveValue(claim);
    expect(navigator.clipboard.writeText).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('copy-draft-only'));
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith('Subject: Subject\n\n' + claim));
    expect(view.open).not.toHaveBeenCalled();
  });
  it.each(['target', 'missing', 'invalid'])('rejects a %s condition receipt without navigating', async fault => {
    const view = await harness();
    api.validate.mockImplementation(async (...args) => {
      const result = await emailValidationReceipt(...args) as Record<string, unknown>;
      if (fault === 'target') result.target_version = 'wt1:' + 'b'.repeat(64);
      if (fault === 'missing') delete result.target_conditions;
      if (fault === 'invalid') result.target_conditions = { version: 1, conditions: [] };
      return result;
    });
    fireEvent.click(button()); await waitFor(() => expect(view.window.close).toHaveBeenCalledOnce());
    expect(view.window.location.href).toBe('about:blank'); expect(screen.getByDisplayValue(draft.body)).toBeVisible();
  });
  it.each([
    ['another opportunity', { opportunity_id: 'other' }],
    ['another contact context', { contact_context_receipt: { version: 1, purpose: 'first_contact', context_sig: '0'.repeat(64) } }],
    ['a ready outcome with an issue', { outcome: 'ready', issues: ['unsupported_attachment_claim'] }],
    ['a review outcome without an issue', { outcome: 'review_required', issues: [] }],
    ['an unknown issue code', { outcome: 'review_required', issues: ['private text'] }],
  ])('treats a draft check for %s as unfinished without navigating', async (_fault, override) => {
    const view = await harness();
    api.validate.mockImplementation(async (...args) => ({ ...(await emailValidationReceipt(...args) as Record<string, unknown>), ...override }));
    fireEvent.click(button()); await waitFor(() => expect(view.window.close).toHaveBeenCalledOnce());
    await screen.findByText(/The check did not finish. Your draft is kept/);
    expect(view.window.location.href).toBe('about:blank'); expect(api.recipient).not.toHaveBeenCalled();
    expect(screen.getByDisplayValue(draft.body)).toBeVisible(); expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull();
  });
  it('cancels a held draft check after a manual edit and never opens the stale result', async () => {
    const view = await harness(); const held = deferred<unknown>(); api.validate.mockReturnValue(held.promise);
    fireEvent.click(button()); await waitFor(() => expect(api.validate).toHaveBeenCalledOnce());
    const args = api.validate.mock.calls[0]; fireEvent.change(screen.getByLabelText('coldEmail.body'), { target: { value: 'My newer text' } });
    await act(async () => held.resolve(await emailValidationReceipt(...args)));
    expect(view.window.location.href).toBe('about:blank'); expect(api.recipient).not.toHaveBeenCalled();
    expect(screen.getByDisplayValue('My newer text')).toBeVisible(); expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull();
  });
  it('keeps an offline backup copy available without a success or contact claim', async () => {
    const view = await harness(); api.validate.mockRejectedValue(new Error('offline'));
    fireEvent.click(button('copy')); await screen.findByText(/The check did not finish. Your draft is kept/);
    expect(navigator.clipboard.writeText).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('copy-draft-only')); await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledOnce());
    expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull(); expect(view.open).not.toHaveBeenCalled();
  });

  it('opens historical confirmation only on an explicit action, and retires it when the text changes', async () => {
    await harness(); fireEvent.click(screen.getByTestId('record-sent-email'));
    const confirm = await screen.findByTestId('cold-email-confirm-sent');
    expect(api.validate).not.toHaveBeenCalled(); expect(api.confirm).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('coldEmail.body'), { target: { value: 'Different draft' } });
    expect(screen.queryByTestId('cold-email-confirm-sent')).toBeNull(); fireEvent.click(confirm);
    expect(api.confirm).not.toHaveBeenCalled();
  });

  it('records a user-confirmed historical email after a condition rejection without rechecking it', async () => {
    await harness(); api.validate.mockImplementation(async (...args) => ({ ...(await emailValidationReceipt(...args) as Record<string, unknown>), outcome: 'review_required', issues: ['unsupported_attachment_claim'] }));
    api.confirm.mockResolvedValue({ interaction: { type: 'contacted' } });
    fireEvent.click(button('copy')); await screen.findByText(/No attachment has been confirmed here/);
    fireEvent.click(screen.getByTestId('record-sent-email')); fireEvent.click(await screen.findByTestId('cold-email-confirm-sent'));
    await waitFor(() => expect(api.confirm).toHaveBeenCalledOnce()); expect(api.validate).toHaveBeenCalledOnce();
    expect(api.confirm.mock.calls[0][1]).toMatchObject({ recipient: draft.recipient_email, subject: draft.subject, body: draft.body });
  });
  it('keeps historical confirmation available when a current target refresh fails', async () => {
    const view = await harness(); api.confirm.mockResolvedValue({ interaction: { type: 'contacted' } });
    view.rerender(<ColdEmailModal {...view.props} targetReady={false} targetRefresh={{ ...view.props.targetRefresh, status: 'failed' }} />);
    fireEvent.click(screen.getByTestId('record-sent-email')); fireEvent.click(await screen.findByTestId('cold-email-confirm-sent'));
    await waitFor(() => expect(api.confirm).toHaveBeenCalledOnce()); expect(api.validate).not.toHaveBeenCalled();
  });

});

it.each(['not-an-email', 'a@example.edu,b@example.edu', 'Name <a@example.edu>', 'a@example.edu?cc=b@example.edu&bcc=c@example.edu'])('refuses an invalid manually entered recipient before opening any window: %s', async (recipient) => {
  const view = await harness();
  fireEvent.change(screen.getByLabelText('coldEmail.to'), { target: { value: recipient } });
  expect(button('gmail')).toBeDisabled();
  fireEvent.click(button('gmail'));
  expect(view.open).not.toHaveBeenCalled(); expect(view.profileCheck).not.toHaveBeenCalled(); expect(api.confirm).not.toHaveBeenCalled();
  expect(screen.getByDisplayValue(recipient)).toBeVisible();
});
