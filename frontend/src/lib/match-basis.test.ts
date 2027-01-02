import { describe, expect, it } from 'vitest';
import { translate } from '@/i18n/translate';
import { facultyBasis, facultyReason, isMajorsDepartment, type ModelRead, researchAreasText, splitAreas, studentTopics } from './match-basis';

const basis = (
  researchAreas: string | null, topics: string[], keywords: string[] = [], keywordsAttribution?: 'inferred',
) => facultyBasis({ researchAreas, keywords, keywordsAttribution }, studentTopics(topics.join(', ')));
// The profile form's own example text, in both languages.
const SENTENCE = "I'm interested in machine learning applications in healthcare, particularly medical image analysis using deep learning...";
const SENTENCE_ZH = '我对机器学习在医疗中的应用感兴趣，尤其是利用深度学习进行医学影像分析...';
const written = (
  researchAreas: string | null, interests: string, keywords: string[] = [], keywordsAttribution?: 'inferred', model?: ModelRead,
) => facultyBasis({ researchAreas, keywords, keywordsAttribution }, studentTopics(interests), model);

describe('splitAreas', () => {
  it('keeps the page’s own wording and the commas inside parentheses', () => {
    expect(splitAreas('Robotics; Sensing (radar, lidar), Control • Vision')).toEqual([
      'Robotics', 'Sensing (radar, lidar)', 'Control', 'Vision',
    ]);
  });

  it('reads headings and numbering as layout, not as part of an area', () => {
    expect(splitAreas('(1) Generative Models, (2) Inverse Problems; Haptics - building gloves; Vision: depth')).toEqual([
      'Generative Models', 'Inverse Problems', 'Haptics', 'building gloves', 'Vision', 'depth',
    ]);
  });

  it('ends an area at a link', () => {
    expect(splitAreas('Signal Processing ----> Visit, https://example.edu/, Optics')).toEqual(['Signal Processing', 'Visit', 'Optics']);
  });

  it('leaves out prizes, venues and memberships', () => {
    expect(splitAreas(
      'Machine Learning, Research Honors, Best Paper Honorable Mention Award, '
      + 'European Conference on Computer Vision (ECCV) (2020), american statistical association, Dean\'s Cabinet',
    )).toEqual(['Machine Learning']);
  });

  it('keeps an area with a year in it', () => {
    expect(splitAreas('U.S. History since 1945, Law and Society')).toEqual(['U.S. History since 1945', 'Law and Society']);
  });
});

describe('studentTopics', () => {
  it('keeps a list of topics as the student wrote them', () => {
    expect(studentTopics('computer vision, Robotics and AI')).toEqual({
      topics: ['computer vision', 'Robotics', 'AI'], sentences: [], unread: false,
    });
    expect(studentTopics('working class history, machine learning applications')).toMatchObject({
      topics: ['working class history', 'machine learning'], unread: false,
    });
    expect(studentTopics('U.S. History; history of immigration')).toMatchObject({
      topics: ['U.S. History', 'history of immigration'], unread: false,
    });
  });

  it('reads a topic behind the words that introduce it', () => {
    for (const text of ['I am interested in robotics', "I'm really interested in robotics.", 'I want to work on robotics', '- robotics', 'My research interests include robotics']) {
      expect(studentTopics(text), text).toEqual({ topics: ['robotics'], sentences: [], unread: false });
    }
  });

  it('names only the areas inside a sentence, and says that it did not read all of it', () => {
    const { topics, unread } = studentTopics(SENTENCE);
    expect(topics).toEqual(['machine learning', 'medical image analysis', 'deep learning']);
    expect(unread).toBe(true);
  });

  it('does not read the courses a student took as what they want to work on', () => {
    expect(studentTopics("I like robotics. I've taken courses in probability, data structures, and intro ML...")).toEqual({
      topics: ['robotics'], sentences: [], unread: true,
    });
  });

  it('cannot compare a Chinese topic with an English page, and keeps the English inside it', () => {
    expect(studentTopics('计算机视觉，机器人')).toEqual({ topics: [], sentences: [], unread: true });
    expect(studentTopics(SENTENCE_ZH)).toEqual({ topics: [], sentences: [], unread: true });
    expect(studentTopics('我对 machine learning 感兴趣')).toEqual({ topics: ['machine learning'], sentences: [], unread: true });
  });

  it('gives nothing for an empty field', () => {
    expect(studentTopics(undefined)).toEqual({ topics: [], sentences: [], unread: false });
  });
});

