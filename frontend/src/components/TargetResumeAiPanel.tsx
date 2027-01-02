'use client';

import { supportGroupsForUnits, type TargetResumeSupportGroup } from '@/lib/target-resume-support';

import { targetResumeEvidenceLabel } from '@/lib/target-resume-evidence';

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useLocale } from '@/i18n/client';
import { translate } from '@/i18n/translate';
import { ApiError, generateTargetResumeSuggestions } from '@/lib/api';
import { isOwnerTokenValid, onLocalOwnerStateChange, type OwnerToken } from '@/lib/identity-owner';
import {
  applyTargetResumeAI, mergeTargetResumeAIResponses, prepareTargetResumeAI, validateTargetResumeAIResponse,
  type TargetResumeAICurrentContext,
} from '@/lib/target-resume-ai';
import type { TargetResumeProvenanceAction, TargetResumeProvenanceAnnotation } from '@/lib/target-resume-provenance';
import type { TargetResumeV1 } from '@/lib/target-resume';
import type { Opportunity, ProfileData } from '@/lib/types';
import type { ProfileRefreshState } from '@/lib/use-profile-refresh';
import type { WritingTargetState } from '@/lib/use-writing-target';
import { useProfileAction } from '@/lib/use-profile-action';
import { useAiWriting, type AiCall } from '@/lib/use-ai-usage';
import AiUsageLine from './AiUsageLine';
import { FULL_TARGET_AI_MAX_INTERESTS_CHARACTERS, type PreparedTargetResumeAi, type TargetResumeAiOp, type TargetResumeAiReceipt, type TargetResumeAiResponse } from '@/lib/target-resume-ai-protocol';

export interface TargetResumeAiPanelProps {
  supportGroups?: TargetResumeSupportGroup[];
  draft: TargetResumeV1;
  profile: ProfileData;
  profileAvailable?: boolean;
  profileRefresh?: ProfileRefreshState;
  target?: Opportunity | null;
  targetRefresh?: WritingTargetState;
  readiness?: 'ready' | 'waiting' | 'blocked';
  owner: OwnerToken;
  contextKey: string;
  currentContext: TargetResumeAICurrentContext | null;
  enabled: boolean;
  onApply: (expectedCanonical: string, next: TargetResumeV1, action: TargetResumeProvenanceAction) => void;
  onDirtyChange?: (dirty: boolean) => void;
  onAuthorityRefusal?: (code: string) => void;
}
type Run = { prepared: PreparedTargetResumeAi; responses: TargetResumeAiResponse[] };
const button = 'rounded-lg border border-gray-300 px-3 py-2 text-sm disabled:opacity-40';
const authorityRefusals = new Set(['target_changed', 'target_not_found', 'TARGET_NOT_ACTIONABLE', 'legacy_target_context']);
const permanent = new Set(['unit_too_large', 'context_too_large', 'target_too_large', 'interests_too_large', 'target_has_no_text']);
// Whole-draft causes: no smaller request can succeed until the draft changes.
const stopping = new Set(['budget_exhausted', 'target_too_large', 'interests_too_large', 'target_has_no_text']);
const successful = (receipt: TargetResumeAiReceipt) => receipt.status !== 'skipped';

