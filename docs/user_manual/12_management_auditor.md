# Management & Auditors

For the **CEO**, **Vice Presidents**, **Board Members**, **District Managers** and **Auditors**. You follow the portfolio through dashboards and reports; most of you also vote on loans — read [Approval committee members](07_committee_members.md). Auditors have read-only access. Read [Getting started](01_getting_started.md) first.

| Role | Menu |
|------|------|
| CEO | Home · My votes · Monitoring · Collections · Reports · Delegations |
| Vice Presidents, Board Member | Home · My votes · Reports · Delegations |
| District Manager | Home · District loans · My votes · Consultation queue · Group loans · Post-approval · Monitoring · Collections · Reports · Delegations |
| Auditor | Home · Reports · Delegations |

What you see is limited to your scope: the whole bank for Head Office roles, your district for District Managers.

---

## 1. The Credit Intelligence dashboard

![Credit Intelligence dashboard](screenshots/MGT-01_dashboard.png)

**Home** opens the dashboard. Use the tabs:

| Tab | Shows |
|-----|-------|
| **Overview** | Approved book, pipeline, approval rate, average credit score, risk-flagged share, high-risk exposure, watchlist, pipeline status, score bands, loans by branch |
| **Insights** | Plain-language findings and trends |
| **Officer** | Work and results per loan officer |
| **Manager** | Branch and district pipeline, waiting items |
| **Portfolio** | Mix by product, score band, branch; concentration |
| **Collateral** | Collateral values and coverage |
| **Assistant** | Ask questions about the portfolio in plain words |

> Figures for **outstanding balance** and **NPL** need core-banking balance data. Until DECSI's core banking provides it, those cards show what Loan Hub knows (approved amounts and appraisal risk), and say so.

---

## 2. Reports

![Portfolio reporting dashboard](screenshots/MGT-02_reports.png)

Open **Reports** (Portfolio reporting dashboard).

**Filters** (click to open): status, committee status, disbursement status, product, origin (branch or Head Office), channel (staff entry or Digital Apply), score band, and a date range. Click **Apply**.

The report then shows:

- **Approval time by level** — decided, median, average and slowest time, and loans waiting now at each committee level;
- **Document fulfilment** by branch;
- **Pipeline funnel**, **queue mix**, **amounts**, **monthly trend**, **open-file aging**;
- **Product mix**, **score bands**, **intake channel**, **origin**, **volume by branch**;
- tables **by branch**, **by officer** and **by product**, and **recent loans** in the filter.

**Export Excel** downloads the figures; **Pipeline table** lists the loans behind them. Use the browser's print (Ctrl+P) to save the page as PDF.

---

## 3. Monitoring and collections (CEO, District Manager)

**Monitoring** lists disbursed loans and the watchlist; **Collections** lists past-due loans with their arrears, workout and write-off status. Open a loan for its covenants, visits and collection actions (see [Loan Officer §13](03_loan_officer.md)). Roles allowed by the bank's process policy also **approve workouts and write-offs** there.

---

## 4. For auditors

- You can open loans, reports and the dashboard but cannot change anything.
- Every action in the system is recorded with user and time: loan history, document checks, committee votes, delegations ("acted by delegate for principal"), and the **security audit log** (sign-ins, two-factor, unlocks).
- Delegation and unlock records keep the reason given and who approved it.

---

## 5. Troubleshooting

| Problem | What to do |
|---------|------------|
| Figures look low | Check the report filters and date range; check your scope (district or bank-wide) |
| A menu item is missing | Your role does not use it |
