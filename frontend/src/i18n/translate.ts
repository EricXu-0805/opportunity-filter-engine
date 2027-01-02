import { en } from './en';

export const LOCALES = ['en', 'zh'] as const;
export type Locale = typeof LOCALES[number];
export const DEFAULT_LOCALE: Locale = 'en';
export type Dictionary = typeof en;

/** A page in English downloads English alone. The other language is added by
 *  ./client when the page is in it, and by ./server for every page. */
const loaded: Partial<Record<Locale, Dictionary>> = { en };

export function hasTexts(locale: Locale): boolean {
  return locale in loaded;
}

export function addTexts(locale: Locale, texts: Dictionary): void {
  loaded[locale] = texts;
}

type Path = string;

type DeepValue = string | DeepObj;
interface DeepObj { [key: string]: DeepValue }

export function resolvePath(dict: DeepObj, path: Path): string | undefined {
  const parts = path.split('.');
  let cur: DeepValue = dict;
  for (let i = 0; i < parts.length; i++) {
    if (typeof cur !== 'object' || cur === null) return undefined;
    // Catalog names can contain literal dots ("Michael G. Foster School of
    // Business"), which naive splitting would shred — prefer an exact-key
    // match on the remaining path before descending segment by segment.
    const rest = parts.slice(i).join('.');
    if (i < parts.length - 1 && typeof (cur as DeepObj)[rest] === 'string') {
      return (cur as DeepObj)[rest] as string;
    }
    if (!(parts[i] in cur)) return undefined;
    cur = (cur as DeepObj)[parts[i]];
  }
  return typeof cur === 'string' ? cur : undefined;
}

export function interpolate(template: string, vars: Record<string, string | number>): string {
  return template.replace(/\{(\w+)\}/g, (match, key) => {
    const v = vars[key];
    return v === undefined || v === null ? match : String(v);
  });
}

export function translate(
  locale: Locale,
  path: Path,
  vars?: Record<string, string | number>,
): string {
  const dict = loaded[locale] ?? en;
  const resolved = resolvePath(dict as DeepObj, path);
  if (resolved === undefined) {
    const fallback = resolvePath(en as DeepObj, path);
    if (fallback === undefined) return path;
    return vars ? interpolate(fallback, vars) : fallback;
  }
  return vars ? interpolate(resolved, vars) : resolved;
}

export function isLocale(v: unknown): v is Locale {
  return typeof v === 'string' && (LOCALES as readonly string[]).includes(v);
}

export function normalizeLocale(v: string | undefined | null): Locale {
  if (!v) return DEFAULT_LOCALE;
  const lower = v.toLowerCase();
  if (lower.startsWith('zh')) return 'zh';
  if (lower.startsWith('en')) return 'en';
  return isLocale(v) ? (v as Locale) : DEFAULT_LOCALE;
}
