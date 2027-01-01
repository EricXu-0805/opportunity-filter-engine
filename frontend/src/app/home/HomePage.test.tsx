import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import type { ProfileData } from '@/lib/types';

// The course list's release switch, as it ships unless a test turns it off.
const release = vi.hoisted(() => ({ courseStatus: true }));
vi.mock('@/lib/release-scope', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/release-scope')>();
  return { ...actual, RELEASE_SCOPE: { ...actual.RELEASE_SCOPE, get courseStatus() { return release.courseStatus; } } };
});
const t = (key: string, vars?: Record<string, string | number>) =>
  vars ? `${key}:${Object.values(vars).join(',')}` : key;
vi.mock('@/i18n/client', () => ({ useLocale: () => 'en', useT: () => ({ locale: 'en', t }) }));
vi.mock('@/lib/analytics', () => ({ trackOnce: vi.fn(), track: vi.fn() }));
vi.mock('./use-database-stats', () => ({
  useDatabaseStats: () => ({ oppCount: 1, facultyCount: 2, lastUpdated: null, status: 'ready' }),
}));
vi.mock('./SaveCta', () => ({ SaveCta: () => null }));
vi.mock('./MergedGuestProfileNotice', () => ({ MergedGuestProfileNotice: () => null }));

// The form itself is covered by its own tests. This stands in for what the
// page hands out from it.
const form = vi.hoisted(() => ({ update: vi.fn(), share: vi.fn(), set: (() => {}) as (next: object) => void }));
const start = vi.hoisted(() => ({ state: {} as Record<string, unknown> }));
vi.mock('./use-profile-form', () => ({
  useProfileForm: () => {
    const [state, setState] = useState<Record<string, unknown>>(start.state);
    form.set = (next) => setState((current) => ({ ...current, ...next }));
    const profile = state.profile as ProfileData;
    return {
      searchWeight: 50, setSearchWeight: vi.fn(), ghLoading: false, ghStatus: null,
      sharedBanner: null, dismissSharedBanner: vi.fn(), shareCopied: false, shareError: null,
      saveStatus: 'idle', isSubmitting: false, profileRefreshStatus: 'ready', canRetrySync: false,
      conflicts: [], hydrationState: 'ready', isValid: false, missingSeekingTypes: false,
      identityGeneration: 0, academicIdentityGeneration: 0, viewSnapshot: null,
      handleShare: form.share, guestRestoreHeld: false, guestRestoreBlocker: null,
      ...state,
      update: (key: string, value: unknown, how?: string) => {
        form.update(key, value, how);
        setState((current) => ({ ...current, profile: { ...profile, [key]: value } }));
      },
    };
  },
}));

import HomePage from './HomePage';
import { DEFAULT_PROFILE } from './types';

function renderHome(profile: Partial<ProfileData> = {}, rest: Record<string, unknown> = {}) {
  start.state = { profile: { ...DEFAULT_PROFILE, ...profile }, ...rest };
  return render(<HomePage />);
}
const row = (id: string) => screen.getByTestId(`optional-${id}`) as HTMLDetailsElement;
const state = (id: string) => screen.getByTestId(`optional-${id}-state`).textContent;

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
  window.history.replaceState(null, '', '/');
});
afterEach(() => { cleanup(); vi.clearAllMocks(); release.courseStatus = true; });

