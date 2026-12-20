# DECSI Loan Hub — Training Data and Reset Procedure

| | |
|---|---|
| **For** | Trainers, DECSI IT (training server), Seqela project team |
| **Companion** | Training Plan §5 (training environment) and §6.2 (practice exercises) |
| **Command** | `python manage.py seed_training_data` |

---

## 1. What it prepares

The training system is divided into **seats**, one per trainee (or pair). Every seat has its own branch, its own accounts for every role, and its own loans, so trainees never work on each other's loans.

For each seat **NN** (01, 02 …):

| Item | Details |
|------|---------|
| Branch | **Training Branch NN**, in **Training District** |
| Accounts | One per role, named `trn-<role>-NN` (table in §3) |
| Loans | 17 loans, each waiting at a different step of the loan process (table in §4) |
| Savings group | **Selam Women Traders NN** with 5 members, ready for the group-loan exercise |
| Consultation queue | 3 walk-in customers waiting |

The loans are moved to their step by the same screens staff use: intake, assignment, collateral registration with photos, engineering check, documents, appraisal, risk review, committee votes, agreement signatures, legal clearance, Finance approval and disbursement. Every loan is therefore in a state the system itself produces.

Customers, documents, photos and signatures are made up. Customer numbers are offline sample customers (`7` + seat + loan, for example `701006`), never real DECSI customers.

---

## 2. Running it

### 2.1 Before the first run

The training server must be a **separate training instance — never production** (Training Plan §5), configured from the signed Configuration Sign-off Workbook: products, collateral types, document types, construction catalog **with unit prices**, committee levels.

Integrations must be in test mode:

| Setting | Training value | Why |
|---------|----------------|-----|
| `DECSI_BASE_URL` | empty | Customer look-ups use the offline sample customers |
| `ADOPAY_BASE_URL` | empty (or `ADOPAY_FORCE_MOCK=1`) | Processing fees are test payments |
| `FAYDA_BASE_URL` | empty | Fayda look-ups use the sample catalogue |
| `DECSI_CBS_LEDGER_MODE` | `manual` or `mock` | Disbursement is recorded, not booked in Temenos |
| `MFA_REQUIRED` | `True` | Trainees practise enrolling two-factor on their own phone |

If the configuration is not loaded yet and the system is empty, `--sample-config` loads the demo configuration first.

### 2.2 Commands

Run them in the project folder on the training server (with Docker, prefix `docker compose exec web`).

Set up 12 seats and write the seat sheet:

```bash
TRAINING_PASSWORD='…' python manage.py seed_training_data --training-instance --seats 12 --sheet seat_sheet.csv
```

**Before each new training group** — delete everything in the training branches and build it again:

```bash
TRAINING_PASSWORD='…' python manage.py seed_training_data --training-instance --seats 12 --reset --sheet seat_sheet.csv
```

| Option | Meaning |
|--------|---------|
| `--training-instance` | Required. Confirms this is the training server |
| `--seats N` | Number of seats (1–40, default 12) |
| `--reset` | Delete all loans, groups and queue tickets in the training branches, clear the trainees' two-factor enrolment, set the password again, then rebuild |
| `--sheet FILE` | Write the seat sheet (CSV) — print one page per seat for the trainees |
| `--sample-config` | Load the demo configuration first (empty system only) |
| `--only-accounts` | Create branches and accounts only, no loans |

It takes about **40 seconds per seat** (about 8 minutes for 12 seats). Running it again **without** `--reset` only adds what is missing (for example extra seats) and leaves passwords, two-factor and existing loans alone.

Data outside the training branches (other branches, users, configuration) is never touched. While it runs, no e-mail or SMS leaves the server. Trainees start with no unread notifications.

### 2.3 Passwords

All training accounts share one password, handed out by the trainer on the day and never written in training materials.

- Give it in `TRAINING_PASSWORD` (recommended: a new one for each group), or
- leave it out on the first run or with `--reset`: a new password is generated and **shown once**, right after the "Accounts ready" line. Note it then: if a later step fails, the accounts keep that password and a re-run will not show it again (run again with `--reset` to set a new one).

At first sign-in each trainee enrols two-factor authentication on their own phone (M0). `--reset` clears these enrolments for the next group.

---

## 3. Accounts per seat

