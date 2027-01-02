import { deriveDesiredFields } from '@/lib/api';

/**
 * Why a professor is on a student's list, read from the professor's own page.
 *
 * The line quotes the research areas the page lists and names the student's
 * topic they meet. The page's list is `research_areas`, which the server sends
 * only when the source states them, and the keywords unless they are marked
 * `inferred`. Rules only, no model. Keywords we inferred are never quoted as
 * the page's words: they have a state of their own.
 */
export type FacultyBasis =
  /** The page lists an area that names the topic. */
  | { kind: 'names'; areas: string[]; topics: string[] }
  /** The page lists an area with the topic in it, on a narrower subject. */
  | { kind: 'narrower'; areas: string[]; topics: string[] }
  /** The page lists an area that has part of the topic ("signal processing"
   *  for "neural signal processing"). */
  | { kind: 'near'; areas: string[]; topics: string[] }
  /** The topic is the name of the professor's own department, and the page
   *  lists narrower areas. */
  | { kind: 'department'; areas: string[]; topics: string[] }
  /** The page lists areas without the topic; a keyword of ours has it. */
  | { kind: 'tagged'; areas: string[]; topics: string[] }
  /** The page lists an area that names a topic the small model added. */
  | { kind: 'added'; areas: string[]; topics: string[] }
  /** The small model put the professor among the first; no area of the page
   *  (none at all, when `areas` is empty) names a topic. */
  | { kind: 'judged'; areas: string[] }
  /** Everything the page lists is the name of a whole field. */
  | { kind: 'broad'; areas: string[] }
  /** The page lists areas, and no topic of the student's is among them. */
  | { kind: 'other'; areas: string[]; partial: boolean }
  /** The page lists areas; the student gave no topics, or wrote them in a way
   *  we cannot compare with a list. */
  | { kind: 'listed'; areas: string[] }
  /** The page has no list of areas; these are topics we inferred. `judged`:
   *  the small model put the professor among the first, and none of them says
   *  why. */
  | { kind: 'inferred'; topics: string[]; judged?: true }
  | { kind: 'none' };

/** The server keeps this much of the source's text (`faculty_profile_summary_fields`). */
const SOURCE_TEXT_LIMIT = 300;
/** The collectors keep this many keywords, so a list this long may go on. */
const KEYWORD_LIMIT = 8;
/** Longer entries are sentences; the line quotes the part that matters. */
const QUOTE_LIMIT = 70;

// Same table as _INTEREST_INITIALISMS in src/matcher/ranker.py.
const SHORT_FORMS: Record<string, string> = {
  ai: 'artificial intelligence', ml: 'machine learning', dl: 'deep learning', rl: 'reinforcement learning',
  nlp: 'natural language processing', cv: 'computer vision', hci: 'human computer interaction',
  llm: 'large language models', llms: 'large language models', vr: 'virtual reality', xr: 'extended reality',
  iot: 'internet things', bci: 'brain computer interfaces', gis: 'geographic information systems',
  hpc: 'high performance computing', cfd: 'computational fluid dynamics',
  uav: 'unmanned aerial vehicles', uavs: 'unmanned aerial vehicles', gnc: 'guidance navigation control',
  ptsd: 'posttraumatic stress disorder', adhd: 'attention deficit hyperactivity disorder',
};

const JOINERS = new Set(['and', 'or', 'of', 'the', 'in', 'for', 'to', 'a', 'an', 'on', 'with']);

// Names of whole fields and departments. Alone they do not say what a person
// works on. Same idea as _BROAD_FIELDS in src/matcher/ranker.py.
const BROAD = new Set([
  'aerospace', 'animal science', 'anthropology', 'artificial intelligence', 'astronomy', 'biology',
  'chemistry', 'communication', 'computer science', 'computing', 'economics', 'education', 'engineering',
  'english', 'environmental science', 'food science', 'geology', 'history', 'information science',
  'interactive computing', 'law', 'linguistics', 'mathematics', 'philosophy', 'physics', 'political science',
  'psychology', 'research', 'science', 'sociology', 'statistics', 'technology', 'bioengineering',
  'material science', 'molecular biology', 'integrative biology', 'crop science', 'atmospheric science',
  'natural resource', 'civil engineering', 'mechanical engineering', 'electrical engineering',
  'chemical engineering', 'nuclear engineering', 'industrial engineering',
].map((name) => key(name)));

