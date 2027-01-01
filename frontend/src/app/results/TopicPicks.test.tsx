import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { translate } from '@/i18n/translate';
import { TopicPicks } from './TopicPicks';

function show(overrides: Partial<React.ComponentProps<typeof TopicPicks>> = {}) {
  const onApply = vi.fn();
  const locale = overrides.locale ?? 'en';
  function Host() {
    const [text, setText] = useState('');
    return (
      <TopicPicks major="Computer Science" college="Grainger College of Engineering" text={text} onTextChange={setText}
        busy={false} failed={false} disabled={false} onApply={onApply} locale={locale}
        t={(key, vars) => translate(locale as 'en' | 'zh', key, vars)} {...overrides} />
    );
  }
  render(<Host />);
  return onApply;
}
const box = () => screen.getByRole('textbox');
const update = () => screen.getByRole('button', { name: 'Update list' });

describe('Topics for a student who gave none', () => {
  it('offers the topics of the major, and saves what was picked with what was typed', () => {
    const onApply = show();
    expect(update()).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Computer Vision' }));
    expect(screen.getByRole('button', { name: 'Computer Vision' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.change(box(), { target: { value: `${(box() as HTMLInputElement).value}, 3D scene reconstruction` } });
    fireEvent.click(update());
    expect(onApply).toHaveBeenCalledExactlyOnceWith('Computer Vision, 3D scene reconstruction');
  });

  it('takes a topic back, and saves nothing when none is left', () => {
    const onApply = show();
    const topic = screen.getByRole('button', { name: 'Robotics' });
    fireEvent.click(topic);
    fireEvent.click(topic);
    expect(box()).toHaveValue('');
    fireEvent.submit(screen.getByTestId('topic-picks'));
    expect(onApply).not.toHaveBeenCalled();
  });

  it('writes topics in English under Chinese names', () => {
    const onApply = show({ locale: 'zh' });
    fireEvent.click(screen.getByRole('button', { name: '计算机视觉' }));
    fireEvent.click(screen.getByRole('button', { name: '更新列表' }));
    expect(onApply).toHaveBeenCalledExactlyOnceWith('Computer Vision');
  });

  it('shows six topics on a phone, and the rest on request', () => {
    show();
    const hidden = () => screen.getByRole('group', { name: 'Suggested topics' }).querySelectorAll('.max-sm\\:hidden').length;
    expect(hidden()).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole('button', { name: 'More topics' }));
    expect(hidden()).toBe(0);
    expect(screen.queryByRole('button', { name: 'More topics' })).toBeNull();
  });

  it('keeps what was written when it could not be saved, and says so', () => {
    const onApply = show({ text: 'Robotics', failed: true });
    expect(screen.getByRole('status')).toHaveTextContent('Your topics were not saved.');
    fireEvent.click(update());
    expect(onApply).toHaveBeenCalledExactlyOnceWith('Robotics');
  });

  it('takes one answer at a time', () => {
    const onApply = show({ text: 'Robotics', busy: true });
    expect(screen.getByRole('button', { name: 'Updating…' })).toBeDisabled();
    expect(box()).toBeDisabled();
    fireEvent.submit(screen.getByTestId('topic-picks'));
    expect(onApply).not.toHaveBeenCalled();
  });
});
