import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { translate } from '@/i18n/translate';
import { MATERIAL_MAX_BYTES } from '@/lib/material-core';
import { MAX_RESUME_TEXT_CHARACTERS } from '@/lib/resume-input';
import PrivacyPage from './page';

// The course list's release switch, as this branch ships it unless a test
// turns it off.
const release = vi.hoisted(() => ({ courseStatus: true }));
vi.mock('@/lib/release-scope', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/release-scope')>();
  return { ...actual, RELEASE_SCOPE: { ...actual.RELEASE_SCOPE, get courseStatus() { return release.courseStatus; } } };
});

describe('Privacy page', () => {
  // The page said "up to ~8,000 characters" of résumé text for weeks after
  // #975 raised the stored limit to 60,000, and it never mentioned the PDF
  // archive that went live on 2026-09-30.
  it('states the résumé text limit the code enforces', () => {
    const { container } = render(<PrivacyPage />);
    const text = container.textContent ?? '';
    expect(text).toContain(`up to ${MAX_RESUME_TEXT_CHARACTERS.toLocaleString('en-US')} characters of extracted résumé text`);
    expect(text).not.toContain('8,000');
  });

  // Checklist M13: a course is stored with a status only once the student sets
  // one. A status a résumé label gives is only a suggestion on the form: never
  // stored or sent. Removing the résumé keeps only the courses the student
  // marked or added; an older app's removal hides the rest until the next
  // change here deletes them.
  it('says what is stored of each course, that a résumé status is only a suggestion, and what removing the résumé keeps', () => {
    const { container } = render(<PrivacyPage />);
    const text = container.textContent ?? '';
    expect(text).toContain('courses (for each one its name, whether it came from your résumé or you added it, and the status you set: completed, in progress, planned or not marked)');
    expect(text).toContain('Of each course found on the résumé we store its name; the line it was found on is not stored, and the form shows it from the stored résumé text.');
    expect(text).toContain('Where a line of the résumé, or a column on it, starts with a label that gives a status, such as “Current courses:” or “Planned courses:”, the form suggests that status (in progress or planned) for the courses listed after it, for you to confirm or change.');
    expect(text).toContain('A suggestion is read from the résumé text each time and is never stored or sent: until you confirm it or choose a status, the course is not marked, in matching and in generated text alike.');
    expect(text).toContain('together with the courses it found that you have not marked yourself; courses you marked or added yourself stay.');
    expect(text).toContain('If an older version of the app removes or replaces the résumé, the courses that résumé found and you had not marked are no longer shown or used, and are deleted from your profile the next time you change your courses or your résumé here.');
    expect(text).not.toContain('is shown and used as in progress or planned');
    expect(text).not.toContain('store the résumé line');
  });

  it('says what needs an account, and that an import goes to an AI provider too', () => {
    const { container } = render(<PrivacyPage />);
    const text = container.textContent ?? '';
    expect(text).toContain("Some features need an account, such as seeing a recipient's email address. AI-assisted drafts and edits may need one too");
    expect(text).toContain('When you import an opportunity, the text you paste, or the link you enter and the text of its page, is sent to them as well, without your profile.');
    expect(text).toContain('do not use the résumé-tailoring, cold-email or import features');
  });

  it('says that research interests go to an AI provider to order the results, and how to turn that off', () => {
    const { container } = render(<PrivacyPage />);
    const text = container.textContent ?? '';
    expect(text).toContain('This is on by default, with or without an account, and you can turn it off');
    expect(text).toContain('the research interests on your profile, with email addresses taken out, your major and your academic year, plus what we list for up to 60 professors and research postings: the department, research topics and paper titles');
    expect(text).toContain('The provider names related research topics, which our own rules then use to order the whole list, and it puts the professors closest to your interests first.');
    expect(text).toContain('Your name, skills, coursework and résumé are not sent for this.');
    expect(text).toContain('Nothing is sent if you leave research interests blank or say you are still exploring.');
    // The names of the panel and of its button, as the results page writes them.
    expect(text).toContain(`open “${translate('en', 'results.built.title')}” on the results page and choose “${translate('en', 'results.built.order.turnOff')}”`);
  });

  it('says what the AI usage history holds, who can read it and when it goes', () => {
    const { container } = render(<PrivacyPage />);
    const text = container.textContent ?? '';
    expect(text).toContain('AI usage history (signed-in accounts only)');
    expect(text).toContain('when it was, which of the three, which opportunity it was for, whether it finished, what it used');
    expect(text).toContain('No email text, résumé text, edit request or profile field is in an entry.');
    expect(text).toContain('how many requests it took');
    expect(text).toContain('Reading your résumé for AI writing, or planning one, makes a résumé entry too.');
    expect(text).toContain('your free allowance for each month, any package you have and every amount added to or taken from a balance, with its payment reference if there is one');
    expect(text).toContain('so are the AI usage history, allowances, packages and balance entries');
    expect(text).toContain('Only you can see these records in the app');
    expect(text).toContain('The operator can read them');
    expect(text).toContain('all of them are removed when your account is deleted (§7)');
  });

  // With the course list switched off, nothing deletes a course the résumé
  // found or stores a status here, so the policy says what it said before
  // the course list (review p2-b, M1), dated with the AI usage history,
  // which does not depend on the switch.
  it('says what it said before the course list while the switch is off', async () => {
    release.courseStatus = false;
    vi.resetModules();
    try {
      const { default: OffPage } = await import('./page');
      const { container } = render(<OffPage />);
      const text = container.textContent ?? '';
      expect(text).toContain('Effective date: January 2, 2027');
      expect(text).toContain('research interests, skills and proficiency levels, coursework, experience level.');
      expect(text).toContain('to pre-fill skills, coursework, and interests.');
      expect(text).toContain(`characters of extracted résumé text as part of your profile. The original PDF file is not stored on our servers. Removing the résumé from your profile clears that text and the coursework it extracted from your current profile, and future matching and generation stop using them. It does not change copies saved elsewhere`);
      expect(text).toContain('skills, coursework, research interests, your own résumé bullet points');
      for (const course of ['not marked yourself', 'the next time you change your courses', 'Of each course found', 'suggests that status', 'courses and their statuses']) {
        expect(text).not.toContain(course);
      }
    } finally {
      release.courseStatus = true;
      vi.resetModules();
    }
  });

  // The fields are the ones scrubEvent builds in src/lib/error-reporting-client.ts.
  it('says what an error report holds and what it leaves out', () => {
    const { container } = render(<PrivacyPage />);
    const row = [...container.querySelectorAll('tr')].find((tr) => tr.textContent?.startsWith('Sentry'))?.textContent ?? '';
    for (const part of ['in your browser or on our server', 'error message, its code and the stack trace', 'when it happened', 'without the query', 'times and results of the page\'s recent requests', 'user-agent (browser, operating system and sometimes device model)', 'app version', 'Request contents, cookies, and your account identity are not sent', 'not to record your IP address']) {
      expect(row).toContain(part);
    }
  });

  it('discloses the application and email PDF archive, its limit and how to remove it', () => {
    const { container } = render(<PrivacyPage />);
    const text = container.textContent ?? '';
    expect(text).toContain('PDFs you submitted or attached');
    expect(text).toContain(`up to ${MATERIAL_MAX_BYTES / 1_000_000} MB`);
    expect(text).toContain('until you delete the file or your account is deleted');
    expect(text).toContain('Target résumés');
    expect(text).toContain('Imports saved to your account');
  });

  // Review of the first wording: a guest merged into an account can keep 41
  // versions until the next save, every target résumé version embeds the
  // whole résumé text, and an import's records live on its own records page.
  it('describes target résumé copies, the version cap after sign-in and import records truthfully', () => {
    const { container } = render(<PrivacyPage />);
    const text = container.textContent ?? '';
    const limit = MAX_RESUME_TEXT_CHARACTERS.toLocaleString('en-US');
    expect(text).not.toContain('up to its 20 most recent saved versions');
    expect(text).toContain('We normally keep the 20 most recent versions of each target résumé');
    expect(text).toContain("the guest session's versions are kept as well until the next save of that résumé trims the list back to 20");
    expect(text).toContain(`each saved version hold a full copy of your profile's résumé text (up to ${limit} characters)`);
    expect(text).toContain('every target résumé you saved and each of its saved versions holds a full copy of the résumé text');
    expect(text).toContain('None of these copies can be deleted in the app');
    expect(text).toContain('on its records page: "View records" under "Imports in your account"');
    expect(text).toContain('not the application and email records (with their PDFs) you made for it;');
    expect(text).not.toContain('or target résumés you made for it');
    expect(text).toContain('keep their content until you delete them in the app; an empty entry with its dates then stays until your account is deleted');
    expect(text).toContain('the target résumés and résumé bullet-editor drafts you save');
    expect(text).toContain('target résumés and bullet-editor drafts; imports you save');
    expect(text).toContain('Application and email records, outcome notes, target résumés and bullet-editor drafts are kept until your account is deleted');
    expect(text).toContain('So is each outcome note you add on a tracker card (one sentence you write, the status you chose with it, if any, and when it was saved). Records and notes cannot be edited or deleted in the app; they are removed when your account is deleted (§7).');
  });
});
