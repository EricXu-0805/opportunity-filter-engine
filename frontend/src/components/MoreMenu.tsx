'use client';

import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { MoreHorizontal } from 'lucide-react';

/**
 * A button that opens a small panel of further actions under it. A
 * disclosure, not an ARIA menu, for the reason InteractionStatusMenu gives:
 * it holds links, buttons and a control with a dialog of its own.
 *
 * `children` gets a `close` that puts focus back on the button first, so a
 * dialog opened from here returns focus to something still on the page.
 */
export function MoreMenu({ label, ariaLabel, children }: {
  label: string;
  ariaLabel: string;
  children: (close: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonId = useId();
  const close = () => {
    document.getElementById(buttonId)?.focus();
    setOpen(false);
  };

  useEffect(() => {
    if (!open) return;
    // Opened near the bottom of the screen, the panel would start below it.
    document.getElementById(panelId)?.scrollIntoView?.({ block: 'nearest' });
    // A dialog opened from the panel renders outside it; using it is not
    // leaving the panel, and its Escape closes only itself.
    const inDialog = (target: EventTarget | null) =>
      target instanceof Element && target.closest('[role="dialog"]') !== null;
    const onPointer = (event: MouseEvent | TouchEvent) => {
      if (rootRef.current?.contains(event.target as Node) || inDialog(event.target)) return;
      setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || document.querySelector('[role="dialog"]')) return;
      document.getElementById(buttonId)?.focus();
      setOpen(false);
    };
    document.addEventListener('mousedown', onPointer);
    document.addEventListener('touchstart', onPointer);
    // Capture, so the dialog is still on the page when its Escape is read.
    document.addEventListener('keydown', onKey, true);
    return () => {
      document.removeEventListener('mousedown', onPointer);
      document.removeEventListener('touchstart', onPointer);
      document.removeEventListener('keydown', onKey, true);
    };
  }, [open, buttonId, panelId]);

  return (
    <div ref={rootRef} className="relative">
      <button
        id={buttonId}
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        aria-label={ariaLabel}
        className="inline-flex items-center justify-center gap-1.5 min-h-11 min-w-11 sm:min-h-8 sm:min-w-0 px-2 rounded-lg text-[12px] font-medium text-gray-600 hover:bg-black/[0.05] focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 transition-colors"
      >
        <MoreHorizontal className="w-4 h-4" aria-hidden="true" />
        <span className="hidden sm:inline">{label}</span>
      </button>
      {open && (
        <div
          id={panelId}
          data-more-panel
          className="absolute right-0 top-full z-30 mt-1 w-64 scroll-mb-3 max-w-[calc(100vw-2rem)] space-y-1 rounded-xl border border-gray-100 bg-white p-1.5 shadow-[0_8px_28px_rgba(0,0,0,0.14)]"
        >
          {children(close)}
        </div>
      )}
    </div>
  );
}

/** One action in the panel, for its buttons and links alike. */
export const MORE_ITEM_CLASS = 'flex w-full items-center gap-2 min-h-11 sm:min-h-9 rounded-lg px-3 text-left text-[13px] text-gray-700 hover:bg-gray-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-indigo-500 disabled:opacity-50 disabled:cursor-wait transition-colors';
