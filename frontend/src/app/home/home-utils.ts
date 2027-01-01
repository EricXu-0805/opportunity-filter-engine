import type { ProfileData } from '@/lib/types';
import { hasSelectedSeekingType, type TFunc } from './types';

// formatRelativeAge lived here and returned hardcoded English. It is now
// lib/humanize-time.formatAgo, which renders through the dictionary.

export function translateKey(t: TFunc, namespace: string, name: string): string {
  const key = `${namespace}.${name}`;
  const out = t(key);
  return out === key ? name : out;
}

export type ProfileCheckKey = 'academic' | 'skills' | 'interests' | 'resume' | 'type';

/**
 * The one list of what a complete profile has, read by the results page's
 * completeness hint. Any other surface that counts reads it too: two lists
 * once told one student "4/5" on one page and "2/4" on the next.
 */
export function profileChecks(profile: ProfileData): Array<{ key: ProfileCheckKey; done: boolean }> {
  return [
    { key: 'academic', done: !!profile.college && !!profile.major && !!profile.grade },
    { key: 'skills', done: (profile.skills?.length ?? 0) >= 2 },
    { key: 'interests', done: !!profile.research_interests?.trim() },
    { key: 'resume', done: !!profile.resume_text?.trim() },
    // The form and the match request both default a missing field to
    // Research + Summer program; this has to count the same selection.
    { key: 'type', done: hasSelectedSeekingType(profile) },
  ];
}