describe('researchAreasText', () => {
  const list = ['Optics', 'Lasers', 'Sensing', 'Control', 'Networks', 'Signals', 'Computer Vision'];
  it('gives the whole list when the server sent its first six', () => {
    expect(researchAreasText({ researchAreas: list.slice(0, 6).join(', '), keywords: list })).toBe(list.join(', '));
  });
  it('marks a list as long as we keep as one that may go on', () => {
    const full = [...list, 'Haptics'];
    expect(researchAreasText({ researchAreas: full.slice(0, 6).join(', '), keywords: full })).toBe(`${full.join(', ')}…`);
  });
  it('never adds our own keywords to the page’s words', () => {
    const areas = list.slice(0, 6).join(', ');
    expect(researchAreasText({ researchAreas: areas, keywords: list, keywordsAttribution: 'inferred' })).toBe(areas);
  });
  it('marks text the server cut', () => {
    expect(researchAreasText({ researchAreas: 'x'.repeat(300), keywords: ['Optics'] })).toBe(`${'x'.repeat(300)}…`);
  });
});

describe('facultyBasis', () => {
  it('quotes the areas that name the topics', () => {
    expect(basis('Databases, Robotics, Computer Vision', ['computer vision', 'robotics'])).toEqual({
      kind: 'names', areas: ['Computer Vision', 'Robotics'], topics: ['computer vision', 'robotics'],
    });
  });

  it('reads a short form and its full name as one topic', () => {
    expect(basis('Artificial Intelligence (AI)', ['AI'])).toMatchObject({ kind: 'names', areas: ['Artificial Intelligence (AI)'] });
    expect(basis('Applied ML', ['machine learning'])).toMatchObject({ kind: 'names', areas: ['Applied ML'] });
  });

  it('reads a word order and an ending as the same topic', () => {
    expect(basis('History of Immigration', ['immigration history'])).toMatchObject({ kind: 'names' });
    expect(basis('Asian American Studies', ['Asian American communities'])).toMatchObject({ kind: 'names' });
    expect(basis('Robotic Manipulation', ['robotics'])).toMatchObject({ kind: 'names' });
  });

  it('does not say a narrower area is the general topic', () => {
    expect(basis('Embodied AI', ['AI'])).toEqual({ kind: 'narrower', areas: ['Embodied AI'], topics: ['AI'] });
    expect(basis('machine learning security', ['Security'])).toEqual({
      kind: 'narrower', areas: ['machine learning security'], topics: ['Security'],
    });
    expect(basis('Security and Privacy', ['Security'])).toMatchObject({ kind: 'names' });
  });

  it('quotes the area that has the largest part of a topic when none has all of it', () => {
    expect(basis('Generative Models, Inverse Problems, Signal Processing', ['neural signal processing'])).toEqual({
      kind: 'near', areas: ['Signal Processing'], topics: ['neural signal processing'],
    });
    expect(basis('Control Systems, Fluid Dynamics', ['GNC', 'CFD'])).toEqual({
      kind: 'near', areas: ['Control Systems', 'Fluid Dynamics'], topics: ['GNC', 'CFD'],
    });
    // A word that many fields share is no part of a topic.
    expect(basis('Data Systems, Learning Theory', ['data science'])).toMatchObject({ kind: 'other' });
    // A whole field is not near one of its topics.
    expect(basis('History, Juries', ['immigration history'])).toMatchObject({ kind: 'other', areas: ['Juries'] });
  });

  it('spells out the short forms the ranking spells out', () => {
    expect(basis('Kinetic Theory, Computational Fluid Dynamics', ['CFD'])).toMatchObject({
      kind: 'names', areas: ['Computational Fluid Dynamics'], topics: ['CFD'],
    });
  });

  it('says so when the topic is the name of the department', () => {
    const sociologist = { researchAreas: 'Crime, Deviance', department: 'Department of Sociology' };
    expect(facultyBasis(sociologist, studentTopics('Sociology'))).toEqual({
      kind: 'department', areas: ['Crime', 'Deviance'], topics: ['Sociology'],
    });
    expect(facultyBasis(sociologist, studentTopics('Sociology, crime'))).toMatchObject({ kind: 'names', topics: ['crime'] });
    expect(facultyBasis(sociologist, studentTopics('robotics'))).toMatchObject({ kind: 'other' });
  });

  it('never reads a degree as a research area', () => {
    for (const degrees of [
      'Ph.D., Cambridge University, 2010', 'PhD, Example University', 'University of Example 1968, Haptics', 'Membership ABC, Haptics',
    ]) {
      expect(JSON.stringify(basis(degrees, ['optics'])), degrees).not.toMatch(/Ph|University|Membership/);
    }
  });

  it('does not quote a sentence that says nothing about the work, or a name', () => {
    const quote = (researchAreas: string, interests = '') =>
      facultyBasis({ researchAreas, name: 'Sample Person' }, studentTopics(interests));
    expect(quote('Sample Person is Professor of Psychology in the Clinical Area')).toEqual({ kind: 'none' });
    expect(quote('As we grow from infancy to adulthood, our bodies change')).toEqual({ kind: 'none' });
    expect(quote("Sample Person's, research interests are in the neuroscience of memory")).toEqual({
      kind: 'listed', areas: ['research interests are in the neuroscience of memory'],
    });
    // A piece this long is no name of an area, whatever its words.
    const long = 'Head of the Sample Pain lab at the school where people with every kind of pain come to be heard';
    expect(quote(`Pain of every kind can keep people awake. ${long}`)).toMatchObject({
      kind: 'listed', areas: [expect.stringMatching(/^Head of the Sample Pain lab.*…$/)],
    });
    expect(quote('Sample Person (formerly Sample Other), Haptics, Optics')).toEqual({ kind: 'listed', areas: ['Haptics', 'Optics'] });
  });

  it('never reads a prize as a research area', () => {
    expect(basis('Optics, European Conference on Computer Vision (ECCV) (2020)', ['computer vision'])).toEqual({
      kind: 'other', areas: ['Optics'], partial: false,
    });
  });

  it('matches whole words', () => {
    expect(basis('Particle Physics', ['art'])).toMatchObject({ kind: 'other' });
    expect(basis('Cartography', ['art'])).toMatchObject({ kind: 'other' });
  });

  it('says when the page lists only a whole field', () => {
    expect(basis('Artificial Intelligence', ['computer vision', 'robotics'])).toEqual({
      kind: 'broad', areas: ['Artificial Intelligence'],
    });
    expect(basis('History', ['immigration history'])).toEqual({ kind: 'broad', areas: ['History'] });
  });

  it('says a topic only our keyword carries is our tag', () => {
    expect(basis('Generative Models, Inverse Problems', ['computer vision'], ['computer vision'], 'inferred')).toEqual({
      kind: 'tagged', areas: ['Generative Models', 'Inverse Problems'], topics: ['computer vision'],
    });
  });

  it('quotes a topic from the source’s own list, wherever it stands', () => {
    // The server sends the first six of a source's topics as the areas.
    const list = ['Neural Networks', 'Big Data', 'Optics', 'Lasers', 'Sensing', 'Control', 'Computer Vision'];
    expect(basis(list.slice(0, 6).join(', '), ['computer vision'], list)).toEqual({
      kind: 'names', areas: ['Computer Vision'], topics: ['computer vision'],
    });
    expect(basis(list.slice(0, 6).join(', '), ['robotics'], list)).toEqual({
      kind: 'other', areas: ['Neural Networks', 'Big Data'], partial: false,
    });
    expect(basis(null, ['computer vision'], list)).toMatchObject({ kind: 'names', areas: ['Computer Vision'] });
    // Eight is as many as we keep, so the page may list more.
    const full = [...list, 'Signals'];
    expect(basis(full.slice(0, 6).join(', '), ['robotics'], full)).toMatchObject({ kind: 'other', partial: true });
  });

  it('makes no claim about a keyword the page’s text does not show', () => {
    // A collector reads "Artificial Intelligence (AI)" as the keyword "machine learning".
    expect(basis('Artificial Intelligence (AI); Graphics (GR)', ['machine learning'], ['machine learning'])).toEqual({
      kind: 'listed', areas: ['Graphics (GR)'],
    });
    // A longer keyword is the page's own words, from beyond the text we keep.
    expect(basis('Signal Processing, Imaging', ['brain-computer interfaces'], ['neuroscience', 'optimization of brain-computer interfaces for walking'])).toEqual({
      kind: 'names', areas: ['optimization of brain-computer interfaces for walking'], topics: ['brain-computer interfaces'],
    });
    // An entry of the page is quoted as the page has it, not as the keyword.
    expect(basis('Machine Learning Systems', ['machine learning'], ['machine learning'])).toMatchObject({
      kind: 'names', areas: ['Machine Learning Systems'],
    });
    expect(basis('Health Economics', ['economics'], ['economics'])).toMatchObject({ kind: 'narrower', areas: ['Health Economics'] });
  });

  it('reads the areas in the form’s example sentence', () => {
    expect(written('Medical imaging and image analysis for diagnosis and radiation therapy; Deep learning for clinical decision-making', SENTENCE))
      .toMatchObject({ kind: 'names', topics: ['medical image analysis', 'deep learning'] });
    expect(written('Trustworthy Machine Learning, Cryptography', SENTENCE)).toEqual({
      kind: 'names', areas: ['Trustworthy Machine Learning'], topics: ['machine learning'],
    });
    expect(written('Rehabilitation robotics, robotic manipulation', 'I am interested in robotics')).toMatchObject({
      kind: 'names', topics: ['robotics'],
    });
  });

  it('never says a topic is missing, broad or ours when it did not read all the student wrote', () => {
    for (const interests of [SENTENCE, SENTENCE_ZH, '计算机视觉，机器人', 'robots that help people walk again after an injury']) {
      expect(written('Computer Security, Compilers', interests), interests).toEqual({
        kind: 'listed', areas: ['Computer Security', 'Compilers'],
      });
      expect(written('History', interests), interests).toEqual({ kind: 'listed', areas: ['History'] });
      expect(written('Compilers', interests, ['machine learning', 'robots'], 'inferred').kind, interests).toBe('listed');
    }
  });

  it('never prints a sentence as a topic', () => {
    const pages = ['Trustworthy Machine Learning', 'Medical Image Analysis', 'Healthcare', 'Deep Learning', 'Applications', 'Learning'];
    for (const page of pages) {
      const found = written(page, SENTENCE, ['machine learning'], 'inferred');
      expect(JSON.stringify(found), page).not.toMatch(/interested|particularly|applications in|using/);
    }
    expect(written('Assistive Robotics', 'building assistive robotics tools people can actually afford')).toMatchObject({
      kind: 'names', topics: ['Assistive Robotics'],
    });
  });

  it('does not take a heading or a title for an area', () => {
    expect(basis('Research Interests: Robotics; Dr', ['optics'])).toMatchObject({ kind: 'other', areas: ['Robotics'] });
    expect(basis('Dr. Sample studies how gears wear; their lubrication, and friction. Haptics', ['optics']))
      .toMatchObject({ kind: 'other', areas: ['Haptics'] });
    expect(basis('Research', ['optics'])).toEqual({ kind: 'none' });
  });

  it('quotes an area before a sentence', () => {
    expect(basis('My research agenda advances design science for health. Haptics, Optics', ['robotics'])).toMatchObject({
      kind: 'other', areas: ['Haptics', 'Optics'],
    });
  });

  it('quotes what the page lists when no topic is there', () => {
    expect(basis('Experiential Learning; The Legal Profession; Juries', ['robotics'])).toEqual({
      kind: 'other', areas: ['Experiential Learning', 'The Legal Profession'], partial: false,
    });
  });

  it('says so when the text we hold is cut', () => {
    const long = `${'Compilers, '.padEnd(291, 'x')}, Databa`.padEnd(300, 's').slice(0, 300);
    expect(basis(long, ['robotics'])).toMatchObject({ kind: 'other', partial: true });
  });

  it('quotes the words around the topic in a sentence', () => {
    const quote = basis(
      'My group studies how people and machines share work on factory floors with a focus on robotics for assembly and repair tasks',
      ['robotics'],
    );
    expect(quote.kind).toBe('names');
    const [area] = (quote as { areas: string[] }).areas;
    expect(area).toMatch(/^….*robotics.*…$/);
    expect(area.length).toBeLessThan(85);
  });

  it('keeps the topics we inferred apart from the page’s words', () => {
    expect(basis(null, ['computer vision'], ['computer science', 'graph theory', 'Computer Vision'], 'inferred')).toEqual({
      kind: 'inferred', topics: ['Computer Vision', 'graph theory'],
    });
    expect(basis('', ['computer vision'], ['history'], 'inferred')).toEqual({ kind: 'none' });
  });

  it('names a topic the small model added when the page names none of the student’s', () => {
    const topics = ['dough fermentation', 'fermentation', 'food chemistry'];
    expect(written('Synthetic Biology, Yeast Fermentation', 'baking', [], undefined, { topics })).toEqual({
      kind: 'added', areas: ['Yeast Fermentation'], topics: ['fermentation'],
    });
    // Text we cannot compare with a list, such as Chinese.
    expect(written('Robotics, Computer Vision', '计算机视觉', [], undefined, { topics: ['computer vision'] })).toEqual({
      kind: 'added', areas: ['Computer Vision'], topics: ['computer vision'],
    });
    // "machines" is in "Machine Learning", and says less than the whole topic.
    expect(written('Machine Learning, Computer Vision', 'teaching machines to see', [], undefined, { topics: ['computer vision'] })).toMatchObject({
      kind: 'added', areas: ['Computer Vision'],
    });
    expect(written('Synthetic Biology, Baking', 'baking', [], undefined, { topics, placed: true })).toMatchObject({ kind: 'names', topics: ['baking'] });
    // One word of an added topic picks what is quoted and explains nothing.
    expect(written('Synthetic Biology, Genomics, Physical Chemistry', 'baking', [], undefined, { topics })).toEqual({
      kind: 'other', areas: ['Physical Chemistry'], partial: false,
    });
  });

  it('says the small model chose a professor whose page names no topic', () => {
    const model = { topics: ['fermentation', 'food chemistry'], placed: true };
    expect(written('Synthetic Biology, Genomics, Physical Chemistry', 'baking', [], undefined, model)).toEqual({ kind: 'judged', areas: ['Physical Chemistry'] });
    expect(written('Machine Learning, Robotics', 'teaching machines to see', [], undefined, { placed: true })).toEqual({ kind: 'judged', areas: ['Machine Learning'] });
    expect(written('Artificial Intelligence', 'teaching machines to see', [], undefined, { placed: true })).toEqual({ kind: 'judged', areas: ['Artificial Intelligence'] });
    expect(written(null, 'baking', [], undefined, model)).toEqual({ kind: 'judged', areas: [] });
    expect(written(null, 'baking', ['genomics'], 'inferred', model)).toEqual({ kind: 'inferred', topics: ['genomics'], judged: true });
  });

  it('puts the inferred topics that meet the student\'s first, then those that meet the model\'s', () => {
    const tags = ['Genomics', 'Food Chemistry', 'Baking', 'Polymers'];
    const model = { topics: ['food chemistry'], placed: true };
    expect(written(null, 'baking', tags, 'inferred', model)).toEqual({ kind: 'inferred', topics: ['Baking', 'Food Chemistry', 'Genomics'] });
    expect(written(null, 'baking', tags.slice(0, 2), 'inferred', model)).toEqual({ kind: 'inferred', topics: ['Food Chemistry', 'Genomics'] });
  });

  it('does not take half of a topic that is one word twice for the topic', () => {
    const model = { topics: ['difference-in-differences'], placed: true };
    expect(written('Sex Differences, Labor Markets', 'causal inference', [], undefined, model)).toEqual({ kind: 'judged', areas: ['Sex Differences'] });
    expect(written('Labor Markets, Difference-in-Differences', 'causal inference', [], undefined, model)).toMatchObject({
      kind: 'added', areas: ['Difference-in-Differences'],
    });
  });

  it('never quotes a line that held an address', () => {
    expect(written('[email redacted], Compilers', 'baking', [], undefined, { placed: true })).toEqual({ kind: 'judged', areas: ['Compilers'] });
  });

  it('only quotes when the student gave no topics', () => {
    expect(basis('Databases, Compilers, Networks', [])).toEqual({ kind: 'listed', areas: ['Databases', 'Compilers'] });
  });
});

