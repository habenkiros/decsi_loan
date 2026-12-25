# DECSI Loan Hub — appraisal questions for DECSI

**Purpose.** The Loan Hub appraisal now follows DECSI's workbook *Cashflow based MSME loan appraisal.xlsx*, sheet by sheet. Some points need a DECSI decision before the system is final. Others are places where the workbook gives a wrong or doubtful result and the system does something different; we ask DECSI to confirm those.

**How to answer.** Each question has the options and our recommendation. Tick an option or write a short answer in the **DECSI answer** line. Section A is the most urgent: question A1 holds up a change.

**Prepared by:** Seqela Technologies · **Date:** 26 December 2026

---

## A. Decisions needed

### A1. Repayment method on a declining-balance loan *(blocks a change)*

| | |
|---|---|
| **Workbook** | Equal instalments (Excel `PMT`): the same amount every period, interest on the falling balance. |
| **System now** | The **repayment schedule** uses equal principal: the principal part is the same each period, so the instalment starts high and falls. The **repayment-capacity checks** (DSCR, maximum loan) assume equal instalments, like the workbook. |
| **Why it matters** | The instalment the officer checks the customer can pay is not the one the schedule will charge. "Loan plus interest" (used for collateral coverage and the debt service ratios) also differs. |

Example: 100,000 at 18% a year for 12 months, monthly.

| | First instalment | Last instalment | Total interest |
|---|---|---|---|
| Equal instalments | 9,168.00 | 9,168.00 | 10,016 |
| Equal principal | 9,833.33 | 8,458.33 | 9,750 |

