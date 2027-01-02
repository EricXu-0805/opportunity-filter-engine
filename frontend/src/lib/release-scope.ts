/**
 * Public release contract.
 *
 * These switches are deliberately source-controlled and fail closed. An
 * environment variable, stale bookmark, or unfinished UI cannot expose an
 * unaccepted feature. Each switch may only move to `true` in the reviewed
 * acceptance PR for that feature.
 */
export const RELEASE_SCOPE = Object.freeze({
  // Accepted (owner's decision, 2027-01-01): a small model adds standard topic
  // words to what the student typed and puts the first professors in order of
  // fit. On by default, guests included, and never charged. /matches/view says
  // in `ai_refined` whether its order is the one on the page.
  matchAiRefine: true,
  crossSchoolMatching: true,
  // These MTP capabilities stay in the codebase and keep their internal test
  // coverage, but are not part of the accepted MVP surface. Each must reopen
  // in a separate product-acceptance PR.
  compare: false,
  // Accepted — see backend/lib/release_scope.py for why the renovation surface
  // carries no fabrication risk the public /api/tailor does not already carry.
  resumeRenovate: true,
  fellowships: false,
  roadmap: false,
  askAi: false,
  professorSignals: false,
  // Still closed, and for a reason that is not about this codebase: Azure
  // publisher verification requires a verified legal entity, which does not
  // exist yet. Opening it shows students an "unverified publisher" consent
  // screen — worse for a product selling trust than one fewer sign-in button,
  // and Google sign-in is live.
  microsoftSchoolAuth: false,
  // Built and closed (owner's decision, 2026-12-25): /pricing and /order 404,
  // and every /api/orders route does too. Opening is its own reviewed change.
  payments: false,
  // The channel that takes the money. Separate from `payments`: it needs a
  // confirmed receiving account, and public/pay/*.png (the two codes) are not
  // on main. With `payments` on and this off, the pages show and no order can
  // be opened.
  conciergePayQr: false,
  // Checklist M13: the course list on Home, where the student marks each
  // course's status, and every write of `courses`. Off, Home shows no list and
  // writes the course names only, as the build before it does, but still
  // reads, sends and answers the `courses` other tabs wrote: turning it off is
  // how the course-status build is rolled back. Requests then carry the names
  // as stored, and `courses` only when the profile holds them; the email's
  // course quick action words a profile without them as that build does. The
  // server reads `courses` either way.
  courseStatus: true,
  // Checklist M54: the three places a student can ask us to handle an
  // application by hand: the section on the opportunity page, the card in the
  // results list, and the request form on /account. Closed because nobody is
  // notified of a request and nobody is assigned to answer one. The rows
  // already on file and the admin queue that reads them are untouched.
  conciergeRequests: false,
} as const);

// Included in every server-side cached discovery URL. Bump whenever the public
// record-visibility contract changes so a new Vercel deployment cannot reuse
// an older deployment's Data Cache entries.
//
// Bumped here because the MVP capability close hides fellowships again. A
// cached discovery response minted while they were public must not survive the
// deployment boundary and reintroduce them into any release surface.
export const PUBLIC_RELEASE_CACHE_VERSION =
  'mvp-core-close-v1-contact-trust-v1-faculty-trust-v1-target-truth-v2';

/** Match a hidden Fellowship preference even when stale storage was written
 * by an older client with different casing or stray whitespace. */
export function isFellowshipPreference(value: unknown): boolean {
  return typeof value === 'string'
    && value.trim().toLowerCase() === 'fellowship';
}

/**
 * Remove preferences for feature families that are outside the public release.
 *
 * Apply this at every profile ingress/egress (stored profile, share URL,
 * account switch, save, and submit). Hiding the selector alone would leave a
 * stale invisible preference able to shape later requests.
 */
export function normalizeProfileForRelease<
  T extends { seeking_types?: string[]; include_cross_school?: boolean },
>(profile: T): T {
  let normalized = profile;
  if (!RELEASE_SCOPE.fellowships && Array.isArray(profile.seeking_types)) {
    const seekingTypes = profile.seeking_types.filter(
      (value) => !isFellowshipPreference(value),
    );
    if (seekingTypes.length !== profile.seeking_types.length) {
      normalized = { ...normalized, seeking_types: seekingTypes };
    }
  }
  if (!RELEASE_SCOPE.crossSchoolMatching && normalized.include_cross_school) {
    normalized = { ...normalized, include_cross_school: false };
  }
  return normalized;
}
