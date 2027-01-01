import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { webcrypto } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import golden from '../../../tests/fixtures/target-resume-context-v4-golden.json';
import { advanceOwnerEpoch, captureOwnerToken, syncLocalIdentityOwner } from '@/lib/identity-owner';
import { appendTargetResumeProvenance } from '@/lib/target-resume-provenance';
import { prepareTargetResumeAI } from '@/lib/target-resume-ai';
import { createTargetResume, type TargetResumeContext, type TargetResumeV1 } from '@/lib/target-resume';
import { createEmptyResumeMaster } from '@/lib/resume-master';
import { targetResumeSupportEvidence, type TargetResumeSupportGroup } from '@/lib/target-resume-support';
import type { ExperienceEntry, ProfileData, ResumeFact } from '@/lib/types';
import type { ProfileActionReceipt } from '@/lib/use-profile-refresh';
import { DEFAULT_PROFILE } from '@/app/home/types';
import type { PreparedTargetResumeAi, TargetResumeAiLink, TargetResumeAiRequest, TargetResumeAiResponse, TargetResumeAiUnit } from '@/lib/target-resume-ai-protocol';
import type { AiUsageRequest } from '@/lib/ai-usage';
import { ApiError } from '@/lib/api';
import TargetResumeAiPanel, { type TargetResumeAiPanelProps } from './TargetResumeAiPanel';
const mocked = vi.hoisted(() => ({ generate: vi.fn(), usage: vi.fn(), locale: 'en' }));
vi.mock('@/i18n/client', () => ({ useLocale: () => mocked.locale }));
vi.mock('@/lib/api', async (load) => ({ ...await load<typeof import('@/lib/api')>(), generateTargetResumeSuggestions: mocked.generate, getAiUsage: mocked.usage }));
vi.mock('@/lib/supabase', async (load) => ({ ...await load<typeof import('@/lib/supabase')>(), onAuthChange: () => () => {} }));
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
const deferred = <T,>() => { let resolve!: (value: T) => void; const promise = new Promise<T>((yes) => { resolve = yes; }); return { promise, resolve }; };
let prepared: PreparedTargetResumeAi;
const rewrite = 'I built a Python parser 😀 with my teammates. I did not lead the team.';
const PYTHON = { field: 'requirement' as const, requirement_index: 0, start: 0, end: 6, quote: 'Python' };
/** The unit's own "Python" linked to the requirement, with codepoint offsets. */
function pythonLinks(unit: TargetResumeAiUnit, entailed: boolean): TargetResumeAiLink[] {
  const at = unit.original.indexOf('Python');
  if (at < 0) return [];
  const start = Array.from(unit.original.slice(0, at)).length;
  return [{ id: 'L1', relation: 'same', entailed, target_evidence: { ...PYTHON }, source_evidence: { unit_id: unit.unit_id, start, end: start + 6, quote: 'Python' }, written_as: null }];
}
function response(payload: TargetResumeAiRequest, structureOnly = false): TargetResumeAiResponse {
  return { ...(payload.support_groups === undefined ? {} : {support_groups:payload.support_groups}), version: 1, pipeline_version: 'full-target-v6', request_id: payload.request_id, document_id: payload.draft.id,
    opportunity_id: payload.draft.opportunity_id, document_signature: payload.document_signature, base: clone(payload.draft.base),
    manifest: { unit_ids: prepared.units.map(unit => unit.unit_id), protected_unit_count: prepared.protected_unit_count }, method: 'ai',
    logical_calls: structureOnly ? 1 : 2, provider_attempts_upper_bound: structureOnly ? 2 : 4,
    receipts: prepared.units.filter((unit) => payload.selected_unit_ids.includes(unit.unit_id)).map((unit) => {
      const experience = unit.evidence.kind === 'experience';
      const rewritten = experience && !structureOnly;
      const links = pythonLinks(unit, rewritten);
      return { unit_id: unit.unit_id, section_id: unit.section_id, block_id: unit.block_id, evidence: clone(unit.evidence), before_text: unit.before_text,
        status: experience && structureOnly ? 'unchanged' : 'suggested', reason_code: experience && structureOnly ? 'already_aligned' : null,
        suggestion: { priority: structureOnly ? 'low' : 'normal', reason: 'The opportunity explicitly mentions Python.',
          target_evidence: links.map(link => link.target_evidence), links, ops: rewritten ? ['lead_with'] : [],
          proposed_text: rewritten ? rewrite : null, alternative_text: null } };
    }) };
}
function props(): TargetResumeAiPanelProps {
  const draft = clone(golden.draft) as TargetResumeV1;
  return { profile: { ...DEFAULT_PROFILE, ...draft.base_snapshot }, draft, owner: captureOwnerToken()!, contextKey: 'source-and-target-one',
    currentContext: clone(golden.draft.base), enabled: true, onApply: vi.fn(), onDirtyChange: vi.fn(), onAuthorityRefusal: vi.fn() };
}
const generate = async () => { fireEvent.click(screen.getByRole('button', { name: 'Generate AI suggestions' })); await waitFor(() => expect(mocked.generate).toHaveBeenCalled()); };
const reviewReady = () => waitFor(() => expect(screen.getByRole('checkbox', { name: 'Use suggested section and block order' })).toBeEnabled());
beforeEach(async () => {
  vi.stubGlobal('crypto', webcrypto); localStorage.clear(); advanceOwnerEpoch('panel-owner'); await syncLocalIdentityOwner('panel-owner');
  mocked.usage.mockReset().mockResolvedValue('off');
  mocked.locale = 'en'; mocked.generate.mockReset(); const result = await prepareTargetResumeAI(golden.draft); if (!result.ok) throw new Error(result.code); prepared = result.value;
  mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest) => response(payload));
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });
describe('full résumé AI review workspace', () => {
  it('requires explicit selection, lets the user reject, and applies only the selected wording to the unchanged baseline', async () => {
    const p = props(); const original = JSON.stringify(p.draft); render(<TargetResumeAiPanel {...p} />); await generate(); await reviewReady();
    expect(p.onApply).not.toHaveBeenCalled(); expect(JSON.stringify(p.draft)).toBe(original);
    const unit = prepared.units.find((item) => item.evidence.kind === 'experience')!;
    const checkbox = screen.getByRole('checkbox', { name: `Use rewrite: ${unit.unit_id}` }); expect(checkbox).not.toBeChecked();
    fireEvent.click(checkbox); fireEvent.click(screen.getByRole('button', { name: `Dismiss suggestion: ${unit.unit_id}` }));
    expect(checkbox).toBeDisabled(); expect(checkbox).not.toBeChecked(); expect(screen.getByRole('button', { name: 'Apply selected suggestions' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: `Dismiss suggestion: ${unit.unit_id}` })); fireEvent.click(checkbox);
    expect(screen.getByText('Preview complete résumé before applying')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' }));
    expect(p.onApply).toHaveBeenCalledTimes(1); const [canonical, next] = vi.mocked(p.onApply).mock.calls[0];
    expect(canonical).toBe(prepared.canonical_draft); expect(next.base_snapshot).toEqual(p.draft.base_snapshot);
    const lines = next.document.sections.flatMap((section) => section.blocks.flatMap((block) => block.lines));
    expect(lines.find((line) => line.id === unit.unit_id)!.text).toBe(rewrite); expect(JSON.stringify(p.draft)).toBe(original);
  });
  it.each(['document', 'source'] as const)('discards a late response after the %s changes', async (change) => {
    const pending = deferred<TargetResumeAiResponse>(); mocked.generate.mockReturnValueOnce(pending.promise);
    const p = props(); const view = render(<TargetResumeAiPanel {...p} />); await generate();
    const payload = mocked.generate.mock.calls[0][0]; const next = { ...p, draft: clone(p.draft) };
    if (change === 'document') next.draft.document.sections[0].blocks[0].lines[0].text = 'Later manual edit';
    else next.contextKey = 'new-source-revision';
    view.rerender(<TargetResumeAiPanel {...next} />); await act(async () => pending.resolve(response(payload)));
    expect(screen.queryByRole('checkbox', { name: /Use rewrite:/ })).toBeNull(); expect(p.onApply).not.toHaveBeenCalled();
    expect(screen.getByText(/Earlier suggestions were discarded/)).toBeVisible();
    expect(mocked.generate.mock.calls[0][1].signal.aborted).toBe(true);
  });
  it('cancels a pending request and does not show its late output', async () => {
    const pending = deferred<TargetResumeAiResponse>(); mocked.generate.mockReturnValueOnce(pending.promise);
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate(); const payload = mocked.generate.mock.calls[0][0];
    fireEvent.click(screen.getByRole('button', { name: 'Cancel generation' })); await act(async () => pending.resolve(response(payload)));
    expect(screen.queryByRole('checkbox', { name: /Use rewrite:/ })).toBeNull(); expect(p.onApply).not.toHaveBeenCalled();
    expect(mocked.generate.mock.calls[0][1].signal.aborted).toBe(true);
  });
  it('clears an authority-refused run and waits for an explicit fresh generation', async () => {
    mocked.generate.mockRejectedValueOnce(new ApiError(409, 'target_changed', 'PRIVATE PROVIDER BODY', false));
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate();
    expect(await screen.findByRole('alert')).toHaveTextContent('The opportunity changed.'); expect(screen.queryByText('PRIVATE PROVIDER BODY')).toBeNull();
    expect(mocked.generate).toHaveBeenCalledTimes(1); expect(p.onApply).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Continue remaining suggestions' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Generate AI suggestions' })); await reviewReady(); expect(mocked.generate).toHaveBeenCalledTimes(2);
  });
  it('keeps structure-only advice in the unsaved close guard and clears it on owner invalidation', async () => {
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest) => response(payload, true));
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate(); await reviewReady();
    expect(screen.queryByRole('checkbox', { name: /Use rewrite:/ })).toBeNull(); expect(p.onDirtyChange).toHaveBeenLastCalledWith(true);
    await act(async () => { advanceOwnerEpoch('other-owner'); });
    expect(screen.queryByRole('checkbox', { name: 'Use suggested section and block order' })).toBeNull(); expect(p.onDirtyChange).toHaveBeenLastCalledWith(false);
    expect(screen.getByRole('button', { name: 'Generate AI suggestions' })).toBeDisabled();
  });
  it('rejects a response with a fabricated target quote without presenting it as advice', async () => {
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest) => {
      const result = response(payload); const linked = result.receipts.find(item => item.suggestion?.links.length)!.suggestion!;
      linked.links[0].target_evidence.quote = 'Invented requirement'; linked.target_evidence[0].quote = 'Invented requirement'; return result;
    });
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate(); expect(await screen.findByRole('alert')).toHaveTextContent('could not be verified');
    expect(screen.queryByText('Invented requirement')).toBeNull(); expect(p.onApply).not.toHaveBeenCalled();
  });
});


