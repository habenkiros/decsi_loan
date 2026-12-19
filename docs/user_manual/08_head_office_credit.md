# Head Office Credit

For the **Credit Department Head** and **Credit Loan Officers** at Head Office. You handle Head Office (large or corporate) loans and, as Credit Department Head, set up the approval committees. You also vote: read [Approval committee members](07_committee_members.md). Read [Getting started](01_getting_started.md) first.

**Credit Loan Officer menu:** Home · Loan requests · Add HO loan · Collateral · My votes · Consultation queue · Group loans · Post-approval · Monitoring · Collections · Reports · Delegations.

**Credit Department Head menu:** Home · Collateral · My votes · Consultation queue · Group loans · Post-approval · Monitoring · Collections · Approval committees · Reports · Delegations.

---

## 1. Create a Head Office loan (Credit Loan Officer)

![Head Office Credit loan](screenshots/HO-01_create.png)

1. Open **Add HO loan**.
2. Fill in the form exactly as for a branch loan: **customer number** → **Look up**, optional **Fayda** check, name, phone, customer history, **category**, **collateral**, **amount**, **reason** (see [Branch Manager §2](02_branch_manager.md)).
3. Click **Create loan request**.

Head Office loans **skip the branch cooperative intake** and go straight to work. You then carry the loan as its loan officer: documents, processing fee, collateral, appraisal, committee, post-approval and disbursement — follow the [Loan Officer](03_loan_officer.md) chapter.

---

## 2. Set up approval committees (Credit Department Head)

![Approval committees](screenshots/HO-02_committees.png)

Open **Approval committees**. Each **level** (for example Branch, District, Head Office, Management) has:

| Setting | Meaning |
|---------|---------|
| **Name** | Shown to staff, for example *Branch approval committee* |
| **Sequence order** | Position in the chain: 1 votes first after the loan officer submits, then 2, and so on |
| **Voter scope** | How role-based voters are limited, for example only the loan's own branch or district |
| **Min loan amount / Max loan amount** | The level is used only for loans in this amount range |
| **Min approvals required** | How many *Approve* votes close the level as approved |
| **Min declines required** | How many *Decline* votes close it as declined |
| **Tiebreaker role** | Whose vote decides a tie |
| **Active** | Untick to stop using a level without deleting it |
| **Members** | By **role** (for example *all Accountants*) or by **named user** |

**Add a level:** click **Add approval level**, fill in the settings and members, and save.

![Add approval level](screenshots/HO-03_add_level.png)

**Change a level:** click **Edit** on it.

Changes apply to loans **submitted after** the change. Loans already in committee keep their routing. Agree changes with the credit policy before saving.

---

## 3. Troubleshooting

| Problem | What to do |
|---------|------------|
| **Add HO loan** missing | Only Credit Loan Officers and the Credit Department Head can create Head Office loans |
| A loan skips a level you expected | Check that level's **Min / Max loan amount** in **Approval committees**. Routing uses the Sheet 6 recommended amount, or the requested amount if none is set |
| A member cannot vote | Check the level's participants include their role or name |
