import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { webcrypto } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import golden from '../../../tests/fixtures/target-resume-context-v4-golden.json';
import withResearch from '../../../tests/fixtures/target-resume-context-v3-golden.json';
import { advanceOwnerEpoch, captureOwnerToken, syncLocalIdentityOwner } from '@/lib/identity-owner';
import { targetResumeSupportEvidence } from '@/lib/target-resume-support';
import { appendTargetResumeProvenance } from '@/lib/target-resume-provenance';
import { prepareTargetResumePlan, measureTargetResumeLength } from '@/lib/target-resume-plan';
import { createTargetResume, targetResumeContextSignature, type TargetResumeContextV4, type TargetResumeV1 } from '@/lib/target-resume';
import type { ProfileActionReceipt } from '@/lib/use-profile-refresh';
import { DEFAULT_PROFILE } from '@/app/home/types';
import type { TargetResumePlanRequest, TargetResumePlanResponse } from '@/lib/target-resume-plan-protocol';
import { ApiError } from '@/lib/api';
import TargetResumePlanPanel, { type TargetResumePlanPanelProps } from './TargetResumePlanPanel';

const mocked = vi.hoisted(() => ({ generate: vi.fn(), usage: vi.fn(), locale: 'en' }));
vi.mock('@/i18n/client', () => ({ useLocale: () => mocked.locale }));
vi.mock('@/lib/api', async load => ({ ...await load<typeof import('@/lib/api')>(), generateTargetResumePlan: mocked.generate, getAiUsage: mocked.usage }));
vi.mock('@/lib/supabase', async (load) => ({ ...await load<typeof import('@/lib/supabase')>(), onAuthChange: () => () => {} }));
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value));
const deferred = <T,>() => { let resolve!: (value: T) => void; const promise = new Promise<T>(yes => { resolve = yes; }); return { promise, resolve }; };
const shorter = 'I did not lead the team.';
async function response(payload: TargetResumePlanRequest): Promise<TargetResumePlanResponse> {
  const p = await prepareTargetResumePlan(payload.draft, payload.options); if (!p.ok) throw new Error(p.code);
  return { ...(payload.support_groups === undefined ? {} : {support_groups:payload.support_groups}), version: 1, pipeline_version: 'full-target-plan-v6', request_id: payload.request_id, document_id: payload.draft.id,
    opportunity_id: payload.draft.opportunity_id, document_signature: payload.document_signature, base: clone(payload.draft.base), options: payload.options,
    manifest: p.value.manifest, scope: p.value.scope, method: 'ai', complete: true, reason_code: null, logical_calls: 1, provider_attempts_upper_bound: 2,
    items: p.value.manifest.map(item => {
      const block = payload.draft.document.sections.find(section => section.id === item.section_id)!.blocks.find(block => block.id === item.block_id)!;
      const source = block.lines[0];
      return { section_id: item.section_id, block_id: item.block_id, action: item.block_id === 'project-one' ? 'compress' : item.block_id === 'publication-one' ? 'omit' : 'keep',
        reason: 'The opportunity mentions Python; review the cited source before choosing.',
        target_evidence: [{ field: 'requirement', requirement_index: 0, start: 0, end: 6, quote: 'Python' }],
        source_evidence: [{ unit_id: source.id, start: 0, end: Array.from(source.original).length, quote: source.original }],
        rewrites: [],
      };
    }) };
}
function props(): TargetResumePlanPanelProps {
  const draft = clone(golden.draft) as TargetResumeV1;
  return { profile: { ...DEFAULT_PROFILE, ...draft.base_snapshot }, draft, owner: captureOwnerToken(), contextKey: 'source-and-target', currentContext: { profile_signature: draft.base.profile_signature, source_signature: draft.base.source_signature, target_signature: draft.base.target_signature }, enabled: true, onApply: vi.fn(), onDirtyChange: vi.fn(), onAuthorityRefusal: vi.fn() };
}
// The v4 golden target has no papers; this gives it the v3 golden's available research snapshot and signs it again.
async function withPapers(p: TargetResumePlanPanelProps) {
  const target: TargetResumeContextV4 = { ...p.draft.target_snapshot as TargetResumeContextV4, research: clone(withResearch.draft.target_snapshot.research) as TargetResumeContextV4['research'] };
  p.draft.target_snapshot = target; p.draft.base.target_signature = await targetResumeContextSignature(target);
  p.currentContext = { ...p.currentContext!, target_signature: p.draft.base.target_signature };
}
const generate = async () => { fireEvent.click(screen.getByRole('button', { name: 'Generate content plan' })); await waitFor(() => expect(mocked.generate).toHaveBeenCalled()); };
const reviewReady = () => screen.findByText('All 5 content blocks in this draft were reviewed. Nothing has been applied.');
const select = (id: string) => fireEvent.click(screen.getByRole('checkbox', { name: `Use content choice: ${id}` }));
const apply = () => fireEvent.click(screen.getByRole('button', { name: 'Apply selected content choices' }));
const project = (doc: TargetResumeV1) => doc.document.sections.find(section => section.id === 'activities')!.blocks[0];
beforeEach(async () => {
  vi.stubGlobal('crypto', webcrypto); localStorage.clear(); advanceOwnerEpoch('plan-owner'); await syncLocalIdentityOwner('plan-owner');
  mocked.usage.mockReset().mockResolvedValue('off');
  mocked.locale = 'en'; mocked.generate.mockReset().mockImplementation(response);
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('whole draft content planning', () => {
  it.each(['en', 'zh'])('(%s) shows the uncut source around excerpts, including negation and qualifiers', async locale => {
    mocked.locale = locale;
    const p = props();
    const t = p.draft.target_snapshot as TargetResumeContextV4;
    t.description = '😀 We do not require Python parsers; students can learn them here.\r\nVisitors may tour the lab.';
    p.draft.base.target_signature = await targetResumeContextSignature(t);
    p.currentContext = { ...p.currentContext!, target_signature: p.draft.base.target_signature };
    const targetQuote = 'Python parsers';
    const targetStart = Array.from(t.description.slice(0, t.description.indexOf(targetQuote))).length;
    const source = project(p.draft).lines[1];
    const sourceQuote = 'lead the team';
    const sourceStart = Array.from(source.original.slice(0, source.original.indexOf(sourceQuote))).length;
    const targetEvidence = { field: 'description' as const, requirement_index: null, start: targetStart, end: targetStart + targetQuote.length, quote: targetQuote };
    const sourceEvidence = { unit_id: source.id, start: sourceStart, end: sourceStart + sourceQuote.length, quote: sourceQuote };
    mocked.generate.mockImplementation(async payload => {
      const value = await response(payload);
      const row = value.items.find(item => item.block_id === 'project-one')!;
      row.target_evidence = [targetEvidence]; row.source_evidence = [sourceEvidence];
      return value;
    });
    const before = JSON.stringify(p.draft);
    render(<TargetResumePlanPanel {...p} />);
    fireEvent.click(screen.getByRole('button', { name: locale === 'zh' ? '生成选材建议' : 'Generate content plan' }));
    await screen.findByRole('checkbox', { name: 'Use content choice: project-one' });
    const card = document.querySelector('[data-plan-block-id="project-one"]') as HTMLElement;
    fireEvent.click(within(card).getByText(locale === 'zh' ? '查看理由和引用原文' : 'Review reason and quoted text'));
    const contexts = [
      [locale === 'zh' ? '查看更多机会介绍' : 'Read more of the opportunity description', t.description, targetQuote],
      [locale === 'zh' ? '查看本行完整原文' : 'Read full source line', source.original, sourceQuote],
    ];
    for (const [label, fullSource, quote] of contexts) {
      const control = within(card).getByText(label);
      const context = control.closest('details')!;
      expect(context.querySelector('mark')).toBeNull(); fireEvent.click(control);
      await waitFor(() => expect(context.querySelector('mark')).toBeVisible());
      const marked = context.querySelector('mark')!;
      expect(marked).toBeVisible(); expect(marked.textContent).toBe(quote);
      expect(marked.parentElement!.textContent).toBe(fullSource);
      fireEvent.click(control);
      await waitFor(() => expect(context.querySelector('mark')).toBeNull());
    }
    expect(p.onApply).not.toHaveBeenCalled(); expect(JSON.stringify(p.draft)).toBe(before);
    expect(mocked.generate).toHaveBeenCalledOnce();
    expect(targetEvidence.quote).toBe(targetQuote); expect(sourceEvidence.quote).toBe(sourceQuote);
  });

  it.each(['en', 'zh'])('(%s) offers a source field only when it holds more than the excerpt, under that field\'s label', async locale => {
    mocked.locale = locale;
    const p = props();
    const requirement = (p.draft.target_snapshot as TargetResumeContextV4).requirements[1];
    const part = { field: 'requirement' as const, requirement_index: 1, start: 1, end: 3, quote: Array.from(requirement).slice(1, 3).join('') };
    mocked.generate.mockImplementation(async payload => {
      const value = await response(payload);
      const row = value.items.find(item => item.block_id === 'project-one')!;
      row.target_evidence = [...row.target_evidence, part];
      return value;
    });
    render(<TargetResumePlanPanel {...p} />);
    fireEvent.click(screen.getByRole('button', { name: locale === 'zh' ? '生成选材建议' : 'Generate content plan' }));
    await screen.findByRole('checkbox', { name: 'Use content choice: project-one' });
    const card = document.querySelector('[data-plan-block-id="project-one"]') as HTMLElement;
    fireEvent.click(within(card).getByText(locale === 'zh' ? '查看理由和引用原文' : 'Review reason and quoted text'));
    // The whole requirement "Python" and the whole source line are already shown in full.
    expect(card.querySelectorAll('details details')).toHaveLength(1);
    const control = within(card).getByText(locale === 'zh' ? '查看完整要求' : 'Read full requirement');
    fireEvent.click(control);
    const context = control.closest('details')!;
    await waitFor(() => expect(context.querySelector('mark')).toBeVisible());
    expect(context.querySelector('mark')!.textContent).toBe(part.quote);
    expect(context.querySelector('mark')!.parentElement!.textContent).toBe(requirement);
    expect(within(context).getByText(locale === 'zh' ? '高亮部分是 AI 实际引用的文字。' : 'Highlighted text is the AI’s exact excerpt.')).toBeVisible();
  });

  it('shows a complete unselected plan, original/current wording, citations and honest length/scope labels', async () => {
    const p = props(), before = JSON.stringify(p.draft); render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady();
    expect(mocked.generate.mock.calls[0][0].draft).toEqual(p.draft);
    expect(screen.getAllByRole('checkbox')).toHaveLength(5);
    for (const control of screen.getAllByRole('checkbox')) expect(control).not.toBeChecked();
    expect(screen.getByRole('button', { name: 'Apply selected content choices' })).toBeDisabled();
    expect(screen.getByTestId('plan-current-length')).toHaveTextContent(String(measureTargetResumeLength(p.draft)));
    expect(screen.getByText(/not a page guarantee/)).toBeVisible();
    expect(screen.getByText('Materials outside this draft')).toBeVisible();
    expect(screen.getByText(/Confirmed experiences outside this draft:/)).toBeInTheDocument();
    const card = document.querySelector('[data-plan-block-id="project-one"]') as HTMLElement;
    fireEvent.click(within(card).getByText('Read complete original and current text'));
    expect(within(card).getByText(project(p.draft).lines[1].original)).toBeVisible();
    expect(within(card).getByText(project(p.draft).lines[1].text)).toBeVisible();
    expect(within(card).getByText('AI-linked text from the opportunity')).not.toBeVisible(); fireEvent.click(within(card).getByText('Review reason and quoted text')); expect(within(card).getByText('AI-linked text from the opportunity')).toBeVisible();
    // M133: the quote is only checked to be in the opportunity's text, so it is not presented as evidence for the reason.
    expect(screen.queryByText('Opportunity evidence')).toBeNull(); expect(screen.queryByText('Review reason and sources')).toBeNull();
    expect(p.onApply).not.toHaveBeenCalled(); expect(JSON.stringify(p.draft)).toBe(before); expect(p.onDirtyChange).toHaveBeenLastCalledWith(true);
  });
  it('applies only an explicitly selected omission, keeping originals, wording and master unchanged', async () => {
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady(); select('publication-one');
    fireEvent.click(screen.getByText('Compare complete draft before applying'));
    expect(within(screen.getByRole('region', { name: 'After selected content choices' })).queryByText('研究记录')).toBeNull();
    expect(within(screen.getByRole('region', { name: 'Before content choices' })).getByText('研究记录')).toBeVisible();
    apply(); const [canonical, next] = vi.mocked(p.onApply).mock.calls[0]; const expected = await prepareTargetResumePlan(p.draft, { target_pages: 1 });
    expect(expected.ok && canonical).toBe(expected.ok && expected.value.canonical_draft);
    expect(next.document.sections.find(section => section.id === 'publications')!.blocks[0].included).toBe(false);
    expect(project(next)).toEqual(project(p.draft)); expect(next.base_snapshot).toEqual(p.draft.base_snapshot);
    expect(next.document.sections[0]).toEqual(p.draft.document.sections[0]);
    expect(screen.getByTestId('plan-preview-length')).toHaveTextContent(String(measureTargetResumeLength(next)));
  });
  it('refuses a plan that carries wording, as a pre-review server sends it, and shows none of it', async () => {
    // full-target-plan-v4 servers (main) send shorter wording that no faithfulness review checked.
    mocked.generate.mockImplementation(async payload => {
      const value = await response(payload) as unknown as { pipeline_version: string; items: TargetResumePlanResponse['items'] };
      value.items.find(item => item.block_id === 'project-one')!.rewrites = [{ unit_id: 'line-6', status: 'suggested', reason_code: null, proposed_text: shorter }];
      return value as unknown as TargetResumePlanResponse;
    });
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate();
    expect(await screen.findByRole('alert')).toHaveTextContent('could not be verified');
    expect(screen.queryByText(shorter)).toBeNull(); expect(screen.queryByRole('checkbox')).toBeNull(); expect(p.onApply).not.toHaveBeenCalled();
  });
  it.each(['full-target-plan-v4', 'full-target-plan-v7'])('refuses a plan stamped %s', async version => {
    mocked.generate.mockImplementation(async payload => ({ ...await response(payload), pipeline_version: version }) as unknown as TargetResumePlanResponse);
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate();
    expect(await screen.findByRole('alert')).toHaveTextContent('could not be verified'); expect(screen.queryByRole('checkbox')).toBeNull();
  });
  it('shows and applies a v5 server\'s plan as before, while the backend deploys after the frontend', async () => {
    mocked.generate.mockImplementation(async payload => ({ ...await response(payload), pipeline_version: 'full-target-plan-v5' }));
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady();
    expect(screen.queryByRole('alert')).toBeNull(); expect(screen.getAllByRole('checkbox')).toHaveLength(5);
    const card = document.querySelector('[data-plan-block-id="publication-one"]') as HTMLElement;
    fireEvent.click(within(card).getByText('Review reason and quoted text'));
    expect(within(card).getByText('AI-linked text from the opportunity')).toBeVisible(); expect(within(card).getByText(/: Python$/)).toBeVisible();
    select('publication-one'); apply();
    const next = vi.mocked(p.onApply).mock.calls[0][1];
    expect(next.document.sections.find(section => section.id === 'publications')!.blocks[0].included).toBe(false);
  });
  it('keeps a hidden block, section and fields hidden while showing why', async () => {
    const p = props(); const section = p.draft.document.sections.find(section => section.id === 'activities')!;
    section.included = false; section.blocks[0].included = false; section.blocks[0].lines[1].included = false;
    render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady();
    expect(screen.getByText(/Selecting its block does not restore the section/)).toBeVisible();
    expect(screen.getByText(/Hidden fields stay hidden/)).toBeVisible();
    expect(screen.getByText('Re-include this block using this choice')).toBeVisible();
    expect(screen.getByText(/The plan proposes no new wording/)).toBeVisible();
  });
  it('re-includes only a selected hidden block and does not silently shorten its wording', async () => {
    const p = props(); project(p.draft).included = false; render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady();
    select('project-one'); apply(); const next = vi.mocked(p.onApply).mock.calls[0][1];
    expect(project(next).included).toBe(true); expect(project(next).lines).toEqual(project(p.draft).lines);
  });
  it('shows a compress choice that carries no wording without promising shorter wording below', async () => {
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady();
    const card = document.querySelector('[data-plan-block-id="project-one"]') as HTMLElement;
    expect(within(card).getByText(/Suggestion：Shorten/)).toBeVisible();
    expect(within(card).queryByText(/Shorter wording is optional below/)).toBeNull();
    expect(screen.queryByRole('checkbox', { name: 'Use shorter wording: line-6' })).toBeNull();
    select('project-one'); apply(); expect(project(vi.mocked(p.onApply).mock.calls[0][1]).lines).toEqual(project(p.draft).lines);
  });
  it.each(['missing block', 'false quote'] as const)('rejects an invalid whole plan (%s) instead of showing partial advice', async defect => {
    mocked.generate.mockImplementation(async payload => { const value = await response(payload); if (defect === 'missing block') value.items.pop(); else value.items[0].source_evidence[0].quote = 'FABRICATED'; return value; });
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate(); expect(await screen.findByRole('alert')).toHaveTextContent('could not be verified');
    expect(screen.queryByRole('checkbox')).toBeNull(); expect(screen.queryByText('FABRICATED')).toBeNull(); expect(p.onApply).not.toHaveBeenCalled();
  });
  it.each(['document', 'target', 'pages'] as const)('retires a pending result after %s changes', async change => {
    const pending = deferred<TargetResumePlanResponse>(); mocked.generate.mockReturnValueOnce(pending.promise);
    const p = props(); const view = render(<TargetResumePlanPanel {...p} />); await generate(); const payload = mocked.generate.mock.calls[0][0];
    const next = { ...p, draft: clone(p.draft) };
    if (change === 'document') next.draft.document.sections[0].blocks[0].lines[0].text = 'Latest manual name';
    if (change === 'target') next.contextKey = 'another-target-source';
    if (change === 'pages') fireEvent.change(screen.getByRole('combobox', { name: 'Length target' }), { target: { value: '2' } });
    else view.rerender(<TargetResumePlanPanel {...next} />);
    await act(async () => pending.resolve(await response(payload)));
    expect(screen.queryByRole('checkbox')).toBeNull(); expect(mocked.generate.mock.calls[0][1].signal.aborted).toBe(true); expect(p.onApply).not.toHaveBeenCalled();
    expect(screen.getByText(/old plan was cleared/)).toBeVisible();
  });
  it('clears already reviewed choices after a source change and tolerates a replacement document with different IDs', async () => {
    const p = props(); const view = render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady(); select('publication-one');
    const next = clone(p.draft); next.document.sections = next.document.sections.filter(section => section.kind === 'basics');
    view.rerender(<TargetResumePlanPanel {...p} draft={next} contextKey="replacement" />);
    expect(screen.queryByRole('checkbox')).toBeNull(); expect(p.onDirtyChange).toHaveBeenLastCalledWith(false); expect(p.onApply).not.toHaveBeenCalled();
  });
  it.each(['cancel', 'unmount', 'owner'] as const)('rejects a late result after %s', async change => {
    const pending = deferred<TargetResumePlanResponse>(); mocked.generate.mockReturnValueOnce(pending.promise);
    const p = props(); const view = render(<TargetResumePlanPanel {...p} />); await generate(); const payload = mocked.generate.mock.calls[0][0];
    if (change === 'cancel') fireEvent.click(screen.getByRole('button', { name: 'Cancel planning' }));
    if (change === 'unmount') view.unmount();
    if (change === 'owner') await act(async () => { advanceOwnerEpoch('next-owner'); });
    await act(async () => pending.resolve(await response(payload)));
    expect(screen.queryByRole('checkbox')).toBeNull(); expect(p.onApply).not.toHaveBeenCalled(); expect(mocked.generate.mock.calls[0][1].signal.aborted).toBe(true);
    expect(p.onDirtyChange).toHaveBeenLastCalledWith(false);
  });
  it('keeps verified advice and explicit choices through a temporary readiness pause', async () => {
    const p = props(); const view = render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady(); select('publication-one');
    view.rerender(<TargetResumePlanPanel {...p} enabled={false} readiness="waiting" />);
    expect(screen.getByRole('checkbox', { name: 'Use content choice: publication-one' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Use content choice: publication-one' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Apply selected content choices' })).toBeDisabled();
    view.rerender(<TargetResumePlanPanel {...p} />);
    expect(screen.getByRole('button', { name: 'Apply selected content choices' })).toBeEnabled(); expect(mocked.generate).toHaveBeenCalledTimes(1);
  });
  it('does not revive an in-flight result when readiness returns unchanged', async () => {
    const pending = deferred<TargetResumePlanResponse>(); mocked.generate.mockReturnValueOnce(pending.promise);
    const p = props(); const view = render(<TargetResumePlanPanel {...p} />); await generate(); const payload = mocked.generate.mock.calls[0][0];
    view.rerender(<TargetResumePlanPanel {...p} enabled={false} readiness="waiting" />); view.rerender(<TargetResumePlanPanel {...p} />);
    await act(async () => pending.resolve(await response(payload)));
    expect(screen.queryByRole('checkbox')).toBeNull(); expect(p.onApply).not.toHaveBeenCalled(); expect(mocked.generate).toHaveBeenCalledTimes(1);
  });
  it.each([['target_changed', 409], ['target_not_found', 404], ['TARGET_NOT_ACTIONABLE', 409], ['legacy_target_context', 409]] as const)('retires an earlier selected plan after authority rejection %s', async (code, status) => {
    const p = props(), original = JSON.stringify(p.draft); const view = render(<TargetResumePlanPanel {...p} />);
    await generate(); await reviewReady(); select('publication-one'); select('project-one');
    expect(screen.getByRole('button', { name: 'Apply selected content choices' })).toBeEnabled();
    mocked.generate.mockRejectedValueOnce(new ApiError(status, code, 'PRIVATE PROVIDER MESSAGE', false));
    fireEvent.click(screen.getByRole('button', { name: 'Generate content plan' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(code === 'target_changed' ? 'The opportunity changed.' : code === 'legacy_target_context' ? 'This older draft lacks complete opportunity requirements.' : code === 'TARGET_NOT_ACTIONABLE' ? 'This opportunity is currently unavailable for résumé planning.' : 'This opportunity is unavailable');
    expect(p.onAuthorityRefusal).toHaveBeenCalledWith(code);
    expect(screen.queryByRole('checkbox', { name: /Use content choice:/ })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Apply selected content choices' })).toBeNull();
    view.rerender(<TargetResumePlanPanel {...p} enabled={false} readiness="waiting" />); view.rerender(<TargetResumePlanPanel {...p} />);
    expect(screen.queryByRole('button', { name: 'Apply selected content choices' })).toBeNull();
    expect(p.onApply).not.toHaveBeenCalled(); expect(JSON.stringify(p.draft)).toBe(original); expect(p.onDirtyChange).toHaveBeenLastCalledWith(false);
    expect(screen.queryByText('PRIVATE PROVIDER MESSAGE')).toBeNull(); expect(mocked.generate).toHaveBeenCalledTimes(2);
  });
  it.each([['budget_exhausted', 429], ['REQUEST_TIMEOUT', 504]] as const)('preserves the current draft, earlier plan and choices when regeneration returns %s', async (code, status) => {
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady(); select('publication-one');
    mocked.generate.mockRejectedValueOnce(new ApiError(status, code, 'PRIVATE PROVIDER MESSAGE', false));
    fireEvent.click(screen.getByRole('button', { name: 'Generate content plan' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(code === 'budget_exhausted' ? 'cannot take more requests right now' : 'did not finish in time');
    expect(screen.getByRole('checkbox', { name: 'Use content choice: publication-one' })).toBeChecked(); expect(p.onAuthorityRefusal).not.toHaveBeenCalled();
    expect(screen.queryByText('PRIVATE PROVIDER MESSAGE')).toBeNull(); expect(p.onApply).not.toHaveBeenCalled(); expect(mocked.generate).toHaveBeenCalledTimes(2);
  });
  it('cancels a queued generation when the page target changes during live profile verification', async () => {
    const p = props(), pending = deferred<ProfileActionReceipt | null>();
    const checkForAction = vi.fn(() => pending.promise), refresh = vi.fn().mockResolvedValue(true);
    render(<TargetResumePlanPanel {...p} profileRefresh={{ status: 'ready', checkForAction, refresh }} />);
    fireEvent.click(screen.getByRole('button', { name: 'Generate content plan' })); await waitFor(() => expect(checkForAction).toHaveBeenCalledTimes(1));
    expect(mocked.generate).not.toHaveBeenCalled(); expect(p.onDirtyChange).toHaveBeenLastCalledWith(true);
    fireEvent.change(screen.getByRole('combobox', { name: 'Length target' }), { target: { value: '2' } });
    await act(async () => pending.resolve({ checkId: 1, owner: captureOwnerToken(), revision: 2, source: 'cloud', profile: clone(p.profile) }));
    expect(mocked.generate).not.toHaveBeenCalled(); expect(screen.getByText(/changed during the check/)).toBeVisible();
  });
  it('shows the final block beyond 24 items and sends every original rather than only the first batch', async () => {
    const p = props();
    for (let index = 0; index < 26; index += 1) p.profile.resume_master!.skills.push({ id: `additional-skill-${index}`, revision: 1, value: `Confirmed skill ${index}`, status: 'confirmed', source: { kind: 'manual' } });
    p.draft = await createTargetResume(p.profile, p.draft.target_snapshot);
    p.currentContext = { profile_signature: p.draft.base.profile_signature, source_signature: p.draft.base.source_signature, target_signature: p.draft.base.target_signature };
    render(<TargetResumePlanPanel {...p} />); await generate();
    expect(await screen.findByText('All 31 content blocks in this draft were reviewed. Nothing has been applied.')).toBeVisible();
    expect(screen.getByRole('checkbox', { name: 'Use content choice: additional-skill-25' })).not.toBeChecked();
    expect(document.querySelectorAll('[data-plan-block-id]')).toHaveLength(31);
    const payload = mocked.generate.mock.calls[0][0] as TargetResumePlanRequest;
    expect(payload.draft.document.sections.flatMap(section => section.blocks).at(-2)?.id).toBe('additional-skill-25');
    expect(JSON.stringify(payload.draft)).toContain('Confirmed skill 25'); expect(p.onApply).not.toHaveBeenCalled();
  });
  it('does not present an unavailable whole-plan response as a complete plan', async () => {
    mocked.generate.mockImplementation(async payload => ({ ...await response(payload), method: 'unavailable', complete: false, reason_code: 'context_too_large', items: [] }));
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate();
    expect(await screen.findByRole('alert')).toHaveTextContent('Nothing was cut');
    expect(screen.queryByRole('checkbox')).toBeNull(); expect(screen.queryByText(/All 5 content blocks/)).toBeNull(); expect(p.onApply).not.toHaveBeenCalled();
  });
  it.each([
    ['en', 'Your research interests are over 8000 characters'],
    ['zh', '研究兴趣超过 8000 个字符'],
  ] as const)('names long research interests as the cause of an unavailable plan (%s)', async (locale, text) => {
    mocked.locale = locale;
    mocked.generate.mockImplementation(async payload => ({ ...await response(payload), method: 'unavailable', complete: false, reason_code: 'interests_too_large', logical_calls: 0, provider_attempts_upper_bound: 0, items: [] }));
    const p = props(); render(<TargetResumePlanPanel {...p} />);
    fireEvent.click(screen.getByRole('button', { name: locale === 'zh' ? '生成选材建议' : 'Generate content plan' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(text);
    expect(screen.queryByRole('checkbox')).toBeNull(); expect(p.onApply).not.toHaveBeenCalled();
  });
  it.each([
    ['en', 'The plan lacks a verifiable opportunity citation. Your draft is unchanged.'],
    ['zh', '选材缺少可核对的机会引文，文稿未变。'],
  ] as const)('reports a missing opportunity quote without calling it evidence (%s)', async (locale, text) => {
    mocked.locale = locale;
    mocked.generate.mockImplementation(async payload => ({ ...await response(payload), method: 'unavailable', complete: false, reason_code: 'no_target_evidence', items: [] }));
    const p = props(); render(<TargetResumePlanPanel {...p} />);
    fireEvent.click(screen.getByRole('button', { name: locale === 'zh' ? '生成选材建议' : 'Generate content plan' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(text);
    expect(screen.queryByRole('checkbox')).toBeNull(); expect(p.onApply).not.toHaveBeenCalled();
  });
  it('labels the posting quote in Chinese as text the AI linked, not as evidence for the reason', async () => {
    mocked.locale = 'zh'; const p = props(); render(<TargetResumePlanPanel {...p} />);
    fireEvent.click(screen.getByRole('button', { name: '生成选材建议' }));
    await screen.findByText('已覆盖本稿全部 5 个内容块，尚未应用。');
    const card = document.querySelector('[data-plan-block-id="project-one"]') as HTMLElement;
    expect(within(card).getByText('AI 关联的机会原文')).not.toBeVisible();
    fireEvent.click(within(card).getByText('查看理由和引用原文'));
    expect(within(card).getByText('AI 关联的机会原文')).toBeVisible(); expect(within(card).getByText('机会引用: Python')).toBeVisible();
    expect(screen.queryByText('机会依据')).toBeNull(); expect(screen.queryByText('查看理由和依据')).toBeNull();
  });
  it.each([
    ['en', 'lab_text', 'AI-linked text from the opportunity', 'Official page 1, section 2 text: Causal inference'],
    ['zh', 'lab_text', 'AI 关联的机会原文', '官网第 1 页，第 2 节正文: Causal inference'],
    ['en', 'paper_title', 'AI-linked text from the opportunity', 'Paper 1 title: 机器人😀研究'],
    ['zh', 'paper_title', 'AI 关联的机会原文', '论文 1 标题: 机器人😀研究'],
  ] as const)('(%s) heads a %s quote as AI-linked opportunity text, never as posting text', async (locale, field, heading, cited) => {
    // M133 round 2: plan quotes also come from official lab pages and papers, which "from the posting" misnamed.
    mocked.locale = locale; const p = props();
    if (field === 'paper_title') await withPapers(p);
    const quote = field === 'lab_text' ? { field, page_index: 0, section_index: 1, start: 0, end: 16, quote: 'Causal inference' }
      : { field, paper_index: 0, start: 0, end: 6, quote: '机器人😀研究' };
    mocked.generate.mockImplementation(async payload => {
      const value = await response(payload); value.items.find(item => item.block_id === 'project-one')!.target_evidence = [quote]; return value;
    });
    render(<TargetResumePlanPanel {...p} />);
    fireEvent.click(screen.getByRole('button', { name: locale === 'zh' ? '生成选材建议' : 'Generate content plan' }));
    await screen.findByText(locale === 'zh' ? '已覆盖本稿全部 5 个内容块，尚未应用。' : 'All 5 content blocks in this draft were reviewed. Nothing has been applied.');
    const card = document.querySelector('[data-plan-block-id="project-one"]') as HTMLElement;
    fireEvent.click(within(card).getByText(locale === 'zh' ? '查看理由和引用原文' : 'Review reason and quoted text'));
    const rows = [within(card).getByText(heading), within(card).getByText(cited), within(card).getByText(locale === 'zh' ? '原文依据' : 'Source evidence')];
    for (const row of rows) expect(row).toBeVisible();
    for (let i = 1; i < rows.length; i += 1) expect(rows[i - 1].compareDocumentPosition(rows[i]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(card.textContent).not.toMatch(/posting|岗位/);
  });
  it('uses Chinese visible copy and clears dirty review state only after explicit dismissal', async () => {
    mocked.locale = 'zh'; const p = props(); render(<TargetResumePlanPanel {...p} />);
    fireEvent.change(screen.getByRole('combobox', { name: '篇幅目标' }), { target: { value: '2' } });
    fireEvent.click(screen.getByRole('button', { name: '生成选材建议' }));
    await screen.findByText('已覆盖本稿全部 5 个内容块，尚未应用。');
    expect(mocked.generate.mock.calls[0][0]).toMatchObject({ locale: 'zh', options: { target_pages: 2 } });
    expect(screen.getByText(/实际页数请查看导出文件/)).toBeVisible(); expect(p.onDirtyChange).toHaveBeenLastCalledWith(true);
    fireEvent.click(screen.getByRole('button', { name: '放弃本次安排' })); expect(screen.queryByRole('checkbox')).toBeNull(); expect(p.onDirtyChange).toHaveBeenLastCalledWith(false);
  });
});


describe('accepted content-plan operation records', () => {
  it.each(['target-resume-generation-v1:' + 'a'.repeat(64), undefined])('saves the generation record for version %s with the accepted choices', async version => {
    mocked.generate.mockImplementation(async payload => ({ ...await response(payload), ...(version ? { generation_version: version } : {}) }));
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady();
    select('publication-one'); apply();
    const [, next, action] = vi.mocked(p.onApply).mock.calls[0];
    const record = appendTargetResumeProvenance(null, p.draft, next, action)!;
    if (version) {
      expect(action.generation).toEqual({ version, pipeline_version: 'full-target-plan-v6',
        document_signature: mocked.generate.mock.calls[0][0].document_signature, request_ids: [mocked.generate.mock.calls[0][0].request_id] });
      expect(record.version).toBe(4); expect(record.events[0].generation).toEqual(action.generation);
    } else { expect(action).not.toHaveProperty('generation'); expect(record.version).toBe(3); expect(record.events[0]).not.toHaveProperty('generation'); }
  });
  it('records only the selected omission, with no check, since the plan changes no text', async () => {
    mocked.generate.mockImplementation(async payload => ({ ...await response(payload), check_version: 'target-resume-source-checks-v1' }));
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady();
    expect(p.onApply).not.toHaveBeenCalled(); select('publication-one'); select('project-one'); apply();
    const [, next, action] = vi.mocked(p.onApply).mock.calls[0];
    const records = appendTargetResumeProvenance(null, p.draft, next, action)!;
    expect(records.events).toHaveLength(1); expect(records.events[0].kind).toBe('plan');
    const changes = records.events[0].changes; expect(changes).toHaveLength(1);
    expect(changes[0].field).toBe('included'); expect(changes[0].block_id).toBe('publication-one');
    expect(changes[0].check).toBeNull(); expect(changes[0].after).toBe(false);
    expect(changes[0].reason).toContain('mentions Python'); expect(changes[0].target_evidence[0].quote).toBe('Python');
    expect(project(next).lines).toEqual(project(p.draft).lines);
  });
  it('shows no AI-linked opportunity text heading for a block whose advice cites only its own line, and records the omission', async () => {
    mocked.generate.mockImplementation(async payload => {
      const value = await response(payload);
      const item = value.items.find(item => item.block_id === 'publication-one')!;
      item.reason = 'Omit suggestion: Review the cited material before giving this block less space.'; item.target_evidence = [];
      return value;
    });
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady();
    const card = document.querySelector('[data-plan-block-id="publication-one"]') as HTMLElement;
    fireEvent.click(within(card).getByText('Review reason and quoted text'));
    expect(within(card).queryByText('AI-linked text from the opportunity')).toBeNull(); expect(within(card).getByText('Source evidence')).toBeVisible();
    const other = document.querySelector('[data-plan-block-id="project-one"]') as HTMLElement;
    expect(within(other).getByText('AI-linked text from the opportunity')).toBeInTheDocument();
    select('publication-one'); apply();
    const [, next, action] = vi.mocked(p.onApply).mock.calls[0];
    const changes = appendTargetResumeProvenance(null, p.draft, next, action)!.events[0].changes;
    expect(changes).toHaveLength(1); expect(changes[0].block_id).toBe('publication-one'); expect(changes[0].target_evidence).toEqual([]);
  });
  it('does not create a record for an accepted choice that changes nothing', async () => {
    const p = props(); render(<TargetResumePlanPanel {...p} />); await generate(); await reviewReady(); select('project-one'); apply();
    const [, next, action] = vi.mocked(p.onApply).mock.calls[0];
    expect(next).toEqual(p.draft); expect(appendTargetResumeProvenance(null, p.draft, next, action)).toBeNull();
  });
});


it('sends confirmed support groups but refuses a combined plan rewrite, which no review checked',async()=>{
  const originalProps=props();const profile=clone(originalProps.profile);profile.experience_entries!.push({id:'same-project-support',revision:1,status:'confirmed',text:'I wrote Python tests for the parser and documented each failing case.',source:{kind:'manual'}});profile.resume_master!.activities[0].details.push({id:'same-project-support',revision:1});
  const draft=await createTargetResume(profile,originalProps.draft.target_snapshot,'plan-support-draft');const block=project(draft),experiences=block.lines.filter(line=>line.evidence.kind==='experience');const groups=[{unit_id:experiences[0].id,support_unit_ids:[experiences[1].id],confirmed:true as const}];
  const p={...originalProps,profile,draft,supportGroups:groups,currentContext:{profile_signature:draft.base.profile_signature,source_signature:draft.base.source_signature,target_signature:draft.base.target_signature}};
  const view=render(<TargetResumePlanPanel {...p}/>);await generate();await screen.findByRole('checkbox',{name:'Use content choice: project-one'});expect(mocked.generate.mock.calls[0][0].support_groups).toEqual(groups);
  view.rerender(<TargetResumePlanPanel {...p} supportGroups={[]}/>);expect(screen.queryByRole('checkbox',{name:'Use content choice: project-one'})).toBeNull();expect(p.onApply).not.toHaveBeenCalled();
  mocked.generate.mockImplementation(async(payload:TargetResumePlanRequest)=>{const result=await response(payload);const group=payload.support_groups![0];result.items.find(item=>item.block_id==='project-one')!.rewrites=[{unit_id:group.unit_id,status:'suggested',reason_code:null,proposed_text:'I wrote parser tests.',source_evidence:targetResumeSupportEvidence(payload.draft,group)}];return result;});
  view.rerender(<TargetResumePlanPanel {...p}/>);await generate();expect(await screen.findByRole('alert')).toHaveTextContent('could not be verified');
  expect(screen.queryByText('I wrote parser tests.')).toBeNull();expect(p.onApply).not.toHaveBeenCalled();
});

describe('the usage ledger', () => {
  it('a plan names its action and says it uses nothing by itself', async () => {
    mocked.usage.mockResolvedValue({ gift: { email: 3, resume: 1, resetsAt: '2027-02-01T00:00:00+00:00' }, package: { email: 0, resume: 0, nextExpiresAt: null },
    balanceCents: 0, includedEdits: 3, prices: { email: 80, resume: 80, edit: 10 }, freeRepeats: { email: 2, resume: 39, edit: 2 }, actions: [] });
    render(<TargetResumePlanPanel {...props()} />);
    await waitFor(() => expect(screen.getByTestId('target-plan-usage')).toHaveTextContent('A plan alone uses nothing.'));
    await generate(); await reviewReady();
    expect(mocked.generate.mock.calls[0][1].usage.actionId).toMatch(/^[0-9a-f-]{36}$/);
    expect(screen.getByTestId('target-plan-usage')).toHaveTextContent('A plan alone uses nothing.');
  });
  it('tells a guest to save first: only a saved draft comes along', async () => {
    mocked.usage.mockRejectedValue(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<TargetResumePlanPanel {...props()} />);
    await waitFor(() => expect(screen.getByTestId('target-plan-usage')).toHaveTextContent('Save this draft first so it comes with you.'));
  });
  it('the daily limit is not read as the used-up AI budget', async () => {
    mocked.usage.mockResolvedValue({ gift: { email: 3, resume: 1, resetsAt: '2027-02-01T00:00:00+00:00' }, package: { email: 0, resume: 0, nextExpiresAt: null },
      balanceCents: 0, includedEdits: 3, prices: { email: 80, resume: 80, edit: 10 }, freeRepeats: { email: 2, resume: 39, edit: 2 }, actions: [] });
    mocked.generate.mockRejectedValueOnce(new ApiError(429, 'AI_STEPS_LIMIT', 'x', false));
    render(<TargetResumePlanPanel {...props()} />);
    await waitFor(() => expect(screen.getByTestId('target-plan-usage')).toHaveTextContent('A plan alone'));
    await generate();
    await waitFor(() => expect(screen.getByTestId('target-plan-usage')).toHaveTextContent('Too many résumés today'));
    expect(screen.queryByRole('alert')).toBeNull();
  });
  it('a refused plan gives the ledger\'s reason, not an unavailable plan', async () => {
    mocked.usage.mockResolvedValue({ gift: { email: 3, resume: 1, resetsAt: '2027-02-01T00:00:00+00:00' }, package: { email: 0, resume: 0, nextExpiresAt: null },
    balanceCents: 0, includedEdits: 3, prices: { email: 80, resume: 80, edit: 10 }, freeRepeats: { email: 2, resume: 39, edit: 2 }, actions: [] });
    mocked.generate.mockRejectedValueOnce(new ApiError(409, 'AI_ACTION_IN_PROGRESS', 'x', true));
    render(<TargetResumePlanPanel {...props()} />);
    await waitFor(() => expect(screen.getByTestId('target-plan-usage')).toHaveTextContent('A plan alone'));
    await generate();
    await waitFor(() => expect(screen.getByTestId('target-plan-usage')).toHaveTextContent('This one is still being written.'));
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
