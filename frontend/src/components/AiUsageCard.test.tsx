import { beforeEach, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';

const read = vi.hoisted(() => vi.fn());
vi.mock('@/lib/api', () => ({ getAiUsage: () => read() }));
vi.mock('@/lib/supabase', () => ({ onAuthChange: () => () => {} }));
import { LanguageProvider } from '@/i18n/client';
import { refreshAiUsage } from '@/lib/use-ai-usage';
import AiUsageCard from './AiUsageCard';
vi.mock('next/navigation', () => ({ useRouter: () => ({ refresh: () => {} }) }));

const action = { id: 'a', kind: 'email', parentId: null, opportunityId: 'opp/1', state: 'charged', source: 'gift', cents: 0,
  createdAt: '2027-01-01T18:00:00Z', settledAt: null, editsUsed: 0 };
const usage = (over = {}) => ({ gift: { email: 2, resume: 1, resetsAt: '2027-02-01T00:00:00+00:00' }, package: { email: 0, resume: 0, nextExpiresAt: null },
  balanceCents: 0, includedEdits: 3, prices: { email: 80, resume: 80, edit: 10 }, freeRepeats: { email: 2, resume: 39, edit: 2 }, actions: [], ...over });
const show = async (locale: 'en' | 'zh' = 'en') => {
  const view = render(<LanguageProvider initialLocale={locale}><AiUsageCard /></LanguageProvider>);
  await act(async () => {});
  return view;
};
beforeEach(async () => { read.mockReset(); read.mockResolvedValue('off'); await refreshAiUsage(); });

it('is not on the page while usage is not counted', async () => {
  const { container } = await show();
  expect(container).toBeEmptyDOMElement();
});
it('shows what is left, when it returns and what each action used', async () => {
  read.mockResolvedValue(usage({ balanceCents: 240, actions: [action, { ...action, id: 'b', kind: 'edit', source: 'included' },
    { ...action, id: 'c', kind: 'edit', source: 'balance', cents: 10 }, { ...action, id: 'd', kind: 'resume', state: 'released', opportunityId: null }] }));
  await show();
  expect(screen.getByText('Free emails left').nextSibling).toHaveTextContent('2');
  expect(screen.getByText('Back to full on February 1.')).toBeInTheDocument();
  expect(screen.getByText('Balance: $2.40.')).toBeInTheDocument();
  expect(screen.queryByText(/Package/)).toBeNull();
  const rows = screen.getAllByRole('listitem', { hidden: true }).map((item) => item.textContent);
  expect(rows[0]).toMatch(/^Email.*1 free email.*View opportunity$/);
  expect(rows[1]).toContain('Included edit');
  expect(rows[2]).toContain('$0.10');
  expect(rows[3]).toMatch(/^Résumé.*Nothing used$/);
  expect(screen.getAllByRole('link', { hidden: true })[0]).toHaveAttribute('href', '/opportunities/opp%2F1');
});
it('offers another try when the allowance could not be read', async () => {
  read.mockRejectedValue(Object.assign(new Error('x'), { code: 'AI_LEDGER_UNAVAILABLE' }));
  await show('zh');
  expect(screen.getByRole('status')).toHaveTextContent('暂时读不到你的 AI 额度。');
  read.mockResolvedValue(usage());
  await act(async () => { fireEvent.click(screen.getByRole('button')); });
  expect(screen.getByText('2月1日恢复。')).toBeInTheDocument();
});