| Account | Role | Placed in |
|---------|------|-----------|
| `trn-bm-NN` | Branch Manager | Training Branch NN |
| `trn-lo-NN` | Loan Officer | Training Branch NN |
| `trn-coop-NN` | Branch Cooperative Manager | Training Branch NN |
| `trn-acct-NN` | Accountant (branch committee) | Training Branch NN |
| `trn-eng-NN` | Engineer / Valuer | Training Branch NN |
| `trn-eh-NN` | Engineering Head | Training District |
| `trn-dm-NN` | District Manager | Training District |
| `trn-credit-NN` | Credit Department Head | Head office (Credit) |
| `trn-clo-NN` | Credit Loan Officer | Head office (Credit) |
| `trn-fin-NN` | Finance Manager | Head office (Finance) |
| `trn-legal-NN` | Legal Officer | Head office |
| `trn-risk-NN` | Risk & Compliance Officer | Head office |
| `trn-ceo-NN` | CEO | Management |
| `trn-vp-NN` | Vice President | Management |
| `trn-board-NN` | Board Member | Board |
| `trn-audit-NN` | Auditor | Head office |
| `trn-admin-NN` | Super Administrator | — (for M11) |

Head-office, district and management roles see the loans of **all** seats, as they would see all branches in production. Customer names differ from seat to seat, and the seat sheet lists each seat's loan IDs, so trainees open their own seat's loan.

> `trn-admin-NN` accounts are full administrators. They exist only on the training server; never create them on production.

---

## 4. Loans per seat and the practice exercises

| Step | Waiting for | Sign in as | Exercise (Training Plan §6.2) |
|------|-------------|------------|-------------------------------|
| intake | Cooperative intake | `trn-coop-NN` | Approve or reject the intake |
| assign | Branch manager | `trn-bm-NN` | Assign the loan officer, send to engineering |
| eng-assign | Engineering head | `trn-eh-NN` | Assign an engineer |
| field | Engineer | `trn-eng-NN` | Register and value the building with photos and GPS, submit |
| qa | Engineering head | `trn-eh-NN` | Quality-check the valuation |
| appraisal | Loan officer | `trn-lo-NN` | Documents, processing fee, appraisal sheets |
| risk | Risk & Compliance | `trn-risk-NN` | Risk review; then the officer submits to committee |
| vote-a | Committee | `trn-acct-NN` (or `trn-bm-NN`) | Review the file and vote with a comment |
| vote-b | Committee | `trn-bm-NN` | Return the loan to the officer with comments |
| post-approval | Loan officer | `trn-lo-NN` | Conditions, restriction letter, agreement and signatures |
| legal-a | Legal | `trn-legal-NN` | Clear for disbursement |
| legal-b | Legal | `trn-legal-NN` | Return with a reason |
| fin-ready | Finance | `trn-fin-NN` | Approve the disbursement |
| fin-not-ready | Finance | `trn-fin-NN` | Try to approve; name what is missing (schedule not confirmed, not marked ready) |
| disburse | Loan officer | `trn-lo-NN` | Record the disbursement with the Temenos loan account |
| disbursed | — | `trn-ceo-NN`, `trn-audit-NN` | Monitoring, reports, audit trail |
| declined | — | `trn-ceo-NN` | A committee-declined loan in reports and the audit trail |

Notes for trainers:

- **Branch Manager exercise** (create a loan with a Temenos look-up): use the sample customer numbers **2000050041 – 2000050052**. Each returns a full sample customer.
- **Loan Officer exercise**: the `appraisal` loan covers documents to completed appraisal. Committee submission needs the Risk sign-off first; use the `risk` loan, or have `trn-risk-NN` clear the trainee's loan on the Risk desk.
- **Engineers** practise the field visit on a phone or tablet with the `field` loan, including offline capture (M4).
- **Administrators** (M11) can create their practice user in Training Branch NN; it is not removed by `--reset`, so delete it afterwards or reuse the name.
- Committee routing follows the configured levels. With the sample configuration every loan passes all four levels, and each seat's own voters can approve at each level.

---

## 5. If something fails

The command stops at the first step that does not work and says which one, as which account, and the message the screen showed, for example:

```
StepFailed: submit to committee: did not take effect as trn-lo-03. Messages: ['Risk & Compliance must sign off …']
```

Usual causes are configuration gaps (no unit prices for the catalog, no committee levels, a required document type the sample upload does not cover) or a live integration still switched on (§2.1). Fix the cause and run the same command again; with `--reset` it starts that seat from scratch.
