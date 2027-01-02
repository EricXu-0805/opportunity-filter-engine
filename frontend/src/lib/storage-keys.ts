// Single source of truth for web-storage keys used in more than one file.
// Values are persisted in users' browsers — do not change them unless a
// release contract deliberately invalidates stale state.
export const STORAGE_KEYS = {
  PROFILE: 'ofe_profile',
  // Sits BESIDE the raw PROFILE blob rather than replacing it: every screen
  // still reads `ofe_profile` in its original shape, while the coordinator
  // (lib/profile-sync.ts) keeps the cloud revision and the not-yet-confirmed
  // write here. Splitting them this way means shipping CAS cannot invalidate
  // any existing user's stored profile.
  PROFILE_SYNC: 'ofe_profile_sync_v1',
  // The durable intent journal. Written SYNCHRONOUSLY at edit/action time —
  // before any debounce — so a crash inside the 1.5s autosave window still
  // leaves the operation on disk. One lane PER TAB (…_<tabId>, plus a single
  // …_settled lane), because a shared key would need a read-modify-write that
  // two tabs can interleave: whichever wrote last would silently drop the
  // other's operation. Appends therefore never touch another tab's lane at
  // all; only the merge/claim/settle pass reads across lanes, and that pass
  // runs under an exclusive Web Lock (see profile-journal.ts).
  PROFILE_JOURNAL_PREFIX: 'ofe_profile_journal_v1_',
  // Frozen application attempts survive uncertain requests and reloads.
  APPLICATION_ATTEMPT_PREFIX: 'ofe_application_attempt_v1_',
  APPLICATION_MATERIAL_ATTEMPT_PREFIX: 'ofe_application_material_attempt_v1_',
  APPLICATION_MATERIAL_DELETE_PREFIX: 'ofe_application_material_delete_v1_',
  CONTACT_MATERIAL_ATTEMPT_PREFIX: 'ofe_contact_material_attempt_v1_',
  CONTACT_MATERIAL_DELETE_PREFIX: 'ofe_contact_material_delete_v1_',
  // _v2: #226 switched the opt-in rerank from the (regressing) embedding
  // blend to the LLM "AI smart match" — pre-#226 caches held embedding-ranked
  // sets. _v3: the publication trust boundary — pre-boundary caches hold
  // name-matched/unverified recent_works and ai_reason lines derived from
  // them, which must not keep rendering for up to the 7-day TTL. The cache is
  // regenerable (just match results), so invalidating it is safe.
  // _v4: canonical-matcher consistency — the payload now carries
  // matcher_version + field_relevant_count, and hashProfile covers five more
  // matcher inputs, so every pre-_v4 hash is incomparable. From _v4 on,
  // matcher-generation invalidation is AUTOMATIC (the server's matcher_version
  // is part of the payload); manual suffix bumps remain only for shape changes.
  // _v5: public release-scope boundary. A pre-_v5 self-contained payload may
  // still contain hidden Fellowship records, AI-refined order, or professor
  // responsiveness influence, so it must be regenerated deterministically.
  // _v6: bounded server-view paging. Older payloads claimed a complete total
  // while silently truncating the locally cached array at 2,500 rows.
  // _v7: contact-trust boundary. Pre-_v7 payloads may retain an address copied
  // into a public description, reason, recent-work, or URL field. They are
  // regenerable and must not survive the stricter server projection.
  MATCH_RESULTS: 'ofe_match_results_v7',
  // Versioned opt-in key: the legacy `ofe_semantic_rerank` defaulted on and
  // cannot prove active consent under the deterministic-default contract.
  SEMANTIC_RERANK: 'ofe_semantic_rerank_opt_in_v1',
  FILTER_PRESETS: 'ofe_filter_presets',
  CUSTOM_IMPORTS: 'ofe_custom_imports',
  EMAIL_HINT: 'ofe_email_hint',
  FAVORITES_FALLBACK: 'ofe_favs_fallback',
  // W6: auth uid that owns the user-scoped local values below. Plain string,
  // written beside the data (never wrapped around it) — see identity-owner.ts.
  LOCAL_IDENTITY_OWNER: 'ofe_local_identity_owner',
  TAILOR_DRAFT_PREFIX: 'ofe_tailor_draft_',
  COLD_EMAIL_DRAFT_PREFIX: 'ofe_cold_email_draft_v1_',
  // Unsubmitted answers in the target résumé's supplement panel, one per owner
  // uid and opportunity. Removed once the answers are added or discarded.
  RESUME_SUPPLEMENT_DRAFT_PREFIX: 'ofe_resume_supplement_draft_v1_',
  ANCHOR_3FAV_DISMISSED: 'ofe_anchor_3fav_dismissed',
  JUST_SIGNED_OUT: 'ofe_just_signed_out',
  GUEST_BANNER_DISMISSED: 'ofe_guest_banner_dismissed',
  LOCALE: 'ofe_lang',
  OAUTH_LINK_PROVIDER: 'ofe_oauth_link_provider',
  // Left by the first-visit tour, which is gone. Read by SchoolConfirmGate only.
  ONBOARDING_SEEN: 'ofe_onboarding_seen',
  // The matching scope is not trustworthy until the student has confirmed the
  // school once: with the home form's Generate or Change, or in the school gate.
  // Value: JSON {slug, ts} — see lib/school-confirmation.ts. User-scoped in
  // the W6 registry (school choice is an account-level decision).
  SCHOOL_CONFIRMED: 'ofe_school_confirmed',
  // DEVICE-scoped companion to SCHOOL_CONFIRMED, kept across sign-out so an
  // account that signs back in here is not asked again. Value: JSON array of
  // fingerprints, at most one per account — never a uid or a school. See
  // lib/school-confirmation.ts.
  SCHOOL_CONFIRMED_PRINTS: 'ofe_school_confirmed_prints',
  // Flow B: a merge-grant token minted on the anon (source) session right
  // before an existing-account sign-in redirect, with that session's uid.
  // Survives the redirect in localStorage and is redeemed once on
  // /auth/callback, then cleared.
  MERGE_GRANT: 'ofe_merge_grant',
  // Flow B: the merge just redeemed kept the account's own profile and saved
  // this browser's guest profile in the account's history; names that archived
  // row. Written by /auth/callback, read by Home's restore notice, removed once
  // the student restores or keeps the account's profile, or the row can no
  // longer be restored. See lib/merged-guest-profile.ts.
  MERGED_GUEST_PROFILE: 'ofe_merged_guest_profile',
  RESULTS_CTA_DISMISSED: 'ofe_results_cta_dismissed',
  // sessionStorage, one tab: the order page keeps the links a student arrived
  // by together with the first eight characters of the order they led to, so
  // a reload shows that order and not the form again. Value: JSON {links,
  // order, visits}; `visits` are the Navigation API's keys for the history
  // entries that saw the order, where the browser has such keys. The eight
  // newest of each list.
  ORDER_USED_LINK: 'ofe_order_used_link',
  // localStorage, device-level, one sign-in: the package and the lab named in
  // the address of the order page a sign-in was started on, and when. Value:
  // JSON {v, package, opportunity, at}. Written as a sign-in starts there,
  // read and removed by /auth/callback when a sign-in succeeds, removed when
  // a sign-in starts anywhere else, on sign-out, and by any page load an hour
  // later. See lib/order-return.ts.
  ORDER_RETURN: 'ofe_order_return',
  // localStorage, device-level, one sign-in: which opportunity's draft a guest
  // was writing when AI writing sent them to sign in. Value: JSON {uid,
  // opportunityId, at}, no text. Read and removed by /auth/callback; removed
  // too when that sign-in is dismissed, when a sign-in starts anywhere else
  // and on sign-out. See lib/ai-sign-in-draft.ts.
  AI_SIGN_IN_DRAFT: 'ofe_ai_sign_in_draft',
  // W15: the SINGLE in-progress feedback draft (message/email/category/
  // subject + its idempotency token), so a reload or a failed send doesn't
  // destroy what the user typed. Deliberately one draft and no history:
  // feedback routinely contains personal detail, so the widget clears this
  // the moment a send is confirmed rather than accumulating a local archive.
  // User-scoped in the W6 registry — see identity-owner.ts.
  FEEDBACK_DRAFT: 'ofe_feedback_draft',
} as const;

// Window CustomEvent fired when the school picker or gate sets the campus, so a
// home profile form that already mounted (and already read its profile) updates
// its home_school live instead of waiting for a reload. detail = school slug.
export const HOME_SCHOOL_EVENT = 'ofe:home-school';