describe('AI action profile checks and partial coverage', () => {
  const receipt = (p: TargetResumeAiPanelProps): ProfileActionReceipt => ({ checkId: 1, owner: captureOwnerToken(), revision: 2, source: 'cloud', profile: clone(p.profile) });
  it('retains verified partial receipts during Continue checking, then requests only remaining units', async () => {
    const p = props(), firstCheck = vi.fn().mockResolvedValue(receipt(p)), refresh = vi.fn().mockResolvedValue(true);
    const retriedUnit = prepared.units.find((unit) => unit.evidence.kind === 'experience')!.unit_id;
    mocked.generate.mockImplementationOnce(async (payload: TargetResumeAiRequest) => {
      const result = response(payload); const skipped = result.receipts.find((unit) => unit.unit_id === retriedUnit)!;
      result.method = 'partial'; skipped.status = 'skipped'; skipped.reason_code = 'budget_exhausted'; skipped.suggestion = null; return result;
    });
    const view = render(<TargetResumeAiPanel {...p} profileRefresh={{ status: 'ready', refresh, checkForAction: firstCheck }} />);
    await generate(); expect(await screen.findByRole('alert')).toHaveTextContent('cannot take more requests right now');
    const coverage = screen.getByText(/0 rewrites · 8 advice-only · 0 no change · 0 pending · 1 unprocessed/); expect(coverage).toBeVisible();
    const wait = deferred<ProfileActionReceipt | null>(), checkForAction = vi.fn(() => wait.promise);
    view.rerender(<TargetResumeAiPanel {...p} profileRefresh={{ status: 'ready', refresh, checkForAction }} />);
    fireEvent.click(screen.getByRole('button', { name: 'Continue remaining suggestions' }));
    await waitFor(() => expect(checkForAction).toHaveBeenCalledTimes(1)); expect(mocked.generate).toHaveBeenCalledTimes(1);
    view.rerender(<TargetResumeAiPanel {...p} enabled={false} readiness="waiting" profileRefresh={{ status: 'checking', refresh, checkForAction }} />);
    expect(coverage).toBeVisible(); expect(screen.getByRole('checkbox', { name: 'Use suggested section and block order' })).toBeDisabled();
    await act(async () => wait.resolve(receipt(p))); expect(mocked.generate).toHaveBeenCalledTimes(1);
    view.rerender(<TargetResumeAiPanel {...p} profileRefresh={{ status: 'ready', refresh, checkForAction }} />);
    await reviewReady(); expect(mocked.generate).toHaveBeenCalledTimes(2);
    expect(mocked.generate.mock.calls[1][0].selected_unit_ids).toEqual([retriedUnit]);
    expect(screen.getByText(/1 rewrites · 8 advice-only · 0 no change · 0 pending · 0 unprocessed/)).toBeVisible(); expect(p.onApply).not.toHaveBeenCalled();
  });
  it('aborts an in-flight batch on a read pause and rejects the late batch even after readiness returns', async () => {
    const p = props();
    const wait = deferred<TargetResumeAiResponse>();
    mocked.generate.mockReturnValueOnce(wait.promise);
    const view = render(<TargetResumeAiPanel {...p} />); await generate(); const payload = mocked.generate.mock.calls[0][0];
    view.rerender(<TargetResumeAiPanel {...p} enabled={false} readiness="waiting" />);
    expect(mocked.generate.mock.calls[0][1].signal.aborted).toBe(true);
    view.rerender(<TargetResumeAiPanel {...p} />);
    await act(async () => wait.resolve(response(payload)));
    expect(screen.queryByRole('checkbox', { name: /Use rewrite:/ })).toBeNull(); expect(p.onApply).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Continue remaining suggestions' })).toBeEnabled();
  });
  it.each(['document', 'source'] as const)('cancels a queued AI intent when the %s changes during the check', async (kind) => {
    const p = props(), wait = deferred<ProfileActionReceipt | null>(), checkForAction = vi.fn(() => wait.promise), refresh = vi.fn().mockResolvedValue(true);
    const view = render(<TargetResumeAiPanel {...p} profileRefresh={{ status: 'ready', refresh, checkForAction }} />);
    fireEvent.click(screen.getByRole('button', { name: 'Generate AI suggestions' })); await waitFor(() => expect(checkForAction).toHaveBeenCalledTimes(1));
    const changed = clone(p.draft); if (kind === 'document') changed.document.sections[0].blocks[0].lines[0].text = 'Latest hand edit';
    view.rerender(<TargetResumeAiPanel {...p} draft={changed} contextKey={kind === 'source' ? 'changed-source' : p.contextKey} profileRefresh={{ status: 'ready', refresh, checkForAction }} />);
    await act(async () => wait.resolve(receipt(p))); expect(mocked.generate).not.toHaveBeenCalled(); expect(p.onApply).not.toHaveBeenCalled();
    expect(screen.getByText(/changed during the check/)).toBeVisible();
  });
  it('keeps existing suggestions on a failed recheck and does not silently retry the model', async () => {
    const p = props(), checkForAction = vi.fn().mockResolvedValue(receipt(p)), refresh = vi.fn().mockResolvedValue(true);
    render(<TargetResumeAiPanel {...p} profileRefresh={{ status: 'ready', refresh, checkForAction }} />); await generate(); await reviewReady();
    fireEvent.click(screen.getByRole('checkbox', { name: /Use rewrite:/ }));
    expect(screen.getByRole('button', { name: 'Apply selected suggestions' })).toBeEnabled();
    checkForAction.mockResolvedValue(null); fireEvent.click(screen.getByRole('button', { name: 'Generate AI suggestions' }));
    await screen.findByText(/Current profile could not be verified/);
    expect(screen.getByText(/0 pending · 0 unprocessed/)).toBeVisible(); expect(screen.getByRole('button', { name: 'Apply selected suggestions' })).toBeDisabled(); expect(mocked.generate).toHaveBeenCalledTimes(1); expect(p.onApply).not.toHaveBeenCalled();
  });
});


