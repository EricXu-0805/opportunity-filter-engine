'use client';

/** What the next AI click uses, or what the last one used. Nothing while the ledger is off. */
export default function AiUsageLine({ id, enabled, text, className = '' }: {
  id: string; enabled: boolean; text: string; className?: string;
}) {
  return enabled ? <p id={id} role="status" data-testid={id} className={`text-xs text-gray-600 ${className}`}>{text}</p> : null;
}
