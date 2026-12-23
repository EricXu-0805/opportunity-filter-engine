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

  it('waits for the release when the thumb is held still', () => {
    fireEvent.pointerDown(screen.getByRole('slider'));
    drag(5, 10);
    act(() => { vi.advanceTimersByTime(1000); });
    drag(15, 20);
    expect(applied).not.toHaveBeenCalled();
    // The pointer is often off the track by the time it is released.
    fireEvent.pointerUp(document.body);
    act(() => { vi.advanceTimersByTime(250); });
    expect(applied.mock.calls).toEqual([[20]]);
  });

  // WebKit sends no pointerup after a press that opens the context menu.
  it.each([
    ['right-click', { button: 2 }],
    ['Ctrl-click', { button: 0, ctrlKey: true }],
  ])('still applies arrow-key steps after a %s that is never released', (_name, press) => {
    fireEvent.pointerDown(screen.getByRole('slider'), press);
    drag(5, 10);
    act(() => { vi.advanceTimersByTime(250); });
    expect(applied.mock.calls).toEqual([[10]]);
  });

  it('keeps the button text, which sets where the panel sits, until the value is applied', () => {
    drag(5, 10);
    expect(screen.getByText('results.minScore.button')).toBeInTheDocument();
    expect(screen.getByText('10')).toBeInTheDocument();
    act(() => { vi.advanceTimersByTime(250); });
    expect(screen.getByText('results.minScore.buttonActive:10')).toBeInTheDocument();
  });

  it('done keeps the last position', () => {
    drag(5, 10);
    fireEvent.click(screen.getByText('results.minScore.done'));
    act(() => { vi.advanceTimersByTime(250); });
    expect(applied.mock.calls).toEqual([[10]]);
  });
});
