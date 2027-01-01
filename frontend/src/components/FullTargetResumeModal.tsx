'use client';

import { targetResumeEvidenceLabel } from '@/lib/target-resume-evidence';

import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useLocale } from '@/i18n/client';
import { translate } from '@/i18n/translate';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { appendTargetResumeProvenance, type TargetResumeProvenance } from '@/lib/target-resume-provenance';
import { FULL_TARGET_AI_VERSION } from '@/lib/target-resume-ai-protocol';
import type { ProfileViewSnapshot } from '@/lib/profile-sync';
import type { ProfileRefreshState } from '@/lib/use-profile-refresh';
import type { WritingTargetState } from '@/lib/use-writing-target';
import type { PrivateResumeTargetState } from '@/lib/use-private-resume-target';
import { isPrivateResumeContext, privateResumeKey, type PrivateResumeContext } from '@/lib/private-resume-context';
import { useProfileAction } from '@/lib/use-profile-action';
import { writingTargetKey } from '@/lib/writing-target';
import ProfileRefreshBanner, { profileRefreshReady } from './ProfileRefreshBanner';
import PrivateResumeStatus from './PrivateResumeStatus';
import ResumeSupplementPanel from './ResumeSupplementPanel';
import ResumeExperienceAssignmentPanel from './ResumeExperienceAssignmentPanel';
import TargetResumeSupportPanel from './TargetResumeSupportPanel';
import type { TargetResumeSupportGroup } from '@/lib/target-resume-support';
import { markResumeSupplementDraft, readResumeSupplementDraft, resumeSupplementEditorGone, resumeSupplementEditorLock, writeResumeSupplementDraft, type ResumeSupplementDraftSnapshot } from '@/lib/resume-supplement-draft';
import { useSignInOpen } from '@/lib/use-sign-in-open';
import TargetResumeAiPanel from './TargetResumeAiPanel';
import TargetResumePlanPanel from './TargetResumePlanPanel';
import TargetResumeCriteria from './TargetResumeCriteria';
import TargetResumeExportPanel from './TargetResumeExportPanel';
import type { Opportunity, ProfileData } from '@/lib/types';
import { sourceDigest, validateExperienceEntries } from '@/lib/experience-evidence';
import { buildResumeMasterPreview, validateResumeMaster } from '@/lib/resume-master';
import {
  createTargetResume, suggestTargetResumeOrder, targetResumeContextFromOpportunity,
  targetResumeContextSignature, targetResumeProfileSignature, validateTargetResume, isCurrentTargetResumeContext,
  TARGET_RESUME_SAVED_TARGET_LIMITS, type LoadedTargetResume, type TargetResumeLine, type TargetResumeV1,
} from '@/lib/target-resume';
import {
  loadTargetResume, loadTargetResumeHistory, loadTargetResumeVersion, saveTargetResume,
  type TargetResumeVersionSummary,
} from '@/lib/target-resume-storage';
import {
  captureOwnerToken, isOwnerTokenValid, isTokenOwnerStillCurrent, onLocalOwnerStateChange, type OwnerToken,
} from '@/lib/identity-owner';

type Scope = { active: boolean; owner: OwnerToken; targetId: string; context: string; creation: number; historyRequest: number; historyGeneration: number; historyListRequest: number; reads: Map<string, AbortController> };
type Session = {
  scope: Scope; phase: 'loading' | 'load-error' | 'idle' | 'creating' | 'doc';
  doc: TargetResumeV1 | null; provenance: TargetResumeProvenance | null; provenanceError: boolean; revision: number; savedJson: string | null; editRevision: number;
  saving: boolean; reloading: boolean; conflict: LoadedTargetResume | null;
  // The account cap only frees when this owner scope ends, so it outlives edits.
  quota: 'guest' | 'member' | 'unknown' | null;
  error: 'create' | 'invalid' | 'save' | 'missing' | 'unavailable' | 'reload' | 'context' | 'checking' | 'provenance' | 'timeout' | 'private-source' | 'too-large' | null;
  history: TargetResumeVersionSummary[] | null; historyBusy: boolean; historyError: boolean; historyHasMore: boolean;
  selectedRevision: number | null; selectedVersion: LoadedTargetResume | null; versionBusy: boolean; versionError: boolean;
};
type LeaveAction = 'close' | 'legacy' | 'master' | 'rebuild';
function beginRead(scope: Scope, kind: 'current' | 'history' | 'version'): AbortSignal {
  scope.reads.get(kind)?.abort();
  const controller = new AbortController(); scope.reads.set(kind, controller);
  return controller.signal;
}
function retireScope(scope: Scope): void {
  scope.active = false;
  for (const controller of scope.reads.values()) controller.abort();
  scope.reads.clear();
}

const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;
// Synchronous content equality retires creation before a late digest completes.
function canonical(value: unknown): string {
  return JSON.stringify(value, (_key, item: unknown) => !item || typeof item !== 'object' || Array.isArray(item)
    ? item : Object.fromEntries(Object.entries(item as Record<string, unknown>).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0)));
}
const button = 'rounded-lg border border-gray-300 px-3 py-2 text-sm disabled:opacity-40';
const bundleKey = (doc: TargetResumeV1, provenance: TargetResumeProvenance | null | undefined) => canonical({ doc, provenance: provenance ?? null });
const isDirty = (session: Session) => !!session.doc && (session.provenanceError || bundleKey(session.doc, session.provenance) !== session.savedJson);

type TargetProps = { opportunity: Opportunity; privateTarget?: never; privateResumeRefresh?: never }
  | { opportunity?: never; privateTarget: PrivateResumeContext; privateResumeRefresh: PrivateResumeTargetState };