describe('the optional card', () => {
  it('holds every field that is not needed for a list, each in a closed row', () => {
    renderHome();
    const rows = ['majors', 'focus', 'name', 'skills', 'courses', 'resume', 'experience', 'links', 'master'];
    expect(screen.getAllByTestId(/^optional-[a-z]+$/).map((node) => node.dataset.testid))
      .toEqual(rows.map((id) => `optional-${id}`));
    for (const id of rows) expect(row(id)).not.toHaveAttribute('open');
    for (const [id, field] of [['name', '#student_name'], ['links', '#github_url'], ['experience', '#experience-library'], ['master', '#resume-master']]) {
      expect(row(id)).toContainElement(document.querySelector(field));
    }
  });

  it('says on each row what it holds now', () => {
    renderHome();
    expect(['majors', 'focus', 'name', 'skills', 'courses', 'resume', 'experience', 'links', 'master'].map(state)).toEqual([
      'home.optional.state.none', 'home.optional.focus.balanced', 'home.optional.name.missing',
      'home.optional.state.none', 'home.optional.state.none', 'home.optional.state.notAdded',
      'home.optional.experience.state:0', 'home.optional.state.none', 'home.optional.master.notStarted',
    ]);
    cleanup();
    renderHome({
      major: 'Computer Science', additional_majors: ['Mathematics'], name: 'Alex Chen', exploring: true,
      skills: [{ name: 'Python', level: 'beginner' }, { name: 'C++', level: 'beginner' }],
      coursework: ['CS 225'], resume_text: 'Alex Chen', linkedin_url: 'https://linkedin.com/in/example',
    });
    expect(['majors', 'focus', 'name', 'skills', 'courses', 'resume', 'links'].map(state)).toEqual([
      'home.optional.state.added:1', 'home.optional.focus.exploring', 'Alex Chen', 'home.optional.state.added:2',
      'home.optional.state.added:1', 'home.optional.state.onFile', 'home.optional.state.added:1',
    ]);
  });

  it('a row that closes keeps what was half typed in it', () => {
    renderHome();
    row('skills').open = true;
    fireEvent.change(screen.getByPlaceholderText('skills.searchPlaceholder'), { target: { value: 'half typed' } });
    row('skills').open = false;
    expect(screen.getByPlaceholderText('skills.searchPlaceholder')).toHaveValue('half typed');
  });

  it('asks for the major before a second one', () => {
    renderHome();
    expect(within(row('majors')).getByText('home.optional.majors.needsMajor')).toBeInTheDocument();
    expect(screen.queryByPlaceholderText('home.form.additionalMajorsPlaceholder')).toBeNull();
  });

  it('clears a pending skill or major search when the identity changes, and keeps the typed name', () => {
    renderHome({ home_school: 'unc', major: 'Biology', name: 'Alex Chen' });
    fireEvent.change(screen.getByPlaceholderText('skills.searchPlaceholder'), { target: { value: 'Private skill search' } });
    fireEvent.change(screen.getByPlaceholderText('home.form.additionalMajorsPlaceholder'), { target: { value: 'Private major search' } });
    const name = document.querySelector('#student_name');
    act(() => form.set({ identityGeneration: 1 }));
    expect(screen.getByPlaceholderText('skills.searchPlaceholder')).toHaveValue('');
    expect(screen.getByPlaceholderText('home.form.additionalMajorsPlaceholder')).toHaveValue('');
    expect(document.querySelector('#student_name')).toBe(name);
    act(() => form.set({ identityGeneration: 2, academicIdentityGeneration: 1 }));
    expect(document.querySelector('#student_name')).not.toBe(name);
    expect(form.update).not.toHaveBeenCalled();
  });

  it('offers Share profile once the required fields are filled', () => {
    renderHome();
    expect(screen.queryByRole('button', { name: 'home.actions.shareProfile' })).toBeNull();
    act(() => form.set({ isValid: true }));
    fireEvent.click(screen.getByRole('button', { name: 'home.actions.shareProfile' }));
    expect(form.share).toHaveBeenCalledTimes(1);
  });
});

