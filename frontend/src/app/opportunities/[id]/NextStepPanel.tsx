'use client';

import Link from 'next/link';
import { useRef, type FocusEvent, type ReactNode } from 'react';
import { Check, ExternalLink, FileText, Mail, Share2, Sparkles, UserRound } from 'lucide-react';
import { useAuthModal } from '@/lib/auth-modal-context';
import { contactEmailBlock, contactInstructionCopy } from '@/lib/contact-instructions';
import { safeHttpUrl } from '@/lib/detail-fields';
import { daysUntil, opportunityRecordKind } from '@/lib/match-utils';
import { facultyPageLeads, hasFacultyInquiryContact } from '@/lib/record-kind';
import { opportunityApplicationUrl, pendingApplicationOpening, targetPosture } from '@/lib/target-truth';
import type { Opportunity } from '@/lib/types';
import type { Locale } from '@/i18n/translate';
import { deadlineCountdown, hostOf, isNsfAwardPage, OFFICIAL_PAGE_LABEL, officialPage } from './detail-utils';
import type { TFunc } from './types';

const baseClass = 'inline-flex min-h-11 items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-[14px] transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 focus-visible:ring-offset-2';
const solidClass = `${baseClass} bg-indigo-600 font-semibold text-white hover:bg-indigo-700 disabled:cursor-wait disabled:opacity-60`;
const outlineClass = `${baseClass} border border-gray-200 bg-white font-medium text-gray-700 hover:bg-gray-50`;
const linkClass = 'flex min-h-11 w-full items-center gap-2.5 rounded-lg text-left text-[14px] font-medium text-gray-700 hover:text-indigo-700 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 disabled:cursor-wait disabled:opacity-50';

/** The page's one main button, decided once for the card and the phone bar. */
export interface MainAction {
  id: 'apply' | 'draft' | 'profile' | 'page';
  label: string;
  /** False on a record nothing can be done about: its page is there to read. */
  solid: boolean;
  href?: string;
  onClick?: () => void;
  disabled?: boolean;
}

export interface NextStepActions {
  /** 'checking' until this device's profile has been read, 'none' without one. */
  profileState: 'checking' | 'none' | 'ready';
  // Undefined, not disabled: withholding an opener removes the control from
  // the accessibility tree and the tab order entirely.
  onOpenEmailModal?: () => void;
  onOpenTailorModal?: () => void;
  /** True while the owner identity for this target isn't confirmed yet. */
  tailorDisabled: boolean;
  onOpenRenovationModal?: () => void;
  onShare: () => void;
  shareCopied: boolean;
}

/** Only a live target can be written to, and not one whose instructions rule email out. */
function emailAllowed(opp: Opportunity): boolean {
  return targetPosture(opp) === 'actionable' && !contactEmailBlock(opp)
    && opp.faculty_availability_status !== 'not_accepting_undergraduates';
}

function isAwardPage(url: string | undefined): boolean {
  const safe = safeHttpUrl(url);
  return safe !== null && isNsfAwardPage(safe);
}

/** What the student does next. */
export function mainAction(opp: Opportunity, actions: NextStepActions, t: TFunc): MainAction | null {
  const actionable = targetPosture(opp) === 'actionable';
  const isFaculty = opportunityRecordKind(opp) === 'faculty_contact';
  const page = officialPage(opp);
  const applyUrl = opportunityApplicationUrl(opp);
  if (isAwardPage(applyUrl)) return { id: 'page', label: t('detail.nextStep.openListingPage'), solid: true, href: applyUrl };
  if (applyUrl) return { id: 'apply', label: t('detail.apply'), solid: true, href: applyUrl };
  if (isFaculty && emailAllowed(opp) && !facultyPageLeads(opp, page?.url, actionable)) {
    if (actions.onOpenEmailModal || actions.profileState === 'checking') {
      return { id: 'draft', label: t('detail.draftEmail'), solid: true,
        onClick: actions.onOpenEmailModal, disabled: !actions.onOpenEmailModal };
    }
    // Drafting reads a profile. Without one on this device there is nothing
    // to draft from, so the button goes where a profile is made.
    if (actions.profileState === 'none' && hasFacultyInquiryContact(opp)) {
      return { id: 'profile', label: t('detail.nextStep.makeProfile'), solid: true, href: '/' };
    }
  }
  if (!page) return null;
  const label = !actionable ? OFFICIAL_PAGE_LABEL[page.kind]
    : page.kind === 'profile' ? 'detail.nextStep.openFacultyPage'
      : page.kind === 'directory' ? OFFICIAL_PAGE_LABEL.directory
        : isFaculty ? OFFICIAL_PAGE_LABEL.source : 'detail.nextStep.openListingPage';
  return { id: 'page', label: t(label), solid: actionable, href: page.url };
}

