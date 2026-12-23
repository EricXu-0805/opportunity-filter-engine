/* @vitest-environment jsdom */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MinScoreFilter } from './MinScoreFilter';

const applied = vi.fn();

function Harness() {
  const [value, setValue] = useState(0);
  return (
    <MinScoreFilter
      value={value}
      onChange={(next) => { applied(next); setValue(next); }}
      t={(key, vars) => (vars ? `${key}:${vars.value}` : key)}
    />
  );
}

describe('MinScoreFilter', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    applied.mockReset();
    render(<Harness />);
    fireEvent.click(screen.getByRole('button'));
  });
  afterEach(() => { vi.useRealTimers(); });

  const drag = (...stops: number[]) => {
    for (const stop of stops) {
      fireEvent.change(screen.getByRole('slider'), { target: { value: String(stop) } });
      act(() => { vi.advanceTimersByTime(60); });
    }
  };

  it('applies one value for a whole drag and shows every step on the way', () => {
    drag(5, 10, 15, 20, 25);
    expect(screen.getByRole('slider')).toHaveValue('25');
    expect(applied).not.toHaveBeenCalled();
    act(() => { vi.advanceTimersByTime(250); });
    expect(applied.mock.calls).toEqual([[25]]);
    expect(screen.getByRole('slider')).toHaveValue('25');
  });

  it('reset applies at once and drops the drag that was waiting', () => {
    drag(5, 10);
    fireEvent.click(screen.getByText('results.minScore.reset'));
    act(() => { vi.advanceTimersByTime(500); });
    expect(applied.mock.calls).toEqual([[0]]);
    expect(screen.getByRole('slider')).toHaveValue('0');
  });

  it('done keeps the last position', () => {
    drag(5, 10);
    fireEvent.click(screen.getByText('results.minScore.done'));
    act(() => { vi.advanceTimersByTime(250); });
    expect(applied.mock.calls).toEqual([[10]]);
  });
});
