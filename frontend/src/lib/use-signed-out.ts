'use client';

import { useEffect, useState } from 'react';
import { getAuthState, onAuthChange, type AuthState } from './supabase';

/**
 * Whether this visitor has no account session: null until that is known.
 *
 * An anonymous session counts as signed out. It is how a guest's own records
 * work at all, not an account they made. A check that fails answers false, so
 * the page falls back to its "not ready" wording instead of guessing.
 */
export function useSignedOut(): boolean | null {
  const [signedOut, setSignedOut] = useState<boolean | null>(null);
  useEffect(() => {
    let active = true;
    let observed = false;
    const accept = ({ session, isAnonymous }: AuthState) => { if (active) setSignedOut(!session || isAnonymous); };
    const stop = onAuthChange((state) => { observed = true; accept(state); });
    getAuthState().then(
      (state) => { if (!observed) accept(state); },
      () => { if (active && !observed) setSignedOut(false); },
    );
    return () => { active = false; stop(); };
  }, []);
  return signedOut;
}
