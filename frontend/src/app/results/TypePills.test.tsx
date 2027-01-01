import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { TypePills } from './TypePills';

it('lets a student narrow the list to one kind, and back to all of them', () => {
  const onChange = vi.fn();
  const show = (value?: 'professor') => (
    <TypePills value={value} types={['professor', 'summer_program', 'internship']} onChange={onChange} t={(key) => key} />
  );
  const { rerender } = render(show());
  expect(screen.getByRole('group', { name: 'results.kinds.aria' })).toBeInTheDocument();
  expect(screen.getAllByRole('button').map((pill) => [pill.textContent, pill.getAttribute('aria-pressed')])).toEqual([
    ['results.kinds.all', 'true'], ['results.kinds.professor', 'false'],
    ['results.kinds.summer_program', 'false'], ['results.kinds.internship', 'false'],
  ]);
  fireEvent.click(screen.getByRole('button', { name: 'results.kinds.professor' }));
  expect(onChange).toHaveBeenLastCalledWith('professor');

  rerender(show('professor'));
  expect(screen.getByRole('button', { name: 'results.kinds.professor' })).toHaveAttribute('aria-pressed', 'true');
  fireEvent.click(screen.getByRole('button', { name: 'results.kinds.all' }));
  expect(onChange).toHaveBeenLastCalledWith(undefined);
});
