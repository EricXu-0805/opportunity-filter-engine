import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { translate } from '@/i18n/translate';
import type { Opportunity } from '@/lib/types';

const openModal = vi.hoisted(() => vi.fn());
vi.mock('@/lib/auth-modal-context', () => ({ useAuthModal: () => ({ openModal }) }));

import { mainAction, MainActionButton, NextStepPanel, SignInToRecord, type NextStepActions } from './NextStepPanel';

const TRUTH = {
  listing_state: 'unknown', reference_only: false, actionable: true, accepting_state: 'unknown',
  reason_code: null, verified_at: null, expires_at: null,
} as const;
const page = 'https://example.edu/people/ada-example';
const professor = (overrides: Record<string, unknown> = {}) => ({
  id: 'faculty-1', title: 'Ada Example', organization: 'Example University',
  source_type: 'faculty_research', record_kind: 'faculty_contact', url: page, faculty_page: { kind: 'profile', url: page },
  faculty_availability_status: 'unknown', contact_email_status: 'sign_in_required', target_truth: { ...TRUTH }, ...overrides,
}) as unknown as Opportunity;
const program = (overrides: Record<string, unknown> = {}) => ({
  id: 'program-1', title: 'Summer Program', source_type: 'summer_program', record_kind: 'listing',
  url: 'https://listings.example.edu/1', application: { application_url: 'https://www.program.example.edu/apply' },
  target_truth: { ...TRUTH, listing_state: 'open', accepting_state: 'accepting' }, ...overrides,
}) as unknown as Opportunity;

const noop = () => {};
const actions = (overrides: Partial<NextStepActions> = {}): NextStepActions => ({
  profileState: 'ready', onOpenEmailModal: noop, onOpenTailorModal: noop, tailorDisabled: false,
  onShare: noop, shareCopied: false, ...overrides,
});
const say = (locale: 'en' | 'zh') => (key: string, vars?: Record<string, string | number>) => translate(locale, key, vars);
const en = say('en');
const noProfile = { profileState: 'none' as const, onOpenEmailModal: undefined, onOpenTailorModal: undefined };

function show(opp: Opportunity, { given = actions(), signedOut = false, locale = 'en' as 'en' | 'zh' } = {}) {
  const t = say(locale);
  return render(
    <NextStepPanel opp={opp} action={mainAction(opp, given, t)} actions={given} signedOut={signedOut} locale={locale} t={t}>
      <p>record</p>
    </NextStepPanel>,
  );
}

describe('the one main button', () => {
  it.each([
    ['a professor with an address on file', professor(), {}, 'draft', 'Draft email'],
    ['a professor whose address is shown', professor({ contact_email_status: 'revealed' }), {}, 'draft', 'Draft email'],
    ['a professor with none', professor({ contact_email_status: 'unavailable' }), {}, 'page', 'Open faculty page'],
    ['a visitor with no profile yet', professor(), noProfile, 'profile', 'Add your profile to draft'],
    ['no profile and no address', professor({ contact_email_status: 'unavailable' }), noProfile, 'page', 'Open faculty page'],
    ['a program that takes applications', program(), {}, 'apply', 'Apply now'],
  ] as const)('%s', (_label, opp, given, id, label) => {
    const action = mainAction(opp, actions(given), en);
    expect(action).toMatchObject({ id, label, solid: true });
  });

  it('opens the listing of a program that gives no application link', () => {
    const action = mainAction(program({ application: {} }), actions(), en);
    expect(action?.solid).toBe(true);
    expect(action?.href).toMatch(/^https:/);
  });

  it('waits, in place, while this device\'s profile is still being read', () => {
    const action = mainAction(professor(), actions({ profileState: 'checking', onOpenEmailModal: undefined }), en)!;
    expect(action).toMatchObject({ id: 'draft', disabled: true });
    render(<MainActionButton action={action} className="" />);
    expect(screen.getByRole('button', { name: 'Draft email' })).toBeDisabled();
  });

  it.each([
    ['closed', { ...TRUTH, listing_state: 'closed', reference_only: true, actionable: false, accepting_state: 'not_accepting', reason_code: 'listing_closed' }],
    ['unreadable', { listing_state: 'open' }],
    ['missing', undefined],
  ])('is only a plain link to the page for a %s record', (_label, truth) => {
    const opp = program({ target_truth: truth });
    expect(mainAction(opp, actions(), en)).toMatchObject({ id: 'page', solid: false, href: 'https://listings.example.edu/1' });
    show(opp);
    expect(screen.getByRole('heading', { name: 'What you can still do' })).toBeInTheDocument();
    for (const name of ['Apply now', 'Draft email', 'Tailor resume']) {
      expect(screen.queryByText(name), name).toBeNull();
    }
  });

  it('never offers email to a professor who takes no undergraduates', () => {
    const opp = professor({
      faculty_availability_status: 'not_accepting_undergraduates',
      target_truth: { ...TRUTH, actionable: false, accepting_state: 'not_accepting', reason_code: 'faculty_not_accepting' },
    });
    show(opp);
    expect(screen.queryByRole('button', { name: 'Draft email' })).toBeNull();
  });
});