- [ ] **Equal instalments**, as in the workbook — the schedule changes to match the capacity checks. *(Recommended, unless DECSI's core banking system charges equal principal.)*
- [ ] **Equal principal** — the capacity checks change to test the first (largest) instalment.
- [ ] Depends on the product — please list which products use which.

**Also:** which method does the core banking system (CBS) use to collect repayments? The schedule should match it.

**DECSI answer:** ______________________________________________

---

### A2. Which result decides: the workbook decision or the 5-pillar scorecard?

| | |
|---|---|
| **Workbook** | Sheet 6 gives **ACCEPT** only if all four factors pass: character ≥ 0.75, financial ≥ 0.75, E&S ≥ 0.6 (loans above 200,000 only), collateral coverage ≥ 0.80 (when the loan is decided "with collateral"). |
| **System now** | Shows the workbook decision on Sheet 6 and raises a warning when it is REJECT, but does **not** stop the loan. Next to it, a 5-pillar score out of 100 (character 20, financial 30, live banking conduct 20, E&S 15, collateral 15) plus DECSI policy checks. The officer chooses the recommendation. |

- [ ] **Workbook decision governs.** A REJECT stops the appraisal unless a manager overrides it with a reason. The 5-pillar score is shown for information. *(Recommended — it is DECSI's own method.)*
- [ ] **Both shown, officer decides** (as now).
- [ ] **5-pillar score governs**; the workbook decision is for information.

**Also:** should the live banking conduct (account turnover and bureau) and the stress test count in the decision, or be shown for information only?

**DECSI answer:** ______________________________________________

---

### A3. Character pass mark: above 75, or 75 and above?

| | |
|---|---|
| **Workbook** | Sheet 2 passes when the total is **more than 75** (75 fails). Sheet 6 then needs score × 0.95 ≥ 0.75, which means **79 or more** in practice. |
| **System now** | Same as the workbook for MSME loans (above 75 on Sheet 2; 79 or more for Sheet 6 to pass). Corporate loans pass at 75 or more. |

- [ ] Keep the workbook rule: above 75, and 79+ for the Sheet 6 decision. *(Recommended.)*
- [ ] 75 or more on both.
- [ ] Other: ________

**DECSI answer:** ______________________________________________

---

### A4. Turnover tax (TOT) rate

| | |
|---|---|
| **Workbook** | Sales of 500,000 or more a year: VAT 15% (less VAT on purchases). Below that: TOT at **10%** for every business. |
| **System now** | The same, with the TOT rate set per loan (default 10%). The officer can also choose VAT, TOT or no tax. |

- [ ] 10% for all, as the workbook.
- [ ] Different rates by type of business — please give them: ________
- [ ] Other: ________

**DECSI answer:** ______________________________________________

---

## B. Workbook formulas to confirm

### B1. Full-time equivalent of part-time staff

| | |
|---|---|
| **Workbook** | FT equivalent = part-time and seasonal hours **per month** ÷ (56 × 52). 56 × 52 = 2,912 is a year of 56-hour weeks, so the result is about 12 times too small. |
| **System now** | Hours per month ÷ (56 × 52 ÷ 12) = ÷ 242.67. 485 hours a month = 2.0 full-time staff. |

- [ ] Correct as the system does it. *(Recommended.)*
- [ ] A full-time week is not 56 hours — use ____ hours.

**DECSI answer:** ______________________________________________

---

### B2. Valuing unsold finished goods

| | |
|---|---|
| **Workbook** | Closing stock of goods for sale is valued at the **selling price**. This makes cost of goods sold lower and profit higher than valuing it at cost. |
| **System now** | Same as the workbook. |

- [ ] Keep selling price.
- [ ] Value at cost (purchase or production cost). *(Recommended — usual accounting practice, and more conservative.)*

**DECSI answer:** ______________________________________________

---

### B3. Receivables and payables on the balance sheet

| | |
|---|---|
| **Workbook** | Accounts receivable = the year's **credit sales**; accounts payable = the year's **credit purchases**. A year's credit is usually much more than what is owed on one day. |
| **System now** | Fills these from the year's credit sales and purchases only when the officer leaves them blank; the officer can type the actual amounts. |

- [ ] Keep as the workbook (yearly credit amounts).
- [ ] Ask for the amounts owed on the application date; use the yearly amounts only as a hint. *(Recommended.)*

**DECSI answer:** ______________________________________________

---

### B4. The "after-loan acid test" on Sheet 6

| | |
|---|---|
| **Workbook** | Before the loan: (cash + bank) ÷ current liabilities. After the loan: **a year's operating cash flow** ÷ (current liabilities × inventory growth + a year's loan principal). The two are on very different scales (in a test case 1.83 before, 9.39 after), and Sheet 6 averages them. |
| **System now** | Same as the workbook. |

- [ ] Keep the workbook formula.
- [ ] After the loan, use the same ratio as before: projected cash ÷ projected current liabilities. *(Recommended.)*

**DECSI answer:** ______________________________________________

---

### B5. The new loan in the 12-month cash projection

| | |
|---|---|
| **Workbook** | Puts the loan amount in as cash in month 1, and does not take out the new loan's instalments. The after-loan debt service ratio is then worked out from the year-end cash, which includes the loan itself. |
| **System now** | Leaves the loan amount out, so the loan does not count as its own repayment capacity. Instalments are still not taken out (as the workbook). |

- [ ] Correct as the system does it. *(Recommended.)*
- [ ] Put the loan in month 1, as the workbook.
- [ ] Also take the new instalments out of each month and count negative months after repayment.

**DECSI answer:** ______________________________________________

---

### B6. Collateral lending percentage and guarantors

| | |
|---|---|
| **Workbook** | Collateral counts at 100% of its value for WEDP loans and 50% for other products. A guarantor counts as monthly salary × 33% × loan term in months. |
| **System now** | Same. The percentage is set on each loan product (default 50%; products named WEDP start at 100%). |

- [ ] Correct.
- [ ] Other products or percentages: ________

**DECSI answer:** ______________________________________________

---

## C. Corrections the system makes — please confirm

These are places where the workbook gives a clearly wrong result. The system corrects them. Tick each one you agree with.

| # | Workbook | System | Agree? |
|---|---|---|---|
| C1 | E&S result compares the **number** of desired answers with 80% (a count, not a percentage), so it almost always shows PASS. | Uses the **percentage** of desired answers: PASS at 80%, action points at 60%. | [ ] |
| C2 | A Yes to question 1.1 (excluded activities) does not change the E&S result. | A Yes to 1.1 means REJECT, as the question says the investment cannot proceed. | [ ] |
| C3 | VAT can come out negative when purchases are more than sales. | No VAT is charged; the credit is carried forward. | [ ] |
| C4 | Profit tax on a loss comes out as a negative tax (a gain). | No profit tax when there is a loss. | [ ] |
| C5 | Annual repayment counts as 2 instalments a year, and bi-weekly as 24. | Annual = 1, bi-weekly = 26. | [ ] |
| C6 | Grace months are subtracted from the number of instalments, which is only right for monthly loans. | Grace is handled in months for every frequency. | [ ] |

**DECSI comments:** ______________________________________________

---

## D. After DECSI answers

- **A1 (repayment method):** about one day to change and test.
- **A2–A4 and section B:** mostly settings or small formula changes, a few hours each.
- Section C needs no work if DECSI agrees.

Seqela will update the system and the gap report (`docs/appraisal_excel_gap_analysis.md`) with DECSI's answers.
