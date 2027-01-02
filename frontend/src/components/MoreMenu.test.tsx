import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { MoreMenu } from './MoreMenu';

function show() {
  const chosen = vi.fn();
  render(
    <>
      <MoreMenu label="More" ariaLabel="More actions for Ada Example">
        {(close) => <button type="button" onClick={() => { close(); chosen(); }}>Tailor</button>}
      </MoreMenu>
      <p>outside</p>
    </>,
  );
  const button = screen.getByRole('button', { name: 'More actions for Ada Example' });
  return { button, chosen };
}

describe('MoreMenu', () => {
  it('opens its panel, says so, and runs an action with focus back on the button', () => {
    const { button, chosen } = show();
    expect(button).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('Tailor')).toBeNull();
    fireEvent.click(button);
    expect(button).toHaveAttribute('aria-expanded', 'true');
    expect(document.getElementById(button.getAttribute('aria-controls')!)).toContainElement(screen.getByText('Tailor'));
    fireEvent.click(screen.getByText('Tailor'));
    expect(chosen).toHaveBeenCalledOnce();
    expect(screen.queryByText('Tailor')).toBeNull();
    expect(button).toHaveFocus();
  });

  it('closes on Escape, with focus back on the button, and on a press outside', () => {
    const { button } = show();
    fireEvent.click(button);
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(screen.queryByText('Tailor')).toBeNull();
    expect(button).toHaveFocus();
    fireEvent.click(button);
    fireEvent.mouseDown(screen.getByText('outside'));
    expect(screen.queryByText('Tailor')).toBeNull();
  });

  it('stays open while a dialog opened from it is used or closed', () => {
    const { button } = show();
    fireEvent.click(button);
    const dialog = document.body.appendChild(Object.assign(document.createElement('div'), { textContent: 'dialog' }));
    dialog.setAttribute('role', 'dialog');
    fireEvent.mouseDown(dialog);
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.getByText('Tailor')).toBeInTheDocument();
    dialog.remove();
  });
});