export default function FullTargetResumeModal({ isOpen, onClose, profile, opportunity, privateTarget, privateResumeRefresh, onOpenLegacy, onCloseRequestChange, targetReady = true, targetChecking = false, profileAvailable = true, profileRefresh, targetRefresh, targetMembershipReady }: {
  isOpen: boolean; onClose: () => void; profile: ProfileData; onOpenLegacy?: () => void;
  onCloseRequestChange?: (request: (() => boolean) | null) => void;
  targetReady?: boolean; targetChecking?: boolean; profileAvailable?: boolean; profileRefresh?: ProfileRefreshState;
  targetRefresh?: WritingTargetState; targetMembershipReady?: boolean;
} & TargetProps) {
  const locale = useLocale();
  const sourceReady = profileAvailable && targetReady && profileRefreshReady(profileRefresh) && (!targetRefresh || targetRefresh.status === 'ready')
    && (!privateResumeRefresh || privateResumeRefresh.status === 'ready');
  const profileAvailableRef = useRef(profileAvailable);
  useLayoutEffect(() => { profileAvailableRef.current = profileAvailable; }, [profileAvailable]);
  const copy = (en: string, zh: string) => locale === 'zh' ? zh : en;
  const domId = useId();
  const router = useRouter();
  const incomingProfileKey = canonical(profile);
  const [supplementProfile, setSupplementProfile] = useState<{ view: ProfileViewSnapshot; inputKey: string } | null>(null);
  const acceptedProfile = profileAvailable && supplementProfile && supplementProfile.inputKey === incomingProfileKey
    && isOwnerTokenValid(supplementProfile.view.token, supplementProfile.view.token.uid)
    ? supplementProfile.view.renderedProfile : profile;
  const profileKey = canonical(acceptedProfile);
  const target = privateTarget ?? targetResumeContextFromOpportunity(opportunity!);
  const targetId = target.opportunity_id;
  const targetKey = canonical(target);
  // The persisted résumé snapshot is deliberately narrower than the live
  // public target. Retire pending work for any live change without rebinding
  // that snapshot or reopening this owner-scoped editor.
  const liveTargetKey = privateTarget ? privateResumeKey(privateTarget) : writingTargetKey(opportunity!);
  const contextKey = `${profileKey}\n${targetKey}\n${liveTargetKey}`;
  const profileSnapshot = useMemo<ProfileData>(() => JSON.parse(profileKey), [profileKey]);
  const targetSnapshot = useMemo(() => JSON.parse(targetKey) as typeof target, [targetKey]);
  const [checks, setChecks] = useState<{ key: string; profile: string; target: string; source: string; canCreate: boolean } | null>(null);
  const [session, setSession] = useState<Session | null>(null);
  const [lifecycle, setLifecycle] = useState(0);
  const [leave, setLeave] = useState<LeaveAction | null>(null);
  const [supplementOpen, setSupplementOpen] = useState(false);
  const [supplementMounted, setSupplementMounted] = useState(false);
  const [assignmentDirty, setAssignmentDirty] = useState(false);
  const [supportDirty, setSupportDirty] = useState(false);
  const [supportSelection, setSupportSelection] = useState<{key:string;groups:TargetResumeSupportGroup[]} | null>(null);
  const [supplementDirty, setSupplementDirty] = useState(false);
  // Unsubmitted answers recoverable from this browser need no leave warning.
  const [supplementStored, setSupplementStored] = useState(false);
  const [supplementDraft, setSupplementDraft] = useState<ResumeSupplementDraftSnapshot | null>(null);
  const savedSupplementRef = useRef<string | null>(null);
  // This editor's id in the stored copy. Another tab adopts the copy only after this editor closes.
  const editorRef = useRef('');
  const editorId = () => editorRef.current ||= crypto.randomUUID();
  const [aiDirty, setAiDirty] = useState(false);
  const [planDirty, setPlanDirty] = useState(false);
  const authorityRef = useRef<{ owner: string; context: string; code: string } | null>(null);
  const [authorityRefusal, setAuthorityRefusal] = useState<typeof authorityRef.current>(null);
  const supplementInputRef = useRef<string | null>(null);
  const incomingProfileRef = useRef(incomingProfileKey);
  const routerRef = useRef(router);
  useLayoutEffect(() => {
    if (!profileAvailable || incomingProfileRef.current !== incomingProfileKey) {
      // A missing or newly rendered profile retires this temporary accepted view.
      setSupplementProfile(null);
    }
    incomingProfileRef.current = incomingProfileKey; routerRef.current = router;
  }, [incomingProfileKey, profileAvailable, router]);
  const scopeRef = useRef<Scope | null>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  const legacyRef = useRef(onOpenLegacy);
  useLayoutEffect(() => { closeRef.current = onClose; legacyRef.current = onOpenLegacy; }, [onClose, onOpenLegacy]);
  const current = useCallback((scope: Scope) => scope.active && scopeRef.current === scope
    && isTokenOwnerStillCurrent(scope.owner) && captureOwnerToken().generation === scope.owner.generation, []);
  const update = useCallback((scope: Scope, change: (old: Session) => Session) => {
    if (!current(scope)) return;
    setSession((old) => old?.scope === scope ? change(old) : old);
  }, [current]);
  const exit = useCallback((action: 'close' | 'legacy' | 'master') => {
    if (scopeRef.current) retireScope(scopeRef.current);
    setLeave(null);
    if (action === 'legacy') legacyRef.current?.();
    else { closeRef.current(); if (action === 'master') routerRef.current.push('/#resume-master'); }
  }, []);

  useEffect(() => {
    if (!isOpen) return;
    let active = true;
    void Promise.all([
      targetResumeProfileSignature(profileSnapshot), targetResumeContextSignature(targetSnapshot),
      sourceDigest(profileSnapshot.resume_text ?? ''),
    ]).then(([profileSignature, targetSignature, source]) => {
      const master = validateResumeMaster(profileSnapshot.resume_master);
      const entries = validateExperienceEntries(profileSnapshot.experience_entries);
      const preview = master.ok && master.value && entries.ok ? buildResumeMasterPreview(master.value, entries.value,
        { rawText: profileSnapshot.resume_text ?? '', expectedDigest: source }) : null;
      if (active) setChecks({ key: contextKey, profile: profileSignature, target: targetSignature, source,
        canCreate: !!preview?.sections.some((section) => section.blocks.some((block) => block.lines.length > 0)) });
    }).catch(() => { if (active) setChecks(null); });
    return () => { active = false; };
  }, [isOpen, contextKey, profileSnapshot, targetSnapshot]);

  useLayoutEffect(() => {
    if (!isOpen) {
      // Closing the whole workspace retires its private answer buffer.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setSupplementDirty(false); setAssignmentDirty(false); setSupportDirty(false); setSupportSelection(null); setAiDirty(false); setPlanDirty(false); authorityRef.current = null; setAuthorityRefusal(null); setSupplementMounted(false); setSupplementOpen(false);
      supplementInputRef.current = null; setSupplementStored(false); setSupplementDraft(null); savedSupplementRef.current = null;
      return;
    }
    const previous = scopeRef.current;
    const scope: Scope = { active: true, owner: captureOwnerToken(), targetId: targetId,
      context: contextKey, creation: 0, historyRequest: 0, historyGeneration: 0, historyListRequest: 0, reads: new Map() };
    scopeRef.current = scope;
    // A target-document read retry does not discard independent answers.
    if (!previous || previous.targetId !== scope.targetId || previous.owner.uid !== scope.owner.uid
      || previous.owner.epoch !== scope.owner.epoch || previous.owner.generation !== scope.owner.generation) {
      setSupplementDirty(false); setAssignmentDirty(false); setSupportDirty(false); setSupportSelection(null); setAiDirty(false); setPlanDirty(false); authorityRef.current = null; setAuthorityRefusal(null); setSupplementMounted(false); setSupplementOpen(false);
      supplementInputRef.current = null; setSupplementStored(false); setSupplementDraft(null); savedSupplementRef.current = null;
    }
    // Pending plans belong to the document workspace being replaced.
    setPlanDirty(false);
    // Opening/retrying/target replacement defines a new private document scope.
    setSession({ scope, phase: 'loading', doc: null, provenance: null, provenanceError: false, revision: 0, savedJson: null, editRevision: 0,
      saving: false, reloading: false, conflict: null, quota: null, error: null, history: null, historyBusy: false,
      historyError: false, historyHasMore: false, selectedRevision: null, selectedVersion: null, versionBusy: false, versionError: false });
    setLeave(null);
    const unsubscribe = onLocalOwnerStateChange(() => {
      if (!scope.active) return;
      const next = captureOwnerToken();
      if (!isTokenOwnerStillCurrent(scope.owner)) {
        retireScope(scope); setSession(null); setLeave(null); closeRef.current(); return;
      }
      if (next.generation !== scope.owner.generation && isOwnerTokenValid(next, next.uid)) {
        retireScope(scope); setLifecycle((old) => old + 1);
      }
    });
    void loadTargetResume(targetId, scope.owner, { signal: beginRead(scope, 'current') }).then((loaded) => {
      update(scope, (old) => loaded === null ? { ...old, phase: 'idle' }
        : { ...old, phase: 'doc', doc: clone(loaded.doc), provenance: clone(loaded.provenance ?? null), provenanceError: false, revision: loaded.revision, savedJson: bundleKey(loaded.doc, loaded.provenance) });
    }).catch((error: unknown) => update(scope, (old) => ({ ...old, phase: 'load-error', error: error && typeof error === 'object' && 'code' in error && error.code === 'timeout' ? 'timeout' : null })));
    return () => { retireScope(scope); unsubscribe(); };
    // Content-only changes preserve local work and retire creation below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, targetId, lifecycle, update]);

  useLayoutEffect(() => {
    const scope = scopeRef.current;
    if (!isOpen || !scope?.active || scope.context === contextKey) return;
    scope.context = contextKey; scope.creation += 1;
    authorityRef.current = null; setAuthorityRefusal(null);
    update(scope, (old) => ({ ...old, phase: old.phase === 'creating' ? old.doc ? 'doc' : 'idle' : old.phase,
      error: old.phase === 'creating' ? 'context' : old.error }));
  }, [isOpen, contextKey, update]);

  useLayoutEffect(() => {
    const scope = scopeRef.current;
    if (sourceReady || !isOpen || !scope?.active) return;
    // A check can finish with unchanged content. Retire work at its start,
    // so that a false -> true readiness cycle never revives a late result.
    scope.creation += 1;
    update(scope, (old) => old.phase === 'creating'
      ? { ...old, phase: old.doc ? 'doc' : 'idle', error: 'checking' } : old);
  }, [sourceReady, isOpen, update]);

  const activeSession = isOpen && session?.scope.targetId === targetId
    && isTokenOwnerStillCurrent(session.scope.owner) ? session : null;
  const ownerReady = !!activeSession && isOwnerTokenValid(activeSession.scope.owner, activeSession.scope.owner.uid);
  const dirty = !!activeSession && isDirty(activeSession);
  const authorityOwner = (scope: Scope) => `${scope.owner.uid}:${scope.owner.epoch}:${scope.owner.generation}`;
  const authorityBlocked = !!activeSession && authorityRefusal?.owner === authorityOwner(activeSession.scope) && authorityRefusal.context === contextKey;
  const authorityRefused = (scope: Scope, context: string) => authorityRef.current?.owner === authorityOwner(scope) && authorityRef.current.context === context;
  const reportAuthorityRefusal = (scope: Scope, context: string, code: string) => {
    if (!current(scope) || scope.context !== context) return;
    const refusal = { owner: authorityOwner(scope), context, code };
    authorityRef.current = refusal; setAuthorityRefusal(refusal);
  };

  const doc = activeSession?.doc ?? null;
  const supportKey = `${contextKey}\n${doc ? canonical(doc) : ''}`;
  const supportGroups = supportSelection?.key === supportKey ? supportSelection.groups : [];
  const comparable = profileAvailable && checks?.key === contextKey ? checks : null;
  const incompleteTarget = !!doc && !isCurrentTargetResumeContext(doc.target_snapshot) && !isPrivateResumeContext(doc.target_snapshot);
  const outdated = incompleteTarget || (!!doc && !!comparable && (doc.base.profile_signature !== comparable.profile
    || doc.base.target_signature !== comparable.target || doc.base.source_signature !== comparable.source));
  const creating = activeSession?.phase === 'creating';
  const acceptedCreation = activeSession?.scope.creation;
  const canEdit = ownerReady && !!doc && !creating && !activeSession?.reloading;
  // Another tab may have replaced this editor's copy since it was written.
  const supplementKept = useCallback(() => supplementStored && !!session
    && readResumeSupplementDraft(session.scope.owner, session.scope.targetId)?.editor === editorRef.current, [session, supplementStored]);
  const askLeave = useCallback((action: 'close' | 'legacy' | 'master') => {
    if (assignmentDirty || supportDirty || (supplementDirty && !supplementKept()) || aiDirty || planDirty || (session && (isDirty(session) || session.saving))) { setLeave(action); return false; }
    exit(action); return true;
  }, [session, assignmentDirty, supportDirty, supplementDirty, supplementKept, aiDirty, planDirty, exit]);

  const activeScope = activeSession?.scope ?? null;
  useEffect(() => {
    if (!activeScope || !ownerReady || !profileAvailable || supplementMounted) return;
    // Reopening shows unsubmitted answers for review; restoring submits nothing.
    // A round still open in another tab stays there: this editor starts its own.
    const stored = readResumeSupplementDraft(activeScope.owner, activeScope.targetId);
    if (!stored) return;
    let active = true;
    const adopt = (draft: ResumeSupplementDraftSnapshot) => {
      if (!active) return;
      supplementInputRef.current = incomingProfileRef.current;
      setSupplementDraft(draft); setSupplementMounted(true); setSupplementOpen(true);
    };
    if (stored.closed || stored.editor === editorId()) adopt(stored.draft);
    // An editor that never closed but no longer holds its lock was in a tab that crashed or was killed.
    else void resumeSupplementEditorGone(stored.editor).then((gone) => {
      const again = active && gone && readResumeSupplementDraft(activeScope.owner, activeScope.targetId);
      if (again && again.editor === stored.editor && !again.closed) adopt(again.draft);
    });
    return () => { active = false; };
  }, [activeScope, ownerReady, profileAvailable, supplementMounted]);
  useEffect(() => {
    if (!isOpen) return;
    const editor = editorId();
    // Held while the editor is open; the browser releases it if the tab closes or crashes.
    let released = false; let release = () => { released = true; };
    if (typeof navigator !== 'undefined' && navigator.locks?.request) {
      void navigator.locks.request(resumeSupplementEditorLock(editor), () => released ? undefined
        : new Promise<void>((resolve) => { release = resolve; })).catch(() => {});
    }
    // Marks under the current scope's owner, which follows a same-owner generation change while open.
    const mark = (closed: boolean) => { const scope = scopeRef.current; if (scope) markResumeSupplementDraft(scope.owner, targetId, editor, closed); };
    const hide = () => mark(true);
    const show = (event: PageTransitionEvent) => { if (event.persisted) mark(false); };
    window.addEventListener('pagehide', hide); window.addEventListener('pageshow', show);
    // Closing or unmounting the editor makes its kept answers recoverable.
    return () => { window.removeEventListener('pagehide', hide); window.removeEventListener('pageshow', show); hide(); release(); };
  }, [isOpen, targetId]);
  const storeSupplement = (scope: Scope, snapshot: ResumeSupplementDraftSnapshot | null) => {
    if (!current(scope)) return;
    // Answers too large to keep leave the previous copy and the leave warning in place.
    if (!snapshot) { setSupplementStored(false); return; }
    const saved = snapshot.entryId === savedSupplementRef.current;
    setSupplementStored(writeResumeSupplementDraft(scope.owner, scope.targetId, editorId(), saved ? null : snapshot) && !saved);
  };
  const settleSupplement = (scope: Scope, entryId: string) => {
    if (!current(scope)) return;
    // Answers left unselected by a confirmed save are not kept.
    savedSupplementRef.current = entryId; writeResumeSupplementDraft(scope.owner, scope.targetId, editorId(), null); setSupplementStored(false);
  };
  // Discarding unsaved work at the leave prompt includes this editor's kept answers.
  const discardSupplement = () => {
    if (activeSession && current(activeSession.scope)) writeResumeSupplementDraft(activeSession.scope.owner, activeSession.scope.targetId, editorId(), null);
  };
  const signInOpen = useSignInOpen();
  const leaveRef = useRef(askLeave);
  useLayoutEffect(() => { leaveRef.current = askLeave; }, [askLeave]);
  useLayoutEffect(() => {
    if (!isOpen) return;
    onCloseRequestChange?.(() => leaveRef.current('close'));
    return () => onCloseRequestChange?.(null);
  }, [isOpen, onCloseRequestChange]);
  useEffect(() => {
    if (!isOpen) return;
    const previousFocus = document.activeElement as HTMLElement | null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    panelRef.current?.querySelector<HTMLButtonElement>('button')?.focus();
    const keydown = (event: KeyboardEvent) => {
      if (signInOpen.current) return;
      if (event.key === 'Escape') { event.preventDefault(); leaveRef.current('close'); return; }
      if (event.key !== 'Tab') return;
      const items = Array.from(panelRef.current?.querySelectorAll<HTMLElement>('button:not([disabled]), a[href], input:not([disabled]), textarea:not([disabled]), select:not([disabled]), summary') ?? [])
        .filter((item) => !item.closest('[hidden]') && (!item.closest('details:not([open])') || item.tagName === 'SUMMARY'));
      if (!items.length) return;
      if (event.shiftKey && document.activeElement === items[0]) { event.preventDefault(); items.at(-1)?.focus(); }
      else if (!event.shiftKey && document.activeElement === items.at(-1)) { event.preventDefault(); items[0].focus(); }
    };
    document.addEventListener('keydown', keydown);
    return () => { document.body.style.overflow = previousOverflow; document.removeEventListener('keydown', keydown); previousFocus?.focus(); };
  }, [isOpen, signInOpen]);

  const edit = (change: (draft: TargetResumeV1) => void, kind: 'manual' | 'target_order' = 'manual') => {
    if (!activeSession || !canEdit) return;
    update(activeSession.scope, (old) => {
      if (!old.doc) return old;
      const next = clone(old.doc); change(next);
      if (canonical(old.doc) === canonical(next)) return old;
      try {
        const provenance = old.provenanceError ? old.provenance : appendTargetResumeProvenance(old.provenance, old.doc, next, { kind });
        return { ...old, doc: next, provenance, editRevision: old.editRevision + 1, error: null };
      } catch {
        // Preserve every keystroke even when its record exceeds capacity.
        return { ...old, doc: next, provenanceError: true, editRevision: old.editRevision + 1, error: null };
      }
    });
  };
  const create = async () => {
    if (!sourceReady || !activeSession || !ownerReady || !comparable?.canCreate || activeSession.saving || activeSession.reloading || activeSession.conflict) return;
    const scope = scopeRef.current;
    if (!scope || scope !== activeSession.scope || !current(scope)) return;
    const creation = ++scope.creation;
    scope.historyGeneration += 1; scope.historyRequest += 1; scope.reads.get('history')?.abort(); scope.reads.get('version')?.abort();
    update(scope, (old) => ({ ...old, phase: 'creating', error: null, history: null, historyBusy: false, historyHasMore: false,
      selectedVersion: null, selectedRevision: null, versionBusy: false, versionError: false }));
    setLeave(null);
    try {
      const next = await createTargetResume(profileSnapshot, targetSnapshot, activeSession.doc?.id);
      if (!current(scope) || scope.creation !== creation) return;
      update(scope, (old) => ({ ...old, phase: 'doc', doc: next, provenance: null, provenanceError: false, editRevision: old.editRevision + 1, error: null }));
    } catch (error) {
      const reason = error instanceof Error && 'code' in error && error.code === 'document_too_large' ? 'too-large' : 'create';
      if (current(scope) && scope.creation === creation) update(scope, (old) => ({ ...old, phase: old.doc ? 'doc' : 'idle', error: reason }));
    }
  };
  const createReadiness = !profileAvailable || !ownerReady || activeSession?.saving || activeSession?.reloading || activeSession?.conflict
    ? 'blocked' : profileRefresh?.status === 'checking' || targetChecking || !comparable
      ? 'waiting' : !targetReady || !profileRefreshReady(profileRefresh) || !comparable.canCreate ? 'blocked' : 'ready';
  const createAction = useProfileAction<'create'>({
    isOpen: isOpen && !!activeSession, profile: acceptedProfile, profileAvailable,
    scopeKey: `${targetId}:${lifecycle}:${liveTargetKey}`, editRevision: activeSession?.editRevision ?? 0,
    refresh: profileRefresh, target: opportunity, targetRefresh, privateResume: privateTarget, privateResumeRefresh, readiness: createReadiness, execute: () => { void create(); },
  });
  const verifyPrivateSource = privateTarget && privateResumeRefresh ? async (owner: OwnerToken, signal?: AbortSignal): Promise<boolean> => {
    const scope = scopeRef.current;
    if (!scope || !current(scope) || signal?.aborted || targetMembershipReady === false) return false;
    const receipt = await privateResumeRefresh.checkForAction();
    return !!receipt && !signal?.aborted && current(scope) && scope.context === contextKey
      && receipt.owner.uid === owner.uid && receipt.owner.epoch === owner.epoch && receipt.owner.generation === owner.generation
      && isOwnerTokenValid(receipt.owner, owner.uid) && receipt.target.opportunity_id === targetId
      && receipt.key === liveTargetKey && privateResumeKey(receipt.target) === liveTargetKey;
  } : undefined;
  const persist = async (payload: TargetResumeV1, provenance: TargetResumeProvenance | null) => {
    if (!activeSession || activeSession.provenanceError || !ownerReady || activeSession.saving || activeSession.reloading || activeSession.conflict || activeSession.quota) return;
    const validation = validateTargetResume(payload);
    if (!validation.ok) { update(activeSession.scope, (old) => ({ ...old, error: 'invalid' })); return; }
    const { revision, editRevision } = activeSession;
    const scope = scopeRef.current;
    if (!scope || scope !== activeSession.scope || !current(scope)) return;
    const snapshot = clone(validation.value);
    const provenanceSnapshot = clone(provenance);
    update(scope, (old) => ({ ...old, saving: true, error: null }));
    try {
      if (verifyPrivateSource && !await verifyPrivateSource(scope.owner)) {
        update(scope, old => ({ ...old, saving: false, error: 'private-source' })); return;
      }
      if (!current(scope)) return;
      const result = await saveTargetResume(snapshot, revision, scope.owner, provenanceSnapshot);
      if (!current(scope)) return;
      if (result.status === 'saved' || result.status === 'unchanged') {
        scope.historyGeneration += 1; scope.historyRequest += 1; scope.reads.get('history')?.abort(); scope.reads.get('version')?.abort(); setLeave(null);
        update(scope, (old) => ({ ...old,
        doc: old.editRevision === editRevision ? clone(result.value.doc) : old.doc,
        provenance: old.editRevision === editRevision ? clone(result.value.provenance ?? null) : old.provenance,
        provenanceError: old.editRevision === editRevision ? false : old.provenanceError,
        phase: 'doc', revision: result.value.revision, savedJson: bundleKey(result.value.doc, result.value.provenance), saving: false,
        conflict: null, error: null, history: null, historyBusy: false, historyHasMore: false, versionBusy: false,
        selectedVersion: null, selectedRevision: null }));
      } else if (result.status === 'conflict') update(scope, (old) => ({ ...old, saving: false, conflict: result.current }));
      else if (result.status === 'quota') update(scope, (old) => ({ ...old, saving: false, quota: result.account }));
      else update(scope, (old) => ({ ...old, saving: false,
        error: result.status === 'missing' ? 'missing' : result.status === 'unavailable' || result.status === 'abandoned' ? 'unavailable' : 'save' }));
    } catch { update(scope, (old) => ({ ...old, saving: false, error: 'save' })); }
  };
  const reloadServer = async () => {
    if (!activeSession || !ownerReady || activeSession.saving || activeSession.reloading) return;
    const scope = scopeRef.current;
    if (!scope || scope !== activeSession.scope || !current(scope)) return;
    update(scope, (old) => ({ ...old, reloading: true, error: null }));
    try {
      const loaded = await loadTargetResume(targetId, scope.owner, { signal: beginRead(scope, 'current') });
      if (!loaded) { update(scope, (old) => ({ ...old, reloading: false, error: 'missing' })); return; }
      if (!current(scope)) return;
      scope.historyGeneration += 1; scope.historyRequest += 1; scope.reads.get('history')?.abort(); scope.reads.get('version')?.abort();
      update(scope, (old) => ({ ...old, phase: 'doc', doc: clone(loaded.doc), provenance: clone(loaded.provenance ?? null), provenanceError: false, revision: loaded.revision,
        savedJson: bundleKey(loaded.doc, loaded.provenance), editRevision: old.editRevision + 1, conflict: null, reloading: false,
        selectedVersion: null, selectedRevision: null, history: null, historyBusy: false, historyHasMore: false, versionBusy: false }));
    } catch { update(scope, (old) => ({ ...old, reloading: false, error: 'reload' })); }
  };
  const history = async (older = false) => {
    if (!activeSession || !ownerReady || activeSession.historyBusy) return;
    const scope = scopeRef.current;
    if (!scope || scope !== activeSession.scope || !current(scope)) return;
    const before = older ? activeSession.history?.at(-1)?.revision : undefined;
    if (older && (!before || !activeSession.historyHasMore)) return;
    if (!older) { scope.historyGeneration += 1; scope.reads.get('version')?.abort(); }
    const generation = scope.historyGeneration;
    const request = ++scope.historyListRequest;
    update(scope, (old) => ({ ...old, historyBusy: true, historyError: false,
      ...(!older ? { selectedRevision: null, selectedVersion: null, versionBusy: false, versionError: false } : {}) }));
    try {
      const versions = await loadTargetResumeHistory(targetId, scope.owner, before, { signal: beginRead(scope, 'history') });
      if (current(scope) && scope.historyGeneration === generation && scope.historyListRequest === request) update(scope, (old) => {
        const combined = older ? [...(old.history ?? []), ...versions] : versions;
        return { ...old, history: combined.filter((version, index) => combined.findIndex((item) => item.revision === version.revision) === index),
          historyBusy: false, historyHasMore: versions.length === 20 };
      });
    } catch {
      if (current(scope) && scope.historyGeneration === generation && scope.historyListRequest === request)
        update(scope, (old) => ({ ...old, historyBusy: false, historyError: true }));
    }
  };
  const selectVersion = async (revision: number) => {
    if (!activeSession || !ownerReady) return;
    const scope = scopeRef.current;
    if (!scope || scope !== activeSession.scope || !current(scope)) return;
    const request = ++scope.historyRequest;
    const generation = scope.historyGeneration;
    update(scope, (old) => ({ ...old, selectedRevision: revision, selectedVersion: null, versionBusy: true, versionError: false }));
    try {
      const loaded = await loadTargetResumeVersion(targetId, revision, scope.owner, { signal: beginRead(scope, 'version') });
      if (current(scope) && scope.historyRequest === request && scope.historyGeneration === generation) update(scope, (old) => ({ ...old, selectedVersion: loaded, versionBusy: false, versionError: !loaded }));
    } catch { if (current(scope) && scope.historyRequest === request && scope.historyGeneration === generation) update(scope, (old) => ({ ...old, versionBusy: false, versionError: true })); }
  };
  const labels: Record<string, string> = {
    name: copy('Full name', '姓名'), email: copy('Email', '邮箱'), phone: copy('Phone', '电话'), location: copy('Location', '地点'),
    url: copy('URL', '链接'), school: copy('School', '学校'), degree: copy('Degree', '学位'), field: copy('Field of study', '专业'),
    start: copy('Start date', '开始日期'), end: copy('End date', '结束日期'), title: copy('Title', '名称'), organization: copy('Organization', '组织'),
    authors: copy('Authors in exact order', '作者及准确顺序'), venue: copy('Journal / conference', '期刊／会议'), date: copy('Date', '日期'),
    publication_status: copy('Publication status', '发表状态'), doi: 'DOI', skill: copy('Skill', '技能'), other: copy('Detail', '内容'), experience: copy('Experience detail', '经历详情'),
  };
  const label = (line: TargetResumeLine) => line.label || labels[line.role] || copy('Detail', '内容');
  const sectionTitle = (section: TargetResumeV1['document']['sections'][number]) => section.heading || ({
    basics: copy('Contact and identity', '姓名与联系方式'), education: copy('Education', '教育'), activities: copy('Experience and projects', '经历与项目'),
    publications: copy('Publications', '论文与出版物'), skills: copy('Skills', '技能'), other: copy('Other', '其他'),
  })[section.kind];
  const renderPreview = (draft: TargetResumeV1, title: string) => <section aria-label={title} className="rounded-xl border border-indigo-100 bg-indigo-50/30 p-4">
    <h3 className="font-semibold">{title}</h3>
    {draft.document.sections.filter((section) => section.included).map((section) => <div key={section.id} className="mt-4">
      <h4 className="font-medium">{sectionTitle(section)}</h4>
      {section.blocks.filter((block) => block.included).map((block) => <dl key={block.id} className="mt-3 space-y-2">
        {block.lines.filter((line) => line.included).map((line) => <div key={line.id}>
          <dt className="text-xs text-gray-500">{label(line)}</dt>
          <dd className="whitespace-pre-wrap break-words text-sm">{line.text || copy('[Empty selected field]', '［已选字段为空］')}</dd>
        </div>)}
      </dl>)}
    </div>)}
  </section>;
  const savedAt = (value: string) => {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleString(locale === 'zh' ? 'zh-CN' : 'en-US', { dateStyle: 'medium', timeStyle: 'short' });
  };
  const recordKind = (kind: string, field: string) => kind === 'manual' ? copy('Manual edit', '手动修改')
    : kind === 'target_order' ? copy('Order suggested from the target', '按目标建议排序')
      : field === 'order' ? copy('Accepted AI order', '采用 AI 排序')
        : kind === 'plan' && field === 'included' ? copy('Accepted content choice', '采用选材安排')
          : kind === 'plan' ? copy('Accepted whole-draft compression', '采用整稿压缩') : copy('Accepted AI rewrite', '采用 AI 改写');
  const lineRecords = new Map<string, { kind: string; change: TargetResumeProvenance['events'][number]['changes'][number] }>();
  if (!activeSession?.provenanceError) for (const event of activeSession?.provenance?.events ?? []) {
    for (const change of event.changes) if (change.field === 'text' && change.line_id) lineRecords.set(change.line_id, { kind: event.kind, change });
  }
  const renderProvenance = (draft: TargetResumeV1, provenance: TargetResumeProvenance | null | undefined, title: string) => <details className="my-4 min-w-0 rounded-xl border p-3">
    <summary className="cursor-pointer font-medium">{title}</summary>
    <p className="mt-2 text-xs text-gray-600">{copy('Change records are for review. They do not certify factual accuracy.', '修改记录用于回看，不代表事实已审核。')}</p>
    {!provenance ? <p className="mt-2 text-sm">{copy('Change source unknown. This version has no saved operation record.', '来源未知：此版本没有保存修改记录。')}</p>
      : <ol className="mt-3 max-h-96 space-y-3 overflow-auto">{[...provenance.events].reverse().map(event => <li key={event.id} className="min-w-0 rounded-lg bg-gray-50 p-3">
        {event.changes.map((change, index) => {
          const section = draft.document.sections.find(item => item.id === change.section_id);
          const block = section?.blocks.find(item => item.id === change.block_id);
          const line = block?.lines.find(item => item.id === change.line_id);
          const location = line ? label(line) : block?.lines.find(item => item.role === 'title')?.text || (section ? sectionTitle(section) : copy('Whole draft', '全文'));
          const orderItems = block ? block.lines.map(item => ({ id: item.id, name: label(item) }))
            : section ? section.blocks.map((item, i) => ({ id: item.id, name: item.lines.find(line => line.role === 'title')?.text || `${copy('Content block', '内容块')} ${i + 1}` }))
              : draft.document.sections.map(item => ({ id: item.id, name: sectionTitle(item) }));
          const orderNames = new Map(orderItems.map((item, i) => [item.id, orderItems.filter(other => other.name === item.name).length > 1 ? `${item.name} (${i + 1})` : item.name]));
          const value = (item: typeof change.before) => typeof item === 'boolean' ? item ? copy('Included', '选用') : copy('Not selected', '暂不选用')
            : Array.isArray(item) ? item.map(id => orderNames.get(id) ?? copy('Unavailable item', '无法读取的条目')).join(' → ') : item;
          return <div key={index} className="min-w-0 space-y-2 border-b py-2 last:border-0">
            <p className="text-sm font-medium">{recordKind(event.kind, change.field)} · {location}</p>
            <p className="whitespace-pre-wrap break-words text-xs">{copy('Before', '修改前')}: {value(change.before)}</p>
            <p className="whitespace-pre-wrap break-words text-xs">{copy('After', '修改后')}: {value(change.after)}</p>
            {change.reason && <p className="whitespace-pre-wrap break-words text-sm">{copy('Reason', '理由')}: {change.reason}</p>}
            {event.kind === 'plan' && change.target_evidence.length > 0 && <p className="text-xs font-medium">{copy('AI-linked text from the opportunity', 'AI 关联的机会原文')}</p>}
            {change.target_evidence.map((quote, i) => <p key={`target-${i}`} className="whitespace-pre-wrap break-words text-xs">{targetResumeEvidenceLabel(quote, locale)}: {quote.quote}</p>)}
            {event.kind === 'plan' && change.source_evidence.length > 0 && <p className="text-xs font-medium">{copy('Student original', '学生原文')}</p>}
            {change.source_evidence.map((quote, i) => <p key={`source-${i}`} className="whitespace-pre-wrap break-words text-xs">{copy('Source citation', '原文引用')}: {quote.quote}</p>)}
            {change.check && <p className="break-words text-xs text-gray-600">{copy('Recorded check version', '记录的检查版本')}: {change.check.version}</p>}
            {!change.check && change.field === 'text' && event.kind !== 'manual' && <p className="text-xs text-gray-600">{copy('Check version unknown.', '检查版本未知。')}</p>}
          </div>;
        })}
        {(event.kind === 'ai_rewrite' || event.kind === 'plan') && (event.generation ? <details className="mt-2 text-xs text-gray-600">
          <summary className="cursor-pointer">{copy('Generation details', '生成记录')}</summary>
          <p className="mt-1 break-all">{copy('Configuration ID', '配置标识')}: {event.generation.version}</p>
          <p className="break-all">{copy('Pipeline version', '生成规则版本')}: {event.generation.pipeline_version}</p>
          <p className="break-all">{copy('Source draft signature', '生成前文稿签名')}: {event.generation.document_signature}</p>
          <p className="break-all">{copy('Request IDs', '请求标识')}: {event.generation.request_ids.join(', ')}</p>
        </details> : <p className="mt-2 text-xs text-gray-600">{copy('Generation configuration: unknown', '生成配置：未知')}</p>)}
      </li>)}</ol>}
  </details>;
  // A deleted or missing import fails every later source check, so say so instead of asking for a retry.
  const privateGone = !!privateResumeRefresh && (!(targetMembershipReady ?? targetReady) || privateResumeRefresh.status === 'missing');
  const errors = {
    'too-large': copy('The complete résumé and opportunity text exceed the draft limit. Nothing was truncated or saved.', '完整简历和机会原文超过文稿容量，内容未截断，也未保存。'),
    'private-source': privateGone ? copy('Saving and export are unavailable for a deleted import.', '已删除的导入无法保存或导出文稿。')
      : copy('The private source changed or could not be checked. Your edits are kept; review the source and save again.', '私有来源已变更或暂时无法核对。编辑仍保留，请核对来源后重新保存。'),
    provenance: copy('The suggestion was not applied because its change record could not be saved. Your existing draft and records are kept; you can still edit and save them.', '建议未应用：修改记录无法保存。原有文稿和记录均保留，仍可编辑和保存。'),
    checking: copy('A profile or target check started. The unfinished draft was discarded; your existing edits are kept.', '已开始核对资料或目标，未完成的生成已作废，原有编辑仍保留。'),
    create: copy('Could not create a draft from confirmed materials. Review the master résumé and try again. Your existing work remains here.', '无法从已确认材料创建文稿，请核对母版后重试。原有编辑仍保留。'),
    invalid: copy('This draft cannot be saved yet. Check its structure and size limits. Your complete input is still here.', '此文稿暂不能保存，请检查结构与篇幅限制。输入全文仍保留。'),
    timeout: copy('Reading the saved résumé took too long. Nothing was replaced; try reading it again.', '读取已保存简历超时，未替换任何内容，请重试读取。'),
    save: copy('The save was not confirmed. Your local edits remain here; retry saving.', '保存尚未确认。本地编辑仍保留，请重试保存。'),
    missing: copy('The saved document is unavailable. Your local edits have not been replaced.', '已保存文稿暂不可用，本地编辑未被替换。'),
    unavailable: copy('Cloud saving is unavailable for this session. Your local edits remain here.', '本次会话暂不能保存到云端，本地编辑仍保留。'),
    reload: copy('The server version could not be read. Your local edits remain here; retry loading.', '无法读取服务器版本，本地编辑仍保留，请重试读取。'),
    context: copy('Your profile or target changed while creating the draft. The late result was discarded; create again from the current materials.', '创建时资料或目标已变更，迟到结果已作废，请使用当前材料重新创建。'),
  };
  if (!isOpen) return null;
  return <div role="dialog" aria-modal="true" aria-labelledby={`${domId}-title`} className="fixed inset-0 z-[55] flex sm:items-center sm:justify-center">
    <div className="absolute inset-0 bg-gray-900/60" aria-hidden="true" onClick={() => askLeave('close')} />
    <div ref={panelRef} className="relative flex h-full w-full flex-col overflow-hidden bg-white shadow-xl sm:mx-4 sm:h-auto sm:max-h-[92vh] sm:max-w-6xl sm:rounded-2xl">
      <header className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-3 border-b p-4 sm:flex sm:justify-between sm:px-6">
        <div className="min-w-0"><h2 id={`${domId}-title`} className="text-lg font-bold">{copy('Target résumé', '目标简历')}</h2><p className="mt-1 break-words text-sm text-gray-600">{target.title}</p></div>
        <div className="contents sm:ml-3 sm:flex sm:shrink-0 sm:items-start sm:gap-2">
          <button type="button" className={`${button} col-start-1 row-start-2 justify-self-start`} disabled={!ownerReady || (!profileAvailable && !supplementMounted)} aria-expanded={supplementOpen} aria-controls={`${domId}-supplement`}
            onClick={() => {
              if (!supplementMounted) {
                supplementInputRef.current = incomingProfileKey;
                const stored = activeSession && readResumeSupplementDraft(activeSession.scope.owner, activeSession.scope.targetId);
                setSupplementDraft(stored && (stored.closed || stored.editor === editorId()) ? stored.draft : null);
              }
              setSupplementMounted(true); setSupplementOpen((old) => !old);
            }}>
            {copy('Add experience details', '补充经历')}
          </button>
          <button type="button" className={`${button} col-start-2 row-start-1`} onClick={() => askLeave('close')} aria-label={copy('Close target résumé', '关闭目标简历')}>×</button>
        </div>
      </header>
      {privateResumeRefresh && <PrivateResumeStatus state={privateResumeRefresh} available={targetMembershipReady ?? targetReady} draft={!!doc} />}
      <ProfileRefreshBanner locale={locale} refresh={profileRefresh} targetRefresh={targetRefresh} targetReady={privateTarget ? true : targetMembershipReady ?? targetReady} profileAvailable={profileAvailable} onBeforeReview={() => { askLeave('master'); return false; }} />
        {leave && <div role="alert" className="mx-4 my-2 max-h-[35vh] shrink-0 overflow-y-auto rounded-xl border border-amber-300 bg-amber-50 p-3">
          <p>{leave === 'rebuild'
            ? copy('Create a new draft from your current master? Existing edits will not carry over. Your latest 20 saved versions remain in history; any unsaved target edits will be replaced. Your answers in the side panel stay here.', '要根据当前母版创建新稿吗？原有手改不会自动带入；最近 20 个已保存版本仍在历史中，未保存的目标稿编辑将被替换。侧栏答案会保留。')
            : copy('You have unsaved edits, suggestions or answers. Keep editing, or discard them to leave. A save already in progress may still finish.', '有未保存的编辑、建议或答案。可以继续编辑，或放弃后离开；已经发出的保存仍可能完成。')}</p>
          <div className="mt-2 flex flex-wrap gap-2"><button type="button" className={button} onClick={() => { createAction.cancel(); setLeave(null); }}>{copy('Keep editing', '继续编辑')}</button>
            <button type="button" className={button} disabled={leave === 'rebuild' && (createAction.busy || !sourceReady || !comparable?.canCreate || activeSession?.saving || activeSession?.reloading || !!activeSession?.conflict)} onClick={() => { if (leave === 'rebuild') createAction.request('create'); else { discardSupplement(); exit(leave); } }}>{leave === 'rebuild' ? copy('Create new draft', '创建新稿') : copy('Discard unsaved edits and continue', '放弃未保存编辑并继续')}</button></div>
        </div>}
      <div className={`min-h-0 overflow-y-auto p-4 sm:p-6 ${supplementOpen ? 'lg:grid lg:grid-cols-[minmax(0,1fr)_22rem] lg:items-start lg:gap-6' : ''}`}>
        {supplementMounted && activeSession && <aside id={`${domId}-supplement`} hidden={!supplementOpen}
          className="mb-5 min-w-0 rounded-xl border bg-gray-50 p-4 lg:order-2 lg:sticky lg:top-0 lg:mb-0 lg:max-h-[calc(92vh-10rem)] lg:overflow-y-auto">
          <ResumeExperienceAssignmentPanel key={`assignment:${activeSession.scope.owner.uid}:${activeSession.scope.owner.epoch}:${activeSession.scope.owner.generation}`}
            owner={activeSession.scope.owner} targetKey={targetKey} profileAvailable={profileAvailable}
            onDirtyChange={(value) => { if (current(activeSession.scope)) setAssignmentDirty(value); }}
            onAcceptedProfile={(view, againstView) => {
              if (profileAvailableRef.current && current(activeSession.scope)
                && activeSession.scope.creation === acceptedCreation && isOwnerTokenValid(view.token, view.token.uid)
                && view.token.uid === activeSession.scope.owner.uid && view.token.epoch === activeSession.scope.owner.epoch
                && view.token.generation === activeSession.scope.owner.generation
                && isOwnerTokenValid(againstView.token, againstView.token.uid)
                && (supplementInputRef.current === incomingProfileRef.current
                  || canonical(againstView.renderedProfile) === incomingProfileRef.current)) {
                setSupplementProfile({ view, inputKey: incomingProfileRef.current });
              }
            }} />
          <ResumeSupplementPanel key={`${activeSession.scope.owner.uid}:${activeSession.scope.owner.epoch}:${activeSession.scope.owner.generation}`}
            owner={activeSession.scope.owner} targetKey={targetKey} profileAvailable={profileAvailable}
            opportunityId={activeSession.scope.targetId} initialDraft={supplementDraft}
            onDraftSnapshotChange={(snapshot) => storeSupplement(activeSession.scope, snapshot)}
            onDraftSaved={(entryId) => settleSupplement(activeSession.scope, entryId)}
            onDirtyChange={(value) => { if (current(activeSession.scope)) setSupplementDirty(value); }}
            onOpenProfile={() => askLeave('master')}
            onAcceptedProfile={(view, againstView) => {
              if (profileAvailableRef.current && current(activeSession.scope)
                && activeSession.scope.creation === acceptedCreation && isOwnerTokenValid(view.token, view.token.uid)
                && view.token.uid === activeSession.scope.owner.uid && view.token.epoch === activeSession.scope.owner.epoch
                && view.token.generation === activeSession.scope.owner.generation
                && isOwnerTokenValid(againstView.token, againstView.token.uid)
                && (supplementInputRef.current === incomingProfileRef.current
                  || canonical(againstView.renderedProfile) === incomingProfileRef.current)) {
                setSupplementProfile({ view, inputKey: incomingProfileRef.current });
              }
            }} />
        </aside>}
        <div className="min-w-0 lg:order-1">
        <p className="mb-2 text-sm font-medium">{copy('Uses only confirmed items linked to your master résumé.', '只使用母版中已确认并关联的内容。')}</p>
        {doc && <details className="mb-3 rounded-lg border p-3" data-testid="target-resume-direction"><summary className="cursor-pointer text-sm font-medium">{copy('Research interests — direction, not a claim of ability', '研究兴趣：用于确定方向，不代表已有能力')}</summary>
          <p className="mt-2 whitespace-pre-wrap break-words text-sm">{doc.base_snapshot.research_interests === undefined
            ? copy('This older draft does not contain research interests. Create a new draft from your current profile to include them.', '这份旧稿未包含研究兴趣。需要使用当前兴趣时，请根据当前资料创建新稿。')
            : doc.base_snapshot.research_interests || copy('No research interests were provided for this draft.', '这份稿件的资料中没有填写研究兴趣。')}</p>
        </details>}

        <p className="text-sm text-gray-600">{privateTarget ? copy('Select and edit your résumé, add confirmed details, then save or export. AI adaptation for private imports is not available yet.', '选择和修改简历、补充确认过的经历，再保存或导出。私有机会的 AI 适配尚未接通。') : copy('Choose and edit content for this opportunity. Review AI suggestions before applying them, then export the current draft.', '选择并编辑适合该机会的内容。AI 建议经核对后再应用，再导出当前稿。')}</p>
        {(!activeSession || activeSession.phase === 'loading') && <p role="status" className="mt-4">{copy('Loading saved target résumé…', '正在读取已保存的目标简历…')}</p>}
        {activeSession?.phase === 'load-error' && <div role="alert" className="mt-4 rounded-xl bg-red-50 p-4 text-sm text-red-800">
          <p>{activeSession.error === 'timeout' ? copy('Reading the saved résumé took too long. Nothing was replaced; try reading it again.', '读取已保存简历超时，未替换任何内容，请重试读取。') : copy('The saved résumé could not be read. Nothing has been replaced, and creating a new draft is paused.', '无法读取已保存简历，未替换任何内容，暂不创建新稿。')}</p>
          <button type="button" className={`${button} mt-2`} onClick={() => setLifecycle((old) => old + 1)}>{copy('Retry reading saved résumé', '重试读取已保存简历')}</button>
        </div>}
        {createAction.busy && <p role="status" className="mt-3 text-sm">{copy(targetRefresh || privateResumeRefresh ? 'Checking current profile and opportunity before creating the draft…' : 'Checking current profile before creating the draft…', targetRefresh || privateResumeRefresh ? '创建文稿前正在核对最新资料及机会…' : '创建文稿前正在核对最新资料…')}</p>}
        {createAction.error && <p role="alert" className="mt-3 text-sm text-amber-800">{createAction.error === 'changed' ? copy('Your draft or target changed during the check. Your edits are kept; choose the action again when ready.', '核对期间文稿或目标已变更。编辑仍保留，请准备好后重新选择操作。') : copy(targetRefresh || privateResumeRefresh ? 'Your profile or opportunity could not be verified. Your draft is kept; retry the check before creating a new draft.' : 'Current profile could not be verified. Your draft is kept; retry the profile check before creating a new draft.', targetRefresh || privateResumeRefresh ? '未能核对当前资料或机会。文稿仍保留，请重试核对后再创建新稿。' : '未能核对当前资料。文稿仍保留，请重试资料核对后再创建新稿。')}</p>}
        {activeSession?.error && activeSession.phase !== 'load-error' && <p role="alert" className="mt-4 rounded-xl bg-amber-50 p-3 text-sm text-amber-900">{errors[activeSession.error]}</p>}
        {doc && <>
          {!comparable && <p role="status" className="mt-3 text-sm text-amber-800">{copy('Current source comparison is unavailable or still loading. This draft keeps its original source snapshots.', '当前来源对比尚未完成或不可用，此稿仍保留原始来源快照。')}</p>}
          {incompleteTarget && <p role="status" className="mt-3 rounded-xl bg-amber-50 p-3 text-sm text-amber-900">{copy('This older draft did not save all opportunity requirements. You can still edit, save and export it. Rebuild to use AI with the current requirements.', '旧稿未保存完整机会要求，仍可编辑、保存和导出。请重新创建后，再用 AI 按当前要求修改。')}</p>}
          {outdated && !incompleteTarget && <p role="status" className="mt-3 rounded-xl bg-amber-50 p-3 text-sm text-amber-900">{copy('This draft was created from different profile or target materials. Your edits and original source remain intact; they were not rebound to the current profile.', '此稿基于不同版本的资料或目标。编辑与原始来源均已保留，没有改绑到当前资料。')}</p>}
          <details className="mt-4 rounded-xl border p-3"><summary className="cursor-pointer font-medium">{copy('Target requirements and original materials', '目标要求与原始材料')}</summary>
            <p className="mt-2 font-medium">{doc.target_snapshot.title}{doc.target_snapshot.organization && ` · ${doc.target_snapshot.organization}`}</p>
            <p className="mt-2 whitespace-pre-wrap break-words text-sm">{doc.target_snapshot.description}</p>
            <ul className="mt-2 list-inside list-disc text-sm">{doc.target_snapshot.requirements.map((requirement, index) => <li key={index} className="whitespace-pre-wrap break-words">{requirement}</li>)}</ul>
            {doc.target_snapshot.source_url && <p className="mt-2 break-all text-xs text-gray-500">{copy('Source', '来源')}: {doc.target_snapshot.source_url}</p>}
            {isPrivateResumeContext(doc.target_snapshot) && <p className="mt-2 text-sm text-amber-800">{copy('Private import — not independently verified. Saved source version:', '私有导入，未经独立核实。保存的来源版本：')} {doc.target_snapshot.private_source.revision}</p>}
            <TargetResumeCriteria target={doc.target_snapshot} locale={locale} />
            <details className="mt-3"><summary className="cursor-pointer text-sm">{copy('Complete original résumé text', '原始简历全文')}</summary><pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-words font-sans text-sm">{doc.base_snapshot.resume_text || copy('No imported résumé text; this draft uses confirmed master fields.', '没有导入的简历原文，此稿使用已确认母版字段。')}</pre></details>
          </details>
        </>}
        {activeSession && activeSession.phase !== 'loading' && activeSession.phase !== 'load-error' && <div className="mt-4 flex flex-wrap items-center gap-3">
          <button type="button" className={`${button} bg-indigo-600 text-white`} disabled={createAction.busy || !sourceReady || !ownerReady || !comparable?.canCreate || creating || activeSession.saving || activeSession.reloading || !!activeSession.conflict}
            onClick={() => { if (doc) setLeave('rebuild'); else createAction.request('create'); }}>{creating ? copy('Creating draft…', '正在创建文稿…') : doc ? copy('Rebuild from current confirmed master', '从当前已确认母版重新创建') : copy('Create from confirmed master', '从已确认母版创建')}</button>
          {profileAvailable && !comparable?.canCreate && ((dirty || (supplementDirty && !supplementStored))
            ? <p className="text-sm text-amber-800">{copy('Save this draft or close it before opening the master résumé, so your local edits are not lost.', '请先保存或关闭此稿，再打开简历母版，以免丢失本地编辑。')}</p>
            : <Link href="/#resume-master" className="text-sm text-indigo-700 underline"
              // Checked on use: another tab may have replaced this editor's copy since the last render.
              onClick={(event) => { if (supplementDirty && !supplementKept()) { event.preventDefault(); setLeave('master'); } }}>{copy('Confirm your master résumé first', '先确认简历母版')}</Link>)}
        </div>}
        {doc && activeSession && <>
          <div className="my-4 flex flex-wrap items-center gap-3">
            <button type="button" className={button} disabled={!canEdit} onClick={() => {
              try { const ordered = suggestTargetResumeOrder(doc); edit((next) => { next.document = ordered.document; }, 'target_order'); }
              catch { update(activeSession.scope, (old) => ({ ...old, error: 'invalid' })); }
            }}>{copy('Suggest order of whole blocks', '建议完整内容块的顺序')}</button>
          </div>
          {activeSession.provenanceError && <div role="alert" className="my-4 rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm">
            <p>{copy('Your full draft is kept, but its change record could not be recorded. Saving and AI changes are paused. You can export the draft, or discard local changes and load the saved version.', '全文仍保留，但本次修改记录无法保存。保存和 AI 修改已暂停。可先导出，或放弃本地修改并载入已保存版本。')}</p>
            <button type="button" className={`${button} mt-2`} disabled={activeSession.reloading || activeSession.saving || !ownerReady} onClick={() => void reloadServer()}>{copy('Discard local changes and reload saved version', '放弃本地修改并重新载入已保存版本')}</button>
          </div>}
          {activeSession.quota && <p role="alert" className="my-4 rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm">{translate(locale, `tailor.fullTarget.${activeSession.quota === 'guest' ? 'quotaGuest' : activeSession.quota === 'member' ? 'quotaMember' : 'quotaUnknown'}`, {
            limit: TARGET_RESUME_SAVED_TARGET_LIMITS[activeSession.quota === 'guest' ? 'guest' : 'member'],
            guestLimit: TARGET_RESUME_SAVED_TARGET_LIMITS.guest, memberLimit: TARGET_RESUME_SAVED_TARGET_LIMITS.member })}</p>}
          {activeSession.conflict && <div role="alert" className="my-4 rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm">
            <p>{copy('A newer server version exists. Your local edits are preserved and have not overwritten it. Loading the server version will discard your local edits.', '服务器已有更新版本。本地编辑仍保留，未覆盖服务器；载入服务器版本会放弃本地编辑。')}</p>
            <button type="button" className={`${button} mt-2`} disabled={activeSession.reloading || activeSession.saving || !ownerReady} onClick={() => void reloadServer()}>{copy('Discard local edits and load server version', '放弃本地编辑并载入服务器版本')}</button>
          </div>}
          {!activeSession.provenanceError && renderProvenance(doc, activeSession.provenance, copy('Change records', '修改记录'))}
          <TargetResumeExportPanel key={`export:${activeSession.scope.owner.uid}:${activeSession.scope.owner.epoch}:${activeSession.scope.owner.generation}:${doc.id}`}
            draft={doc} owner={activeSession.scope.owner} contextKey={contextKey} enabled={canEdit && (profileRefreshReady(profileRefresh) || !profileAvailable)}
            unsaved={dirty} outdated={outdated} profileAvailable={profileAvailable} verifySource={verifyPrivateSource} sourceGone={privateGone} />
          {authorityBlocked && <p role="alert" className="my-3 rounded-xl bg-amber-50 p-3 text-sm text-amber-900">{copy('This opportunity could not be used for AI adaptation. Both AI tools are paused for these materials. Your draft can still be edited, saved and exported. Close and reopen to check the current opportunity.', '当前机会无法用于 AI 调整，本次材料的选材和改写均已暂停。文稿仍可手改、保存和导出，请关闭后重新打开，核对最新机会。')}</p>}
          {!privateTarget && <><TargetResumeSupportPanel key={supportKey} draft={doc} groups={supportGroups}
            enabled={sourceReady && canEdit && !!comparable && !outdated && !activeSession.conflict && !authorityBlocked && !activeSession.provenanceError}
            onChange={groups=>setSupportSelection({key:supportKey,groups})} onDirtyChange={setSupportDirty}/>
          <TargetResumePlanPanel supportGroups={supportGroups} key={`plan:${activeSession.scope.owner.uid}:${activeSession.scope.owner.epoch}:${activeSession.scope.owner.generation}:${doc.id}`}
            draft={doc} owner={activeSession.scope.owner} contextKey={contextKey}
            profile={acceptedProfile} profileAvailable={profileAvailable} profileRefresh={profileRefresh} target={opportunity} targetRefresh={targetRefresh}
            readiness={authorityBlocked || activeSession.provenanceError ? 'blocked' : createReadiness === 'waiting' ? 'waiting' : !canEdit || outdated || activeSession.conflict ? 'blocked' : createReadiness}
            currentContext={comparable ? { profile_signature: comparable.profile, source_signature: comparable.source, target_signature: comparable.target } : null}
            enabled={sourceReady && canEdit && !!comparable && !outdated && !activeSession.conflict && !authorityBlocked && !activeSession.provenanceError}
            onDirtyChange={(value) => { if (current(activeSession.scope)) setPlanDirty(value); }}
            onAuthorityRefusal={(code) => reportAuthorityRefusal(activeSession.scope, contextKey, code)}
            onApply={(expectedCanonical, next, action) => {
              if (activeSession.provenanceError || !action || authorityRefused(activeSession.scope, contextKey) || !sourceReady || activeSession.scope.creation !== acceptedCreation || !canEdit || !comparable || outdated || activeSession.conflict || !current(activeSession.scope)) return;
              const checked = validateTargetResume(next);
              if (!checked.ok) return;
              update(activeSession.scope, (old) => {
                if (!old.doc || old.provenanceError || canonical(old.doc) !== expectedCanonical || old.scope.context !== contextKey) return old;
                try {
                  const provenance = appendTargetResumeProvenance(old.provenance, old.doc, checked.value, action);
                  return { ...old, doc: clone(checked.value), provenance, editRevision: old.editRevision + 1, error: null };
                } catch { return { ...old, error: 'provenance' }; }
              });
            }} />
          <TargetResumeAiPanel supportGroups={supportGroups} key={`${activeSession.scope.owner.uid}:${activeSession.scope.owner.epoch}:${activeSession.scope.owner.generation}:${doc.id}`}
            draft={doc} owner={activeSession.scope.owner} contextKey={contextKey}
            profile={acceptedProfile} profileAvailable={profileAvailable} profileRefresh={profileRefresh} target={opportunity} targetRefresh={targetRefresh}
            readiness={authorityBlocked || activeSession.provenanceError ? 'blocked' : createReadiness === 'waiting' ? 'waiting' : !canEdit || outdated || activeSession.conflict ? 'blocked' : createReadiness}
            currentContext={comparable ? { profile_signature: comparable.profile, source_signature: comparable.source, target_signature: comparable.target } : null}
            enabled={sourceReady && canEdit && !!comparable && !outdated && !activeSession.conflict && !authorityBlocked && !activeSession.provenanceError}
            onDirtyChange={(value) => { if (current(activeSession.scope)) setAiDirty(value); }}
            onAuthorityRefusal={(code) => reportAuthorityRefusal(activeSession.scope, contextKey, code)}
            onApply={(expectedCanonical, next, action) => {
              if (activeSession.provenanceError || !action || authorityRefused(activeSession.scope, contextKey) || !sourceReady || activeSession.scope.creation !== acceptedCreation || !canEdit || !comparable || outdated || activeSession.conflict || !current(activeSession.scope)) return;
              const checked = validateTargetResume(next);
              if (!checked.ok) return;
              update(activeSession.scope, (old) => {
                if (!old.doc || old.provenanceError || canonical(old.doc) !== expectedCanonical || old.scope.context !== contextKey) return old;
                try {
                  const provenance = appendTargetResumeProvenance(old.provenance, old.doc, checked.value, action);
                  return { ...old, doc: clone(checked.value), provenance, editRevision: old.editRevision + 1, error: null };
                } catch { return { ...old, error: 'provenance' }; }
              });
            }} />
          </>}
          <div className="space-y-4">
            {doc.document.sections.map((section, sectionIndex) => <fieldset key={section.id} className="min-w-0 rounded-xl border p-3" disabled={!canEdit}>
              <legend className="px-1 font-semibold">{sectionTitle(section)}</legend>
              <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={section.included} onChange={(event) => edit((next) => { next.document.sections[sectionIndex].included = event.target.checked; })} />{copy('Include this section', '选用此章节')}</label>
              {section.blocks.map((block, blockIndex) => <div key={block.id} data-testid={`target-block-${block.id}`} className="mt-3 min-w-0 rounded-xl bg-gray-50 p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <label className="mr-auto flex items-center gap-2 text-sm"><input type="checkbox" checked={block.included} onChange={(event) => edit((next) => { next.document.sections[sectionIndex].blocks[blockIndex].included = event.target.checked; })} />{copy('Include whole block', '选用完整内容块')} {blockIndex + 1}</label>
                  {[-1, 1].map((direction) => <button key={direction} type="button" className={button} disabled={!canEdit || blockIndex + direction < 0 || blockIndex + direction >= section.blocks.length}
                    aria-label={`${direction < 0 ? copy('Move block up', '上移内容块') : copy('Move block down', '下移内容块')} ${blockIndex + 1} ${sectionTitle(section)}`}
                    onClick={() => edit((next) => { const blocks = next.document.sections[sectionIndex].blocks; [blocks[blockIndex], blocks[blockIndex + direction]] = [blocks[blockIndex + direction], blocks[blockIndex]]; })}>{direction < 0 ? copy('Move up', '上移') : copy('Move down', '下移')}</button>)}
                </div>
                {block.lines.map((line, lineIndex) => {
                  const inputId = `${domId}-${line.id}`;
                  const record = lineRecords.get(line.id);
                  // Wording an AI step wrote before full-target-v6 (an earlier suggestion or a plan
                  // compression) had no faithfulness review; the student applied it, so it stays, said so.
                  // A changed line with no record at all (a draft saved before change records, or one
                  // whose record could not be kept) may hold such wording too, and nothing says it does not.
                  const changed = line.text !== line.original;
                  const unrecorded = changed && !record;
                  const unreviewedAi = unrecorded || (!!record && record.kind !== 'manual' && changed
                    && record.change.check?.pipeline_version !== FULL_TARGET_AI_VERSION);
                  return <div key={line.id} className="mt-3 min-w-0 rounded-xl border bg-white p-3">
                    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={line.included} onChange={(event) => edit((next) => { next.document.sections[sectionIndex].blocks[blockIndex].lines[lineIndex].included = event.target.checked; })} />{copy('Include field', '选用字段')}: {label(line)}</label>
                    <div className="mt-3 grid min-w-0 gap-3 md:grid-cols-2">
                      <div className="min-w-0"><p className="text-xs font-medium text-gray-500">{copy('Confirmed original', '已确认原文')}</p><p className="mt-1 whitespace-pre-wrap break-words text-sm">{line.original}</p></div>
                      <div className="min-w-0"><label htmlFor={inputId} className="text-xs font-medium text-gray-500">{copy('Edit', '编辑')} {label(line)}</label><textarea id={inputId} value={line.text} rows={4} className="mt-1 w-full rounded-lg border p-2 text-sm"
                        onChange={(event) => edit((next) => { next.document.sections[sectionIndex].blocks[blockIndex].lines[lineIndex].text = event.target.value; })} /></div>
                    </div>
                    <p className="mt-2 text-xs text-gray-500">{line.text === line.original ? copy('Kept exactly from the confirmed source.', '与已确认来源完全一致。') : copy('Edited from the confirmed source. Check the original and target requirements; this wording has not been fully fact-checked.', '已修改。请对照原文和目标要求核对；此表述尚未完成事实核查。')}</p>
                    {record && <p className="mt-2 text-xs text-gray-600">{recordKind(record.kind, 'text')}. {record.kind === 'manual'
                      ? copy('Earlier AI checks do not cover this manual wording.', '之前的 AI 检查不适用于当前手改表述。')
                      : record.change.check ? copy('This rewrite and its sources are recorded.', '已记录本次改写及依据。') : copy('The source check for this wording is unknown.', '此表述的来源核查情况未知。')}</p>}
                    {unreviewedAi && <p className="mt-2 text-xs text-amber-800" data-testid="target-line-unreviewed">{unrecorded
                      ? copy('Not fact-checked: no change record says who wrote this wording. It may hold wording an earlier version of the AI wrote before rewrites were reviewed. Compare it with the confirmed original, or restore the original.', '未经事实核对：没有修改记录说明这段表述由谁写出，其中可能有改写尚未经过核对时由旧版 AI 写出的表述。请对照已确认原文，或恢复原文。')
                      : copy('Not fact-checked: an earlier version of the AI wrote this before rewrites were reviewed. Compare it with the confirmed original, or restore the original.', '未经事实核对：这是改写尚未经过核对时由旧版 AI 写出的表述。请对照已确认原文，或恢复原文。')}</p>}
                    <button type="button" className={`${button} mt-2`} disabled={!canEdit || line.text === line.original} aria-label={`${copy('Restore original', '恢复原文')} ${label(line)}`}
                      onClick={() => edit((next) => { next.document.sections[sectionIndex].blocks[blockIndex].lines[lineIndex].text = line.original; })}>{copy('Restore original', '恢复原文')}</button>
                  </div>;
                })}
              </div>)}
            </fieldset>)}
          </div>
          <div className="mt-6">{renderPreview(doc, copy('Current target draft preview', '当前目标文稿预览'))}</div>
          <details className="mt-6 rounded-xl border p-3"><summary className="cursor-pointer font-medium">{copy('Version history', '版本历史')}</summary>
            <p className="mt-2 text-xs text-gray-600">{copy('Load 20 version summaries at a time, then view a selected document. Restoring creates a new saved version; older versions remain unchanged.', '每次读取 20 个版本摘要，再按需查看具体文稿。恢复时另存为新版本，不修改旧版本。')}</p>
            <button type="button" className={`${button} mt-2`} disabled={!ownerReady || activeSession.historyBusy} onClick={() => void history()}>{activeSession.historyBusy ? copy('Loading history…', '正在读取历史…') : copy('Load latest 20 versions', '读取最近 20 个版本')}</button>
            {activeSession.historyError && <p role="alert" className="mt-2 text-sm text-red-700">{copy('History could not be read. Your current draft is unchanged; retry loading.', '无法读取历史版本，当前文稿未变，请重试。')}</p>}
            {activeSession.history?.length === 0 && <p className="mt-2 text-sm">{copy('No saved history yet.', '暂无已保存历史。')}</p>}
            <div className="mt-3 flex flex-wrap gap-2">{activeSession.history?.map((version) => <button type="button" key={version.revision} className={button} aria-pressed={activeSession.selectedRevision === version.revision} disabled={!ownerReady}
              onClick={() => void selectVersion(version.revision)}>{copy('View version', '查看版本')} {version.revision} · {savedAt(version.updated_at)}</button>)}</div>
            {activeSession.historyHasMore && <button type="button" className={`${button} mt-3`} disabled={!ownerReady || activeSession.historyBusy} onClick={() => void history(true)}>{copy('Load older versions', '读取更早版本')}</button>}
            {activeSession.versionBusy && <p role="status" className="mt-2 text-sm">{copy('Reading selected version…', '正在读取所选版本…')}</p>}
            {activeSession.versionError && <p role="alert" className="mt-2 text-sm text-red-700">{copy('The selected version could not be read. Select it again to retry; your current draft is unchanged.', '无法读取所选版本，可再次选择重试，当前文稿未变。')}</p>}
            {activeSession.selectedVersion && <div className="mt-4">
              {renderPreview(activeSession.selectedVersion.doc, copy('Selected historical version preview', '所选历史版本预览'))}
              {renderProvenance(activeSession.selectedVersion.doc, activeSession.selectedVersion.provenance, copy('Historical change records', '历史修改记录'))}
              <p className="mt-2 text-sm text-amber-800">{copy('Restoring replaces the current working draft, including unsaved edits, after the new save succeeds.', '恢复成功保存为新版本后，会替换当前工作稿，包括未保存编辑。')}</p>
              <button type="button" className={`${button} mt-2`} disabled={!ownerReady || activeSession.provenanceError || activeSession.saving || activeSession.reloading || !!activeSession.conflict || creating}
                onClick={() => void persist(activeSession.selectedVersion!.doc, activeSession.selectedVersion!.provenance ?? null)}>{copy('Restore selected version as a new save', '将所选版本另存为新版本')}</button>
            </div>}
          </details>
        </>}
        {onOpenLegacy && <button type="button" className={`${button} mt-6`} onClick={() => askLeave('legacy')}>{copy('Edit résumé bullets', '编辑经历条目')}</button>}
        </div>
      </div>
      {/* Outside the scrolling editor: on a phone its last field is ~20 screens below the top. */}
      {doc && activeSession && <div className="flex shrink-0 flex-wrap items-center gap-3 border-t bg-white px-4 py-3 sm:px-6">
        <button type="button" className={`${button} bg-indigo-600 text-white`} disabled={!ownerReady || !dirty || activeSession.provenanceError || activeSession.saving || activeSession.reloading || creating || !!activeSession.conflict || !!activeSession.quota} onClick={() => void persist(doc, activeSession.provenance)}>{activeSession.saving ? copy('Saving…', '正在保存…') : copy('Save target draft', '保存目标文稿')}</button>
        <p role="status" className="text-sm text-gray-600">{activeSession.saving ? copy('Waiting for the cloud save result.', '正在等待云端保存结果。') : dirty ? copy('Unsaved local edits', '本地编辑尚未保存') : `${copy('Saved version', '已保存版本')} ${activeSession.revision}`}</p>
      </div>}
    </div>
  </div>;
}
