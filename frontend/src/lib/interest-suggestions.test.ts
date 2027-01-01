import { describe, expect, it } from 'vitest';

import { deriveDesiredFields } from './api';
import { COLLEGE_MAJORS } from './colleges';
import { hasInterest, interestLabel, suggestInterests, toggleInterest } from './interest-suggestions';

const GENERIC = suggestInterests();

describe('suggestInterests', () => {
  it('offers a mix from across the campus when nothing is known', () => {
    expect(GENERIC).toContain('Machine Learning');
    expect(GENERIC).toContain('Climate Change');
    expect(GENERIC).toContain('Public Policy');
    expect(GENERIC.length).toBeLessThanOrEqual(12);
  });

  it('narrows to the field of the selected major', () => {
    const bio = suggestInterests('Molecular & Cellular Biology');
    expect(bio).toContain('Genomics');
    expect(bio).toContain('Immunology');
    expect(bio).not.toContain('Corporate Finance');

    const econ = suggestInterests('Economics');
    expect(econ).toContain('Labor Economics');
    expect(econ).not.toContain('Genomics');

    const history = suggestInterests('History', 'Liberal Arts & Sciences (LAS)');
    expect(history).toContain('Colonialism');
    expect(history).not.toContain('Music History');
  });

  it('gives a two-field major topics from both fields, without duplicates', () => {
    for (const [major, one, other] of [
      ['Computer Science + Music', 'Machine Learning', 'Musicology'],
      ['Computer Science + Crop Sciences', 'Computer Vision', 'Maize'],
      ['Statistics & Computer Science', 'Causal Inference', 'Artificial Intelligence'],
    ]) {
      const topics = suggestInterests(major);
      expect(topics).toContain(one);
      expect(topics).toContain(other);
      expect(new Set(topics).size).toBe(topics.length);
      expect(topics.length).toBeLessThanOrEqual(12);
    }
  });

  it('keeps computer engineering apart from computer science', () => {
    expect(suggestInterests('Computer Engineering')).toContain('Computer Architecture');
    expect(suggestInterests('Computer Science')).not.toContain('Integrated Circuits');
  });

  it('uses the college only when the major is blank or says nothing about a field', () => {
    expect(suggestInterests('', 'Chemistry')).toContain('Organic Chemistry');
    const chem = suggestInterests('Chemistry', 'College of Music');
    expect(chem).toContain('Organic Chemistry');
    expect(chem).not.toContain('Musicology');
  });

  it('gives every UIUC major at least eight topics, and only the undecided the general mix', () => {
    const general: string[] = [];
    for (const [college, majors] of Object.entries(COLLEGE_MAJORS)) {
      for (const major of majors) {
        const topics = suggestInterests(major, college);
        expect(topics.length, major).toBeGreaterThanOrEqual(8);
        if (topics === GENERIC) general.push(major);
      }
    }
    expect(general.sort()).toEqual([
      'Individual Plans of Study', 'Interdisciplinary Studies', 'Liberal Studies', 'Undeclared / Exploring',
    ]);
  });
});

describe('every topic offered to a UIUC student', () => {
  const offered = [...new Set([
    ...GENERIC,
    ...Object.entries(COLLEGE_MAJORS).flatMap(([college, majors]) => majors.flatMap((m) => suggestInterests(m, college))),
  ])];

  it('has a Chinese name and keeps its English one in English', () => {
    for (const term of offered) {
      expect(interestLabel(term, 'zh'), term).toMatch(/[一-鿿]/);
      expect(interestLabel(term, 'en')).toBe(term);
    }
  });

  it('reaches the matcher as one field, whole', () => {
    for (const term of offered) {
      expect(deriveDesiredFields(term), term).toEqual([term]);
    }
  });
});

it('shows a topic with no Chinese name in English', () => {
  expect(interestLabel('Underwater Basketry', 'zh')).toBe('Underwater Basketry');
});

describe('hasInterest', () => {
  it('finds a topic listed on its own, in any case and after any separator', () => {
    expect(hasInterest('robotics', 'Robotics')).toBe(true);
    expect(hasInterest('Optics;  Robotics ', 'Robotics')).toBe(true);
    expect(hasInterest('光学，Robotics', 'Robotics')).toBe(true);
    expect(hasInterest('Optics\nRobotics', 'Robotics')).toBe(true);
  });

  it('does not count a topic inside a sentence or a longer topic', () => {
    expect(hasInterest('soft robotics for surgery', 'Robotics')).toBe(false);
    expect(hasInterest('Machine Learning Theory', 'Machine Learning')).toBe(false);
    expect(hasInterest('', 'Robotics')).toBe(false);
    expect(hasInterest(undefined, 'Robotics')).toBe(false);
  });
});

describe('toggleInterest', () => {
  it('adds the topic after what is typed', () => {
    expect(toggleInterest('', 'Robotics')).toBe('Robotics');
    expect(toggleInterest(undefined, 'Robotics')).toBe('Robotics');
    expect(toggleInterest('Optics', 'Robotics')).toBe('Optics, Robotics');
    expect(toggleInterest('Optics,', 'Robotics')).toBe('Optics, Robotics');
    expect(toggleInterest('Optics, ', 'Robotics')).toBe('Optics, Robotics');
    expect(toggleInterest('Optics\n', 'Robotics')).toBe('Optics\nRobotics');
    expect(toggleInterest('光学，', 'Robotics')).toBe('光学，Robotics');
  });

  it('takes out only that topic', () => {
    expect(toggleInterest('Robotics', 'Robotics')).toBe('');
    expect(toggleInterest('Robotics, Optics', 'Robotics')).toBe('Optics');
    expect(toggleInterest('Optics, Robotics', 'Robotics')).toBe('Optics');
    expect(toggleInterest('Optics, robotics, Lasers', 'Robotics')).toBe('Optics, Lasers');
    expect(toggleInterest('soft robotics for surgery; Robotics\nlasers', 'Robotics'))
      .toBe('soft robotics for surgery\nlasers');
  });

  it('takes out a topic typed twice, so the chip never stays chosen after it is pressed', () => {
    expect(hasInterest(toggleInterest('Robotics, Optics, robotics', 'Robotics'), 'Robotics')).toBe(false);
  });

  it.each(['I like  odd   spacing', 'Optics;Lasers', '光学、激光', 'two\n\nlines', 'Optics'])(
    'returns %j unchanged after on and off', (typed) => {
      expect(toggleInterest(toggleInterest(typed, 'Robotics'), 'Robotics')).toBe(typed);
    },
  );
});
