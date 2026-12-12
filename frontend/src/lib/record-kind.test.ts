import { describe, expect, it } from 'vitest';

import { facultyPageLeads } from './record-kind';

describe('facultyPageLeads', () => {
  const page = 'https://chem.example.edu/people/ada-example';
  const classified = { faculty_page: { kind: 'profile', url: page } };

  it('leads for an actionable professor with no usable contact whose link the server classified', () => {
    expect(facultyPageLeads({ ...classified, contact_email_status: 'unavailable' }, page, true)).toBe(true);
  });

  it('does not lead on a record that is no longer actionable', () => {
    expect(facultyPageLeads({ ...classified, contact_email_status: 'unavailable' }, page, false)).toBe(false);
  });

  it.each([undefined, null])('does not lead with a link the server has not classified (%j)', (answer) => {
    // An older API or a cached match page: the old guess can call a roster the person's page.
    expect(facultyPageLeads({ faculty_page: answer, contact_email_status: 'unavailable' }, page, true)).toBe(false);
  });

  it.each(['sign_in_required', 'revealed'])('does not lead when there is a usable contact (%s)', (status) => {
    expect(facultyPageLeads({ ...classified, contact_email_status: status }, page, true)).toBe(false);
  });
});
