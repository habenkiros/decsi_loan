# DECSI Loan Hub — User Manual

This manual explains how to use **DECSI Loan Hub** (CreditNexa · *AI-powered Credit Intelligence*). It is organised **by job role**: find your role in the table below and read **Getting started** plus your own chapter. You do not need to read the chapters for other roles.

In the system, open **Help** (the book icon at the top right of every staff page) to read the same chapters on screen.

---

## Which chapter is mine?

| Your role in the system | Read |
|-------------------------|------|
| Everyone on the staff hub | [Getting started](01_getting_started.md) |
| Branch Manager | [Branch Manager](02_branch_manager.md) |
| Loan Officer | [Loan Officer](03_loan_officer.md) |
| Branch Cooperative Manager | [Branch Cooperative Manager](04_cooperative_manager.md) |
| Engineering Head | [Engineering Head](05_engineering_head.md) |
| Engineer / Valuer | [Engineer / Valuer](06_engineer.md) |
| Accountant, District Manager, Credit Department Head, Credit Loan Officer, Finance Manager, CEO, Vice Presidents, Board Member (anyone who votes on loans) | [Approval committee members](07_committee_members.md) |
| Credit Department Head, Credit Loan Officer (Head Office) | [Head Office Credit](08_head_office_credit.md) |
| Finance Manager | [Finance Manager](09_finance_manager.md) |
| Legal Officer | [Legal Officer](10_legal_officer.md) |
| Risk & Compliance Officer | [Risk & Compliance](11_risk_compliance.md) |
| CEO, Vice Presidents, Board Member, District Manager, Auditor | [Management & Auditors](12_management_auditor.md) |
| System Administrator / Super Administrator | [Administrator](13_administrator.md) |
| Customers applying online | [Customers — Digital Apply](14_customers.md) |
| Dealers and price reporters | [Market partners](15_market_partners.md) |
| DECSI IT staff | [IT installation](16_installation_it.md) |

Some people hold more than one job. For example, a Finance Manager also votes on loans, so they read both **Finance Manager** and **Approval committee members**.

---

## The life of a loan

Every loan passes through the same stages. Each stage is done by a different role; the system moves the loan to the next person and notifies them.

| # | Stage | Who | Where in the system |
|---|-------|-----|---------------------|
| 1 | Customer comes in: walk-in ticket, appointment or online application | Loan Officer / customer | Consultation queue, Digital Apply |
| 2 | Loan request created | Branch Manager (branch loans) or Credit Loan Officer (Head Office loans) | Loan requests → **New loan request** |
| 3 | Intake approval | Branch Cooperative Manager | Loan intake (cooperative) |
| 4 | Loan officer assigned | Branch Manager | Loan detail → **Assign loan officer** |
| 5 | Documents collected, processing fee paid | Loan Officer | Loan detail → **Documents** tab |
| 6 | Sent for collateral valuation | Branch Manager | Loan detail → **Send to engineering head** |
| 7 | Engineer assigned | Engineering Head | Loans sent for collateral |
| 8 | Field visit and valuation, then submitted | Engineer / Valuer | Collateral |
| 9 | Valuation checked | Engineering Head | Engineering QA |
| 10 | Appraisal (7 sheets) and recommendation | Loan Officer | Loan detail → **Appraisal** tab |
| 11 | Submitted to the approval committee | Loan Officer | Loan detail → **Committee** tab |
| 12 | Committee votes, level by level | Committee members | My votes |
| 13 | Conditions, closing papers, agreement signatures, schedule | Loan Officer | Post-approval |
| 14 | Legal clearance | Legal Officer | Legal desk |
| 15 | Finance disbursement approval | Finance Manager | Disbursement queue |
| 16 | Booked in Temenos by the CBS team, then recorded in Loan Hub | Loan Officer | Post-approval → **Confirm disbursement** |
| 17 | Follow-up after disbursement | Loan Officer, managers, collections staff | Monitoring, Collections |

> **Core banking.** Loan Hub reads customer details from DECSI's core banking system, but it does not yet book loans in Temenos automatically. The CBS team books each loan in Temenos, and the loan officer records the Temenos loan account number in Loan Hub when confirming the disbursement (stage 16). The money always goes to the **client's own DECSI account**.

---

## Words used in this manual

| Word | Meaning |
|------|---------|
| **Loan ID / Queue ID** | The number given to every loan request, for example `DCSI-S0012` or `HK-000001007`. Quote it when asking a colleague about a loan |
| **Customer number** | The customer's DECSI core-banking number. Loan Hub uses it to fill in name, phone and history |
| **Fayda FIN** | The 12-digit Fayda national ID number |
| **Appraisal** | The loan officer's analysis of the customer, business, cash flow and risk, in 7 sheets |
| **Collateral estimation / valuation** | The engineer's measurement and value of the pledged property |
| **Committee** | The approval committee levels that vote on a loan after appraisal |
| **Post-approval** | Everything between committee approval and disbursement |
| **Closing pack** | The legal papers and signatures needed before disbursement |
| **Delegation** | A time-limited arrangement where a colleague covers part of your work while you are away |

---

## Getting help

- **Help** (book icon, top right) — this manual on screen. **Download PDF** prints the whole manual.
- **Assist** (green button, bottom right) — an assistant that answers questions about a loan or the system. It cannot approve, value or disburse anything.
- Ask your system administrator about accounts, roles, branches and passwords.
