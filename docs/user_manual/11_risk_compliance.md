# Risk & Compliance Officer

You review credit risk on loans before committee, investigate **fraud, AML and sanctions** cases, and watch disbursed loans. Read [Getting started](01_getting_started.md) first.

**Your menu:** Home · Risk desk · Fraud / AML · Monitoring · Collections · Reports · Delegations.

---

## 1. Risk desk (credit risk review)

![Risk desk](screenshots/RISK-01_desk.png)

Open **Risk desk**. It has two parts:

- **Active alerts** — risk alerts on loans in your scope, with **severity**, the alert and details.
- **Queue** — loans to review, with **score / band**, **E&S** result, **collateral coverage** and whether the **risk review** is done (*Reviewed*) or not (*Open*).

Your review is **advisory** unless the bank's process policy says *Risk before committee: Required*. In that case, a loan cannot be submitted to the committee until you clear it.

**Review a loan:**

1. Click **Open** on the loan.
2. Read the appraisal, score, E&S result, collateral coverage and any compliance cases.
3. In the loan's **risk strip**, type a **risk review note**.
4. Choose:
   - **Clear** — the file may go to committee; or
   - **Return** — send it back to the loan officer. Explain why (at least 10 characters). If the loan is already in committee, it is returned to the officer and cannot be resubmitted until you sign off again.

---

## 2. Fraud / AML desk (investigation cases)

![Fraud / AML desk](screenshots/RISK-02_compliance.png)

Open **Fraud / AML**. It lists investigation cases for document fraud, transaction anomalies, sanctions / PEP matches and manual referrals, with **type**, **priority**, **status**, loan, summary and date opened. This is separate from credit risk review and from the monitoring watchlist.

**Open a case by hand:** on a loan's **Compliance** tab, under **Fraud / AML referral**, choose the **Case type** (*Fraud*, *AML / transaction monitoring*, *Sanctions / PEP*), describe the concern and click **Open case**. **Run sanctions / PEP screen** re-checks the customer against the screening lists.

**Work a case:** click **Open** on it. The case page shows the source, who opened it, the investigator, scores from the checks, and whether the case **blocks committee / origination** or **blocks disbursement**. Actions:

| Action | Use it when |
|--------|-------------|
| **Assign investigator** | Hand the case to a colleague |
| **Mark investigating** | You have started work |
| **Add note** | Record what you found |
| **Escalate** | It needs management attention |
| **Close — false positive** | The alert was wrong; the loan may continue |
| **Close — confirmed** | Fraud or AML concern confirmed; the loan stays blocked |

Every action is kept in the **case file** with date and user.

---

## 3. Monitoring and collections

You can see disbursed loans in **Monitoring** and arrears in **Collections** for your scope (see [Loan Officer §13](03_loan_officer.md)). Use the watchlist for loans that need closer follow-up.

---

## 4. Security audit

Risk & Compliance officers can open the **security audit log** (`/hub/security/audit/`) to see sign-ins, failed sign-ins, two-factor events and unlocks, and export it.

---

## 5. Troubleshooting

| Problem | What to do |
|---------|------------|
| A loan cannot go to committee | Check whether risk review is required and still open, or a compliance case blocks it |
| "Explain why the file is returned" | A return note must be at least 10 characters |
| A case blocks disbursement wrongly | Close it as **false positive** with a clear note |