describe('a link into a closed row opens it', () => {
  it('from another page', () => {
    window.history.replaceState(null, '', '/#resume-master');
    renderHome();
    expect(row('master').open).toBe(true);
    expect(row('experience').open).toBe(false);
  });

  it('from another page, and goes to it again once the form above it has its final height', () => {
    window.history.replaceState(null, '', '/#resume-master');
    renderHome({}, { hydrationState: 'loading' });
    const scroll = vi.mocked(Element.prototype.scrollIntoView);
    expect(scroll).toHaveBeenCalledTimes(1);
    // The identity settles with the read, and that replaces the card inside.
    act(() => form.set({ hydrationState: 'ready', identityGeneration: 1 }));
    expect(scroll).toHaveBeenCalledTimes(2);
    expect(scroll.mock.contexts[1]).toBe(document.querySelector('#resume-master'));
    act(() => form.set({ hydrationState: 'loading' }));
    act(() => form.set({ hydrationState: 'ready' }));
    expect(scroll, 'once, not on every later read').toHaveBeenCalledTimes(2);
  });

  it('from another page, also when the browser has opened the row before this page runs', () => {
    window.history.replaceState(null, '', '/#resume-master');
    // Stands in for the browser: the row is open by the time it is looked at.
    const open = vi.spyOn(HTMLDetailsElement.prototype, 'open', 'get').mockReturnValue(true);
    try {
      renderHome({}, { hydrationState: 'loading' });
      expect(Element.prototype.scrollIntoView).not.toHaveBeenCalled();
      act(() => form.set({ hydrationState: 'ready' }));
      expect(Element.prototype.scrollIntoView).toHaveBeenCalledTimes(1);
    } finally {
      open.mockRestore();
    }
  });

  it('from another page, but does not pull back a student who has already moved on', () => {
    window.history.replaceState(null, '', '/#resume-master');
    renderHome({}, { hydrationState: 'loading' });
    fireEvent.wheel(window);
    act(() => form.set({ hydrationState: 'ready' }));
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledTimes(1);
  });

  it('from this page, and again after the row was closed', () => {
    renderHome();
    window.history.replaceState(null, '', '/#experience-library');
    act(() => { window.dispatchEvent(new HashChangeEvent('hashchange')); });
    expect(row('experience').open).toBe(true);
    row('experience').open = false;
    const link = document.body.appendChild(document.createElement('a'));
    link.setAttribute('href', '#experience-library');
    fireEvent.click(link);
    link.remove();
    expect(row('experience').open).toBe(true);
  });
});

describe('courses (checklist M13)', () => {
  it.each([true, false])('shows the course list only while RELEASE_SCOPE.courseStatus is on (%s)', (on) => {
    release.courseStatus = on;
    renderHome({ courses: [{ name: 'CS 225', source: 'manual', status: 'completed' }], coursework: ['CS 225'] });
    expect(screen.queryByTestId('optional-courses') !== null).toBe(on);
    expect(screen.queryByLabelText('courses.statusOf:CS 225') !== null).toBe(on);
    expect(screen.queryByLabelText('courses.addLabel') !== null).toBe(on);
  });

  it('shows a profile saved before statuses as courses not marked, and marks one through the form update', () => {
    renderHome({ coursework: ['CS 225', 'CS 446'] });
    expect(screen.getByLabelText('courses.statusOf:CS 225')).toHaveValue('unknown');
    expect(screen.getByLabelText('courses.statusOf:CS 446')).toHaveValue('unknown');
    fireEvent.change(screen.getByLabelText('courses.statusOf:CS 446'), { target: { value: 'planned' } });
    // Only the status the student set is written: CS 225 stays unset. A
    // status click says so, and the form writes the course list alone.
    expect(form.update).toHaveBeenCalledWith('courses', [
      { name: 'CS 225', source: 'resume' },
      { name: 'CS 446', source: 'resume', status: 'planned' },
    ], 'status');
  });

  it('shows the status the current résumé text gives a course nobody set, as one to check', () => {
    renderHome({
      resume_text: 'Current courses: CS 374\nRelevant Coursework: CS 225',
      courses: [{ name: 'CS 225', source: 'resume' }, { name: 'CS 374', source: 'resume' }],
      coursework: ['CS 225', 'CS 374'],
    });
    expect(screen.getByLabelText('courses.statusOf:CS 374')).toHaveValue('in_progress');
    expect(screen.getByLabelText('courses.statusOf:CS 225')).toHaveValue('unknown');
    expect(screen.getAllByText('courses.inferred')).toHaveLength(1);
  });
});