export default function TargetResumeAiPanel({ supportGroups, draft, profile, profileAvailable = true, profileRefresh, target, targetRefresh, readiness, owner, contextKey, currentContext, enabled, onApply, onDirtyChange, onAuthorityRefusal }: TargetResumeAiPanelProps) {
  const locale = useLocale();
  const copy = (en: string, zh: string) => locale === 'zh' ? zh : en;
  const ai = useAiWriting({ active: true, kind: 'resume', opportunityId: draft.opportunity_id, locale, guestLine: 'guestSave' });
  const callRef = useRef<AiCall | null>(null);
  const draftKey = useMemo(() => JSON.stringify(draft), [draft]);
  const binding = `${owner.uid}:${owner.epoch}:${owner.generation}\n${contextKey}\n${draftKey}\n${JSON.stringify(supportGroups ?? null)}`;
  const [run, setRun] = useState<Run | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<'stale' | 'applied' | 'cancelled' | null>(null);
  // Supporting entries an applied merged rewrite drew on; they stay in the draft.
  const [appliedSupport, setAppliedSupport] = useState<string[]>([]);
  const appliedSupportRef = useRef<string[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  // Rewrites the student chose to use without the posting's terms.
  const [plain, setPlain] = useState<Set<string>>(new Set());
  const [dismissed, setDismissed] = useState<Set<string>>(new Set());
  const [order, setOrder] = useState(false);
  const stateRef = useRef({ binding, enabled, owner, currentContext });
  const runRef = useRef(run);
  const requestRef = useRef<{ generation: number; controller: AbortController | null; busy: boolean }>({ generation: 0, controller: null, busy: false });
  const appliedKey = useRef<string | null>(null);
  const dirtyCallback = useRef(onDirtyChange);
  useLayoutEffect(() => { dirtyCallback.current = onDirtyChange; }, [onDirtyChange]);
  useLayoutEffect(() => { runRef.current = run; }, [run]);

  useLayoutEffect(() => {
    const changed = stateRef.current.binding !== binding;
    const disabled = stateRef.current.enabled && !enabled;
    stateRef.current = { binding, enabled, owner, currentContext };
    if (!changed && !disabled && profileAvailable) return;
    const hadWork = !!runRef.current || requestRef.current.busy;
    requestRef.current.generation += 1;
    requestRef.current.controller?.abort();
    requestRef.current.busy = false;
    setBusy(false);
    // A read/readiness pause retires in-flight requests but keeps validated
    // receipts on the identical baseline. They remain disabled until ready.
    if (!changed && profileAvailable) return;
    // Actual source/document/availability changes invalidate the old advice.
    setRun(null); runRef.current = null; setSelected(new Set()); setPlain(new Set()); setDismissed(new Set()); setOrder(false); setError(null);
    setNotice(appliedKey.current === draftKey ? 'applied' : hadWork ? 'stale' : null);
    setAppliedSupport(appliedKey.current === draftKey ? appliedSupportRef.current : []);
    appliedKey.current = null;
  }, [binding, currentContext, draftKey, enabled, owner, profileAvailable]);

  useEffect(() => {
    const request = requestRef.current;
    const unsubscribe = onLocalOwnerStateChange(() => {
      if (isOwnerTokenValid(stateRef.current.owner, stateRef.current.owner.uid)) return;
      request.generation += 1; request.controller?.abort(); request.busy = false;
      setBusy(false); setRun(null); runRef.current = null; setSelected(new Set()); setPlain(new Set()); setDismissed(new Set()); setOrder(false); setNotice(null); setError(null);
    });
    return () => {
      request.generation += 1; request.controller?.abort(); request.busy = false;
      unsubscribe(); dirtyCallback.current?.(false);
    };
  }, []);

  const merged = run ? mergeTargetResumeAIResponses(run.prepared, run.responses) : null;
  const review = merged?.ok ? merged.value : null;
  const rewrites = review?.receipts.filter((item) => item.status === 'suggested' && typeof item.suggestion?.proposed_text === 'string'
    && item.suggestion?.proposed_text !== item.before_text && item.evidence.kind === 'experience') ?? [];
  const hasOrderAdvice = review?.receipts.some((item) => item.suggestion && item.suggestion.priority !== 'normal');
  const ready = enabled && !!currentContext && isOwnerTokenValid(owner, owner.uid);
  const live = (generation: number, expected: string) => requestRef.current.generation === generation
    && stateRef.current.binding === expected && stateRef.current.enabled
    && isOwnerTokenValid(stateRef.current.owner, stateRef.current.owner.uid);
  const reasonText = (code: string | null) => ({
    unit_too_large: copy('This item is too long for one AI review. Its full text is kept.', '此项超过单次 AI 处理范围，全文仍保留。'),
    context_too_large: copy('This item’s source context is too long. Review it manually.', '此项的来源上下文过长，请手动核对。'),
    target_too_large: copy('The saved opportunity details exceed this AI request’s limit.', '保存的机会资料超过本次 AI 处理范围。'),
    interests_too_large: translate(locale, 'tailor.fullTarget.interestsTooLarge', { limit: FULL_TARGET_AI_MAX_INTERESTS_CHARACTERS }),
    batch_context_too_large: translate(locale, 'tailor.fullTarget.batchContextTooLarge'),
    target_has_no_text: copy('This opportunity lists no research topics or requirements to adapt to. Your draft is unchanged.', '这个机会没有列出可对照的研究方向或要求，文稿未改动。'),
    rewrite_unchecked: copy('The fact check did not finish for this line. Your wording is kept; continue to check it again.', '这一条的事实核对没有完成，保留原表述；可继续处理再核对一次。'),
    no_link: copy('AI gave no link to the opportunity that we could check.', 'AI 没有给出可以核对的与机会的关联。'),
    already_aligned: copy('No change recommended: this line already uses the opportunity’s wording.', '建议保留原文：这一条已使用机会中的表述。'),
    no_safe_change: copy('AI linked this line to the opportunity but did not suggest a rewrite.', 'AI 关联了这条经历与机会，但没有建议改写。'),
    cosmetic_only: copy('No change recommended: the only possible edits were cosmetic.', '建议保留原文：可做的修改只是措辞上的。'),
    beyond_allowed_edit: copy('Kept your wording: the suggested edit went beyond the allowed changes.', '保留你的表述：建议的修改超出了允许的范围。'),
    rewrite_rejected: copy('Kept your wording: the suggestion did not pass the fact check.', '保留你的表述：建议未通过事实核对。'),
    review_rejected: copy('Kept your wording: the suggestion did not pass the fact check.', '保留你的表述：建议未通过事实核对。'),
    legacy_target_context: copy('This older draft is missing saved opportunity requirements. Rebuild before using AI.', '旧稿缺少完整机会要求，请重新创建后再用 AI。'),
    budget_exhausted: copy('AI cannot take more requests right now. Continue in a few minutes, or tomorrow if it stops again.', 'AI 现在接不了更多请求。过几分钟再继续；如果又停下，请明天再试。'),
    missing_result: copy('AI did not return this item. It remains unchanged.', 'AI 未返回此项结果，内容未变。'),
    no_change: copy('No change suggested.', '建议保留原文。'),
    invalid_response: copy('The suggestions could not be verified. Your draft is unchanged.', '无法核对这批建议，文稿未变。'),
    invalid_model_response: copy('AI returned an unusable result. Your draft is unchanged.', 'AI 返回结果不可用，文稿未变。'),
    stale_context: copy('Your materials changed. Review the current master before generating again.', '材料已变更，请核对当前母版后重新生成。'),
    stale_document: copy('Your draft changed. Generate suggestions for the latest version.', '文稿已修改，请基于最新版本重新生成建议。'),
    model_unavailable: copy('AI is unavailable. Your draft and earlier suggestions are kept.', 'AI 暂不可用，原稿及已有建议保留。'),
    timeout: copy('AI did not finish in time. Your draft is kept.', 'AI 未及时完成，原稿保留。'),
    target_changed: copy('The opportunity changed. Reopen its details and rebuild from the current target.', '机会内容已变更，请重新打开详情，再基于最新目标建稿。'),
    target_not_found: copy('This opportunity is no longer available for AI adaptation.', '此机会目前无法用于 AI 适配。'),
    TARGET_NOT_ACTIONABLE: copy('This opportunity is currently unavailable for résumé adaptation. Earlier suggestions were cleared; your draft is kept.', '此机会目前不能用于简历调整，旧建议已作废，文稿保留。'),
    document_too_large: copy('The complete draft exceeds the request limit. Its content is kept.', '完整文稿超过请求容量，内容仍保留。'),
    invalid_full_target_request: copy('The full draft could not be verified. Review your source materials before trying again.', '无法核对完整文稿，请检查来源材料后重试。'),
    generation_config_changed: copy('The AI configuration changed between batches, so these suggestions were cleared. Generate again; your draft is kept.', 'AI 配置在分批生成期间有变，已清除这批建议。请重新生成；文稿保留。'),
  } as Record<string, string>)[code ?? ''] ?? copy('This request did not finish. Your complete draft is kept.', '本次处理未完成，完整原稿保留。');

  const generate = async (resume: boolean) => {
    if (!ready || requestRef.current.busy) return;
    const generation = ++requestRef.current.generation;
    const expected = binding;
    const controller = new AbortController();
    requestRef.current.controller = controller; requestRef.current.busy = true;
    setBusy(true); setError(null); setNotice(null);
    let call: AiCall | null = null, answered = true;
    try {
      let working = resume ? runRef.current : null;
      if (!working) {
        const prepared = await prepareTargetResumeAI(draft,supportGroups);
        if (!live(generation, expected)) return;
        if (!prepared.ok) { setError(prepared.code); return; }
        working = { prepared: prepared.value, responses: [] };
        // Wording choices belong to these suggestions, even when unit IDs repeat.
        // Continue keeps them; a fresh generation requires a fresh choice.
        setSelected(new Set()); setPlain(new Set()); setDismissed(new Set()); setOrder(false);
      }
      setRun(working); runRef.current = working;
      const blocked = working.prepared.skipped.find((item) => stopping.has(item.reason_code ?? ''));
      if (blocked) { setError(blocked.reason_code); return; }
      // One résumé for all its batches, and for Continue.
      const starting = ai.begin();
      call = starting instanceof Promise ? await starting : starting;
      if (!live(generation, expected) || !call) return;
      callRef.current = call;
      const queue = working.prepared.batches.map((batch) => [...batch]);
      while (queue.length) {
        const batch = queue.shift()!;
        if (!live(generation, expected)) return;
        const coverage = mergeTargetResumeAIResponses(working.prepared, working.responses);
        if (!coverage.ok) { setError(coverage.code); return; }
        const previous = new Map(coverage.value.receipts.map((item) => [item.unit_id, item]));
        const ids = batch.filter((id) => {
          const item = previous.get(id);
          return !item || (!successful(item) && !permanent.has(item.reason_code ?? ''));
        });
        if (!ids.length) continue;
        const payload = { version: 1 as const, request_id: crypto.randomUUID(), locale: locale === 'zh' ? 'zh' as const : 'en' as const,
          draft: working.prepared.draft, document_signature: working.prepared.document_signature, selected_unit_ids: ids,
          ...(working.prepared.support_groups === undefined ? {} : {support_groups:supportGroupsForUnits(working.prepared.support_groups,ids)}) };
        const response = await generateTargetResumeSuggestions(payload, { owner, signal: controller.signal, ...(call.usage ? { usage: call.usage } : {}) });
        if (!live(generation, expected)) return;
        const checked = validateTargetResumeAIResponse(working.prepared, payload, response);
        if (!checked.ok) { setError(checked.code); return; }
        working = { ...working, responses: [...working.responses, checked.value] };
        const combined = mergeTargetResumeAIResponses(working.prepared, working.responses);
        const stop = checked.value.receipts.find((item) => stopping.has(item.reason_code ?? ''));
        const failed = checked.value.receipts.find((item) => item.status === 'skipped'
          && !permanent.has(item.reason_code ?? '') && item.reason_code !== 'batch_context_too_large');
        if (!combined.ok) {
          // Every unit of this batch was skipped, so nothing from the other configuration would join: say why it stopped, keep the run.
          if (combined.code === 'generation_config_changed' && checked.value.method === 'unavailable' && (stop || failed)) {
            setError(stop?.reason_code ?? failed?.reason_code ?? 'model_unavailable'); return;
          }
          // Continuing would only meet the new configuration again: start over instead.
          if (combined.code === 'generation_config_changed') {
            runRef.current = null; setRun(null); setSelected(new Set()); setDismissed(new Set()); setOrder(false); appliedKey.current = null;
          }
          setError(combined.code); return;
        }
        setRun(working); runRef.current = working;
        // The server refused only the combination; each half is a smaller request.
        const split = checked.value.receipts.filter((item) => item.reason_code === 'batch_context_too_large').map((item) => item.unit_id);
        if (split.length) queue.unshift(...[split.slice(0, Math.ceil(split.length / 2)), split.slice(Math.ceil(split.length / 2))].filter((part) => part.length));
        if (stop || (checked.value.method === 'unavailable' && failed)) {
          setError(stop?.reason_code ?? failed?.reason_code ?? 'model_unavailable');
          return;
        }
      }
    } catch (caught) {
      answered = false;
      if (!live(generation, expected)) return;
      const refused = call ? await call.failed(caught) : null;
      if (!live(generation, expected) || refused) return;
      if (caught instanceof ApiError && authorityRefusals.has(caught.code)) {
        runRef.current = null; setRun(null); setSelected(new Set()); setDismissed(new Set()); setOrder(false); appliedKey.current = null;
        setError(caught.code); onAuthorityRefusal?.(caught.code);
      } else setError(caught instanceof ApiError && caught.status === 429 ? 'budget_exhausted'
        : caught instanceof ApiError && (caught.code === 'REQUEST_TIMEOUT' || caught.status === 504) ? 'timeout'
          : caught instanceof ApiError && caught.code === 'invalid_full_target_request' ? caught.code
            : caught instanceof ApiError && caught.status === 413 ? 'document_too_large' : 'model_unavailable');
    } finally {
      if (requestRef.current.generation === generation) { requestRef.current.busy = false; requestRef.current.controller = null; setBusy(false); if (answered) call?.done(); }
    }
  };
  const action = useProfileAction<'start' | 'continue'>({
    isOpen: true, profile, profileAvailable, scopeKey: binding, editRevision: draftKey,
    refresh: profileRefresh, target, targetRefresh, readiness: readiness ?? (enabled ? 'ready' : 'blocked'),
    execute: (intent) => { void generate(intent === 'continue'); },
  });
  const working = busy || action.busy;
  const dirty = working || (!!run && (order || hasOrderAdvice || rewrites.some((item) => !dismissed.has(item.unit_id))));
  useEffect(() => { dirtyCallback.current?.(dirty); }, [dirty]);
  const cancel = () => {
    action.cancel();
    requestRef.current.generation += 1; requestRef.current.controller?.abort(); requestRef.current.busy = false;
    setBusy(false); setNotice('cancelled');
    callRef.current?.stopped();
  };
  const alternativeUnitIds = () => [...selected].filter((id) => plain.has(id));
  // Without the posting's terms the wording no longer relabels: its own reason and no relabel chip.
  const reasonOf = (item: TargetResumeAiReceipt) => plain.has(item.unit_id) && item.suggestion?.alternative_reason
    ? item.suggestion.alternative_reason : item.suggestion?.reason;
  const opsOf = (item: TargetResumeAiReceipt) => (item.suggestion?.ops ?? []).filter((op) => !(plain.has(item.unit_id) && op === 'relabel'));
  const apply = () => {
    if (!run || runRef.current !== run || !ready || working || action.error || !currentContext) return;
    const result = applyTargetResumeAI(run.prepared, draft, run.responses,
      { rewriteUnitIds: [...selected], alternativeUnitIds: alternativeUnitIds(), applyStructure: order, currentContext, supportGroups });
    if (!result.ok) { setError(result.code); return; }
    appliedKey.current = JSON.stringify(result.value);
    const included = new Map(result.value.document.sections.flatMap((section) => section.blocks.flatMap((block) => block.lines
      .map((line) => [line.id, section.included && block.included && line.included ? line.text : null] as const))));
    appliedSupportRef.current = [...new Set(supportGroupsForUnits(run.prepared.support_groups, [...selected]).flatMap((group) => group.support_unit_ids))]
      .map((id) => included.get(id)).filter((text): text is string => !!text);
    if (appliedKey.current === draftKey) { setNotice('applied'); setAppliedSupport(appliedSupportRef.current); setRun(null); runRef.current = null; setSelected(new Set()); setOrder(false); }
    const annotations: TargetResumeProvenanceAnnotation[] = [];
    for (const unitId of selected) {
      // Match the accepted unit to its successful response, not the last batch.
      const response = run.responses.find(item => item.receipts.some(receipt => receipt.unit_id === unitId && receipt.status === 'suggested'));
      const receipt = response?.receipts.find(item => item.unit_id === unitId && item.status === 'suggested');
      const unit = run.prepared.units.find(item => item.unit_id === unitId);
      if (!response || !receipt?.suggestion || !unit) { setError('invalid_response'); return; }
      annotations.push({ section_id: unit.section_id, block_id: unit.block_id, line_id: unitId, field: 'text',
        reason: reasonOf(receipt)!, target_evidence: receipt.suggestion.target_evidence,
        source_evidence: receipt.suggestion.source_evidence ?? (unit.original.trim() ? [{ unit_id: unitId, start: 0, end: Array.from(unit.original).length, quote: unit.original }] : []),
        check: response.check_version ? { version: response.check_version, pipeline_version: response.pipeline_version,
          request_id: response.request_id, document_signature: response.document_signature, original: unit.original, evidence: unit.evidence } : null });
    }
    // Merged batches share one version (mergeTargetResumeAIResponses), so the first speaks for all.
    const generationVersion = run.responses[0]?.generation_version;
    // The requests that supplied what was accepted: the chosen rewrites, or every reviewed line for an order change.
    const requestIds = [...new Set(run.responses.filter(item => item.receipts.some(receipt => receipt.status !== 'skipped'
      && (order || selected.has(receipt.unit_id)))).map(item => item.request_id))];
    onApply(run.prepared.canonical_draft, result.value, { kind: 'ai_rewrite', annotations,
      ...(generationVersion === undefined ? {} : { generation: { version: generationVersion, pipeline_version: run.responses[0].pipeline_version,
        document_signature: run.prepared.document_signature, request_ids: requestIds } }) });
  };
  const nextPreview = run && ready && !working && !action.error && currentContext && (selected.size > 0 || order)
    ? applyTargetResumeAI(run.prepared, draft, run.responses, { rewriteUnitIds: [...selected], alternativeUnitIds: alternativeUnitIds(), applyStructure: order, currentContext, supportGroups }) : null;
  const opLabel = (op: TargetResumeAiOp) => ({
    lead_with: copy('Leads with the matching part', '相关内容放在最前'), relabel: copy('Uses the opportunity’s term', '改用机会中的术语'),
    verb_first: copy('Starts with your own verb', '以你原有的动词开头'), personal_first: copy('Puts your own part first', '先写你本人负责的部分'),
    tighten: copy('Drops a repeated word', '删去重复的词'),
  })[op];
  const kept = review?.receipts.filter((item) => item.status === 'unchanged') ?? [];
  const skipped = review?.receipts.filter((item) => item.status === 'skipped') ?? [];
  const canContinue = !!run && (review?.coverage.pending || review?.receipts.some((item) => item.status === 'skipped' && !permanent.has(item.reason_code ?? '')));
  const unitLabel = (id: string) => {
    const unit = run?.prepared.units.find((item) => item.unit_id === id);
    return unit?.label || (unit?.role === 'experience' ? copy('Experience', '经历') : unit?.role ?? id);
  };
  const receiptList = (items: TargetResumeAiReceipt[]) => <ul className="mt-2 space-y-3">
    {items.map((item) => <li key={item.unit_id} className="min-w-0 break-words">
      <p className="text-xs font-medium">{unitLabel(item.unit_id)}</p>
      <blockquote className="mt-1 whitespace-pre-wrap break-words border-l-2 pl-2 text-gray-900">{item.before_text}</blockquote>
      <p className="mt-1">{reasonText(item.reason_code)}</p>
    </li>)}
  </ul>;
  const fullPreview = (value: TargetResumeV1, title: string) => <section aria-label={title} className="min-w-0 rounded-lg border p-3">
    <h4 className="font-medium">{title}</h4>
    {value.document.sections.filter((section) => section.included).map((section) => <div key={section.id} className="mt-3">
      <h5 className="text-sm font-medium">{section.heading || ({ basics: copy('Contact', '基本信息'), education: copy('Education', '教育'), activities: copy('Experience and projects', '经历与项目'), publications: copy('Publications', '论文'), skills: copy('Skills', '技能'), other: copy('Other', '其他') } as Record<string, string>)[section.kind] || section.kind}</h5>
      {section.blocks.filter((block) => block.included).map((block) => <div key={block.id} className="mt-2 space-y-1">
        {block.lines.filter((line) => line.included).map((line) => <p key={line.id} className="whitespace-pre-wrap break-words text-sm">{line.text}</p>)}
      </div>)}
    </div>)}
  </section>;

  return <section aria-label="AI adaptation suggestions" className="my-5 min-w-0 rounded-xl border border-indigo-200 p-4">
    <h3 className="font-semibold">{copy('AI adaptation', 'AI 定向调整')}</h3>
    <p className="mt-1 text-sm text-gray-600">{copy('Review suggestions before applying them. Facts stay linked to your confirmed master. Reasons for applied changes are saved with the draft. Unapplied advice stays only in this workspace.', '核对建议后再应用。事实仍关联已确认母版；已应用修改的理由随文稿保存；未应用建议仅在当前工作区保留。')}</p>
    {!ready && <p className="mt-2 text-sm text-amber-800">{copy('Use a draft based on your current confirmed profile and target to generate AI suggestions.', '请使用基于当前已确认资料及目标的文稿生成 AI 建议。')}</p>}
    <div className="mt-3 flex flex-wrap gap-2">
      <button type="button" className={button} disabled={!ready || working} aria-describedby={ai.enabled ? 'target-ai-usage' : undefined} onClick={() => { if (!ai.signInFirst()) action.request('start'); }}>{copy('Generate AI suggestions', '生成 AI 建议')}</button>
      {canContinue && <button type="button" className={button} disabled={!ready || working} aria-describedby={ai.enabled ? 'target-ai-usage' : undefined} onClick={() => { if (!ai.signInFirst()) action.request('continue'); }}>{copy('Continue remaining suggestions', '继续处理未完成项')}</button>}
      {working && <button type="button" className={button} onClick={cancel}>{copy('Cancel generation', '停止生成')}</button>}
    </div>
    <AiUsageLine id="target-ai-usage" className="mt-2" enabled={ai.enabled} text={busy ? '' : ai.draftLine()} />
    {action.busy && <p role="status" className="mt-2 text-sm">{copy(targetRefresh ? 'Checking current profile and opportunity before AI review…' : 'Checking current profile before AI review…', targetRefresh ? 'AI 核对前正在检查最新资料及机会…' : 'AI 核对前正在检查最新资料…')}</p>}
    {action.error && <p role="alert" className="mt-2 text-sm text-amber-800">{action.error === 'changed' ? copy('Your draft, profile or target changed during the check. Review the current materials before trying again.', '核对期间文稿、资料或目标已变更，请核对当前材料后再试。') : copy(targetRefresh ? 'Your profile or opportunity could not be verified. Your draft and completed suggestions are kept.' : 'Current profile could not be verified. Your draft and completed suggestions are kept.', targetRefresh ? '未能核对当前资料或机会。文稿及已完成建议保留。' : '未能核对当前资料。文稿及已完成建议保留。')}</p>}
    {busy && <p role="status" className="mt-2 text-sm">{copy('Reviewing your complete materials…', '正在核对完整材料…')}</p>}
    {error && <p role="alert" className="mt-3 rounded-lg bg-amber-50 p-3 text-sm">{reasonText(error)}</p>}
    {notice && <p role="status" className="mt-2 text-sm">{notice === 'applied'
      ? copy('Selected changes applied locally. Review the complete draft and save when ready.', '已将所选修改应用到本地稿。核对全文后再保存。')
      : notice === 'stale' ? copy('Your draft, profile or target changed. Earlier suggestions were discarded; your edits are kept.', '文稿、资料或目标已变更，旧建议已作废，手动编辑保留。')
        : copy('Generation stopped. Your draft and completed suggestions are kept.', '已停止生成，原稿及已完成建议保留。')}</p>}
    {notice === 'applied' && appliedSupport.length > 0 && <div role="status" className="mt-2 text-sm text-indigo-900" data-testid="target-resume-support-applied">
      <p>{copy('The applied rewrite drew on these supporting entries. They are still separate entries in your draft, so check for repetition and deselect any you no longer need. Nothing was deselected automatically.', '已应用的改写使用了以下补充条目。它们仍是稿件中的独立条目，请检查是否重复，并按需自行取消选用；系统不会自动取消。')}</p>
      <ul className="mt-1 list-inside list-disc">{appliedSupport.map((text, index) => <li key={index} className="whitespace-pre-wrap break-words">{text}</li>)}</ul>
    </div>}
    {review && <>
      <p role="status" className="mt-3 text-sm">{copy(`Suggested ${review.coverage.rewrites} rewrites · ${review.coverage.advice} advice-only · ${review.coverage.unchanged} no change · ${review.coverage.pending} pending · ${review.coverage.skipped} unprocessed`,
        `建议改写 ${review.coverage.rewrites} 条 · 仅供参考 ${review.coverage.advice} 条 · 保留原文 ${review.coverage.unchanged} 条 · 待处理 ${review.coverage.pending} 条 · 未完成 ${review.coverage.skipped} 条`)}</p>
      {skipped.length > 0 && <section aria-label={copy('Unprocessed lines', '未完成的条目')} className="mt-3 text-sm text-amber-800">
        <h4 className="text-xs font-medium">{copy('Unprocessed', '未完成')}</h4>
        {receiptList(skipped)}
      </section>}
      {kept.length > 0 && <section aria-label={copy('Lines kept as written', '保留原文的条目')} className="mt-3 text-sm">
        <h4 className="text-xs font-medium text-gray-500">{copy('Kept as written', '保留原文')}</h4>
        {receiptList(kept)}
      </section>}
      <details className="mt-3 rounded-lg border p-3"><summary className="cursor-pointer text-sm font-medium">{copy('Content priorities and target evidence', '内容优先级与目标依据')}</summary>
        {review.receipts.filter((item) => item.status !== 'skipped').map((item) => <div key={item.unit_id} className="mt-3 min-w-0 border-t pt-3 text-sm">
          <p className="whitespace-pre-wrap break-words">{run?.prepared.units.find((unit) => unit.unit_id === item.unit_id)?.original}</p>
          <p className="mt-1 text-xs font-medium">{copy('Content priority', '内容优先级')}: {item.suggestion?.priority === 'high' ? copy('High', '高') : item.suggestion?.priority === 'low' ? copy('Low', '低') : copy('Normal', '普通')}</p>
          <p className="mt-1 whitespace-pre-wrap break-words text-gray-600">{reasonOf(item) || reasonText(item.reason_code)}</p>
          {item.suggestion?.target_evidence.map((evidence, index) => <blockquote key={index} className="mt-1 whitespace-pre-wrap break-words border-l-2 border-indigo-200 pl-2">{targetResumeEvidenceLabel(evidence, locale)}: {evidence.quote}</blockquote>)}
        </div>)}
      </details>
      <label className="mt-3 flex items-start gap-2 text-sm"><input type="checkbox" checked={order} disabled={!ready || working || !!action.error || !review.structureReady}
        onChange={(event) => setOrder(event.target.checked)} />{copy('Use suggested section and block order', '使用建议的章节与内容块顺序')}</label>
      {!review.structureReady && <p className="mt-1 text-xs text-gray-500">{copy('Ordering is available after every content item has a usable review.', '所有内容项核对完成后，才能应用整稿排序。')}</p>}
      {rewrites.map((item) => <article key={item.unit_id} className="mt-4 min-w-0 rounded-lg border p-3" aria-label={`AI rewrite ${item.unit_id}`}>
        <label className="flex items-start gap-2 text-sm font-medium"><input type="checkbox" aria-label={`Use rewrite: ${item.unit_id}`}
          checked={selected.has(item.unit_id)} disabled={!ready || working || !!action.error || dismissed.has(item.unit_id)} onChange={(event) => setSelected((old) => {
            const next = new Set(old); if (event.target.checked) next.add(item.unit_id); else next.delete(item.unit_id); return next;
          })} />{unitLabel(item.unit_id)}</label>
        <div className="mt-3 grid min-w-0 gap-3 md:grid-cols-2">
          <div className="min-w-0"><h4 className="text-xs text-gray-500">{copy('Current wording', '当前表述')}</h4><p className="mt-1 whitespace-pre-wrap break-words text-sm">{item.before_text}</p></div>
          <div className="min-w-0"><h4 className="text-xs text-gray-500">{copy('Suggested wording — check the facts', '建议表述——请核对事实')}</h4><p className="mt-1 whitespace-pre-wrap break-words text-sm">{plain.has(item.unit_id) ? item.suggestion!.alternative_text : item.suggestion!.proposed_text}</p></div>
        </div>
        <ul className="mt-2 flex flex-wrap gap-1" aria-label={copy('What changed', '改动')}>{opsOf(item).map((op) => <li key={op} className="rounded-full bg-indigo-50 px-2 py-0.5 text-xs text-indigo-700">{opLabel(op)}</li>)}</ul>
        {item.suggestion!.alternative_text !== null && <label className="mt-2 flex items-start gap-2 text-sm"><input type="checkbox" checked={plain.has(item.unit_id)}
          disabled={!ready || working || !!action.error || dismissed.has(item.unit_id)} onChange={(event) => setPlain((old) => {
            const next = new Set(old); if (event.target.checked) next.add(item.unit_id); else next.delete(item.unit_id); return next;
          })} />{copy('Use without the posting’s terms', '不使用机会中的术语')}</label>}
        <p className="mt-2 whitespace-pre-wrap break-words text-sm text-gray-600">{reasonOf(item)}</p>
        <details className="mt-2 text-sm"><summary className="cursor-pointer">{copy('Review sources', '查看依据')}</summary>
        {item.suggestion!.target_evidence.map((evidence, index) => <blockquote key={index} className="mt-2 whitespace-pre-wrap break-words border-l-2 border-indigo-200 pl-2 text-sm">{targetResumeEvidenceLabel(evidence, locale)}: {evidence.quote}</blockquote>)}
        {item.suggestion!.source_evidence?.map((evidence,index)=><blockquote key={index} className="mt-2 whitespace-pre-wrap break-words border-l-2 pl-2">{evidence.quote}</blockquote>)}
        </details>
        <button type="button" className={`${button} mt-2`} disabled={working} aria-label={`Dismiss suggestion: ${item.unit_id}`} onClick={() => {
          setDismissed((old) => { const next = new Set(old); if (next.has(item.unit_id)) next.delete(item.unit_id); else next.add(item.unit_id); return next; });
          setSelected((old) => { const next = new Set(old); next.delete(item.unit_id); return next; });
        }}>{dismissed.has(item.unit_id) ? copy('Review again', '重新核对') : copy('Reject this wording', '拒绝此表述')}</button>
      </article>)}
      {nextPreview?.ok && <details className="mt-4"><summary className="cursor-pointer text-sm font-medium">{copy('Preview complete résumé before applying', '应用前对比完整简历')}</summary>
        <div className="mt-3 grid min-w-0 gap-3 lg:grid-cols-2">{fullPreview(draft, copy('Before AI changes', '应用前全文'))}{fullPreview(nextPreview.value, copy('After selected AI changes', '应用所选建议后全文'))}</div>
      </details>}
      <button type="button" className={`${button} mt-4 bg-indigo-600 text-white`} disabled={!ready || working || !!action.error || (!order && selected.size === 0)} onClick={apply}>{copy('Apply selected suggestions', '应用所选建议')}</button>
    </>}
  </section>;
}
