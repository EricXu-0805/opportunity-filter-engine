import { describe, it, expect, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { translate } from '@/i18n/translate';
import { SubmitRow } from './SubmitRow';

const t = ((key: string) => key) as never;

function renderRow(overrides: Partial<Parameters<typeof SubmitRow>[0]> = {}) {
  return render(
    <SubmitRow
      isValid
      saveStatus="idle"
      hydrationState="ready"
      isSubmitting={false}
      hasConflict={false}
      canRetrySync={false}
      onRetrySync={vi.fn()}
      onRetryProfileLoad={vi.fn()}
      onKeepMyChanges={vi.fn()}
      onUseCloudVersion={vi.fn()}
      onSubmit={vi.fn()}
      t={t}
      {...overrides}
    />,
  );
}

describe('SubmitRow — generating matches requires a loaded profile row', () => {
  it('is enabled, with no note, once the row is ready', () => {
    renderRow();
    expect(screen.getByTestId('generate-matches')).not.toBeDisabled();
    expect(screen.queryByTestId('hydration-note')).toBeNull();
  });

  it('is disabled while the row is still loading, and says so', () => {
    renderRow({ hydrationState: 'loading' });
    expect(screen.getByTestId('generate-matches')).toBeDisabled();
    expect(screen.getByTestId('hydration-note').textContent).toBe('home.actions.profileLoading');
  });

  it('is disabled when the row could not be read, with the failure reason — not the loading one', () => {
    renderRow({ hydrationState: 'failed' });
    expect(screen.getByTestId('generate-matches')).toBeDisabled();
    expect(screen.getByTestId('hydration-note').textContent).toBe('home.actions.profileLoadFailed');
  });

  it('retries a failed read independently of saving and matching, with no event argument', () => {
    const onRetryProfileLoad = vi.fn(), onRetrySync = vi.fn(), onSubmit = vi.fn();
    renderRow({ hydrationState: 'failed', isValid: false, onRetryProfileLoad, onRetrySync, onSubmit });
    fireEvent.click(screen.getByRole('button', { name: 'home.actions.retryProfileLoad' }));
    expect(onRetryProfileLoad.mock.calls).toEqual([[]]);
    expect(onRetrySync).not.toHaveBeenCalled();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('names a sign-in from another tab as the reason, with one button that loads the account profile', () => {
    const onRetryProfileLoad = vi.fn();
    renderRow({ hydrationState: 'failed', signedInElsewhere: true, onRetryProfileLoad });
    expect(screen.getByTestId('hydration-note').textContent).toBe('home.actions.profileSignedInElsewhere');
    expect(screen.queryByRole('button', { name: 'home.actions.retryProfileLoad' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'home.actions.loadAccountProfile' }));
    expect(onRetryProfileLoad.mock.calls).toEqual([[]]);
    expect(screen.getByTestId('generate-matches')).toBeDisabled();
  });

  it('says it is loading, not why the last read failed, while the account profile loads', () => {
    renderRow({ hydrationState: 'loading', signedInElsewhere: true });
    expect(screen.getByTestId('hydration-note').textContent).toBe('home.actions.profileLoading');
    expect(screen.queryByTestId('retry-profile-load')).not.toBeInTheDocument();
  });

  it.each(['loading', 'ready'] as const)('does not offer another read while %s', (hydrationState) => {
    renderRow({ hydrationState });
    expect(screen.queryByTestId('retry-profile-load')).not.toBeInTheDocument();
  });

  it('stays disabled for an incomplete profile even when the row is ready', () => {
    renderRow({ isValid: false });
    expect(screen.getByTestId('generate-matches')).toBeDisabled();
  });

  it.each([
    ['cloud-failed', 'home.actions.profileCloudFailed'],
    ['device-failed', 'home.actions.profileDeviceFailed'],
    ['error', 'home.actions.profileSaveFailed'],
  ] as const)(
    'shows %s with its own copy and a working retry, even on an INCOMPLETE profile',
    (status, copyKey) => {
      const onRetrySync = vi.fn();
      // isValid false is the case that used to hide the whole status area:
      // a half-landed save is exactly as true, and as retriable, on a form
      // the user has not finished filling in.
      renderRow({ saveStatus: status, onRetrySync, isValid: false, canRetrySync: true });

      expect(screen.getByText(copyKey)).toBeTruthy();
      fireEvent.click(screen.getByTestId('retry-sync'));
      expect(onRetrySync).toHaveBeenCalledTimes(1);
    },
  );

  it.each(['cloud-failed', 'device-failed', 'error'] as const)(
    'reports %s WITHOUT a retry button when there is no write left to replay',
    (status) => {
      // The affordance used to be inferred from the wording alone, so a
      // failure whose payload had already been dropped — a retry disowned by
      // an identity move, a rejected answer — still drew a button whose click
      // returned silently. Saying what happened is honest; offering a way out
      // that does nothing is not.
      renderRow({ saveStatus: status, canRetrySync: false });
      expect(screen.queryByTestId('retry-sync'),
        'no button with nothing behind it').toBeNull();
    },
  );

  it('waiting for college, major and grade is grey, with its own copy and NO retry', () => {
    // Nothing failed: a create cannot be sent until those fields are filled
    // in, so a Retry would be a button that can never succeed — even if
    // something left canRetrySync on.
    renderRow({ saveStatus: 'awaiting-required', isValid: false, canRetrySync: true });
    const status = screen.getByTestId('awaiting-required');
    expect(status.textContent).toBe('home.actions.profileAwaitingRequired');
    expect(status.closest('.text-amber-700'), 'said plainly, not as a warning').toBeNull();
    expect(screen.queryByTestId('retry-sync')).toBeNull();
    expect(screen.queryByText('home.actions.profileSaveFailed')).toBeNull();
    expect(screen.queryByTestId('conflict-keep-mine')).toBeNull();
  });

  it('while it waits for college, major and grade, the hint under Generate does not say the same thing again', () => {
    renderRow({ saveStatus: 'awaiting-required', isValid: false });
    expect(screen.queryByText('home.validation.requiredFields')).not.toBeInTheDocument();
    // Generate is still described, by the line that now says it.
    expect(screen.getByTestId('generate-matches'))
      .toHaveAccessibleDescription('home.actions.profileAwaitingRequired');
  });

  it('does not ask for college, major and year once all three are chosen', () => {
    // Left within a second of choosing the year, the page comes back with a
    // complete form whose first save is still marked as waiting for it.
    renderRow({ saveStatus: 'awaiting-required', isValid: true });
    expect(screen.getByTestId('generate-matches')).toBeEnabled();
    expect(screen.queryByTestId('awaiting-required')).toBeNull();
    expect(screen.getByRole('status')).toBeEmptyDOMElement();
  });

  it('the hint stays whenever the status line is not saying it', () => {
    renderRow({ saveStatus: 'saving', isValid: false });
    expect(screen.getByTestId('generate-matches')).toHaveAccessibleDescription('home.validation.requiredFields');
    // A missing opportunity type is not what the status line is about.
    renderRow({ saveStatus: 'awaiting-required', isValid: false, missingSeekingTypes: true });
    expect(screen.getByText('home.validation.seekingRequired')).toBeInTheDocument();
  });

  it('SR-conflict-live: the answer controls belong to the QUESTION, not to the last save', () => {
    const onKeepMyChanges = vi.fn();
    const onUseCloudVersion = vi.fn();
    // A disagreement nobody has answered, while an unrelated clean save has
    // since taken the status line. The question is still open; the only way
    // out of it must still be on screen.
    renderRow({
      saveStatus: 'saved', hasConflict: true, onKeepMyChanges, onUseCloudVersion,
    });

    fireEvent.click(screen.getByTestId('conflict-keep-mine'));
    fireEvent.click(screen.getByTestId('conflict-use-cloud'));
    expect(onKeepMyChanges).toHaveBeenCalledTimes(1);
    expect(onUseCloudVersion).toHaveBeenCalledTimes(1);
    // With NO arguments. Both take an optional list of fields to answer, so
    // handing the click straight to onClick passes React's event object as
    // that list — and the blanket answer throws on `only.includes` before it
    // resolves anything. A bare `toHaveBeenCalled` cannot see this.
    expect(onKeepMyChanges.mock.calls[0],
      'the blanket answer names no fields').toEqual([]);
    expect(onUseCloudVersion.mock.calls[0]).toEqual([]);
  });

  it('SR-conflict-and-failure: an unanswered question and a failed sync are shown together', () => {
    const onKeepMyChanges = vi.fn();
    // A rejected answer: the transport failed, and the question it was about
    // is still open. Replacing the choice with a generic Retry would leave the
    // person a button that cannot unlock the key (see the coordinator's lock
    // rule) and no way back to the decision they were asked to make.
    // canRetrySync TRUE: a conflict result really does arm a retryable, so
    // this is the live case. A generic Retry still cannot unlock a conflicted
    // key — the choice is the way out, and it is the only one offered.
    renderRow({ saveStatus: 'cloud-failed', hasConflict: true, canRetrySync: true, onKeepMyChanges });

    expect(screen.getByText('home.actions.profileCloudFailed'),
      'the sync failure is still reported').toBeTruthy();
    expect(screen.queryByTestId('retry-sync'),
      'with no Retry standing in for the decision').toBeNull();
    fireEvent.click(screen.getByTestId('conflict-keep-mine'));
    expect(onKeepMyChanges, 'and the question is still answerable').toHaveBeenCalledTimes(1);
  });

  it.each(['cloud-failed', 'saved', 'idle'] as const)(
    'explains the pending choice after the latest save status becomes %s', (saveStatus) => {
      renderRow({ saveStatus, hasConflict: true });
      expect(screen.getByText('home.actions.profileConflict')).toBeVisible();
      expect(screen.getByTestId('conflict-keep-mine')).toBeVisible();
      expect(screen.getByTestId('conflict-use-cloud')).toBeVisible();
    },
  );

  it('SR-conflict-retired: no controls once the question itself is gone', () => {
    // The complement of the two above: `hasConflict` is what draws them, so a
    // saveStatus that still says 'conflict' after the list was retired must
    // not leave buttons bound to nothing.
    renderRow({ saveStatus: 'conflict', hasConflict: false });
    expect(screen.queryByText('home.actions.profileConflict')).toBeNull();
    expect(screen.queryByTestId('conflict-keep-mine')).toBeNull();
    expect(screen.queryByTestId('conflict-use-cloud')).toBeNull();
  });

  it('a question that was already answered elsewhere is SHOWN, with no controls behind it', () => {
    const onKeepMyChanges = vi.fn();
    const onRetrySync = vi.fn();
    renderRow({ saveStatus: 'conflict-stale', onKeepMyChanges, onRetrySync });

    // Visible, or the click reads as a button that does nothing.
    expect(screen.getByTestId('conflict-stale').textContent)
      .toContain('home.actions.profileConflictStale');
    // And no way back to a question that is gone: neither resolve control nor
    // a retry, because there is nothing behind either of them.
    expect(screen.queryByTestId('conflict-keep-mine')).toBeNull();
    expect(screen.queryByTestId('conflict-use-cloud')).toBeNull();
    expect(screen.queryByTestId('retry-sync')).toBeNull();
  });

  it('a question that went away without an answer says so, and only so, with no controls behind it', () => {
    renderRow({ saveStatus: 'conflict-gone', canRetrySync: true });
    expect(screen.getByTestId('conflict-gone').textContent).toContain('home.actions.profileConflictGone');
    expect(screen.queryByText('home.actions.profileConflictStale'), 'nobody is said to have answered it').toBeNull();
    expect(screen.queryByTestId('conflict-keep-mine')).toBeNull();
    expect(screen.queryByTestId('retry-sync')).toBeNull();
  });

  it('a Keep refused because other tabs typed different values keeps the question answerable', () => {
    const onUseCloudVersion = vi.fn();
    renderRow({ saveStatus: 'conflict-several-typed', hasConflict: true, onUseCloudVersion });
    expect(screen.queryByText('home.actions.profileConflict')).toBeNull();
    expect(screen.getByTestId('conflict-several-typed').textContent)
      .toContain('home.actions.profileConflictSeveralTyped');
    fireEvent.click(screen.getByTestId('conflict-use-cloud'));
    expect(onUseCloudVersion).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('conflict-keep-mine')).toBeTruthy();
  });

  it('a question a newer version of the page asked shows the reload message, once, instead of the two buttons', () => {
    renderRow({ saveStatus: 'conflict-newer-build', hasConflict: true, conflictHeldForNewerBuild: true, canRetrySync: true });
    expect(screen.queryByText('home.actions.profileConflict')).toBeNull();
    expect(screen.getAllByTestId('conflict-newer-build').map((node) => node.textContent))
      .toEqual(['home.actions.profileConflictNewerBuild']);
    expect(screen.queryByTestId('conflict-keep-mine')).toBeNull();
    expect(screen.queryByTestId('conflict-use-cloud')).toBeNull();
    expect(screen.queryByTestId('retry-sync')).toBeNull();
  });

  it('keeps the reload message on screen while the status line says something else', () => {
    renderRow({ saveStatus: 'cloud-failed', hasConflict: true, conflictHeldForNewerBuild: true, canRetrySync: true });
    expect(screen.queryByText('home.actions.profileConflict')).toBeNull();
    expect(screen.getAllByTestId('conflict-newer-build').map((node) => node.textContent))
      .toEqual(['home.actions.profileConflictNewerBuild']);
    expect(screen.queryByTestId('conflict-keep-mine')).toBeNull();
    expect(screen.queryByTestId('retry-sync')).toBeNull();
  });

  // Checklist M179: on a 390 px phone the message and the two answer buttons
  // shared one line, and each button was squeezed to three or four lines.
  // jsdom has no layout, so this pins the class that moves them under it.
  it('lets the answer buttons move under the message when both do not fit on one line', () => {
    renderRow({ saveStatus: 'cloud-failed', hasConflict: true, canRetrySync: true });
    const line = screen.getByTestId('profile-save-problem');
    expect(line).toContainElement(screen.getByTestId('conflict-keep-mine'));
    expect([...line.classList], 'the status line wraps').toContain('flex-wrap');
    expect([...line.classList].filter((name) => name.endsWith('flex-nowrap')), 'at every width').toEqual([]);
  });

  // jsdom has no layout; cloud-save-scenarios.spec.ts measures these at 390 px.
  it.each([
    [{ hasConflict: true }, ['conflict-keep-mine', 'conflict-use-cloud']],
    [{ saveStatus: 'cloud-failed', canRetrySync: true }, ['retry-sync']],
    [{ saveStatus: 'device-failed', canRetrySync: true }, ['retry-sync']],
    [{ saveStatus: 'error', canRetrySync: true }, ['retry-sync']],
  ] as const)('with %o every answer is a full thumb target', (state, ids) => {
    renderRow(state as never);
    for (const id of ids) expect(screen.getByTestId(id)).toHaveClass('min-h-11', 'px-4');
  });

  // Checklist M179: the other side can be another tab of this browser, not
  // another device, and the question is answered with the two buttons.
  it.each([
    ['en', 'Changed somewhere else — this edit was not saved yet. Choose which version to keep.'],
    ['zh', '在别处改过了 —— 这次编辑还没保存，请选择保留哪一版。'],
  ] as const)('an open question says in %s that the field was changed somewhere else, beside the two answers', (locale, text) => {
    renderRow({ saveStatus: 'conflict', hasConflict: true, t: ((key: string) => translate(locale, key)) as never });
    expect(screen.getByText(text)).toBeVisible();
    expect(screen.getByTestId('conflict-keep-mine')).toBeVisible();
    expect(screen.getByTestId('conflict-use-cloud')).toBeVisible();
  });

  it('is disabled and says it is working while a submit is in flight', () => {
    renderRow({ isSubmitting: true });
    expect(screen.getByTestId('generate-matches')).toBeDisabled();
    expect(screen.getByTestId('generate-matches').textContent).toContain('home.actions.generating');
  });
});


describe('SubmitRow — an empty opportunity selection', () => {
  it('explains the missing types, disables Generate, and does not submit', () => {
    const onSubmit = vi.fn();
    renderRow({ isValid: false, missingSeekingTypes: true, onSubmit });
    const button = screen.getByTestId('generate-matches');
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription('home.validation.seekingRequired');
    expect(screen.queryByText('home.validation.requiredFields')).not.toBeInTheDocument();
    fireEvent.click(button);
    expect(onSubmit).not.toHaveBeenCalled();
  });
});


describe('SubmitRow — background profile checks', () => {
  it.each(['failed', 'deleted'] as const)('keeps a separate %s notice and retries reading without saving or matching', (profileRefreshStatus) => {
    const onRetryProfileRefresh = vi.fn(), onRetrySync = vi.fn(), onSubmit = vi.fn();
    renderRow({ profileRefreshStatus, onRetryProfileRefresh, onRetrySync, onSubmit,
      saveStatus: 'cloud-failed', canRetrySync: true });
    expect(screen.getByTestId('generate-matches')).toBeDisabled();
    expect(screen.getByTestId('home-profile-refresh-status')).toHaveTextContent(
      profileRefreshStatus === 'deleted' ? 'home.actions.profileRefreshDeleted' : 'home.actions.profileRefreshFailed');
    expect(screen.getByText('home.actions.profileCloudFailed')).toBeVisible();
    expect(screen.queryByTestId('retry-sync')).toBeNull();
    fireEvent.click(screen.getByTestId('retry-profile-refresh'));
    expect(onRetryProfileRefresh.mock.calls).toEqual([[]]);
    expect(onRetrySync).not.toHaveBeenCalled(); expect(onSubmit).not.toHaveBeenCalled();
  });

  it('makes an explicit pending check unavailable for duplicate reads and matching, and then says what the save did', () => {
    renderRow({ profileRefreshStatus: 'checking', onRetryProfileRefresh: vi.fn(), saveStatus: 'saved' });
    expect(screen.getByTestId('generate-matches')).toBeDisabled();
    expect(screen.getByTestId('home-profile-refresh-status')).toHaveTextContent('home.actions.profileRefreshing');
    expect(screen.queryByTestId('retry-profile-refresh')).toBeNull();
    cleanup();
    renderRow({ profileRefreshStatus: 'ready', saveStatus: 'saved' });
    expect(screen.getByText('home.actions.profileSaved')).toBeVisible();
  });

  it('retains the conflict question while a failed read pauses its answer buttons', () => {
    renderRow({ profileRefreshStatus: 'failed', hasConflict: true, saveStatus: 'conflict' });
    expect(screen.getByTestId('conflict-keep-mine')).toBeVisible();
    expect(screen.getByTestId('conflict-keep-mine')).toBeDisabled();
    expect(screen.getByTestId('conflict-use-cloud')).toBeDisabled();
  });

  it('has no refresh banner once the read is ready', () => {
    renderRow({ profileRefreshStatus: 'ready', onRetryProfileRefresh: vi.fn() });
    expect(screen.getByTestId('generate-matches')).toBeEnabled();
    expect(screen.queryByTestId('home-profile-refresh-status')).toBeNull();
  });
  it('holds Generate, Retry and the conflict answers, and says why, while a guest-profile restore is unresolved', () => {
    const onSubmit = vi.fn(), onRetrySync = vi.fn();
    renderRow({ guestRestoreHeld: true, saveStatus: 'cloud-failed', canRetrySync: true, hasConflict: true, onSubmit, onRetrySync });
    expect(screen.getByTestId('generate-matches')).toBeDisabled();
    expect(screen.getByTestId('guest-restore-hold')).toHaveTextContent('home.actions.guestRestoreHold');
    expect(screen.queryByTestId('retry-sync')).toBeNull();
    expect(screen.getByTestId('conflict-keep-mine')).toBeDisabled();
    expect(screen.getByTestId('conflict-use-cloud')).toBeDisabled();
    expect(screen.queryByTestId('home-profile-refresh-status')).toBeNull();
  });
});

describe('SubmitRow — the bar at the bottom of the window', () => {
  const bar = () => screen.getByTestId('generate-bar');

  it('holds the one Generate button, and the one line that is announced', () => {
    renderRow({ saveStatus: 'saved' });
    expect(screen.getAllByTestId('generate-matches')).toHaveLength(1);
    expect(bar()).toContainElement(screen.getByTestId('generate-matches'));
    expect(bar()).toContainElement(screen.getByRole('status'));
    expect(screen.getByRole('status')).toHaveTextContent('home.actions.profileSaved');
  });

  it.each([
    [{ hydrationState: 'failed' }, 'home.bar.loadFailed', 'retry-profile-load'],
    [{ profileRefreshStatus: 'failed', onRetryProfileRefresh: vi.fn() }, 'home.bar.paused', 'retry-profile-refresh'],
    [{ guestRestoreHeld: true }, 'home.bar.paused', 'guest-restore-hold'],
    [{ hasConflict: true }, 'home.bar.conflict', 'conflict-keep-mine'],
    [{ saveStatus: 'cloud-failed', canRetrySync: true }, 'home.bar.cloudFailed', 'retry-sync'],
    [{ saveStatus: 'device-failed', canRetrySync: true }, 'home.bar.deviceFailed', 'retry-sync'],
    [{ saveStatus: 'error', canRetrySync: true }, 'home.bar.notSaved', 'retry-sync'],
    [{ saveStatus: 'conflict-gone' }, 'home.bar.settled', 'conflict-gone'],
  ] as const)('with %o says one short line, and links to where the page explains it', (state, line, control) => {
    renderRow(state as never);
    expect(screen.getByRole('status')).toHaveTextContent(line);
    const review = screen.getByRole('link', { name: 'home.bar.review' });
    const target = document.querySelector(review.getAttribute('href')!)!;
    expect(target).toContainElement(screen.getByTestId(control));
    expect(bar()).not.toContainElement(screen.getByTestId(control));
  });

  it('leaves the page room for its own height, and gives it back on the way out', () => {
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, get: () => 88 });
    try {
      const { unmount } = renderRow();
      expect(document.body.style.paddingBottom).toBe('88px');
      expect(document.documentElement.style.scrollPaddingBottom).toBe('calc(88px + 1rem)');
      // The header is fixed over the top of the page in the same way.
      expect(document.documentElement.style.scrollPaddingTop).toBe('4rem');
      unmount();
      expect(document.body.style.paddingBottom).toBe('');
      expect(document.documentElement.style.scrollPaddingBottom).toBe('');
      expect(document.documentElement.style.scrollPaddingTop).toBe('');
    } finally {
      delete (HTMLElement.prototype as { offsetHeight?: number }).offsetHeight;
    }
  });
});