// A topic this general names an area only when the area is that topic.
// "embodied AI" is not what a student who listed AI asked for, and "machine
// learning security" is not security.
const GENERAL = new Set([
  'artificial intelligence', 'security', 'vision', 'design', 'system', 'modeling', 'control', 'data', 'energy',
  'health', 'learning', 'network', 'theory', 'policy', 'optimization', 'sensing', 'imaging', 'software',
  'hardware', 'culture', 'literature', 'history', 'biology', 'chemistry', 'physics', 'statistics', 'economics',
  'education', 'law', 'psychology', 'engineering', 'mathematics', 'genetics', 'art', 'music', 'language',
  'environment', 'medicine', 'healthcare', 'neuroscience', 'finance', 'marketing', 'management',
].map((name) => key(name)));

// Words many fields share. An area with only these in common with a topic is
// not near it. Same idea as _LOW_SIGNAL_ALIGN_TOKENS in src/matcher/ranker.py.
const COMMON = new Set([
  'science', 'scientific', 'computer', 'computing', 'computational', 'data', 'social', 'technology', 'engineering',
  'information', 'system', 'study', 'applied', 'general', 'theory', 'analysis', 'method', 'design', 'development',
  'advanced', 'modern', 'interdisciplinary', 'quantitative', 'research', 'learning', 'application', 'model', 'modeling',
].map((name) => key(name)));

// Words that end a topic without narrowing it ("Asian American communities").
const TAILS = new Set(['study', 'community', 'research', 'topic', 'issue', 'field', 'area']);

// What stands above or beside a list of areas on a page.
const HEADINGS = new Set([
  'research', 'interest', 'interests include', 'research interest', 'research area', 'current research', 'research focus',
  'area', 'expertise', 'areas of expertise', 'overview', 'bio', 'biography', 'dr', 'prof', 'professor', 'how', 'why',
].map((name) => key(name)));
const SENTENCE_LIKE = /\b(my|our|we|his|her|their|is|are|can|will|has|have|this|these|such|which|focus(es)? on|explores?|examines?|investigates?|advances|seeks|aims)\b|^(dr|prof|professor)\b/i;

// What a page lists beside its areas: prizes, venues, memberships, degrees.
const NOT_AN_AREA = new RegExp([
  String.raw`\b(award|awards|awardee|honou?rs?|honou?rable mention|prize|medal|fellow|fellows|fellowship|scholarship)\b`,
  String.raw`\b(conference|symposium|workshop|proceedings|transactions|journal|editor|editorial|best paper)\b`,
  String.raw`\b(american|national|international|ieee|acm|royal)\b.*\b(society|association|academy|institute)\b`,
  String.raw`\b(ph\.?d|m\.?s|b\.?s|m\.?a|b\.?a)\.?(?=\s|,|$).*\b(university|college|institute)\b`,
  // "Ph.D., Cambridge University, 2010" arrives in pieces.
  String.raw`^ph\.?\s?d\b|^(university|college) of\b|\buniversity(\s+\d{4})?$|\bmembership\b`,
  String.raw`\bdean'?s\b|\bcabinet\b|\bcommittee\b|\[email redacted\]`,
  String.raw`\((19|20)\d{2}\)\s*$`,
].join('|'), 'i');

function stem(word: string): string {
  if (word.length <= 3) return word;
  if (word.endsWith('ics')) return word.slice(0, -3);
  if (word.endsWith('ies') && word.length > 5) return `${word.slice(0, -3)}y`;
  let base = word;
  if (base.endsWith('s') && !/(ss|us|is)$/.test(base)) base = base.slice(0, -1);
  return base.endsWith('ic') && base.length > 5 ? base.slice(0, -2) : base;
}