export function MainActionButton({ action, className }: { action: MainAction; className: string }) {
  const Icon = action.id === 'draft' ? Mail : action.id === 'profile' ? UserRound : ExternalLink;
  const classes = `${action.solid ? solidClass : outlineClass} ${className}`;
  const content = <><Icon className="h-4 w-4 shrink-0" aria-hidden="true" />{action.label}</>;
  if (action.id === 'profile') return <Link href={action.href!} className={classes}>{content}</Link>;
  if (action.href) {
    return <a href={action.href} target="_blank" rel="noopener noreferrer" className={classes}>{content}</a>;
  }
  return <button type="button" onClick={action.onClick} disabled={action.disabled} className={classes}>{content}</button>;
}

/** Why this is the step, and what pressing the button does and does not do. */
function stepText(opp: Opportunity, action: MainAction | null, { signedOut, locale, t }:
{ signedOut: boolean | null; locale: Locale; t: TFunc }): { lead?: string; due?: string; countdown?: string; notes: string[] } {
  const isFaculty = opportunityRecordKind(opp) === 'faculty_contact';
  if (!action?.solid) return { notes: [] };
  if (isFaculty) {
    const asksNothing = opp.faculty_availability_status === 'unknown';
    if (action.id === 'page') {
      const block = contactEmailBlock(opp);
      if (block) return { lead: contactInstructionCopy[locale][block], notes: [] };
      return hasFacultyInquiryContact(opp) ? { notes: [] } : { lead: t('detail.nextStep.noAddress'), notes: [] };
    }
    return {
      ...(asksNothing ? { lead: t('detail.nextStep.askFaculty') } : {}),
      notes: action.id === 'profile' ? [t('detail.nextStep.profileNeeded'), t('detail.nextStep.youSend')] : [
        t('detail.nextStep.youSend'),
        ...(signedOut && opp.contact_email_status === 'sign_in_required' ? [t('detail.nextStep.signedOutDraft')] : []),
      ],
    };
  }
  const opening = pendingApplicationOpening(opp);
  if (opening) return { lead: t('badges.applicationsOpenOn', { date: opening.text }), notes: [] };
  const notes = isAwardPage(action.href) ? [t('detail.nextStep.awardPage')]
    : action.id === 'apply' && action.href && safeHttpUrl(action.href)
      ? [t('detail.nextStep.applyThere', { host: hostOf(action.href) })] : [];
  if (opp.deadline_is_estimate) {
    // Our own guess is no headline, and one behind us says nothing about the
    // program: the next round may still be ahead.
    const days = daysUntil(opp.deadline);
    return { ...(days !== null && days >= 0 ? { lead: t('detail.nextStep.dueEstimate', { date: opp.deadline! }) } : {}), notes };
  }
  const countdown = deadlineCountdown(opp, t);
  return { ...(countdown && opp.deadline ? { due: t('detail.nextStep.due', { date: opp.deadline }), countdown } : {}), notes };
}

