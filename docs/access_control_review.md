# DECSI Loan Hub — role access review

**Date:** 27 Dec 2026 · **Code:** `main` at 85938f0 · **Method:** code reading plus a live probe. The probe requested all 306 URL patterns anonymously and as one test user for each of the 21 roles. It ran twice: once with users in the loan's own branch, and once for loan pages with users from a different branch and district (Mekelle vs Training Branch 01). It ran inside a database transaction that was rolled back, so nothing was kept.

## 1. Findings (most serious first)

| # | Severity | Finding | Where |
|---|---|---|---|
| 1 | **High — fixed 27 Dec 2026** | **Branch managers and district managers could open any branch's loan file.** *Fixed: the page now allows only their own branch / district, a district-level branch manager's district, files they cover through delegation, or files at a committee level they sit on.* The loan detail page lets these roles through with no branch/district check, so a Mekelle branch manager can read a Training Branch 01 file (applicant, documents tab, appraisal results, committee status). Their other loan pages (documents, assign officer, send to engineering, collateral) are correctly scoped. The scope check already exists (`user_can_access_loan_for_assign`) but this page skips it. | `loans/views.py` `loan_request_detail` |
| 2 | **Closed — intended (DECSI, 27 Dec 2026)** | **Branch Cooperative Manager acts on every branch.** *DECSI: Branch Cooperative is a head-office department with its own division under the VP Operations, so organisation-wide intake is correct. No change.* The intake list shows all branch-originated loans organisation-wide, and the intake approve page and collateral pages open for a cooperative manager from another branch. This is right if the role sits in a head-office Cooperative department. It is wrong if each branch has its own. **Needs a DECSI answer.** | `view_loan_requests_operation_manager`, `update_operation_manager_approval`, collateral views |
| 3 | **Medium — fixed 27 Dec 2026 (roll-out is DECSI's)** | **MFA was optional.** *Fixed: the server setting `MFA_REQUIRED_ROLES` (default `superadmin,admin`) makes those roles enrol an authenticator at their next sign-in and stops them turning it off. Settings → Two-factor sign-in (Super Administrators) shows, per role, how many staff have enrolled, and adds roles — or everyone — without editing the server or restarting. Roles marked Recommended (management, credit head, finance, risk, engineering head, auditor) can read every loan or approve at committee; switch them on as their staff get phones ready. The page can't lift a role the server setting requires; changes go to the security log.* `MFA_REQUIRED` defaults to False, and locally 1 of 37 users has enrolled. When MFA is on, every staff user must enrol before using the hub. | `.env` `MFA_REQUIRED` |
| 4 | **Medium — fixed 27 Dec 2026** | **Delegation approval had no maker-checker rule and no maximum length.** *Fixed: an admin can't approve a cover where they are the principal, the delegate or the requester (superusers included); another admin must. A cover can run at most `DELEGATION_MAX_DAYS` days (default 30), checked on request and again on approval.* An admin can approve a cover where they are the principal or the delegate, and a cover can run for any length of time. | `loans/views_delegation.py` `approve_delegation`, `forms_delegation.py` |
| 10 | **Medium — fixed 27 Dec 2026** | **`/media/` files were login-only, not loan-scoped.** *Fixed: each file is matched to the record that owns it (loan document, guarantor document, legal document, signature, collateral photo, online application file, group document) and served only to staff who can open that loan, using the same rule as the loan detail page. Legal desk users also see legal documents and signatures; collateral staff see photos for loans in their collateral queue. Blank document-type samples stay open to all staff. Files with no owning record, or in an unknown folder, are admin-only. A refused request gets "not found" and is written to the app log.* Any signed-in staff user can open any uploaded file (KYC, title deeds, collateral photos, signatures) by its path, whether or not they can see that loan. Paths are year/month plus the original file name (e.g. `loan_application_docs/2026/12/id.pdf`), so they can be guessed. Reads are now logged (finding 7) but not blocked. Fix: check the owning loan before serving, or serve only through the per-document views. | `loans/media_views.py` `serve_protected_media` |
| 5 | **Closed — intended (DECSI, 27 Dec 2026)** | **Wide read access for management roles.** *DECSI: management may see all customer data. Follow-up: give them filters and decision-level reports, filterable every available way, so the data is easy to use.* CEO, VPs (including VP IT and VP Customer Service), board members, finance manager, engineering head and credit head can read every loan file. That includes the collateral dossier ZIP with title deeds and photos. This may be intended (management oversight), but VP IT and board members rarely need customer documents. **Needs a DECSI answer.** | collateral views, `loan_request_detail` |
| 6 | **Low — fixed 27 Dec 2026** | **`/license/` was public with full details.** *Fixed: the page stays open without login (a lapsed licence blocks sign-in too), but only Super / System Administrators see the licensee, dates, features and install path. Everyone else sees only whether the licence is active; the blocked page likewise just says to contact DECSI IT.* It showed the licensee, the expiry date and the key's install path without login. | `product_license_status` |
| 7 | **Info — fixed 27 Dec 2026** | **File reads weren't recorded.** *Fixed: the security log now has "Loan file viewed" (loan detail page) and "Document / file opened" (loan documents, guarantor documents, collateral dossier JSON/ZIP, and any `/media/` file). Each records the user, IP, loan and file. Repeat opens of the same file by the same user within 30 minutes are recorded once. Both can be filtered and exported on the security log page.* The security log records sign-ins, lockouts, MFA, user changes, password events, session timeouts and audit exports. It does not record who opened which loan file or document (audit pack downloads excepted). | `SecurityAuditLog` |
| 8 | **Info — fixed 27 Dec 2026 (off until switched on)** | **No time-of-day limit.** *Fixed: Settings → Sign-in hours (superusers) can limit staff to chosen days and hours, in Addis Ababa time, overnight windows included. Outside them sign-in is refused and anyone still signed in is signed out at their next click; both are logged as "Refused outside sign-in hours". Exempt roles (default Super / System Administrator) and superusers are never blocked. It stays off until DECSI decides to use it. There's still no network (IP) restriction.* Staff can sign in at any hour and from any network. | — |
| 9 | **Info — fixed 27 Dec 2026 (DECSI: admins manage users)** | **"System Administrator" (admin) can't manage users or settings.** *Fixed: System Administrators now have Users (list, create, edit, reset a lost authenticator, unlock). They can't give anyone the Super Administrator role or change a Super Administrator's account; those rows show "Locked". Creating and editing users is now in the security log ("User created" / "User updated", with who did it and what changed). Branches, categories, document types, process policy, sign-in hours and bulk uploads (including the Excel user upload, which can set any role) stay Super Administrator only.* Users, branches, categories, document types, process policy and bulk uploads (39 pages) are Super Administrator only. The admin role can approve delegations and see all loans. | `is_superuser` checks |

Checked and fine:
- Pages without login are the intended public ones: the applicant portal, the queue kiosk, the market portal, password reset, the field app's offline shell and certificate, and `/license/` (status only; details for admins, finding 6).
- The "update approval" pages only change data on POST.
- No page crashed for any role.
- Loan officers and engineers only reach loans assigned to them, or held through cover.
- Accountants are branch-scoped.
- Risk, legal and auditor land on their own desks.

## 2. Who: roles and their reach

| Role | Scope | Main powers |
|---|---|---|
| Super Administrator | Everything | Users, branches, categories, policy, uploads, all loans |
| System Administrator | All loans; all accounts except Super Administrators | Loan pages, committee pages, approve delegations, manage users (finding 9). No settings |
| Loan Officer | Assigned loans; a district officer (district, no branch) can also open district files to pick up | Appraisal sheets 1–7, documents, guarantors, submit to committee |
| Credit Loan Officer | Assigned head-office loans | As loan officer |
| Engineer / Valuer | Loans assigned to them | Collateral estimation |
| Engineering Head | All loans | Assign engineers, collateral QA, unlock review |
| Branch Manager | Own branch (district-level BM: own district) | Assign officer, documents, send to engineering |
| District Manager | Own district | Assign officer in district |
| Accountant | Own branch | Collateral read; loan access only when covering assign-officer |
| Branch Cooperative Manager | All branch-originated loans (head-office department under VP Operations; finding 2) | Intake approve / reject |
| Finance Manager | All approved loans | Disbursement approval |
| Credit Department Head | All loans read; head-office loans for assignment | Assign officer (HO), packs, approval committee setup |
| CEO / VPs / Board | All loans, read | Dashboards, credit intelligence, committee votes at their level |
| Risk & Compliance | All loans, read | Risk desk (sign-off before committee), Fraud / AML desk, security log, audit pack |
| Legal Officer | Legal desk loans | Legal actions, prohibition letters |
| Auditor / Viewer | All loans, read | Security log and export, audit pack |

Committee voting is separate from role: a user votes only if they sit on the committee level the loan is currently at, or hold that member's cover.

**Approval limits (DECSI, 27 Dec 2026).** Every loan is applied for and processed at a branch first. A loan goes up one level each time its amount is above the current level's limit, and must be approved at each level on the way:

| Level | Approves up to | Joins the chain from |
|---|---|---|
| Branch committee | 1,000,000 birr | every loan |
| District committee (district manager, district loan officers) | 2,000,000 birr | 1,000,000.01 |
| Head office — credit department | 4,000,000 birr | 2,000,000.01 |
| Management (CEO, VPs) | above 4,000,000 birr | 4,000,000.01 — only after head office approves; management approves, it doesn't process files |

Migration `0101_decsi_committee_limits` sets these on the four standard levels; they stay editable under Settings → Approval committees. The amount used is the Sheet 6 recommended amount when set, else the requested amount. The management report's loan-size bands use the same limits.

## 3. How access is checked

1. **Sign-in:** username and password, with a minimum length of 10. After 5 failed attempts the account locks for 15 minutes, with a separate per-IP throttle. A TOTP code is asked for when the user has MFA on, or for everyone when `MFA_REQUIRED=True`.
2. **Middleware on every request**, in this order:
   - licence check;
   - **delegation lock-out**: a user whose work is covered by someone else can't use the hub until the cover ends;
   - **MFA enrolment** when required;
   - **idle timeout**.
3. **Page checks:** `@login_required` (235 views) plus `@user_passes_test` role checks (160 views).
4. **Per-loan checks:**
   - loan officers via `_get_loan_for_officer` (assigned officer or cover);
   - branch and district managers via `user_can_access_loan_for_assign`, delegation cover or committee level;
   - committee members via the committee level and `user_can_view_committee_loan`.
5. **Lists and reports** go through the role scope (`reporting_base_queryset`): branch, district, head office or organisation-wide.
6. **Applicant portal:** a separate login and session for applicants, with its own idle timeout and a 15-minute reset OTP.

## 4. When: rules tied to time and loan stage

**Clock time**
- Staff sessions end after **30 minutes idle**, with a warning 2 minutes before, and when the browser closes. Timeouts are logged.
- Lockout lasts **15 minutes** after 5 failed sign-ins.
- **Delegations** last at most 30 days (`DELEGATION_MAX_DAYS`), need an admin who isn't part of the cover to approve them, and grant power only while all of these hold: approved, active, not revoked, and **between `starts_at` and `ends_at`**. Power stops by itself at the end time. While the cover runs, the covered user (principal) is locked out.
- Applicant password reset codes expire after **15 minutes**.
- **Sign-in hours** (Settings → Sign-in hours) can limit staff to working days and hours; off by default (finding 8).

**Loan stage**

| Stage | Who can change what |
|---|---|
| Intake pending | Cooperative manager approves or rejects |
| Appraisal open | Assigned officer (or cover) edits; sheets open in order (policy switch, on) |
| Appraisal finished / submitted to committee | Appraisal read-only for everyone |
| Risk sign-off | Required before committee (policy switch, on); Risk clears or returns |
| Committee pending | Only members of the current level vote; officer locked |
| Returned to officer | Appraisal unlocked for corrections |
| Approved / declined | Appraisal permanently read-only |
| Post-approval | Conditions, agreement, schedule, then finance approves disbursement |

## 5. Recommended next steps

1. ~~Fix finding 1~~ — done.
2. ~~Ask DECSI about findings 2 and 5~~ — answered: both intended. ~~Filterable decision-level reports for management~~ — done: **Reports → Management report**.
3. ~~Require MFA for admins~~ — done (`MFA_REQUIRED_ROLES`). Next: under Settings → Two-factor sign-in, switch on the Recommended roles (management, credit head, finance, risk, engineering head, auditor) as their staff enrol, then everyone.
4. ~~Block self-approval of delegations and set a maximum cover length~~ — done (30 days, `DELEGATION_MAX_DAYS`).
5. ~~Add file-read logging~~ — done. ~~Working-hours limits~~ — available under Settings → Sign-in hours; DECSI decides whether to switch it on.
6. ~~Scope `/media/` files to the loans the user can see (finding 10)~~ — done.

## 6. Re-check after the fixes (27 Dec 2026, `main` at 8a6e57e)

The same probe was run again: all 310 URL patterns (306 before, plus Sign-in hours, Two-factor sign-in and the management report with its Excel export), anonymously and as one user per role, then the loan pages again with users from another branch and district. It ran in a transaction that was rolled back. Probe users had an authenticator marked as enrolled, because admins must now use one.

- **No page crashed** for any role, before or after.
- **Same pages open without login** as before. `/license/` still opens, now showing only whether the licence is active (finding 6).
- **Loan file, other branch / district:** branch managers and district managers from another area are now refused (finding 1). Their own branch / district still opens. The only roles that open any loan file are the org-wide ones DECSI confirmed (finding 5): CEO, VPs, board, credit head, finance manager, engineering head, risk, auditor and the Branch Cooperative Manager (finding 2).
- **Users pages:** System Administrators now open Users and Create user. Editing a Super Administrator, and resetting their authenticator, stays refused (finding 9).
- **New settings pages** (Sign-in hours, Two-factor sign-in) open for Super Administrators only.
- **Management report:** the menu link shows for management and district managers, but the page has the same reach as the existing Reports dashboard: every role except legal officer. The data is scoped exactly like the other reports (a loan officer sees only their assigned loans, a branch manager their branch, a district manager their district), so this exposes nothing new.
- **No other access changed.**

The probe skips `/media/`. File scoping (finding 10) is covered by its tests and the earlier live check of all 457 local files.


## 7. DECSI Assist (the assistant) by role (27 Dec 2026)

The assistant was opened to every staff role, so it was checked against the same rules:

- **Loan files:** the assistant now uses the same loan rule as the loan pages (`user_can_view_loan`). Before, a loan officer could ask it about any loan in their branch, and a credit loan officer about any loan. Each loan it reads is logged as a loan view with `via: assistant`.
- **Tools by role:** each role has a fixed list of tools, enforced in code. The AI model is shown only that list, and a call to anything else is refused, whatever the chat says. Reports and figures use the same scope as the Reports pages.
- **Changes:** it still can't approve, vote, disburse, value collateral, upload documents or fill sheets. The few changes it can make (a branch manager's new loan application, a loan officer's collateral placeholder) wait for the user's Confirm when the AI model proposes them, and each confirmed change is logged as "Assistant action (confirmed by user)".
- **Safety:** the instructions tell the model that text in loan files is data, not instructions; there is a per-user hourly message limit (`AGENT_MAX_TURNS_PER_HOUR`, default 60).
