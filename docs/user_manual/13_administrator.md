# Administrator

For the **System Administrator** and **Super Administrator**. You set up the organisation, users, loan products, documents, committees, Digital Apply and bank-wide rules, approve delegations, and check go-live status. Read [Getting started](01_getting_started.md) first.

**Who sees what:**

- A **Super Administrator account** (superuser) sees the full **Administration** menu described below.
- A **System Administrator** without superuser rights sees **Home**, **Checkup** (read access to loan requests, post-approval, legal desk, reports, catalog, unit prices, collateral) and **Delegations**.

DECSI IT creates the first superuser during installation ([IT installation](16_installation_it.md)).

---

## 1. The Administration menu

| Group | Items |
|-------|-------|
| Workspace | Home · Checkup · Loan intake (cooperative) · Disbursement queue · Delegations |
| Administration | Users · Districts · Branches · Departments |
| **Area** | Regions · Zones · Cities (Woredas) |
| **Settings** | Loan categories · Collateral types · Document types · Digital apply · Process policy · Go-live status · Security audit · Loan intake (online) · Approval committees · Collateral policy · Estimation config · Unlock queue |

---

## 2. Setting up for the first time

Do it in this order — later items depend on earlier ones:

1. **Districts**, then **Branches**, then **Departments** (Head Office: Cooperative, Finance, Credit, Management, Board).
2. **Area:** **Regions → Zones → Cities (Woredas)**. Collateral unit prices and market areas use these.
3. **Users** (§3).
4. **Loan categories** (§4) and their **document packs** (§5).
5. **Approval committees** (with the Credit Department Head — see [Head Office Credit §2](08_head_office_credit.md)).
6. **Collateral types**, **Collateral policy** and **Estimation config** (§6).
7. **Process policy** (§7).
8. **Digital apply** (§8).
9. Check **Go-live status** (§9).

Lists can also be loaded from CSV files (regions, zones, cities, districts, branches, loan categories, users) using the upload pages linked from each list.

---

## 3. Users

![Users](screenshots/ADM-01_users.png)

**Create a staff user:**

1. **Users** → **Create user**.
2. Fill in:
   - **Username** (for example `firstname.lastname`);
   - **Password** and confirmation — a temporary one, at least 10 characters;
   - **Role** — decides the menu and the work the person can do (see the table in the [overview](README.md));
   - **Phone number**;
   - **District** and **Branch** (branch staff), or **Department** (Head Office staff).
3. Save.

![Create user](screenshots/ADM-02_create_user.png)

Give the temporary password to the person privately. On first sign-in they set up two-factor authentication.

**Edit a user:** click the user to change **username**, **email**, **role**, **phone number**, **department**, **district** or **branch**, then **Save changes**. The **Account security** box shows whether two-step sign-in is set up and whether the account is locked; click **Unlock account** to release a lock.

**Deactivate a user or reset two-step sign-in:** open `/admin/` (Django admin) → **Users** → the user. Untick **Active** to deactivate. To make a user set up two-step sign-in again (for example after losing their phone), untick **MFA enabled** and clear the stored MFA secret, then save.

Rules:

- One person = one account. Never share accounts.
- When someone moves branch or changes job, edit their branch and role the same day.
- When someone leaves, **deactivate** the account; do not delete it (the history stays).
- Customers are **not** created here — they register themselves in Digital Apply.

---

## 4. Loan categories (products)

![Loan categories](screenshots/ADM-04_categories.png)

**Settings → Loan categories.** For each product set:

| Field | Meaning |
|-------|---------|
| **Name** | Shown to staff and customers, for example *MSME Trade* |
| **Appraisal mode** | *MSME / cashflow* or *Corporate* — which appraisal sheets are used |
| **Lending model** | *Individual loan*; *Solidarity group* (each member own loan, joint guarantee); *Group loan* (one loan to the group, members co-borrowers). Group loans need a solidarity or group product |
| **Processing fee (ETB)** | Charged through Ado Pay before collateral; 0 means no fee |
| **Guarantors required** | Minimum number of guarantors |
| **Applicant summary / eligibility / notes** | Text shown to customers in Digital Apply |

---

## 5. Document types and document packs

![Document types](screenshots/ADM-05_doc_types.png)

