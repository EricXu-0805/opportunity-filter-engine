'use client';

import { hasInterest, interestLabel, toggleInterest } from '@/lib/interest-suggestions';

/** Research topics as toggles over a text box: a chosen one is an entry in
 *  the box, and one typed there shows as chosen. */
export function TopicToggles({ topics, text, onChange, label, locale, disabled = false }: {
  topics: readonly string[];
  text: string;
  onChange: (next: string) => void;
  label: string;
  locale: string;
  disabled?: boolean;
}) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-2">
      {topics.map((topic) => {
        const chosen = hasInterest(text, topic);
        return (
          <button
            key={topic}
            type="button"
            aria-pressed={chosen}
            disabled={disabled}
            onClick={() => onChange(toggleInterest(text, topic))}
            className={`min-h-11 rounded-full border px-3 text-xs transition-colors disabled:opacity-60 sm:min-h-8 ${
              chosen
                ? 'border-indigo-600 bg-indigo-600 text-white hover:bg-indigo-700'
                : 'border-indigo-100 bg-indigo-50 text-indigo-700 hover:bg-indigo-100'
            }`}
          >
            {interestLabel(topic, locale)}
          </button>
        );
      })}
    </div>
  );
}
