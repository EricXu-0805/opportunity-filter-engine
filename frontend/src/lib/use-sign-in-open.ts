'use client';

import { useEffect, useRef } from 'react';
import { useAuthModal } from './auth-modal-context';

/** For the key handler of a window the sign-in can open over: its Escape and Tab then belong to the sign-in. */
export function useSignInOpen(): { readonly current: boolean } {
  const { open } = useAuthModal();
  const ref = useRef(false);
  // After the key event that closed it, so that Escape does not close both.
  useEffect(() => {
    if (open) { ref.current = true; return; }
    const timer = setTimeout(() => { ref.current = false; }, 0);
    return () => clearTimeout(timer);
  }, [open]);
  return ref;
}