describe('request size refusals', () => {
  const refuse = (payload: TargetResumeAiRequest, reason: (id: string) => 'batch_context_too_large' | 'context_too_large'): TargetResumeAiResponse => {
    const result = response(payload);
    for (const item of result.receipts) Object.assign(item, { status: 'skipped', reason_code: reason(item.unit_id), suggestion: null });
    return { ...result, method: 'unavailable', logical_calls: 0, provider_attempts_upper_bound: 0 };
  };
  it('splits a request the server finds too large as a whole and reviews every unit', async () => {
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest) => payload.selected_unit_ids.length > 1
      ? refuse(payload, () => 'batch_context_too_large') : response(payload));
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate(); await reviewReady();
    expect(screen.getByText(/0 pending · 0 unprocessed/)).toBeVisible(); expect(screen.queryByRole('alert')).toBeNull();
    const requested = mocked.generate.mock.calls.map(([payload]) => payload.selected_unit_ids as string[]);
    expect(requested[0]).toEqual(prepared.batches[0]); expect(requested).toHaveLength(2 * prepared.units.length - 1);
    expect(requested.filter(ids => ids.length === 1).flat().sort()).toEqual(prepared.units.map(unit => unit.unit_id).sort());
  });
  it('keeps reviewing the rest when one unit is too large even on its own', async () => {
    const tooLarge = prepared.units.find(unit => unit.evidence.kind === 'fact')!.unit_id;
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest) => payload.selected_unit_ids.length > 1
      ? refuse(payload, id => id === tooLarge ? 'context_too_large' : 'batch_context_too_large')
      : payload.selected_unit_ids[0] === tooLarge ? refuse(payload, () => 'context_too_large') : response(payload));
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate();
    expect(await screen.findByText(/7 advice-only · 0 no change · 0 pending · 1 unprocessed/)).toBeVisible();
    expect(screen.queryByRole('alert')).toBeNull(); expect(screen.getByText(/source context is too long/)).toBeVisible();
    expect(mocked.generate.mock.calls.some(([payload]) => payload.selected_unit_ids.length === 1 && payload.selected_unit_ids[0] === tooLarge)).toBe(false);
    expect(screen.queryByRole('button', { name: 'Continue remaining suggestions' })).toBeNull();
  });
  it('names over-long research interests as the cause instead of blaming each item', async () => {
    const p = props(); p.profile = { ...p.profile, research_interests: 'i'.repeat(8001) };
    p.draft = await createTargetResume(p.profile, p.draft.target_snapshot); p.currentContext = clone(p.draft.base);
    render(<TargetResumeAiPanel {...p} />);
    fireEvent.click(screen.getByRole('button', { name: 'Generate AI suggestions' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('research interests are over 8000 characters');
    expect(screen.queryByText(/source context is too long/)).toBeNull(); expect(mocked.generate).not.toHaveBeenCalled();
  });
});


describe('authority rejection after partial AI results', () => {
  const rejections = [['target_changed', 409], ['target_not_found', 404], ['TARGET_NOT_ACTIONABLE', 409], ['legacy_target_context', 409]] as const;
  const startPartial = async () => {
    const retryId = prepared.units.find(unit => unit.evidence.kind === 'fact')!.unit_id;
    mocked.generate.mockImplementationOnce(async (payload: TargetResumeAiRequest) => {
      const result = response(payload); result.method = 'partial'; const missed = result.receipts.find(item => item.unit_id === retryId)!;
      missed.status = 'skipped'; missed.reason_code = 'missing_result'; missed.suggestion = null; return result;
    });
    await generate(); const checkbox = await screen.findByRole('checkbox', { name: /Use rewrite:/ }); fireEvent.click(checkbox);
    expect(screen.getByRole('button', { name: 'Apply selected suggestions' })).toBeEnabled();
    return retryId;
  };
  it.each(rejections)('retires earlier selected receipts when Continue returns %s', async (code, status) => {
    const p = props(), original = JSON.stringify(p.draft); const view = render(<TargetResumeAiPanel {...p} />); const retryId = await startPartial();
    mocked.generate.mockRejectedValueOnce(new ApiError(status, code, 'PRIVATE PROVIDER MESSAGE', false));
    fireEvent.click(screen.getByRole('button', { name: 'Continue remaining suggestions' })); await screen.findByRole('alert');
    await waitFor(() => expect(mocked.generate).toHaveBeenCalledTimes(2));
    expect(mocked.generate.mock.calls[1][0].selected_unit_ids).toEqual([retryId]); expect(p.onAuthorityRefusal).toHaveBeenCalledWith(code);
    const staleApply = screen.queryByRole('button', { name: 'Apply selected suggestions' }); if (staleApply && !staleApply.hasAttribute('disabled')) fireEvent.click(staleApply);
    expect(p.onApply).not.toHaveBeenCalled(); expect(screen.queryByRole('checkbox', { name: /Use rewrite:/ })).toBeNull();
    expect(screen.queryByRole('checkbox', { name: 'Use suggested section and block order' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Continue remaining suggestions' })).toBeNull();
    view.rerender(<TargetResumeAiPanel {...p} enabled={false} readiness="waiting" />); view.rerender(<TargetResumeAiPanel {...p} />);
    expect(screen.queryByRole('button', { name: 'Apply selected suggestions' })).toBeNull();
    expect(JSON.stringify(p.draft)).toBe(original); expect(p.onDirtyChange).toHaveBeenLastCalledWith(false);
    expect(screen.queryByText('PRIVATE PROVIDER MESSAGE')).toBeNull();
  });
  it.each(rejections)('retires the completed first batch when the next automatic batch returns %s', async (code, status) => {
    const p = props(); for (let i = 0; i < 26; i += 1) p.profile.resume_master!.skills.push({ id: `extra-${i}`, revision: 1, value: `Skill ${i}`, status: 'confirmed', source: { kind: 'manual' } });
    p.draft = await createTargetResume(p.profile, p.draft.target_snapshot); p.currentContext = clone(p.draft.base);
    const result = await prepareTargetResumeAI(p.draft); if (!result.ok) throw new Error(result.code); prepared = result.value;
    expect(prepared.batches).toHaveLength(2);
    mocked.generate.mockImplementationOnce(async (payload: TargetResumeAiRequest) => response(payload));
    mocked.generate.mockRejectedValueOnce(new ApiError(status, code, 'PRIVATE PROVIDER MESSAGE', false));
    render(<TargetResumeAiPanel {...p} />); await generate(); await screen.findByRole('alert');
    expect(mocked.generate).toHaveBeenCalledTimes(2); expect(mocked.generate.mock.calls[1][0].selected_unit_ids).toEqual(prepared.batches[1]); expect(p.onAuthorityRefusal).toHaveBeenCalledWith(code);
    const staleCheckbox = screen.queryByRole('checkbox', { name: /Use rewrite:/ });
    if (staleCheckbox) { fireEvent.click(staleCheckbox); fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' })); }
    expect(p.onApply).not.toHaveBeenCalled(); expect(screen.queryByRole('checkbox', { name: /Use rewrite:/ })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Continue remaining suggestions' })).toBeNull();
    expect(p.onDirtyChange).toHaveBeenLastCalledWith(false);
  });
  it.each([['budget_exhausted', 429], ['REQUEST_TIMEOUT', 504]] as const)('keeps completed receipts and retries only the remaining unit after %s', async (code, status) => {
    const p = props(); render(<TargetResumeAiPanel {...p} />); const retryId = await startPartial();
    mocked.generate.mockRejectedValueOnce(new ApiError(status, code, 'PRIVATE PROVIDER MESSAGE', false));
    fireEvent.click(screen.getByRole('button', { name: 'Continue remaining suggestions' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(code === 'budget_exhausted' ? 'cannot take more requests right now' : 'did not finish in time');
    expect(screen.getByRole('checkbox', { name: /Use rewrite:/ })).toBeChecked(); expect(screen.getByRole('button', { name: 'Apply selected suggestions' })).toBeEnabled();
    expect(p.onApply).not.toHaveBeenCalled(); expect(mocked.generate).toHaveBeenCalledTimes(2); expect(p.onAuthorityRefusal).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Continue remaining suggestions' })); await reviewReady();
    expect(mocked.generate).toHaveBeenCalledTimes(3); expect(mocked.generate.mock.calls[2][0].selected_unit_ids).toEqual([retryId]);
    expect(screen.getByRole('checkbox', { name: /Use rewrite:/ })).toBeChecked();
    fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' })); expect(p.onApply).toHaveBeenCalledTimes(1);
  });
});


describe('a batch from another generation configuration', () => {
  const a = 'target-resume-generation-v1:' + 'a'.repeat(64), b = 'target-resume-generation-v1:' + 'b'.repeat(64);
  const changed = 'The AI configuration changed between batches, so these suggestions were cleared. Generate again; your draft is kept.';
  const twoBatches = async () => {
    const p = props(); for (let i = 0; i < 26; i += 1) p.profile.resume_master!.skills.push({ id: `extra-${i}`, revision: 1, value: `Skill ${i}`, status: 'confirmed', source: { kind: 'manual' } });
    p.draft = await createTargetResume(p.profile, p.draft.target_snapshot); p.currentContext = clone(p.draft.base);
    const result = await prepareTargetResumeAI(p.draft); if (!result.ok) throw new Error(result.code); prepared = result.value;
    expect(prepared.batches).toHaveLength(2);
    return p;
  };
  const versioned = (version?: string) => async (payload: TargetResumeAiRequest) =>
    ({ ...response(payload), ...(version === undefined ? {} : { generation_version: version }) });
  const cleared = (p: TargetResumeAiPanelProps) => {
    expect(screen.queryByRole('checkbox', { name: /Use rewrite:/ })).toBeNull();
    expect(screen.queryByRole('checkbox', { name: 'Use suggested section and block order' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Continue remaining suggestions' })).toBeNull();
    expect(p.onApply).not.toHaveBeenCalled(); expect(p.onAuthorityRefusal).not.toHaveBeenCalled();
    expect(p.onDirtyChange).toHaveBeenLastCalledWith(false);
  };
  it.each([b, undefined])('clears the run when the automatic second batch carries %s', async second => {
    const p = await twoBatches(), original = JSON.stringify(p.draft);
    mocked.generate.mockImplementationOnce(versioned(a)).mockImplementationOnce(versioned(second));
    render(<TargetResumeAiPanel {...p} />); await generate();
    expect(await screen.findByRole('alert')).toHaveTextContent(changed);
    expect(mocked.generate).toHaveBeenCalledTimes(2); cleared(p); expect(JSON.stringify(p.draft)).toBe(original);
  });
  it('clears the run when Continue meets another configuration', async () => {
    const p = props(); render(<TargetResumeAiPanel {...p} />);
    const retryId = prepared.units.find(unit => unit.evidence.kind === 'fact')!.unit_id;
    mocked.generate.mockImplementationOnce(async (payload: TargetResumeAiRequest) => {
      const result = { ...response(payload), generation_version: a }; result.method = 'partial'; const missed = result.receipts.find(item => item.unit_id === retryId)!;
      missed.status = 'skipped'; missed.reason_code = 'missing_result'; missed.suggestion = null; return result;
    }).mockImplementationOnce(versioned(b));
    await generate(); fireEvent.click(await screen.findByRole('checkbox', { name: /Use rewrite:/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Continue remaining suggestions' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(changed);
    expect(mocked.generate).toHaveBeenCalledTimes(2); cleared(p);
  });
  it.each(['rewrite', 'order'] as const)('names only the requests that supplied an accepted %s', async choice => {
    const p = await twoBatches(); mocked.generate.mockImplementation(versioned(a));
    render(<TargetResumeAiPanel {...p} />); await generate(); await reviewReady();
    const requests = mocked.generate.mock.calls.map(call => call[0]);
    const unit = prepared.units.find(item => item.evidence.kind === 'experience')!.unit_id;
    const supplier = requests.find(request => request.selected_unit_ids.includes(unit))!;
    expect(requests.some(request => !request.selected_unit_ids.includes(unit))).toBe(true);
    fireEvent.click(choice === 'order' ? screen.getByRole('checkbox', { name: 'Use suggested section and block order' })
      : screen.getByRole('checkbox', { name: `Use rewrite: ${unit}` }));
    fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' }));
    const [, next, action] = vi.mocked(p.onApply).mock.calls[0];
    expect(action.generation?.request_ids).toEqual(choice === 'order' ? requests.map(request => request.request_id) : [supplier.request_id]);
    if (choice === 'rewrite') expect(appendTargetResumeProvenance(null, p.draft, next, action)!.events[0].generation).toEqual(action.generation);
  });
  it('does not name a request whose receipt for the accepted line was skipped', async () => {
    const p = props(), unit = prepared.units.find(item => item.evidence.kind === 'experience')!.unit_id;
    mocked.generate.mockImplementationOnce(async (payload: TargetResumeAiRequest) => {
      const result = { ...response(payload), generation_version: a }; result.method = 'partial'; const missed = result.receipts.find(item => item.unit_id === unit)!;
      missed.status = 'skipped'; missed.reason_code = 'missing_result'; missed.suggestion = null; return result;
    }).mockImplementationOnce(versioned(a));
    render(<TargetResumeAiPanel {...p} />); await generate();
    fireEvent.click(await screen.findByRole('button', { name: 'Continue remaining suggestions' })); await reviewReady();
    expect(mocked.generate).toHaveBeenCalledTimes(2); expect(mocked.generate.mock.calls[1][0].selected_unit_ids).toEqual([unit]);
    fireEvent.click(screen.getByRole('checkbox', { name: `Use rewrite: ${unit}` }));
    fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' }));
    expect(vi.mocked(p.onApply).mock.calls[0][2].generation?.request_ids).toEqual([mocked.generate.mock.calls[1][0].request_id]);
  });
  it('names a request whose receipts were all kept unchanged when its priorities supplied the applied order', async () => {
    const p = props(), unit = prepared.units.find(item => item.evidence.kind === 'experience')!.unit_id;
    mocked.generate.mockImplementationOnce(async (payload: TargetResumeAiRequest) => {
      const result = { ...response(payload), generation_version: a }; result.method = 'partial'; const missed = result.receipts.find(item => item.unit_id === unit)!;
      missed.status = 'skipped'; missed.reason_code = 'missing_result'; missed.suggestion = null; return result;
    }).mockImplementationOnce(async (payload: TargetResumeAiRequest) => ({ ...response(payload, true), generation_version: a }));
    render(<TargetResumeAiPanel {...p} />); await generate();
    fireEvent.click(await screen.findByRole('button', { name: 'Continue remaining suggestions' })); await reviewReady();
    expect(mocked.generate).toHaveBeenCalledTimes(2);
    expect((await mocked.generate.mock.results[1].value as TargetResumeAiResponse).receipts.map(item => item.status)).toEqual(['unchanged']);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Use suggested section and block order' }));
    fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' }));
    expect(vi.mocked(p.onApply).mock.calls[0][2].generation?.request_ids).toEqual(mocked.generate.mock.calls.map(call => call[0].request_id));
  });
  it('keeps both batches when they carry the same configuration', async () => {
    const p = await twoBatches();
    mocked.generate.mockImplementation(versioned(a));
    render(<TargetResumeAiPanel {...p} />); await generate(); await reviewReady();
    expect(mocked.generate).toHaveBeenCalledTimes(2); expect(screen.getAllByRole('checkbox', { name: /Use rewrite:/ }).length).toBeGreaterThan(0);
    expect(screen.queryByRole('alert')).toBeNull();
  });
  // The budget stops before any call; an unavailable model may have been asked once and answered nothing.
  const allSkipped = (reason: 'budget_exhausted' | 'model_unavailable', version?: string) => async (payload: TargetResumeAiRequest) => {
    const result = response(payload), calls = reason === 'budget_exhausted' ? 0 : 1;
    for (const item of result.receipts) Object.assign(item, { status: 'skipped', reason_code: reason, suggestion: null });
    return { ...result, method: 'unavailable' as const, logical_calls: calls, provider_attempts_upper_bound: 2 * calls, ...(version === undefined ? {} : { generation_version: version }) };
  };
  it.each([
    ['budget_exhausted', b, 'AI cannot take more requests right now.'], ['budget_exhausted', undefined, 'AI cannot take more requests right now.'],
    ['model_unavailable', b, 'AI is unavailable.'], ['model_unavailable', undefined, 'AI is unavailable.'],
  ] as const)('reports a second batch with every unit skipped (%s, version %s) by its own reason and keeps the first', async (reason, second, text) => {
    const p = await twoBatches();
    mocked.generate.mockImplementationOnce(versioned(a)).mockImplementationOnce(allSkipped(reason, second));
    render(<TargetResumeAiPanel {...p} />); await generate();
    expect(await screen.findByRole('alert')).toHaveTextContent(text); expect(screen.getByRole('alert')).not.toHaveTextContent(changed);
    expect(mocked.generate).toHaveBeenCalledTimes(2); expect(screen.getAllByRole('checkbox', { name: /Use rewrite:/ }).length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'Continue remaining suggestions' })).toBeEnabled();
    // A batch a model then writes under the other configuration is still refused.
    mocked.generate.mockImplementationOnce(versioned(second));
    fireEvent.click(screen.getByRole('button', { name: 'Continue remaining suggestions' }));
    expect(await screen.findByText(changed)).toBeInTheDocument(); expect(mocked.generate).toHaveBeenCalledTimes(3); cleared(p);
  });
  it('still clears the run when a model wrote part of a batch from another configuration', async () => {
    const p = await twoBatches();
    mocked.generate.mockImplementationOnce(versioned(a)).mockImplementationOnce(async (payload: TargetResumeAiRequest) => {
      const result = { ...response(payload), generation_version: b }; result.method = 'partial';
      Object.assign(result.receipts[0], { status: 'skipped', reason_code: 'missing_result', suggestion: null }); return result;
    });
    render(<TargetResumeAiPanel {...p} />); await generate();
    expect(await screen.findByRole('alert')).toHaveTextContent(changed); cleared(p);
  });
  it('carries the shared configuration when applying after both batches', async () => {
    const p = await twoBatches();
    mocked.generate.mockImplementation(versioned(a));
    render(<TargetResumeAiPanel {...p} />); await generate(); await reviewReady();
    expect(mocked.generate).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getAllByRole('checkbox', { name: /Use rewrite:/ })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' }));
    expect(vi.mocked(p.onApply).mock.calls[0][2].generation?.version).toBe(a);
  });
});


describe('accepted wording operation records', () => {
  it.each([['target-resume-generation-v1:' + 'a'.repeat(64), 'rewrite'], ['target-resume-generation-v1:' + 'a'.repeat(64), 'order'], [undefined, 'rewrite']] as const)(
    'saves the generation record for version %s with an accepted %s', async (version, choice) => {
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest) => ({ ...response(payload), check_version: 'target-resume-source-checks-v1',
      ...(version ? { generation_version: version } : {}) }));
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate(); await reviewReady();
    fireEvent.click(choice === 'order' ? screen.getByRole('checkbox', { name: 'Use suggested section and block order' })
      : screen.getAllByRole('checkbox', { name: /Use rewrite:/ })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' }));
    const [, next, action] = vi.mocked(p.onApply).mock.calls[0];
    if (version) expect(action.generation).toEqual({ version, pipeline_version: 'full-target-v6', document_signature: prepared.document_signature,
      request_ids: [mocked.generate.mock.calls[0][0].request_id] });
    else expect(action).not.toHaveProperty('generation');
    // The suggested order of this fixture is its current order, so only the rewrite changes the draft.
    if (choice === 'rewrite') {
      const record = appendTargetResumeProvenance(null, p.draft, next, action)!;
      expect(record.version).toBe(version ? 4 : 3); expect(record.events[0].generation).toEqual(action.generation);
    }
  });
  it.each([undefined, 'target-resume-source-checks-v1'])('captures only accepted wording and the returned check version %s', async checkVersion => {
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest) => ({ ...response(payload), ...(checkVersion ? { check_version: checkVersion } : {}) }));
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate(); await reviewReady();
    expect(p.onApply).not.toHaveBeenCalled();
    const unit = prepared.units.find(item => item.evidence.kind === 'experience')!;
    fireEvent.click(screen.getByRole('checkbox', { name: `Use rewrite: ${unit.unit_id}` }));
    fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' }));
    const [, next, action] = vi.mocked(p.onApply).mock.calls[0];
    const record = appendTargetResumeProvenance(null, p.draft, next, action)!;
    expect(record.events).toHaveLength(1); expect(record.events[0].kind).toBe('ai_rewrite');
    expect(record.events[0].changes).toHaveLength(1);
    const change = record.events[0].changes[0];
    expect(change.line_id).toBe(unit.unit_id); expect(change.before).toBe(unit.before_text); expect(change.after).toBe(rewrite);
    expect(change.reason).toBe('The opportunity explicitly mentions Python.'); expect(change.source_evidence[0].quote).toBe(unit.original);
    expect(change.check?.version ?? null).toBe(checkVersion ?? null);
    if (checkVersion) expect(change.check).toMatchObject({ request_id: mocked.generate.mock.calls[0][0].request_id, original: unit.original, evidence: unit.evidence });
  });
});


describe('evidence-mapped receipts (full-target-v6)', () => {
  const experience = () => prepared.units.find(unit => unit.evidence.kind === 'experience')!;
  const withExperience = (change: (receipt: TargetResumeAiResponse['receipts'][number], result: TargetResumeAiResponse) => void) =>
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest) => {
      const result = response(payload); const item = result.receipts.find(receipt => receipt.unit_id === experience().unit_id);
      if (item) change(item, result); return result;
    });
  it('lists a kept line with its reason and offers nothing to apply for it', async () => {
    withExperience((item) => { Object.assign(item, { status: 'unchanged', reason_code: 'beyond_allowed_edit' }); Object.assign(item.suggestion!, { proposed_text: null, ops: [] }); item.suggestion!.links[0].entailed = false; });
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate(); await reviewReady();
    const kept = screen.getByRole('region', { name: 'Lines kept as written' });
    expect(kept).toHaveTextContent('Kept your wording: the suggested edit went beyond the allowed changes.');
    expect(screen.queryByRole('checkbox', { name: /Use rewrite:/ })).toBeNull();
    expect(screen.getByText(/0 rewrites · 8 advice-only · 1 no change/)).toBeVisible();
  });
  it.each(['en', 'zh'])('identifies each kept or unprocessed line by its complete current wording in %s', async (locale) => {
    mocked.locale = locale;
    const originals = ['Built a Python parser.', 'Measured robot trials.', 'Recorded the observations.'];
    // The first and last lines run past 80 characters, so a shortened quote fails.
    const current = ['My current parser wording 😀, edited by hand after the lab meeting to name the calibration step.\nI did not lead the team.',
      '本稿的实验记录：只负责测量。', 'Current <script> literal text, still waiting for review after the second calibration run of the week.'];
    const master = createEmptyResumeMaster('review-master');
    master.activities = originals.map((_, index) => ({ id: `project-${index}`, kind: 'project', details: [{ id: `entry-${index}`, revision: 1 }] }));
    const profile: ProfileData = { ...DEFAULT_PROFILE, resume_master: master,
      experience_entries: originals.map((text, index) => ({ id: `entry-${index}`, text, revision: 1, status: 'confirmed', source: { kind: 'manual' } })) };
    const draft = await createTargetResume(profile, clone(golden.draft.target_snapshot) as TargetResumeContext, 'review-draft');
    draft.document.sections.flatMap(section => section.blocks.flatMap(block => block.lines)).forEach((line, index) => {
      line.text = current[index];
      if (index === 1) line.included = false;
    });
    const result = await prepareTargetResumeAI(draft); if (!result.ok) throw new Error(result.code); prepared = result.value;
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest) => {
      const result = response(payload, true); result.method = 'partial';
      result.receipts.forEach((item, index) => {
        item.reason_code = index === 0 ? 'no_safe_change' : index === 1 ? 'no_link' : 'model_unavailable';
        if (index === 2) { item.status = 'skipped'; item.suggestion = null; }
      });
      return result;
    });
    const p = { ...props(), draft, profile, currentContext: draft.base }; const before = JSON.stringify(draft);
    render(<TargetResumeAiPanel {...p} />);
    fireEvent.click(screen.getByRole('button', { name: locale === 'zh' ? '生成 AI 建议' : 'Generate AI suggestions' }));
    const kept = await screen.findByRole('region', { name: locale === 'zh' ? '保留原文的条目' : 'Lines kept as written' });
    const keptItems = within(kept).getAllByRole('listitem'); expect(keptItems).toHaveLength(2);
    const expectedReasons = locale === 'zh'
      ? ['AI 关联了这条经历与机会，但没有建议改写。', 'AI 没有给出可以核对的与机会的关联。']
      : ['AI linked this line to the opportunity but did not suggest a rewrite.', 'AI gave no link to the opportunity that we could check.'];
    keptItems.forEach((item, index) => {
      expect(item.querySelector('blockquote')?.textContent).toBe(current[index]);
      expect(item).toHaveTextContent(expectedReasons[index]);
      expect(item).not.toHaveTextContent(originals[index]);
    });
    const skipped = screen.getByRole('region', { name: locale === 'zh' ? '未完成的条目' : 'Unprocessed lines' });
    expect(within(skipped).getAllByRole('listitem')).toHaveLength(1);
    expect(skipped.querySelector('blockquote')?.textContent).toBe(current[2]);
    expect(skipped.querySelector('script')).toBeNull();
    expect(skipped).not.toHaveTextContent(current[0]);
    for (const item of [...keptItems, ...within(skipped).getAllByRole('listitem')]) {
      expect(item.querySelector('p')?.textContent).toBe(locale === 'zh' ? '经历' : 'Experience');
    }
    expect(screen.queryByRole('checkbox', { name: /Use rewrite:/ })).toBeNull();
    expect(screen.getByRole('button', { name: locale === 'zh' ? '应用所选建议' : 'Apply selected suggestions' })).toBeDisabled();
    expect(p.onApply).not.toHaveBeenCalled(); expect(JSON.stringify(draft)).toBe(before);
  });
  it('shows what changed and applies the rewrite without the posting terms when the student asks', async () => {
    const plain = 'I built a parser in Python 😀 with my teammates. I did not lead the team.';
    const reason = "Higher-priority suggestion: Compare the stated methods with the target requirements.\nUses the opportunity's term.\nLeads with the matching part.";
    const plainReason = 'Higher-priority suggestion: Compare the stated methods with the target requirements.\nLeads with the matching part.';
    withExperience((item) => { Object.assign(item.suggestion!, { ops: ['relabel', 'lead_with'], reason, alternative_text: plain, alternative_reason: plainReason }); });
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate(); await reviewReady();
    const unit = experience();
    const card = screen.getByRole('article', { name: `AI rewrite ${unit.unit_id}` });
    expect(card).toHaveTextContent('Uses the opportunity’s term'); expect(card).toHaveTextContent('Leads with the matching part');
    expect(card).toHaveTextContent("Uses the opportunity's term.");
    fireEvent.click(screen.getByRole('checkbox', { name: 'Use without the posting’s terms' }));
    expect(card).toHaveTextContent(plain);
    // The wording no longer uses the posting's term, so neither the chip nor the reason says it does.
    expect(card).not.toHaveTextContent('Uses the opportunity’s term'); expect(card).not.toHaveTextContent("Uses the opportunity's term.");
    expect(card).toHaveTextContent('Leads with the matching part');
    fireEvent.click(screen.getByRole('checkbox', { name: `Use rewrite: ${unit.unit_id}` }));
    fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' }));
    const [, next, provenance] = vi.mocked(p.onApply).mock.calls[0];
    expect(next.document.sections.flatMap(section => section.blocks.flatMap(block => block.lines)).find(line => line.id === unit.unit_id)!.text).toBe(plain);
    expect(provenance!.annotations!.find(annotation => annotation.line_id === unit.unit_id)!.reason).toBe(plainReason);
  });
  it.each([true, false])('requires a fresh wording choice after regenerating (new alternative: %s)', async (hasAlternative) => {
    const plain = 'I built a parser in Python 😀 with my teammates. I did not lead the team.';
    const nextRewrite = 'With my teammates, I built a Python parser 😀. I did not lead the team.';
    const nextPlain = 'With my teammates, I built a parser in Python 😀. I did not lead the team.';
    withExperience(item => { Object.assign(item.suggestion!, { ops: ['relabel', 'lead_with'], alternative_text: plain, alternative_reason: 'First alternative reason.' }); });
    const p = props(); const baseline = JSON.stringify(p.draft);
    render(<TargetResumeAiPanel {...p} />); await generate(); await reviewReady();
    const unit = experience();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Use without the posting’s terms' }));
    fireEvent.click(screen.getByRole('checkbox', { name: `Use rewrite: ${unit.unit_id}` }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Use suggested section and block order' }));
    withExperience(item => {
      Object.assign(item.suggestion!, { proposed_text: nextRewrite, reason: 'New suggestion reason.',
        ops: hasAlternative ? ['relabel', 'lead_with'] : ['lead_with'],
        alternative_text: hasAlternative ? nextPlain : null });
      if (hasAlternative) item.suggestion!.alternative_reason = 'New alternative reason.';
    });
    fireEvent.click(screen.getByRole('button', { name: 'Generate AI suggestions' }));
    await waitFor(() => expect(mocked.generate).toHaveBeenCalledTimes(2)); await reviewReady();
    const card = screen.getByRole('article', { name: `AI rewrite ${unit.unit_id}` });
    expect(card).toHaveTextContent(nextRewrite); expect(card).toHaveTextContent('New suggestion reason.');
    expect(card).not.toHaveTextContent(nextPlain);
    if (hasAlternative) expect(within(card).getByRole('checkbox', { name: 'Use without the posting’s terms' })).not.toBeChecked();
    else expect(within(card).queryByRole('checkbox', { name: 'Use without the posting’s terms' })).toBeNull();
    expect(screen.getByRole('checkbox', { name: `Use rewrite: ${unit.unit_id}` })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Use suggested section and block order' })).not.toBeChecked();
    expect(p.onApply).not.toHaveBeenCalled(); expect(JSON.stringify(p.draft)).toBe(baseline);
    fireEvent.click(screen.getByRole('checkbox', { name: `Use rewrite: ${unit.unit_id}` }));
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' })); });
    expect(p.onApply).toHaveBeenCalledTimes(1);
    const [, next, provenance] = vi.mocked(p.onApply).mock.calls[0];
    expect(next.document.sections.flatMap(section => section.blocks.flatMap(block => block.lines)).find(line => line.id === unit.unit_id)!.text).toBe(nextRewrite);
    expect(provenance!.annotations![0].reason).toBe('New suggestion reason.');
  });
  it('keeps a reviewed wording choice while continuing only the unfinished items', async () => {
    const plain = 'I built a parser in Python 😀 with my teammates. I did not lead the team.';
    const unfinished = prepared.units.find(unit => unit.evidence.kind === 'fact')!.unit_id;
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest) => {
      const result = response(payload);
      for (const item of result.receipts) {
        if (item.evidence.kind === 'experience') Object.assign(item.suggestion!, { ops: ['relabel', 'lead_with'], alternative_text: plain, alternative_reason: 'Chosen alternative reason.' });
        if (mocked.generate.mock.calls.length === 1 && item.unit_id === unfinished) {
          Object.assign(item, { status: 'skipped', reason_code: 'model_unavailable', suggestion: null }); result.method = 'partial';
        }
      }
      return result;
    });
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate();
    const alternative = await screen.findByRole('checkbox', { name: 'Use without the posting’s terms' });
    await waitFor(() => expect(alternative).toBeEnabled());
    fireEvent.click(alternative);
    fireEvent.click(screen.getByRole('checkbox', { name: `Use rewrite: ${experience().unit_id}` }));
    fireEvent.click(screen.getByRole('button', { name: 'Continue remaining suggestions' }));
    await waitFor(() => expect(mocked.generate).toHaveBeenCalledTimes(2)); await reviewReady();
    expect(mocked.generate.mock.calls[1][0].selected_unit_ids).toEqual([unfinished]);
    expect(alternative).toBeChecked(); expect(screen.getByRole('checkbox', { name: `Use rewrite: ${experience().unit_id}` })).toBeChecked();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' })); });
    const [, next, provenance] = vi.mocked(p.onApply).mock.calls[0];
    expect(next.document.sections.flatMap(section => section.blocks.flatMap(block => block.lines)).find(line => line.id === experience().unit_id)!.text).toBe(plain);
    expect(provenance!.annotations![0].reason).toBe('Chosen alternative reason.');
  });
  it('stops on a target with no quotable text and names the cause once', async () => {
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest) => {
      const result = response(payload);
      for (const item of result.receipts) Object.assign(item, { status: 'skipped', reason_code: 'target_has_no_text', suggestion: null });
      return { ...result, method: 'unavailable', logical_calls: 0, provider_attempts_upper_bound: 0 };
    });
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate();
    expect(await screen.findByRole('alert')).toHaveTextContent('lists no research topics or requirements to adapt to');
    expect(mocked.generate).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('button', { name: 'Continue remaining suggestions' })).toBeNull();
  });
  it('keeps a rewrite the review could not check retryable and sends only that line again', async () => {
    mocked.generate.mockImplementationOnce(async (payload: TargetResumeAiRequest) => {
      const result = response(payload); const item = result.receipts.find(receipt => receipt.unit_id === experience().unit_id)!;
      Object.assign(item, { status: 'skipped', reason_code: 'rewrite_unchecked', suggestion: null }); return { ...result, method: 'partial' };
    });
    const p = props(); render(<TargetResumeAiPanel {...p} />); await generate();
    expect(await screen.findByText(/The fact check did not finish for this line/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Continue remaining suggestions' })); await reviewReady();
    expect(mocked.generate.mock.calls[1][0].selected_unit_ids).toEqual([experience().unit_id]);
    expect(screen.getByRole('checkbox', { name: `Use rewrite: ${experience().unit_id}` })).toBeEnabled();
  });
});

describe('applied rewrite with supporting entries', () => {
  const SUPPORT = 'I wrote Python scripts to compare the recorded trials. I did not design the experiment.';
  const MERGED = 'Measured robot trials; wrote Python scripts to compare the recorded trials. I did not lead the team. I did not design the experiment.';
  it('names the supporting entries after applying, and leaves them separate and selected', async () => {
    const fact = (id: string, value: string): ResumeFact => ({ id, value, revision: 1, status: 'confirmed', source: { kind: 'manual' } });
    const entry = (id: string, text: string): ExperienceEntry => ({ id, text, revision: 1, status: 'confirmed', source: { kind: 'manual' } });
    const master = createEmptyResumeMaster('support-master'); master.basics.name = fact('name', 'Alex 王');
    master.activities = [{ id: 'robot', kind: 'research', title: fact('title', 'Robot trials'), details: [{ id: 'original', revision: 1 }, { id: 'support', revision: 1 }] }];
    const profile: ProfileData = { ...DEFAULT_PROFILE, resume_master: master,
      experience_entries: [entry('original', 'Measured robot trials; I did not lead the team.'), entry('support', SUPPORT)] };
    const draft = await createTargetResume(profile, clone(golden.draft.target_snapshot) as TargetResumeContext, 'support-draft');
    const line = (d: TargetResumeV1, id: string) => d.document.sections.flatMap((section) => section.blocks.flatMap((block) => block.lines))
      .find((item) => item.evidence.kind === 'experience' && item.evidence.id === id)!;
    const groups: TargetResumeSupportGroup[] = [{ unit_id: line(draft, 'original').id, support_unit_ids: [line(draft, 'support').id], confirmed: true }];
    const ready = await prepareTargetResumeAI(draft, groups); if (!ready.ok) throw new Error(ready.code); const prep = ready.value;
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest): Promise<TargetResumeAiResponse> => ({
      ...(payload.support_groups === undefined ? {} : { support_groups: payload.support_groups }), version: 1, pipeline_version: 'full-target-v6',
      request_id: payload.request_id, document_id: payload.draft.id, opportunity_id: payload.draft.opportunity_id, document_signature: payload.document_signature,
      base: clone(payload.draft.base), manifest: { unit_ids: prep.units.map((unit) => unit.unit_id), protected_unit_count: prep.protected_unit_count },
      method: 'ai', logical_calls: 2, provider_attempts_upper_bound: 4,
      receipts: prep.units.filter((unit) => payload.selected_unit_ids.includes(unit.unit_id)).map((unit) => {
        const group = groups.find((item) => item.unit_id === unit.unit_id), suggested = !!group || unit.evidence.kind !== 'experience';
        return { unit_id: unit.unit_id, section_id: unit.section_id, block_id: unit.block_id, evidence: clone(unit.evidence), before_text: unit.before_text,
          status: suggested ? 'suggested' : 'unchanged', reason_code: suggested ? null : 'no_link',
          suggestion: { priority: 'normal', reason: 'Review the original trial work and confirmed Python contribution.', target_evidence: [], links: [],
            ops: group ? ['personal_first'] : [], alternative_text: null, proposed_text: group ? MERGED : null,
            ...(group ? { source_evidence: targetResumeSupportEvidence(prep.draft, group) } : {}) } };
      }) }));
    const p = { ...props(), profile, draft, supportGroups: groups,
      currentContext: { profile_signature: draft.base.profile_signature, source_signature: draft.base.source_signature, target_signature: draft.base.target_signature } };
    const view = render(<TargetResumeAiPanel {...p} />); await generate();
    const use = await screen.findByRole('checkbox', { name: `Use rewrite: ${groups[0].unit_id}` });
    expect(screen.queryByTestId('target-resume-support-applied')).toBeNull();
    fireEvent.click(use); fireEvent.click(screen.getByRole('button', { name: 'Apply selected suggestions' }));
    expect(p.onApply).toHaveBeenCalledTimes(1); const next = vi.mocked(p.onApply).mock.calls[0][1];
    expect(line(next, 'original').text).toBe(MERGED);
    expect(line(next, 'support')).toMatchObject({ text: SUPPORT, included: true });
    // The parent applies the rewrite; its source choices belonged to the old draft.
    view.rerender(<TargetResumeAiPanel {...p} draft={next} supportGroups={[]} />);
    const notice = screen.getByTestId('target-resume-support-applied');
    expect(notice).toHaveTextContent('check for repetition and deselect any you no longer need. Nothing was deselected automatically.');
    expect(notice).toHaveTextContent(SUPPORT); expect(notice).not.toHaveTextContent(MERGED);
  });
});

describe('the usage ledger', () => {
  const on = (resume: number) => ({ gift: { email: 3, resume, resetsAt: '2027-02-01T00:00:00+00:00' }, package: { email: 0, resume: 0, nextExpiresAt: null },
    balanceCents: 0, includedEdits: 3, prices: { email: 80, resume: 80, edit: 10 }, freeRepeats: { email: 2, resume: 39, edit: 2 }, actions: [] });
  const line = () => screen.getByTestId('target-ai-usage');
  it('sends no action while it is off', async () => {
    render(<TargetResumeAiPanel {...props()} />); await generate(); await reviewReady();
    expect(mocked.generate.mock.calls[0][1]).not.toHaveProperty('usage'); expect(screen.queryByTestId('target-ai-usage')).toBeNull();
  });
  it('gives every batch of one résumé the same action and counts it once', async () => {
    mocked.usage.mockResolvedValue(on(1)); let batches = 0;
    mocked.generate.mockImplementation(async (payload: TargetResumeAiRequest, { usage }: { usage: AiUsageRequest }) => {
      mocked.usage.mockResolvedValue(on(0));
      usage.onReceipt({ actionId: usage.actionId, outcome: batches++ ? 'free' : 'charged', source: 'gift', cents: 0 });
      // The first answer asks for the batch to be split, so that there are more.
      const result = response(payload);
      if (batches === 1) { result.method = 'partial'; for (const item of result.receipts.slice(1)) Object.assign(item, { status: 'skipped', reason_code: 'batch_context_too_large', suggestion: null }); }
      return result;
    });
    render(<TargetResumeAiPanel {...props()} />);
    await waitFor(() => expect(line()).toHaveTextContent('Uses your last free résumé this month.'));
    await generate(); await reviewReady();
    expect(mocked.generate.mock.calls.length).toBeGreaterThan(1);
    expect(new Set(mocked.generate.mock.calls.map(([, options]) => options.usage.actionId)).size).toBe(1);
    expect(line()).toHaveTextContent('Used your last free résumé this month. More on February 1.');
  });
  it('says the allowance is used instead of calling the AI unavailable', async () => {
    mocked.usage.mockResolvedValue(on(0));
    render(<TargetResumeAiPanel {...props()} />);
    await waitFor(() => expect(line()).toHaveTextContent('They return on February 1.'));
    fireEvent.click(screen.getByRole('button', { name: 'Generate AI suggestions' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Generate AI suggestions' })).toBeEnabled());
    expect(mocked.generate).not.toHaveBeenCalled(); expect(screen.queryByRole('alert')).toBeNull();
  });
  it('tells a guest to save first: only a saved draft comes along', async () => {
    mocked.usage.mockRejectedValue(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<TargetResumeAiPanel {...props()} />);
    await waitFor(() => expect(line()).toHaveTextContent('Save this draft first so it comes with you.'));
  });
  it.each(['en', 'zh'])('the daily limit is not read as the used-up AI budget (%s)', async (locale) => {
    mocked.locale = locale; mocked.usage.mockResolvedValue(on(1));
    mocked.generate.mockRejectedValueOnce(new ApiError(429, 'AI_STEPS_LIMIT', 'x', false));
    render(<TargetResumeAiPanel {...props()} />); await waitFor(() => expect(line()).not.toBeEmptyDOMElement());
    fireEvent.click(screen.getByRole('button', { name: locale === 'zh' ? '生成 AI 建议' : 'Generate AI suggestions' }));
    await waitFor(() => expect(line()).toHaveTextContent(locale === 'zh' ? '今天有多份简历都没有改写出内容' : 'Too many résumés today'));
    expect(screen.queryByRole('alert')).toBeNull();
  });
  it('after Cancel, generating again repeats the action', async () => {
    mocked.usage.mockResolvedValue(on(1)); mocked.generate.mockReturnValueOnce(new Promise(() => {}));
    render(<TargetResumeAiPanel {...props()} />); await waitFor(() => expect(line()).toHaveTextContent('free résumé'));
    await generate(); fireEvent.click(screen.getByRole('button', { name: 'Cancel generation' }));
    expect(line()).toHaveTextContent('No answer arrived. Try again: it will not count twice.');
    fireEvent.click(screen.getByRole('button', { name: 'Generate AI suggestions' }));
    await waitFor(() => expect(mocked.generate).toHaveBeenCalledTimes(2));
    expect(mocked.generate.mock.calls[1][1].usage.actionId).toBe(mocked.generate.mock.calls[0][1].usage.actionId);
  });
});
