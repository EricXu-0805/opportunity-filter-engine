import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AuthState } from './supabase';

const auth = vi.hoisted(() => ({
  get: vi.fn<() => Promise<unknown>>(), listener: null as null | ((state: unknown) => void), stop: vi.fn(),
}));
vi.mock('./supabase', () => ({
  getAuthState: () => auth.get(),
  onAuthChange: (listener: (state: unknown) => void) => { auth.listener = listener; return auth.stop; },
}));

import { useSignedOut } from './use-signed-out';

const state = (session: object | null, isAnonymous = false) => ({ session, isAnonymous }) as unknown as AuthState;

describe('useSignedOut', () => {
  beforeEach(() => { auth.get.mockReset(); auth.stop.mockReset(); });

  it.each([
    ['no session', state(null), true],
    ['a guest\'s anonymous session', state({}, true), true],
    ['an account', state({}), false],
  ])('answers for %s, and not before it knows', async (_label, value, expected) => {
    auth.get.mockResolvedValue(value);
    const { result } = renderHook(() => useSignedOut());
    expect(result.current).toBeNull();
    await waitFor(() => expect(result.current).toBe(expected));
  });

  it('does not call a visitor signed out because the check failed', async () => {
    auth.get.mockRejectedValue(new Error('offline'));
    const { result } = renderHook(() => useSignedOut());
    await waitFor(() => expect(result.current).toBe(false));
  });

  it('follows a sign-in, which a slower first read cannot undo', async () => {
    let answer: (value: unknown) => void = () => {};
    auth.get.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const { result, unmount } = renderHook(() => useSignedOut());
    act(() => auth.listener!(state({})));
    expect(result.current).toBe(false);
    await act(async () => { answer(state(null)); });
    expect(result.current).toBe(false);
    unmount();
    expect(auth.stop).toHaveBeenCalledTimes(1);
  });
});