describe('what the card says about it', () => {
  it.each([
    ['en', 'You edit the draft and send it from your own mailbox. JoinALab does not send it.',
      'The draft starts from a template you can edit by hand without signing in. The recipient’s address appears after you sign in.'],
    ['zh', '草稿由你修改，再用你自己的邮箱发出。JoinALab 不会代发。', '草稿先用模板写好，不登录也能自己修改。收件人地址登录后显示。'],
  ] as const)('tells a signed-out visitor the template needs no sign-in and when the address appears (%s)', (locale, sends, free) => {
    const { unmount } = show(professor(), { signedOut: true, locale });
    expect(screen.getByText(sends)).toBeInTheDocument();
    expect(screen.getByText(free)).toBeInTheDocument();
    unmount();
    show(professor({ contact_email_status: 'revealed' }), { locale });
    expect(screen.getByText(sends)).toBeInTheDocument();
    expect(screen.queryByText(free)).toBeNull();
  });

  it('does not promise an address we do not have', () => {
    show(professor({ contact_email_status: 'unavailable' }), { signedOut: true });
    expect(screen.getByText('We have no address for this person from an official page. Check their page for how to get in touch.')).toBeInTheDocument();
    expect(screen.queryByText(/address appears after you sign in/)).toBeNull();
    // Drafting still works, as a second choice.
    expect(screen.getByRole('button', { name: 'Draft email' })).toBeInTheDocument();
  });

  it('asks about undergraduates only where we found nothing on the page', () => {
    const { unmount } = show(professor());
    expect(screen.getByText(/Write to ask whether they take undergraduates/)).toBeInTheDocument();
    unmount();
    show(professor({ faculty_availability_status: 'accepting_undergraduates' }));
    expect(screen.queryByText(/Write to ask whether they take undergraduates/)).toBeNull();
  });

  it('names the site a program\'s application opens on', () => {
    show(program());
    expect(screen.getByText('Opens program.example.edu. You apply there, not on JoinALab.')).toBeInTheDocument();
  });

  describe('a deadline', () => {
    beforeEach(() => vi.useFakeTimers({ now: new Date(2027, 0, 1, 12) }));
    afterEach(() => vi.useRealTimers());

    it('the listing states is the headline, with the days left', () => {
      show(program({ deadline: '2027-02-01', deadline_is_estimate: false }));
      expect(screen.getByText('Applications are due 2027-02-01')).toBeInTheDocument();
      expect(screen.getByText('31 days left')).toBeInTheDocument();
    });

    it.each([
      ['en', 'We estimate a deadline around 2027-02-15. Check the program’s page for the real one.'],
      ['zh', '我们估计截止日期在 2027-02-15 前后。准确日期请看项目页面。'],
    ] as const)('we worked out is said to be our estimate (%s)', (locale, sentence) => {
      show(program({ deadline: '2027-02-15', deadline_is_estimate: true }), { locale });
      expect(screen.getByText(sentence)).toBeInTheDocument();
      expect(screen.queryByText(/Applications are due|申请截止日期|days left|还剩/)).toBeNull();
    });

    it('we worked out and that is behind us is not mentioned at all', () => {
      show(program({ deadline: '2026-03-01', deadline_is_estimate: true }));
      expect(screen.getByTestId('next-step')).not.toHaveTextContent(/2026-03-01|passed|estimate/);
      expect(screen.getByRole('link', { name: 'Apply now' })).toBeInTheDocument();
    });
  });

  it.each([
    ['en', 'Open listing page', 'Opens the program’s award page on nsf.gov. It has no application form. Look there for who runs the program, then find the program’s own site.'],
    ['zh', '打开项目页面', '将打开该项目在 nsf.gov 上的资助页面，那里没有申请表。先看项目由谁负责，再去找项目自己的网站。'],
  ] as const)('never calls an NSF award page the place to apply (%s)', (locale, label, note) => {
    const award = program({
      source: 'nsf_reu',
      application: { application_url: 'https://www.nsf.gov/awardsearch/showAward?AWD_ID=0000000' },
    });
    show(award, { locale });
    expect(screen.getByRole('link', { name: label })).toHaveAttribute('href', award.application!.application_url);
    expect(screen.getByText(note)).toBeInTheDocument();
    expect(screen.queryByText(/Apply now|You apply there|在那里申请/)).toBeNull();
  });

  it('still says Apply for an application form that NSF itself hosts', () => {
    show(program({ source: 'nsf_reu', application: { application_url: 'https://etap.nsf.gov/award/1/opportunity/2' } }));
    expect(screen.getByRole('link', { name: 'Apply now' })).toBeInTheDocument();
    expect(screen.getByText('Opens etap.nsf.gov. You apply there, not on JoinALab.')).toBeInTheDocument();
  });

  it('keeps the student\'s own record in the same card', () => {
    show(professor());
    expect(within(screen.getByTestId('next-step')).getByText('record')).toBeInTheDocument();
  });
});

describe('SignInToRecord', () => {
  beforeEach(() => openModal.mockClear());
  it.each([['en', 'Sign in to keep a record'], ['zh', '登录后可以记录']] as const)('opens the sign-in window (%s)', (locale, label) => {
    render(<SignInToRecord t={say(locale)} />);
    fireEvent.click(screen.getByRole('button', { name: label }));
    expect(openModal).toHaveBeenCalledWith({ reason: 'tracker-records' });
  });
});