describe('facultyReason', () => {
  const say = (b: Parameters<typeof facultyReason>[0], department: Parameters<typeof facultyReason>[1] = null, locale: 'en' | 'zh' = 'en') =>
    facultyReason(b, department, (path, vars) => translate(locale, path, vars));

  it.each([
    [{ kind: 'names', areas: ['Robotics'], topics: ['robotics'] }, null,
      'Lists “Robotics” on their page. It is one of your topics.'],
    [{ kind: 'names', areas: ['Computer Vision', 'Robotics'], topics: ['computer vision', 'robotics'] }, 'department',
      'Lists “Computer Vision” and “Robotics” on their page. Both are your topics.'],
    [{ kind: 'names', areas: ['Adaptive signal processing'], topics: ['signal processing'] }, null,
      'Lists “Adaptive signal processing” on their page. You listed signal processing.'],
    [{ kind: 'narrower', areas: ['Embodied AI'], topics: ['AI'] }, null,
      'Lists “Embodied AI” on their page. That is narrower than your topic, AI.'],
    [{ kind: 'near', areas: ['Signal Processing'], topics: ['neural signal processing'] }, 'department',
      'Lists “Signal Processing” on their page. You listed neural signal processing.'],
    [{ kind: 'department', areas: ['Crime'], topics: ['Sociology'] }, 'department',
      'Lists “Crime” on their page. You listed Sociology, and that is their department.'],
    [{ kind: 'broad', areas: ['Artificial Intelligence'] }, 'department',
      'Lists only “Artificial Intelligence” on their page. That is too broad to tell if it covers your topics. Read their page before you email.'],
    [{ kind: 'other', areas: ['Juries'], partial: false }, 'department',
      'Lists “Juries” on their page. None of your topics is on the list. Their department is close to your major.'],
    [{ kind: 'inferred', topics: ['graph theory', 'networks'] }, 'department',
      'Topics we inferred: graph theory, networks. We found no list of research areas on their page.'],
    [{ kind: 'none' }, 'department', 'We found no list of research areas on their page. Their department is close to your major.'],
    [{ kind: 'none' }, null, 'We found no list of research areas on their page. Read their page before you email.'],
    [{ kind: 'listed', areas: ['Juries'] }, 'majorDepartment', 'Lists “Juries” on their page. They are in your major’s department.'],
    [{ kind: 'added', areas: ['Food Microbiology'], topics: ['fermentation'] }, 'department',
      'Lists “Food Microbiology” on their page. AI added fermentation to your topics.'],
    [{ kind: 'judged', areas: ['Juries'] }, 'department', 'Lists “Juries” on their page. AI judged their work close to what you wrote.'],
    [{ kind: 'judged', areas: [] }, null, 'We found no list of research areas on their page. AI judged their work close to what you wrote.'],
  ] as const)('says %j, %s', (b, department, line) => {
    expect(say(b as unknown as Parameters<typeof facultyReason>[0], department)).toBe(line);
  });

  it.each([
    ['Department of Psychology', 'Psychology', true],
    ['Physics and Astronomy', 'Physics', true],
    ['School of Art & Art History', 'Art History', true],
    ['Department of Art History', 'History', false],
    ['Electrical and Computer Engineering', 'Computer Science', false],
    ['Department of Statistics', '', false],
    [null, 'Statistics', false],
  ])('reads %s as the department of %s: %s', (department, major, own) => {
    expect(isMajorsDepartment(department, major)).toBe(own);
  });

  it('tells a student who wrote in Chinese what the page lists, and nothing about a topic it cannot compare', () => {
    expect(say(written('Computer Vision, Object Recognition', '计算机视觉，机器人'), 'department', 'zh'))
      .toBe('主页列出了「Computer Vision」和「Object Recognition」。所在院系和你的专业相近。');
  });

  it('quotes the page as it is in Chinese', () => {
    expect(say({ kind: 'names', areas: ['Robotics'], topics: ['robotics'] }, null, 'zh'))
      .toBe('主页列出了「Robotics」，正是你填的方向。');
  });
});