export function NextStepPanel({ opp, action, actions, signedOut, locale, children, t }: {
  opp: Opportunity;
  action: MainAction | null;
  actions: NextStepActions;
  signedOut: boolean | null;
  locale: Locale;
  /** The student's own record: status, applications, notes and reminders. */
  children: ReactNode;
  t: TFunc;
}) {
  const { lead, due, countdown, notes } = stepText(opp, action, { signedOut, locale, t });
  const page = officialPage(opp);
  const isFaculty = opportunityRecordKind(opp) === 'faculty_contact';
  const actionable = targetPosture(opp) === 'actionable';
  const top = useRef<HTMLDivElement>(null);
  // At the end of the page the record controls slide under the card's top, and
  // the browser counts a covered control as visible. Bring the focused one out.
  const uncover = ({ target }: FocusEvent<HTMLElement>) => requestAnimationFrame(() => {
    if (!top.current || !target.matches(':focus-visible')) return;
    const covered = top.current.getBoundingClientRect().bottom + 6 - target.getBoundingClientRect().top;
    if (covered > 0) window.scrollBy({ top: -covered, behavior: 'instant' });
  });
  return (
    <section
      aria-labelledby="next-step-heading"
      className="flex flex-col rounded-2xl bg-white shadow-[0_1px_8px_rgba(0,0,0,0.05)] lg:max-h-[calc(100vh-5.5rem)]"
      data-testid="next-step"
    >
      {/* Outside the scrolling part, and sticky inside the sticky card: neither
          a short window nor the end of the page takes the button out of view. */}
      <div ref={top} className="z-10 shrink-0 rounded-t-2xl border-b border-gray-100 bg-white px-5 pb-3.5 pt-5 sm:px-6 lg:sticky lg:top-[4.5rem]">
        <h2 id="next-step-heading" className="text-[14px] font-semibold tracking-tight text-gray-900">
          {t(action?.solid ? 'detail.nextStep.title' : 'detail.nextStep.titleClosed')}
        </h2>
        {lead && <p className="mt-1.5 text-[14px] leading-relaxed text-gray-700">{lead}</p>}
        {due && <p className="mt-1.5 text-[16px] font-semibold text-gray-900">{due}</p>}
        {countdown && <p className="text-[13px] text-gray-600" suppressHydrationWarning>{countdown}</p>}
        {/* The phone layout has this button in the bar at the bottom. */}
        {action && <MainActionButton action={action} className="mt-3 hidden w-full lg:inline-flex" />}
        {notes.map((note) => <p key={note} className="mt-2 text-[12px] leading-relaxed text-gray-600">{note}</p>)}
      </div>
      <div className="min-h-0 overflow-y-auto rounded-b-2xl" onFocus={uncover}>
        <div className="px-5 py-1.5 sm:px-6">
          {page && isFaculty && action?.id !== 'page' && (
            <a href={page.url} target="_blank" rel="noopener noreferrer" className={linkClass}>
              <ExternalLink className="h-4 w-4 text-gray-400" aria-hidden="true" />
              {t(OFFICIAL_PAGE_LABEL[page.kind])}
            </a>
          )}
          {emailAllowed(opp) && actions.onOpenEmailModal && action?.id !== 'draft' && (
            <button type="button" onClick={actions.onOpenEmailModal} className={linkClass}>
              <Mail className="h-4 w-4 text-gray-400" aria-hidden="true" />
              {t('detail.draftEmail')}
            </button>
          )}
          {actionable && actions.onOpenTailorModal && (
            <button
              type="button"
              onClick={actions.onOpenTailorModal}
              disabled={actions.tailorDisabled}
              aria-busy={actions.tailorDisabled}
              className={linkClass}
            >
              <Sparkles className="h-4 w-4 text-gray-400" aria-hidden="true" />
              {t('card.tailorResume')}
            </button>
          )}
          {actionable && actions.onOpenRenovationModal && (
            <button type="button" onClick={actions.onOpenRenovationModal} className={linkClass}>
              <FileText className="h-4 w-4 text-gray-400" aria-hidden="true" />
              {t('card.renovateResume')}
            </button>
          )}
          <button type="button" onClick={actions.onShare} className={linkClass}>
            {actions.shareCopied
              ? <Check className="h-4 w-4 text-emerald-600" aria-hidden="true" />
              : <Share2 className="h-4 w-4 text-gray-400" aria-hidden="true" />}
            {actions.shareCopied ? t('detail.shareCopied') : t('detail.share')}
          </button>
        </div>
        {children}
      </div>
    </section>
  );
}

/** What a visitor without an account reads where the record controls are. */
export function SignInToRecord({ t }: { t: TFunc }) {
  const { openModal } = useAuthModal();
  return (
    <div className="border-t border-gray-100 px-5 py-3 sm:px-6" data-testid="record-sign-in">
      <button
        type="button"
        onClick={() => openModal({ reason: 'tracker-records' })}
        className="inline-flex min-h-11 items-center rounded-xl bg-indigo-50 px-3.5 py-2 text-[13px] font-semibold text-indigo-700 hover:bg-indigo-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
      >
        {t('detail.nextStep.signInToRecord')}
      </button>
      <p className="mt-1.5 text-[12px] leading-relaxed text-gray-600">{t('detail.nextStep.signInToRecordWhy')}</p>
    </div>
  );
}
