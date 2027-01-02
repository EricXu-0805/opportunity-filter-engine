import { en } from './en';
import { LOCALES, DEFAULT_LOCALE } from './translate';
import type { Dictionary, Locale } from './translate';
import { zh } from './zh';

// Both languages, for the server and the tests. Code that runs in the browser
// goes through ./translate, which starts with one.
export { en, zh, LOCALES, DEFAULT_LOCALE };
export type { Dictionary, Locale };

export const dictionaries: Record<Locale, Dictionary> = {
  en,
  zh: zh as unknown as Dictionary,
};