function words(text: string): string[] {
  return text
    // "Artificial Intelligence (AI)" says the same thing twice.
    .replace(/\(\s*[A-Z]{2,6}s?\s*\)/g, ' ')
    .toLowerCase()
    .replace(/[’']s\b/g, '')
    .split(/[^\p{L}\p{N}+#]+/u)
    .filter(Boolean)
    .flatMap((word) => (SHORT_FORMS[word] ?? word).split(' '))
    .filter((word) => !JOINERS.has(word))
    .map(stem);
}

function key(text: string): string {
  return words(text).join(' ');
}

/** The entries of a page's research-area text, as the page writes them. */
export function splitAreas(raw: string): string[] {
  // An arrow points to a link, which is not part of an area.
  const text = raw.replace(/-{2,}>|https?:\/\/\S+/g, '; ');
  const entries: string[] = [];
  let depth = 0;
  let entry = '';
  for (let i = 0; i < text.length; i += 1) {
    const char = text[i];
    if (char === '(') depth += 1;
    if (char === ')') depth = Math.max(0, depth - 1);
    const sentenceEnd = char === '.' && /^\s+\p{Lu}/u.test(text.slice(i + 1))
      && !/\b\p{L}$/u.test(entry.slice(-2)) && !/\b(dr|prof|st|vs)$/i.test(entry);
    // "Robotics: arms and hands", "Robotics - arms and hands"
    const heading = (char === ':' || (/[-–—]/.test(char) && /\s$/.test(entry))) && /^\s/.test(text.slice(i + 1));
    if (char === '\n' || (depth === 0 && (/[,;|•·；，、]/.test(char) || sentenceEnd || heading))) {
      entries.push(entry);
      entry = '';
    } else {
      entry += char;
    }
  }
  entries.push(entry);
  const seen = new Set<string>();
  return entries.flatMap((written) => {
    const area = written.replace(/\s+/g, ' ').trim().replace(/^(and|&|-|–|\(?\d{1,2}[).])\s+/i, '').replace(/\.$/, '').trim();
    const id = key(area);
    if (area.length < 2 || !id || seen.has(id) || HEADINGS.has(id) || NOT_AN_AREA.test(area)) return [];
    seen.add(id);
    return [area];
  });
}

// What a sentence has that says what the work is. "As we grow from infancy to
// adulthood" opens a page and says nothing.
const ABOUT_THE_WORK = /\b(research|stud(?:y|ies)|works?|lab|interests?|focus(?:es)?|investigates?|examines?|explores?|develops?|analyzes?)\b/i;

/** The entries that are pieces of a sentence about the work, not names of areas. */
function proseEntries(text: string): Set<string> {
  return new Set(text.replace(/\b(dr|prof)\.\s/gi, '$1 ').split(/\n|[;•|]|\.\s+(?=\p{Lu})/u)
    .filter((part) => SENTENCE_LIKE.test(part.trim()))
    .flatMap(splitAreas).map(key));
}

const contains = (whole: string[], part: string[]): boolean =>
  part.length > 0 && whole.some((_, at) => part.every((word, i) => whole[at + i] === word));

/** What a student wrote under research interests, as far as it can be compared. */
export interface StudentTopics {
  /** Topics, in the student's words. */
  topics: string[];
  /** Longer text. An area of the page can be found in it; it is never printed. */
  sentences: string[];
  /** Part of it was not read as a topic, so nothing may be said to be missing. */
  unread: boolean;
}

// The words that introduce a topic.
const LEAD_INS = [
  /^(?:[-•*·–]|\(?\d{1,2}[.)])\s*/,
  /^(?:e\.?g\.?,?|for example,?|such as|including|particularly|especially|specifically|mainly|mostly|primarily|also|and|or|as well as|like|applications? of|(?:anything|something|topics?|areas?|fields?) (?:like|such as|about|in|on|related to))\s+/i,
  /^(?:i'?m|i am) (?:(?:very|really|also|most|mostly|quite|particularly|especially|mainly) )*(?:interested|passionate|curious|excited|fascinated)(?: (?:in|about|by))?\s+/i,
  /^(?:i|i'd) (?:(?:really|also|would|want|hope|plan|wish|like|love|enjoy) )+(?:to )?/i,
  /^(?:i |to )(?=(?:study|learn|explore|research|pursue|do|work)\s)/i,
  /^(?:work|working|learn|learning|do research|doing research|research) (?:more )?(?:on|in|about|with)\s+/i,
  /^(?:study(?! (?:of|abroad)\b)|studying|explore|exploring|pursue|learn about)\s+/i,
  /^my (?:(?:main|primary|current|research|academic) )*(?:interests?|focus) (?:(?:is|are|includes?|lies?) )?(?:(?:in|on) )?/i,
  /^(?:research )?interest(?:ed|s)?(?: in|:)\s+/i,
];
// Joins what is studied to how or where: "deep learning for medical images".
const CONNECTORS = /\s+(?:in|for|using|with|within|on|via|through|about|involving|towards?|applied to|related to)\s+/i;
const SPOKEN = /^i\b|\b(i'm|i've|i'd|me|my|we|our|you|they|that|which|who|can|could|would|want|am|is|are|was|have|has|been|because|really|hoping|how|what|why)\b/i;
const COURSES = /\b(taken|took|taking|courses?|coursework)\b/i;
const EAST_ASIAN = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
const VAGUE = new Set(['people', 'application', 'analysis', 'method', 'problem', 'project', 'society', 'machine', 'computer'].map((name) => key(name)));
const MAX_TOPIC_WORDS = 4;

function afterLeadIns(text: string): string {
  let rest = text.trim();
  for (let before = ''; before !== rest;) {
    before = rest;
    for (const pattern of LEAD_INS) rest = rest.replace(pattern, '').trim();
  }
  return rest.replace(/(?:\s+etc)?[\s.!?…]*$/i, '');
}

/**
 * The topics in a student's research interests. The form asks for free text
 * and its example is a sentence, so a piece between commas is a topic only
 * when it is short and plain. From a longer one only the areas inside it are
 * read, and it is never shown back as if it were a topic.
 */
export function studentTopics(interests: string | undefined): StudentTopics {
  const topics: string[] = [];
  const sentences: string[] = [];
  let unread = false;
  const add = (topic: string) => {
    if (!topics.some((known) => key(known) === key(topic))) topics.push(topic);
  };
  const read = (piece: string) => {
    // "machine learning applications" is machine learning.
    const text = afterLeadIns(piece).replace(/(\s\S+)\s+applications?$/i, '$1');
    const size = words(text).length;
    if (size === 0) return;
    const parts = text.split(CONNECTORS);
    if (parts.length === 1 && size <= MAX_TOPIC_WORDS && !SPOKEN.test(text)) {
      add(text);
      if (size === MAX_TOPIC_WORDS) sentences.push(text);
      return;
    }
    unread = true;
    sentences.push(text);
    for (const part of parts) {
      const area = afterLeadIns(part).replace(/\s+applications?$/i, '');
      const id = key(area);
      const count = words(area).length;
      const plain = count > 1 || /^[A-Z]{2,}$/.test(area) || area.length > 5;
      if (count > 0 && count <= MAX_TOPIC_WORDS && plain && !SPOKEN.test(area)
        && !BROAD.has(id) && !GENERAL.has(id) && !VAGUE.has(id)) add(area);
    }
  };
  const text = (interests ?? '').replace(/’/g, "'").replace(/(\p{L}{2}|\))[.!?…]+(?=\s|$)|[。！？]/gu, '$1\n');
  for (const sentence of text.split('\n')) {
    if (COURSES.test(sentence)) {
      unread = true;
      continue;
    }
    for (const piece of deriveDesiredFields(sentence)) {
      if (EAST_ASIAN.test(piece)) {
        // The pages are in English. Only the English in it can be compared.
        unread = true;
        for (const [latin] of piece.matchAll(/\p{Script=Latin}[\p{Script=Latin}\p{N}\s+#&'/-]+/gu)) read(latin);
      } else if (/\p{Script=Latin}/u.test(piece)) {
        read(piece);
      } else if (/\p{L}/u.test(piece)) {
        unread = true;
      }
    }
  }
  return { topics, sentences, unread };
}

/** Whether the text can be shown as a topic of the student's. */
export function isTopic(text: string): boolean {
  const { topics, unread } = studentTopics(text);
  return !unread && topics.length === 1 && key(topics[0]) === key(text);
}

type Fit = 'names' | 'narrower' | null;

function fit(area: string, topic: string): Fit {
  const want = words(topic);
  const have = words(area);
  while (want.length > 2 && TAILS.has(want[want.length - 1])) want.pop();
  // "difference-in-differences" is one word twice, and that word is no topic.
  if (want.length > 1 && new Set(want).size === 1) return have.join(' ') === want.join(' ') ? 'names' : null;
  const wanted = want.join(' ');
  if (!wanted) return null;
  if (have.join(' ') === wanted) return 'names';
  // "Robotics and motion planning" lists two areas.
  if (area.split(/\s+(?:and|&)\s+|\s*\/\s*/i).some((part) => key(part) === wanted)) return 'names';
  if (contains(have, want)) return GENERAL.has(wanted) ? 'narrower' : 'names';
  // "history of immigration" for "immigration history", in one short entry.
  if (want.length > 1 && have.length <= 8 && want.every((word) => have.includes(word))) return 'names';
  return null;
}

/** Whether a longer text of the student's has the area in it. */
function saidIn(sentence: string, area: string): boolean {
  const have = words(area);
  const named = have.join(' ');
  // One short word of a sentence ("using") is not an area.
  return (have.length > 1 || area.length > 5) && contains(words(sentence), have) && !BROAD.has(named) && !GENERAL.has(named) && !VAGUE.has(named);
}

/** The telling words the area shares with the text. */
function shared(area: string, text: string): string[] {
  const have = new Set(words(area));
  return [...new Set(words(text).filter((word) => have.has(word) && !COMMON.has(word)))];
}

/** An entry as the line quotes it: whole, or the words around the topic. */
function quoted(area: string, topic?: string): string {
  if (area.length <= QUOTE_LIMIT) return area;
  const parts = area.split(' ');
  const want = topic ? words(topic) : [];
  const at = Math.max(0, parts.findIndex((_, i) => want.length > 0
    && contains(words(parts.slice(i, i + want.length + 1).join(' ')), want.slice(0, 1))));
  let from = at;
  let to = at;
  const length = () => parts.slice(from, to + 1).join(' ').length;
  while (length() < QUOTE_LIMIT - 12 && (from > 0 || to < parts.length - 1)) {
    if (to < parts.length - 1) to += 1;
    if (from > 0 && length() < QUOTE_LIMIT - 12) from -= 1;
  }
  const text = parts.slice(from, to + 1).join(' ').replace(/[,;:]$/, '');
  return `${from > 0 ? '…' : ''}${text}${to < parts.length - 1 ? '…' : ''}`;
}

interface ListedAreas {
  /** The source's own research-area text, as the server sends it. */
  researchAreas?: string | null;
  keywords?: string[] | null;
  /** 'inferred' when the keywords are ours. Absent: the source's own. */
  keywordsAttribution?: 'inferred' | null;
  department?: string | null;
  /** The professor's name. An entry with it in is about the person. */
  name?: string | null;
}

/** The source's own keywords, when the text is the first of them: the server
 *  joins six where the source gives a list and no text. */
function listedKeywords({ researchAreas, keywords, keywordsAttribution }: ListedAreas): string[] | null {
  const list = (keywords ?? []).map((word) => word.trim()).filter(Boolean);
  const source = researchAreas?.trim() ?? '';
  const isFirstSix = !source || source === list.slice(0, 6).join(', ').slice(0, SOURCE_TEXT_LIMIT).trim();
  return keywordsAttribution !== 'inferred' && list.length > 0 && isFirstSix ? list : null;
}

/** Everything we hold of the areas a source lists, as text. */
export function researchAreasText(listed: ListedAreas): string {
  const source = listed.researchAreas?.trim() ?? '';
  const list = listedKeywords(listed);
  const more = list ? list.length >= KEYWORD_LIMIT : source.length >= SOURCE_TEXT_LIMIT;
  return `${list?.join(', ') ?? source}${more ? '…' : ''}`;
}

/** What the small model did for a row. */
export interface ModelRead {
  /** The topic phrases it read in what the student typed. */
  topics?: readonly string[];
  /** It put this professor among the first. */
  placed?: boolean;
}

export function facultyBasis(listed: ListedAreas, student: StudentTopics, { topics = [], placed = false }: ModelRead = {}): FacultyBasis {
  const stated = statedBasis(listed, student);
  switch (stated.kind) {
    case 'none':
      return placed ? { kind: 'judged', areas: [] } : stated;
    case 'inferred': {
      // What meets a topic comes first, the student's own before the model's.
      const nearest = (tag: string) => [student.topics, topics].findIndex((list) => list.some((topic) => fit(tag, topic) !== null));
      const own = stated.topics.filter((tag) => nearest(tag) === 0);
      const added = stated.topics.filter((tag) => nearest(tag) === 1);
      const rest = stated.topics.filter((tag) => nearest(tag) < 0);
      return {
        kind: 'inferred', topics: [...own, ...added, ...rest].slice(0, 3),
        ...(placed && own.length + added.length === 0 && { judged: true as const }),
      };
    }
    // Part of a topic ("Machine Learning" for "teaching machines to see") says
    // less than a whole one of the model's, or than that the model chose the row.
    case 'near':
    case 'broad':
    case 'other':
    case 'listed':
      break;
    default:
      return stated;
  }
  const read = topics.length > 0 ? statedBasis(listed, { topics: [...topics], sentences: [], unread: false }) : null;
  if (read?.kind === 'names' || read?.kind === 'narrower') {
    return { kind: 'added', areas: read.areas, topics: read.topics.slice(0, read.areas.length) };
  }
  if (placed) return { kind: 'judged', areas: read?.kind === 'near' ? read.areas : stated.areas };
  // An area with only a part of such a topic ("Physical Chemistry" for
  // "physical fitness") is the one to quote, and explains nothing.
  return read?.kind === 'near' && stated.kind !== 'near' && stated.kind !== 'broad' ? { ...stated, areas: read.areas } : stated;
}

function statedBasis(listed: ListedAreas, { topics, sentences, unread }: StudentTopics): FacultyBasis {
  const inferredKeywords = listed.keywordsAttribution === 'inferred' ? listed.keywords ?? [] : [];
  const list = listedKeywords(listed);
  const source = list ? '' : listed.researchAreas?.trim() ?? '';
  const cut = source.length >= SOURCE_TEXT_LIMIT;
  const inText = splitAreas(source);
  // Keywords nobody stamped, on a page whose text does not show them: some
  // collectors turn a page's label into the keywords of a whole field. Those
  // are short. A longer one is the page's own, from beyond the text we keep.
  const textWords = words(source);
  const notShown = list || listed.keywordsAttribution === 'inferred' ? []
    : (listed.keywords ?? []).filter((word) => !contains(textWords, words(word)));
  const isLabel = (word: string) => words(word).length <= MAX_TOPIC_WORDS;
  const unplaced = notShown.filter(isLabel);
  const areas = list ? [...new Map(list.flatMap(splitAreas).map((area) => [key(area), area])).values()]
    : [...inText, ...notShown.filter((word) => !isLabel(word)).flatMap(splitAreas)];
  const specific = areas.filter((area) => !BROAD.has(key(area)));
  const prose = proseEntries(source);
  const person = words(listed.name ?? '');
  const inSentence = (area: string) => prose.has(key(area)) || contains(words(area), person);
  const listedAreas = specific.filter((area) => !inSentence(area));
  const entries = listedAreas.filter((area) => area.length <= QUOTE_LIMIT);
  const told = specific.filter((area) => !entries.includes(area) && ABOUT_THE_WORK.test(area));
  const unlisted = (): FacultyBasis => {
    const inferred = [...new Map(inferredKeywords
      .filter((word) => word.trim() && !BROAD.has(key(word)))
      .map((word) => [key(word), word.trim()])).values()];
    return inferred.length > 0 ? { kind: 'inferred', topics: inferred } : { kind: 'none' };
  };
  if (areas.length === 0) return unlisted();
  // The last entry of text the server cut is not the page's whole entry.
  const shown = (area: string, topic?: string) =>
    quoted(area, topic) + (cut && area === inText[inText.length - 1] && !quoted(area, topic).endsWith('…') ? '…' : '');

  for (const kind of ['names', 'narrower', 'near'] as const) {
    const met: string[] = [];
    const quotes: string[] = [];
    for (const topic of topics) {
      // The shortest entry that names the topic says it most plainly, and of
      // those with a part of it the one with the largest part.
      const part = (candidate: string) => (kind === 'near' ? shared(candidate, topic) : []);
      const area = (kind === 'near' ? listedAreas : areas)
        .filter((candidate) => (kind === 'near' ? part(candidate).length > 0 : fit(candidate, topic) === kind))
        .sort((a, b) => part(b).length - part(a).length || a.length - b.length)[0];
      if (!area) continue;
      met.push(topic);
      const quote = shown(area, part(area).join(' ') || topic);
      if (!quotes.includes(quote)) quotes.push(quote);
      if (met.length === 2) break;
    }
    if (met.length === 0 && kind === 'names') {
      // The longest entry found in a sentence is the most particular one.
      const area = areas.filter((candidate) => sentences.some((text) => saidIn(text, candidate)))
        .sort((a, b) => b.length - a.length)[0];
      if (area) return { kind, areas: [shown(area)], topics: [area] };
    }
    if (met.length > 0) return { kind, areas: quotes, topics: met };
  }
  // What is nearest to the student's own text first.
  const close = (area: string) => Math.max(0, ...sentences.map((text) => shared(area, text).length));
  const first = (entries.length > 0 ? entries.sort((a, b) => close(b) - close(a))
    // Two pieces of one sentence say less than its beginning.
    : told.length > 0 ? told.slice(0, 1) : areas.filter((area) => !inSentence(area)))
    .slice(0, 2).map((area) => shown(area));
  if (first.length === 0) return unlisted();
  const field = words(listed.department ?? '');
  const own = topics.filter((topic) => contains(field, words(topic)));
  if (own.length > 0 && specific.length > 0) return { kind: 'department', areas: first, topics: own.slice(0, 1) };
  // Nothing is missing from the page on the strength of text we did not read.
  const mayBeThere = topics.some((topic) => unplaced.some((area) => fit(area, topic) !== null));
  if (unread || mayBeThere || topics.length === 0) return { kind: 'listed', areas: first };
  const tags = topics.filter((topic) => inferredKeywords.some((word) => fit(word, topic) === 'names'));
  if (tags.length > 0) return { kind: 'tagged', areas: first, topics: tags.slice(0, 2) };
  if (specific.length === 0 && !cut) return { kind: 'broad', areas: first };
  return { kind: 'other', areas: first, partial: cut || (list?.length ?? 0) >= KEYWORD_LIMIT };
}

type T = (path: string, vars?: Record<string, string | number>) => string;

/** How the professor's department stands to the student's major: the ranking
 *  says it is close ('department'), and it may be the one of that name. */
export type DepartmentTie = 'majorDepartment' | 'department';

/** Whether a department is the major's own: of the same name, or of a joint
 *  name with the major as one of its parts ("Physics and Astronomy"). */
export function isMajorsDepartment(department: string | null | undefined, major: string | null | undefined): boolean {
  const name = key(major ?? '');
  const own = (department ?? '').replace(/^\s*(the\s+)?(department|dept\.?|school|division|program)\s+(of|in)\s+/i, '');
  return !!name && [own, ...own.split(/\s*(?:,|&|\band\b)\s*/i)].some((part) => key(part) === name);
}

/** The basis as one line. */
export function facultyReason(basis: FacultyBasis, department: DepartmentTie | null, t: T): string {
  // Chinese sentences take no space between them.
  return reasonSentences(basis, department, t).replace(/。 /g, '。');
}

function reasonSentences(basis: FacultyBasis, department: DepartmentTie | null, t: T): string {
  const say = (name: string, vars?: Record<string, string>) => t(`card.basis.${name}`, vars);
  const quote = ([a, b]: string[]) => (b ? say('quoteTwo', { a, b }) : say('quoteOne', { a }));
  const list = ([a, b]: string[]) => (b ? say('topicTwo', { a, b }) : a);
  const also = department ? ` ${say(department)}` : '';
  switch (basis.kind) {
    case 'names': {
      const areas = quote(basis.areas);
      const same = basis.areas.length === basis.topics.length
        && basis.areas.every((area, i) => key(area) === key(basis.topics[i]));
      if (same) return say(basis.areas.length > 1 ? 'sameTwo' : 'sameOne', { areas });
      return say('names', { areas, topics: list(basis.topics) });
    }
    case 'department':
      return say('ownDepartment', { areas: quote(basis.areas), topic: basis.topics[0] });
    case 'near':
      return say('names', { areas: quote(basis.areas), topics: list(basis.topics) });
    case 'narrower':
    case 'tagged':
    case 'added':
      return say(basis.kind, { areas: quote(basis.areas), topics: list(basis.topics) });
    case 'broad':
      return `${say('broad', { areas: quote(basis.areas) })} ${say('readPage')}`;
    case 'judged':
      return `${basis.areas.length > 0 ? say('listed', { areas: quote(basis.areas) }) : say('none')} ${say('judged')}`;
    case 'other':
      return say(basis.partial ? 'otherPartial' : 'other', { areas: quote(basis.areas) }) + also;
    case 'listed':
      return say('listed', { areas: quote(basis.areas) }) + also;
    case 'inferred':
      return say('inferred', { topics: basis.topics.join(', ') }) + (basis.judged ? ` ${say('judged')}` : '');
    case 'none':
      return say('none') + (also || ` ${say('readPage')}`);
  }
}