- **Settings → Document types** — the list of all document kinds (National ID, TIN certificate, business licence, bank statement, collateral title…) and their automatic checks.
- **Document pack** — on **Loan categories**, open a category's **Documents** and choose which document types it needs, marking each **required** or **optional**, and their order.

Staff screens and Digital Apply both use the product's pack. After changing a pack, test with one staff loan and one online application.

---

## 6. Collateral settings

| Screen | Purpose |
|--------|---------|
| **Collateral types** | Types offered on loan requests (building, land, vehicle, machinery, group guarantee…) |
| **Collateral policy** | Field-work rules: minimum coverage of the loan, photo distance warning, declared-address gap |
| **Estimation config** | Who values collateral: the **engineering team**, the **loan officer**, or **both**. This changes which buttons branch staff see |
| **Unlock queue** | Approve unlocks of submitted valuations (see [Branch Manager §5](02_branch_manager.md)) |

---

## 7. Process policy (bank-wide rules)

![Process policy](screenshots/ADM-07_process_policy.png)

**Settings → Process policy** sets rules for every loan:

1. **Committee gate** — whether **risk review before committee** is *Required* or *Off*.
2. **Who sees Monitoring and Collections** — tick the roles. Each user still sees only loans in their branch, district or assigned scope.
3. **Who may approve workout and write-off** — these roles must also be ticked in item 2. Approval is recorded in Loan Hub; the CBS team still posts the money.
4. **Closing and disbursement (every loan)** — closing papers every post-approval file must have (collateral restriction, digital agreement signatures, title search, mortgage registration, notary/stamp), **own contribution** (*Required* or *Per loan*) and **tranches** (*On* or *Off*). Officers can add requirements on one loan but cannot switch off a bank rule.

Click **Save process policy**. Superusers always keep access.

---

## 8. Digital Apply settings

![Digital Apply settings](screenshots/ADM-06_digital_apply.png)

**Settings → Digital apply** controls the customer portal:

| Setting | Effect |
|---------|--------|
| **Enabled** | Untick to close the portal; customers see that Digital Apply is temporarily closed |
| **Processing fee (ETB)** | Fee for online applications; 0 = no fee |
| **Password rules** | Minimum length; require uppercase, lowercase, digit, special character |
| **Max failed logins / lockout minutes** | Customer account lockout |
| **Register rate limit per hour** | Limits sign-ups from one place |
| **Session idle minutes** | Customer sign-out after inactivity |
| **Require terms acceptance** | Customer must tick the terms at registration |
| **Require customer lookup** | Customer must have a valid DECSI customer number |
| **Require Fayda KYC** | Customer must verify their Fayda ID |
| **Reminders** | When and how often to remind customers about unfinished applications |

**Loan intake (online)** lists online applications so you can check they reach the branches.

---

## 9. Go-live status

![Go-live status](screenshots/ADM-08_go_live.png)

**Settings → Go-live status** checks the installation: security settings, license, database, backups, email, the customer API, core-banking mode, Ado Pay, Fayda, SMS and sanctions screening. Each item is green (ready), amber (works but not connected yet) or red (must fix). Items DECSI has not connected yet — for example Ado Pay and SMS — run in test mode and are shown as warnings.

---

## 10. Delegations

![Delegations](screenshots/ADM-10_delegations.png)

When staff request cover (see [Getting started §7](01_getting_started.md)), a banner tells you requests are waiting.

1. Open **Delegations**.
2. Check each request: who covers whom, which **scopes** (committee voting, cooperative intake, loan officer appraisal/documents, finance approval, assigning loan officers), the dates and the reason.
3. Click **Approve** or **Reject**.

To end an active cover early, click **Revoke**. The person who requested it regains their access at once.

---

## 11. Security audit and accounts

- **Security audit** lists sign-ins, failed sign-ins, two-factor events and unlocks; export it for investigations.
- A user locked out after failed sign-ins: open the user and click **Unlock account**, or they wait 15 minutes.
- A user who lost their phone: reset their two-step sign-in in `/admin/` (§3) so they can set it up again.

---

## 12. Troubleshooting

| Problem | What to do |
|---------|------------|
| The **Administration** menu is missing | Your account is not a superuser. Ask IT to create or upgrade one |
| A new branch does not appear in the user form | Choose the district first; the branch list follows the district |
| A product does not appear for group loans | Set its lending model to *Solidarity group* or *Group loan* |
| Customers cannot register | Check **Digital apply → Enabled** and the customer API in **Go-live status** |
