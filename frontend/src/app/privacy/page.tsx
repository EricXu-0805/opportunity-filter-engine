import MarkdownPreview from '@/components/MarkdownPreview';
import { MAX_RESUME_TEXT_CHARACTERS } from '@/lib/resume-input';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { selfReferencingMetadata } from '@/lib/site';

export const generateMetadata = selfReferencingMetadata('/privacy', {
  title: 'Privacy Policy',
  description:
    'How JoinALab collects, uses, stores, and shares your information, including AI-provider processing and your data rights.',
});

// With the course list switched off (RELEASE_SCOPE.courseStatus), the policy
// says what it said before it.
const COURSES = RELEASE_SCOPE.courseStatus;
// The AI usage records changed the policy on both sides of the course-status switch.
const EFFECTIVE_DATE = 'January 2, 2027';
const RESUME_TEXT_LIMIT = MAX_RESUME_TEXT_CHARACTERS.toLocaleString('en-US');

const CONTENT = `# Privacy Policy

**Effective date:** ${EFFECTIVE_DATE}
**Operator:** Guoyi (Eric) Xu, sole proprietor, operating "JoinALab" ("we", "us"), located in Illinois, United States.
**Contact for privacy requests:** eric.guoyi.xu@gmail.com

---

## 1. What this service is

JoinALab helps students discover research, internship, and summer-program opportunities, and helps them prepare application materials (a tailored résumé draft and a draft cold-outreach email). You provide a profile; we match it against a catalog of opportunities and, on request, use AI to draft application materials **that you review and send yourself**. JoinALab does not send emails to professors or programs on your behalf without your explicit action.

## 2. Information we collect

### 2.1 Profile information you provide

Only school, college, major, and academic year are required; everything else is optional and you control whether to provide it.

- **Identity / academic:** name (optional), institution, college, major, academic year.
- **International-student status:** an optional flag indicating whether you are an international student. We use this only to assess which opportunities are realistically open to you (e.g. work-authorization or on-campus constraints). You may leave it blank.
- **Background:** research interests, skills and proficiency levels, ${COURSES ? 'courses (for each one its name, whether it came from your résumé or you added it, and the status you set: completed, in progress, planned or not marked)' : 'coursework'}, experience level.
- **Links:** LinkedIn and GitHub URLs (optional).
- **Résumé text:** if you upload a PDF résumé, we extract text from it in your browser session to pre-fill skills, ${COURSES ? 'courses' : 'coursework'}, and interests. We store up to ${RESUME_TEXT_LIMIT} characters of extracted résumé text as part of your profile. ${COURSES ? `Of each course found on the résumé we store its name; the line it was found on is not stored, and the form shows it from the stored résumé text. Where a line of the résumé, or a column on it, starts with a label that gives a status, such as “Current courses:” or “Planned courses:”, the form suggests that status (in progress or planned) for the courses listed after it, for you to confirm or change. A suggestion is read from the résumé text each time and is never stored or sent: until you confirm it or choose a status, the course is not marked, in matching and in generated text alike. ` : ''}**The original PDF file is not stored on our servers.** Removing the résumé from your profile clears that text${COURSES ? ` from your current profile, together with the courses it found that you have not marked yourself; courses you marked or added yourself stay. If an older version of the app removes or replaces the résumé, the courses that résumé found and you had not marked are no longer shown or used, and are deleted from your profile the next time you change your courses or your résumé here. Future matching and generation stop using what was removed.` : ' and the coursework it extracted from your current profile, and future matching and generation stop using them.'} It does not change copies saved elsewhere: earlier saved versions of your profile (§4, profile history) still contain the text, every target résumé you saved and each of its saved versions holds a full copy of the résumé text, and a bullet-editor draft keeps the résumé sections and bullet points it was built from (§4). None of these copies can be deleted in the app; they are removed when you request a full data deletion under §7.
- **Preferences:** the kinds of opportunities you are seeking, search weighting, saved searches, filters.

### 2.2 Activity information

- **Favorites and application tracking:** opportunities you save, and status you set (applied / replied / interviewing / rejected / dismissed).
- **Match feedback:** thumbs-up/down signals you give on matches.
- **Attachments:** files you attach to tracked opportunities (stored under your own private folder; see §4).
- **Application and email records, target résumés, bullet-editor drafts, and saved imports:** what you record about applications you submitted and emails you sent (and any PDF you add to those records), the target résumés and résumé bullet-editor drafts you save, and opportunities you import and save to your account (see §4).

### 2.3 Account / authentication information

- Most of JoinALab works **without an account**: your browser is assigned an anonymous identifier so your data is private to you. Some features need an account, such as seeing a recipient's email address. AI-assisted drafts and edits may need one too, with a confirmed email address.
- You can sign in by email (magic link) or, when offered, link a Google account. Signing in also saves your profile across devices. Your email address and any linked-account identifiers are held by our authentication provider (Supabase, §5); they are **not** stored in JoinALab's own application database.

### 2.4 Information collected automatically

Our hosting providers (Vercel, Render) record standard server logs — IP address, browser/user-agent, and the pages or API endpoints requested — for security and reliability. We apply rate limits keyed to IP address to prevent abuse.

### 2.5 Email addresses for optional features

If you ask us to email your matches or favorites to yourself, you provide an email address for that one-off delivery. We pass it to our email provider (Resend) to send the message and do not retain it afterward. **One exception:** if you turn on the **weekly email digest** for a saved search, we store that email address in our database (alongside the saved search) until you turn the digest off or delete the saved search, so we can send the recurring email — see §4 and §5.

### 2.6 Product analytics and interest signals

To understand how the product is used and where it falls short, we record a small set of in-product events tied to your anonymous identifier — for example, that you landed on the site, generated matches, opened an opportunity, used an AI feature, or clicked the "apply for me" help. These events are stored in our database (Supabase, §5); we do not sell them or use them for advertising. If you register interest in paid "apply for me" help, we also store the email address you provide for that, so we can contact you, until you ask us to remove it.

We do **not** knowingly collect government identifiers, financial-account numbers, precise geolocation, health data, or biometric data.

### 2.7 Feedback you send us

If you use the in-app feedback widget to send a comment, bug report, or suggestion, we store the message text you submit — and the email address you optionally provide for a reply — tied to your anonymous identifier, in our database (Supabase, §5). We use it solely to read, understand, and act on your feedback; we do not sell it or use it for advertising. Please don't include sensitive personal information in a feedback message.

## 3. How we use your information

- To **match** your profile to opportunities and explain why each matched. An AI provider reads the research interests on your profile. It names related research topics, which our own rules then use to order your results, and it puts the professors in them in order. This is on by default, with or without an account, and you can turn it off — see §5.
- To **draft application materials** (résumé tailoring, cold-email drafts) using AI, *at your request, per generation* — see §5 for the AI subprocessors involved.
- To **save** your profile, favorites, tracking, and saved searches so they persist.
- To **send** transactional emails you request (your matches/favorites) and, if you opt in, a recurring weekly email digest for a saved search.
- To **understand and improve** the product — which steps you reach and where people drop off — via in-product analytics events, to follow up if you register interest in paid help, and to read and act on any feedback you send us.
- To **secure and operate** the service (rate limiting, abuse prevention, debugging).

We do **not** sell your personal information, and we do **not** use it for third-party advertising.

## 4. Where your data is stored

- **Your profile, favorites, tracking, saved searches, and match feedback** are stored in a Supabase Postgres database, in rows that are access-restricted to your own identity by database row-level security — other users cannot read your rows. If you enable the weekly email digest for a saved search, the email address you provide for it is stored alongside that saved search until you turn the digest off.
- **Product-analytics events and any paid-help interest you register** (including the contact email you provide) are stored in the same Supabase database, scoped to your own anonymous identity.
- **Attachments** you add to tracked opportunities are stored in Supabase Storage under a folder private to your identity (≤5 MB per file; PDF, common image, DOCX, TXT, Markdown).
- **Application and email records:** when you record on an opportunity's page (for an opportunity you imported, on its records page: "View records" under "Imports in your account" on the Favorites page) that you submitted an application (how and where you applied, the date and your notes) or sent an email (recipient, subject and body), that record is stored in the same database under your identity. So is each outcome note you add on a tracker card (one sentence you write, the status you chose with it, if any, and when it was saved). Records and notes cannot be edited or deleted in the app; they are removed when your account is deleted (§7).
- **PDFs you submitted or attached** (signed-in accounts only): under a recorded application or email you can upload the PDF you actually submitted or attached, up to 50 MB per file. We keep the original file in private Supabase Storage, with its file name, size and checksum, until you delete the file or your account is deleted. Open the record's files on the page where you made the record to download the original PDF or delete it. Deleting stops downloads at once and removes the file name, size and checksum; the stored file is then erased in the background, and only the dates remain on the record. When your account is deleted, these records are removed and the stored files are erased the same way.
- **Target résumés:** a target résumé you save for an opportunity is stored in the same database under your identity, together with its recent saved versions. The target résumé and each saved version hold a full copy of your profile's résumé text (up to ${RESUME_TEXT_LIMIT} characters), and removing the résumé from your profile (§2.1) does not change these copies. We normally keep the 20 most recent versions of each target résumé; if you saved one as a guest and then sign in to an account that already has one for the same opportunity, the guest session's versions are kept as well until the next save of that résumé trims the list back to 20. A draft you save in the résumé bullet editor is stored the same way, with every saved version, and keeps the résumé sections and bullet points it was built from. You can export a target résumé as a PDF or Word file from the résumé window on the opportunity's page; exports are generated on request and not stored. There is no way to delete either kind in the app today; they are removed when your account is deleted (§7).
- **Imports saved to your account** (signed-in accounts only): if you import an opportunity from a link or pasted text and choose to save it to your account, we store the imported content (its title, description, source link and the other details read from the page or text). Under "Imports in your account" on the Favorites page you can read the saved copy or delete it, and "View records" opens the application and email records you made for it. Deleting removes the imported content at once, but not the copy kept in your browser, and not the application and email records (with their PDFs) you made for it; an empty entry with its dates stays until your account is deleted.
- **AI usage history** (signed-in accounts only): when AI writing is counted for your account, we store one entry for each email draft, résumé draft or edit you ask for: when it was, which of the three, which opportunity it was for, whether it finished, what it used (a free or included one, a package, or an amount from a balance), how many requests it took, and what it cost us. Reading your résumé for AI writing, or planning one, makes a résumé entry too. Beside the entries we store your free allowance for each month, any package you have and every amount added to or taken from a balance, with its payment reference if there is one. No email text, résumé text, edit request or profile field is in an entry. Only you can see these records in the app; your account page shows what you have left and the latest 50 entries, without our cost. The operator can read them to keep the count right and to answer your questions. None of these records can be edited or deleted in the app; all of them are removed when your account is deleted (§7).
- **Profile history:** every time your profile is saved, a copy of it is also appended to a version-history table (profile_versions) in the same database, under the same row-level security. That history is append-only: editing your profile — including removing your résumé from it (§2.1) — updates the current profile but does **not** rewrite or remove earlier versions, which still contain what your profile held at the time. There is no self-serve way to purge that history today; it is removed when you request a full data deletion under §7.
- **In your browser:** your profile and some preferences are also cached in your browser's local storage so the app works smoothly and offline-tolerantly. You can clear this at any time via your browser settings.

## 5. Third parties that process your data (subprocessors)

We rely on the following service providers. We share only what each needs to perform its function.

| Provider | Role | What it receives |
|---|---|---|
| **Supabase** (US) | Authentication, database, file storage | Your profile, favorites, tracking, saved searches, attachments; application and email records and the PDFs you add to them; target résumés and bullet-editor drafts; imports you save to your account; your AI usage history, allowances, packages and balance; your email / linked-account identifier for sign-in; a digest email address if you enable a saved-search email digest; product-analytics events; any "apply for me" interest you register (with the contact email you provide); and feedback you submit (with the optional reply email) |
| **Vercel** (US) | Frontend hosting | Standard request logs (IP, user-agent, path) |
| **Render** (US) | Backend hosting | API request contents and server logs |
| **AI language-model provider** — **OpenAI**, **Google (Gemini)**, and/or **Anthropic (Claude)**, reached either directly or through **OpenRouter** (a routing gateway to those providers), depending on configuration. The exact models used are operator-configurable and chosen per task for quality. | Generating résumé and cold-email drafts; reading an opportunity you import; reading your research interests to order your results | **For a draft:** the relevant profile fields (e.g. name, year, major, skills, ${COURSES ? 'courses and their statuses' : 'coursework'}, research interests, your own résumé bullet points, LinkedIn/GitHub URLs) **plus** the opportunity's public details, **only for the specific item you ask us to generate**. When you ask for an AI edit, the draft text and the request you type as well. **For an import:** the text you paste, or the link you enter and the text of its page. **For the order of your results:** the research interests on your profile, with email addresses taken out, your major and your academic year, **plus** what we list for up to 60 professors and research postings: the department, research topics and paper titles |
| **Resend** (US) | Sending transactional email | The recipient email address you provide and the content of that email (including the weekly saved-search digest, if you enable it) |
| **GitHub API** | Importing your public GitHub profile (only if you use that feature) | The public GitHub username you enter |
| **Sentry** (US, optional) | Error monitoring | When something fails in your browser or on our server: the error message, its code and the stack trace, with email addresses and sign-in tokens removed; when it happened; the path of the page or request, without the query after it; the addresses (also without queries), times and results of the page's recent requests; your browser's user-agent (browser, operating system and sometimes device model); and the app version. Request contents, cookies, and your account identity are not sent, and Sentry is told not to record your IP address |

**Important — AI processing disclosure.** When you ask JoinALab to tailor a résumé or draft a cold email, the relevant parts of your profile (which can include your name, academic details, skills, and your own résumé text) are sent to one of the AI providers named above (OpenAI, Google, or Anthropic, reached directly or through the OpenRouter gateway) to generate that output. When you ask for an AI edit, the draft text and the request you type are sent too. When you import an opportunity, the text you paste, or the link you enter and the text of its page, is sent to them as well, without your profile. These providers process the data under their own terms; we do not control their retention.

When JoinALab lists your results, it also sends one of these providers your research interests, your major and your academic year. The provider names related research topics, which our own rules then use to order the whole list, and it puts the professors closest to your interests first. Your name, skills, coursework and résumé are not sent for this. Nothing is sent if you leave research interests blank or say you are still exploring. To turn it off in this browser, open “How this list is built” on the results page and choose “Turn AI ordering off”; our own rules then set the order.

If you do not want your data processed by an AI provider, **turn AI ordering off, and do not use the résumé-tailoring, cold-email or import features**. Matching and saving work without them.

## 6. How long we keep your data

- **Account and profile data** is retained until you delete it (see §7) or until your account is closed.
- **PDFs added to application and email records** are kept until you delete them in the app or your account is deleted. **Imports saved to your account** keep their content until you delete them in the app; an empty entry with its dates then stays until your account is deleted (§4). **Application and email records, outcome notes, target résumés and bullet-editor drafts** are kept until your account is deleted (§4), and so are the **AI usage history, allowances, packages and balance entries**.
- **Browser local storage** persists in your browser until you clear it.
- **Email content** is not retained by JoinALab after sending; the email provider retains it per its own policy.
- **Server and error logs** are retained by our hosting and monitoring providers per their standard retention windows.

## 7. Your choices and rights

Depending on where you live (including California residents under the CCPA/CPRA), you may have the right to access, correct, delete, or obtain a copy of your personal information, and to not be discriminated against for exercising these rights.

- **Access / view:** your profile, favorites, tracking, and saved searches are visible to you in the app at any time. You can also email your matches and favorites to yourself.
- **Correct:** edit your profile in the app at any time.
- **Delete or export:** JoinALab does not yet offer a one-click self-serve delete/export button. **To delete or export all your data, email eric.guoyi.xu@gmail.com from the address or with the account associated with your data, and we will action your request within 30 days.** We will verify the request is genuinely yours before acting.
- **Clear local data:** clear your browser's local storage / site data to remove the locally cached copy.

We do not sell personal information, so there is no "do not sell" action to take.

## 8. Security

- Your stored rows are isolated to your own identity by database row-level security.
- Connections use HTTPS; security headers (HSTS, frame protection, content-type protection) are applied.
- We apply rate limits and per-recipient sending limits to prevent abuse and email bombing, and we sanitize the text that is incorporated into AI prompts to reduce injection and fabrication risks.
- No system is perfectly secure; we cannot guarantee absolute security, but we work to protect your information and to limit what each provider receives.

## 9. International users

JoinALab is operated from the United States and stored with U.S.-based providers. If you access JoinALab from outside the U.S., you understand your information will be processed in the U.S.

## 10. Children

JoinALab is intended for college and university applicants and students. You must be at least 18 to use JoinALab on your own. If you are between 13 and 17, you may use JoinALab only with the consent and involvement of a parent or guardian. JoinALab is not directed to children under 13, and we do not knowingly collect personal information from children under 13.

## 11. Changes to this policy

We may update this policy as the service evolves. We will revise the "Effective date" and, for material changes, take reasonable steps to notify users.

## 12. Contact

Questions or privacy requests: **eric.guoyi.xu@gmail.com**.
`;

export default function PrivacyPage() {
  return (
    <div className="max-w-3xl mx-auto px-4 sm:px-6 lg:px-8 py-16">
      <article className="prose prose-sm sm:prose-base prose-gray max-w-none prose-headings:font-semibold prose-h1:text-3xl prose-a:text-indigo-600 prose-table:text-sm">
        <MarkdownPreview>{CONTENT}</MarkdownPreview>
      </article>
    </div>
  );
}
