/**
 * What kind of thing a corpus record is, decided from its source type alone.
 *
 * Its own module so `match-utils` and `target-truth` share ONE list. A second
 * copy would drift, and the direction it drifts is unsafe: a source type
 * present in one list and absent from the other means one surface treats a
 * record as a real opening while another does not.
 *
 * Imports nothing — both consumers can depend on it without a cycle.
 */
export type OpportunityRecordKind = 'faculty_contact' | 'listing' | 'unknown';

// Every value currently emitted by the canonical collectors for a real
// listing. New collector kinds must be reviewed and added explicitly; a
// missing, stale, or unfamiliar source type cannot prove that a job/program
// opening exists.
export const LISTING_SOURCE_TYPES = new Set([
  'campus_announcement',
  'campus_career',
  'campus_department',
  'campus_lab',
  'campus_program',
  'external',
  'external_reu',
  'internship',
  'job',
  'manual',
  'rss',
  'summer_program',
  'ucb_announcement',
  'ucb_career',
  'ucb_department',
  'ucb_lab',
  'ucb_program',
  'uiuc_research',
]);

export function opportunityRecordKind(
  opp: { source_type?: string | null },
): OpportunityRecordKind {
  if (opp?.source_type === 'faculty_research') return 'faculty_contact';
  if (typeof opp?.source_type === 'string' && LISTING_SOURCE_TYPES.has(opp.source_type)) {
    return 'listing';
  }
  return 'unknown';
}

/** The source confirms a way to inquire. It says nothing about a vacancy. */
export function hasFacultyInquiryContact(opp: { contact_email_status?: string }): boolean {
  return opp.contact_email_status === 'sign_in_required' || opp.contact_email_status === 'revealed';
}

/**
 * Owner's decision M04: for a professor with no confirmed way to inquire, the
 * page to read leads and drafting an email follows. `pageUrl` is the person's
 * own page or, failing that, the department directory they are listed on.
 */
export function facultyPageLeads(
  opp: { contact_email_status?: string; faculty_page?: unknown }, pageUrl: string | undefined, actionable: boolean,
): boolean {
  // A link the server has not classified (an older API, a cached match page)
  // can be a roster under the name "faculty page": it stays the secondary link.
  return !!pageUrl && actionable && opp.faculty_page != null && !hasFacultyInquiryContact(opp);
}

export function facultyOutreachLabel(opp: { contact_email_status?: string }): string {
  return hasFacultyInquiryContact(opp)
    ? 'card.facultyInquiryUnconfirmed'
    : 'card.facultyContactUnconfirmed';
}
