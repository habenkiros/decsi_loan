# Appraisal workbook vs Loan Hub — gap analysis

Reference: `docs/Cashflow based MSME loan appraisal.xlsx` (9 sheets, ~6,750 formulas).
Compared with the Loan Hub appraisal (Sheets 1–7) as of commit `0671a0c`.

> **Update 25 Dec 2026:** Sheet 2 scoring (headline gaps 1–6) is now built: Excel points per option, credit history auto-scored into the 100 (capped at 10), justification required, Defaulted / negative history stops, pass above 75, duplicate record-keeping factor merged. Corporate mode keeps its equal 10-point factors.

> **Update 25 Dec 2026 (2):** Sheet 6 Excel decision (headline gaps 11–12, and the E&S answer share from 13) is built: four factors with the 95% confidence level, six weighted financial indicators, E&S only above 200,000, collateral against loan plus interest at 80% with a with/without choice → ACCEPT / REJECT, shown on Sheet 6, saved with the appraisal and raised as a warning. Advisory; the 5-pillar scorecard stays alongside.

> **Update 25 Dec 2026 (3):** Sheet 4 E&S auto-result (headline gap 13) is built: desired Yes/No per question, live share of desired answers → PASS / PASS WITH ACTION POINTS / REJECT (using the %, not the Excel's count bug), suggested risk Low / Medium / High, a Yes to excluded activities rejects, blank eligibility and risk are filled on save, and a more lenient officer choice raises a warning.

> **Update 26 Dec 2026:** Sheet 5 collateral worksheet is built: lending % per loan product (100 WEDP, 50 others, set on the loan category), guarantors as salary × 33% × term, total lending value and coverage of loan plus interest (norm 0.80), and Sheet 6's collateral factor now uses that lending value.

> **Update 26 Dec 2026 (2):** Sheet 1 checks are built: women owners and %, women and planned staff per row, dependants, part-time hours → FT equivalent (hours ÷ 56 × 52 / 12 — DECSI to confirm), cash contribution %, working-capital / investment purpose split with its OK / ERROR check, purpose lines typed WC or investment with sub-totals reconciled, and residual cash flagged as EXCESS (> 20%) or NEGATIVE. Warnings show on Sheet 1 and in the analysis gates.

> **Update 26 Dec 2026 (3):** Sheet 3 build-up (headline gaps 7–9) is built: sales and purchase item tables (per day 360 / week 52 / month 12, cash %, stock), opening inventory and WIP, COGS as in the Excel, VAT 15% / TOT (rate per appraisal, 10% default) and 30% profit tax (neither below zero, unlike the Excel), repairs / interest / lease lines, growth rates with justification → projected year, accrual and cash income statements. The cash-basis year fills monthly sales, COGS and taxes. Matches the workbook's sample to the cent. Still open: balance sheet line items, seasonality %, other cash sources by type (gap 10).

> **Update 26 Dec 2026 (4):** Rest of Sheet 3 and the before / after-loan score are built: balance sheet line items with equity as the balancing figure (receivables, inventory and payables linked to the build-up when blank), record type, other cash sources by type (gap 10), seasonality % and a 12-month projection with running cash and negative-month count. Sheet 6 now scores each indicator on the average of its before- and after-loan value (each × 0.95), with the Excel's acid test (cash ÷ current liabilities) and debt service ratios (annual cash × repayment years ÷ loan plus interest). Unlike the Excel, the new loan's money is not counted as cash in month 1 of the projection. Without the build-up the before-loan value is scored alone.

> **Update 26 Dec 2026 (5):** Small gaps closed. Sheet 6 repayment capacity as the Excel (headline gap 17): 70% of the lower of operating and all-sources annual cash flow (each × 0.95) × term ÷ 12, against total principal, interest and due, with the 3 / 1 flag; shown for information and raised as a warning when short (the Excel does not use it in the decision). Sheet 6 recommended interest basis, grace and interest-only months (blank keeps the Sheet 1 request); the repayment schedule and committee pack use them. Sheet 3 off-balance-sheet lease (value, term, rate). Sheet 2 credit history "date received". Sheet 4 risk category justification. Still open: the repayment method (gap 16, DECSI to decide) and extra / early payments (optional).

> **Update 26 Dec 2026 (6):** The committee pack (page, PDF and Excel) now carries the workbook results: the Excel ACCEPT / REJECT with its four factors, the before / after-loan financial indicators, repayment capacity, the checks raised during the appraisal, the Sheet 1 owner / staff / loan-use checks, the Sheet 3 income statement, balance sheet, lease and 12-month projection, the Sheet 4 desired-answer shares and justification, the Sheet 5 lending-value worksheet, and the recommended interest basis, grace and interest-only months. Corporate packs are unchanged.

> **Update 26 Dec 2026 (7):** Sheet 3 Excel import: officers download a template (pre-filled with what Sheet 3 has) with sheets for sales and purchase items, settings, monthly expenses, growth with reasons, other cash sources, seasonality and the balance sheet, fill it from the applicant's records or audited accounts, and upload it. The file is saved through the Sheet 3 form, so the same checks and calculations run; blank cells keep current values, item rows replace that table, and a file with any problem changes nothing. MSME mode only. Bank-statement exports are not read: their layout differs by bank.

Legend: **Match** = same as Excel · **Differs** = present but calculated differently · **Missing** = not in the app · **App only** = app goes beyond Excel.

---

## 1. Headline gaps (decide these first)

| # | Area | Excel | Loan Hub | Status |
|---|------|-------|----------|--------|
| 1 | Sheet 2 factor points | Unequal weights: credit history 10, years 10, management 15, supplier 14, sales 15, project plan 10, savings 6, responsiveness 5, record keeping 10, 3rd party 5 = 100. Fixed points per option (e.g. 15 / 7.5 / 3) | 10 factors × 10 points; option scored 100% / 50% / 25% of 10 | **Differs** — totals will not match Excel |
| 2 | Sheet 2 factor list | 9 factors + credit history | 10 factors incl. both "record keeping & asset management" and "record keeping" (duplicate); credit history not in the 100 | **Differs** |
| 3 | Credit history score | Status lookup: Regular 3, Settled on time 5, Settled late 0, Irregular −5, Defaulted −15, None 0; total of first two rows (max 10) counts in the 100 | Status stored, score typed by hand, not added to total | **Missing** (auto-score) |
| 4 | Defaulted / negative history | "Do not Proceed" on any Defaulted row; Sheet 6 "REJECT … DO NOT SPEND ANY MORE TIME" if history score < 0 | Only bureau `defaults_ever` policy gate | **Missing** |
| 5 | Justification per factor | Each factor needs a text; otherwise total shows INVALID and decision fails | `notes` optional | **Missing** |
| 6 | Qualitative pass mark | > 75 (strict), and in Sheet 6 score × 0.95 confidence ≥ 0.75 (i.e. ≥ 79/100) | ≥ 75 | **Differs** |
| 7 | Sheet 3 build-up | Sales & purchases from item × unit price × period (day 360 / week 52 / month 12), cash/credit split, inventory, COGS = opening stock + purchases − closing stock | Monthly figures typed directly (sales, COGS, salaries …) | **Missing** |
| 8 | VAT/TOT and profit tax | VAT 15% (sales ≥ 500k, net of input VAT on purchases) else TOT 10%; profit tax 30% of PBT | Taxes typed as one monthly figure | **Missing** |
| 9 | Growth rates (Step 4) | Per-line % growth (sales, inventory, 8 expense lines) with justification → projected year | No projected year | **Missing** |
| 10 | Other cash sources | Fixed-asset sale/purchase, other loans, iqqub, other business, household, other — monthly | `other_monthly_income/expenses` only | **Partial** |
| 11 | Financial score (Sheet 6) | 6 indicators, weights 10/10/25/35/15/5, average of before-loan and after-loan values × 0.95; pass ≥ 75% | DSCR / stressed DSCR / capacity / current ratio / D:E → 30-point pillar | **Differs** |
| 12 | Final decision rule | ACCEPT only if all four ✓: qualitative ≥ 0.75, financial ≥ 0.75, E&S ≥ 0.6 (only loans > 200,000), collateral ≥ 80% (only "with collateral") | 5-pillar 100-point scorecard (adds banking 20) + policy hard blocks; officer picks recommendation | **Differs** |
| 13 | E&S recommendation | Auto: % of desired "Yes" and desired "No" answers → PASS (≥ 80%) / PASS WITH ACTION POINTS (≥ 60%) / REJECT | 21-item checklist, but eligibility chosen by hand | **Missing** (auto-calc) |
| 14 | Collateral valuation | Per item: declared value, market/forced-sale value, × max guarantee % (100% WEDP, 50% other products); guarantors = salary × 33% × term months | Four lump-sum category totals, no product haircut, no guarantor formula | **Missing** |
| 15 | Collateral coverage | Haircut collateral ÷ **loan + total interest**; norm 80% | Collateral ÷ amount requested; policy minimum | **Differs** |
| 16 | Instalment method (declining) | Equal instalments (annuity, `PMT`) | Schedule: **equal principal** + interest on balance; but DSCR uses an annuity instalment | **Differs** — and the app is internally inconsistent |
| 17 | Max loan capacity | 70% × min(ops cashflow, all-sources cashflow) × term/12 (× 0.95) — cash-based, ignores interest | Annuity principal at DSCR 1.2 | **Differs** |

---

## 2. Sheet by sheet

### Sheet 1 — Basic info & loan request

| Item | Excel | App | Status |
|------|-------|-----|--------|
| Business name, analyst, date, branch, application ID | inputs | from loan request | Match |
| Loan product list | WEDP, Regular MSME, YouthFund, Enterprise, Business, Others | loan products table | Check list matches DECSI products |
| Applicant names, TIN, gender, age, marital status, education, spouse, address, phone | inputs + dropdowns | fields present | Match |
| Peak / lowest sales months | inputs | present (+ % in app) | Match / App only |
| Number of owners / **women owners / women %** | C26, E26, G26 = E26/C26 | owners only | **Missing** women count & % |
| Form of ownership, sector, subsector | dropdowns | present | Match (check option lists) |
| Employees current / **women / planned** for FT, PT, seasonal, family | 4 × 3 grid | current only | **Missing** women & planned |
| Part-time hours / month → FT equivalent = hours ÷ (56 × 52) | formula | `employees_ft_equivalent` typed | **Missing** formula (Excel's 56×52 is a weekly-hours/year figure applied to monthly hours — confirm intended formula) |
| Number of dependants | input | — | **Missing** |
| Amount, rate, term, frequency, interest basis, grace, interest-only | inputs | present | Match |
| Cash contribution and % of loan | C46, D46 | amount only | **Missing** % |
| Instalments per year | Weekly 48, Bi-weekly 24, Monthly 12, Quarterly 4, else 2 | Bi-weekly 26, Monthly 12, Quarterly 4, Semi 2, Annual 1 | App is correct; Excel maps **Annual → 2 (bug)** and bi-weekly to 24 |
| Total instalments = term/12 × per-year − grace | formula | schedule computes periods | Match in effect (Excel subtracts grace *months* from *instalments* — only right for monthly) |
| Purpose split Working capital / Investment, each % of (loan + contribution), check = total ("OK"/"ERROR") | D51, D52, F51 | — | **Missing** |
| Project cost table: WC items and investment items (qty × unit price), sub-totals reconciled to purpose split | E57–E79 | `AppraisalPurposeLine` one list, no WC/investment type, no reconciliation | **Partial** |
| Residual cash = loan + contribution − items; warn "EXCESS CASH" > 20%, "NEGATIVE CASH" < 0 | F79, G79, G80 | — | **Missing** |

### Sheet 2 — Business & character

| Item | Excel | App | Status |
|------|-------|-----|--------|
| NBE report Y/N, total repaid loans | inputs | present | Match |
| Credit history rows: lender, date received, amount, balance, maturity, purpose, status, letter | inputs | present except **date received** | Partial |
| Status → score, max 10, part of total | lookup | manual | **Missing** (see headline 3) |
| Factor options | 9 dropdown lists | same wording | Match |
| Factor points | unequal (see headline 1) | equal 10 / 5 / 2.5 | **Differs** |
| Justification required | per factor | optional notes | **Missing** |
| Pass rule | > 75 | ≥ 75 | **Differs** |
| Sector score table (Manufacturing 10, Agro 10, Construction 8, Tourism 8, others 0) | lookup present but unused | — | Not needed unless DECSI wants it |

### Sheet 3 — Cashflow analysis

| Item | Excel | App | Status |
|------|-------|-----|--------|
| Sales items (units, price), period basis, cash % / credit % | E8:G15 | — | **Missing** |
| Purchase items, cash % / credit %, stock units & value, WIP | E18:J31 | — | **Missing** |
| Opening inventory | A26 | — | **Missing** |
| Income statement historical vs projected, accrual vs cash basis | C39:G58 | monthly figures only | **Missing** |
| VAT/TOT, profit tax 30% | C40, C56 | manual taxes | **Missing** |
| Expense lines: COGS, salaries, rent, utilities, transport, repairs, interest, lease, other | 9 lines | 8 (no repairs, interest, lease separately) | Partial |
| Off-statement flows (asset sale, loans, iqqub, other business, household, other) | rows 62–67, 138–143 | other income / other expenses | Partial |
| Balance sheet: cash, bank, receivables (= credit sales), iqqub receivable, inventory (= stock), prepaid, other; furniture, machines, land/buildings; payables (= credit purchases), short-term loans, iqqub payables, current LTD, LTD, other; equity is the balancing figure | rows 73–91 | five totals (CA, CL, inventory, TL, equity) | **Partial** — no line items, no balancing |
| Record type (estimation / partial / complete / audited) and application date | C71, F71 | — | **Missing** |
| Lease off-balance-sheet | row 93 | — | **Missing** |
| Growth rates + justification | rows 99–108 | — | **Missing** |
| 12-month projection with seasonality %, opening / closing cash | rows 114–148 | 12-month grid with seeding | Partial — no seasonality %, no running cash balance |
| Months with negative cashflow | Sheet 6 E23 | — | **Missing** |
| Ratios: acid test (cash ÷ CL), D:E, net profit margin, DSR aggregate, DSR operational — historical and projected | J79–L87 | current ratio, acid test ((CA − inventory) ÷ CL), D:E, DSCR monthly / annual | Differs (acid-test definition; no margin; no projected ratios) |
| DSCR | annual net cashflow × loan years ÷ total due | annual net ÷ annual debt service | Equivalent when there is no grace |
| Stress test | — | sales drop / cost increase → stressed DSCR | App only |
| Live account conduct, bureau | — | banking pillar | App only |

### Sheet 4 — E&S

| Item | Excel | App | Status |
|------|-------|-----|--------|
| 21 questions in 5 sections, desired Yes / desired No, description, mitigation | B4:G28 | 21-item checklist | Match (verify desired answer per item is stored) |
| Count of desired answers ÷ items rated → % | C35:D37 | — | **Missing** |
| PASS / PASS WITH ACTION POINTS / REJECT | D38 | chosen by officer | **Missing** auto-recommendation |
| Risk category Low / Medium / High with justification | rows 30–32 | category, no justification field (notes only) | Partial |
| Screened / checked / approved by, date | rows 43–53 | present | Match |
| High risk → refer to senior E&S officer | note | optional hard block | App only / Partial |

### Sheet 5 — Collateral

| Item | Excel | App | Status |
|------|-------|-----|--------|
| Immovable items: age, declared, market / forced-sale value | rows 4–9 | collateral module (buildings, land) with valuation | Match on capture |
| Moveable: vehicle, machinery, tractor, combiner … | rows 13–18 | other collateral items | Match on capture |
| Intangible: blocked savings, shares, bonds, sales contracts | rows 22–29 | lump-sum field | Partial |
| Max guarantee % = 100% WEDP, 50% other products | F4, F13… | — | **Missing** |
| Guarantors: monthly salary × 33% × term months | rows 33–37 | guarantor records, value typed | **Missing** formula |
| Coverage = collateral ÷ (loan + interest) | C41 | ÷ amount requested | **Differs** |

### Sheet 6 — Summary & decision

| Item | Excel | App | Status |
|------|-------|-----|--------|
| Header (customer, business, product, officer, branch, request) | rows 2–12 | summary page | Match (Excel has `#REF!` errors here) |
| Financial indicators, before & after loan, rating bands Low/Medium/High, weights, earned score | rows 19–25 | different scoring (see headline 11) | **Differs** |
| Character table with 1–3 rating per factor | rows 27–37 | factor list with points | Partial |
| Repayment capacity: total principal / interest / due, net cashflow ops & all sources, max loan capacity, capacity ≥ total due (3 / 1 flag) | rows 40–46 | DSCR, max capacity | Differs |
| Confidence level 95% applied to every score | B50 | — | **Missing** |
| E&S required only if loan > 200,000; collateral only if "with collateral" | F50, F51 | E&S always, collateral always | **Missing** conditions |
| Four decision factors with norms 0.75 / 0.75 / 0.6 / 0.8 → ACCEPT / REJECT | rows 54–59 | scorecard band + gates | **Differs** |
| Strengths, weaknesses, recommendations, committee comments | rows 64–70 | present | Match |
| Approved amount, term, rate | rows 73–75 | present | Match |
| Approved **interest basis, grace, interest-only months** | rows 75–77 | — | **Missing** |

### Sheet 7 & amortization sheet — Repayment schedule

| Item | Excel | App | Status |
|------|-------|-----|--------|
| Declining basis | equal instalment (`PMT`, `PPMT`, `IPMT`) | equal principal | **Differs** |
| Flat basis | P ÷ n + P × rate ÷ instalments-per-year | P × rate × years spread evenly | Match in effect |
| Periodic rate | rate ÷ instalments per year (C81); top block uses (1 + r)^(1/n) − 1 (broken `#REF!`) | rate ÷ periods per year | Match with C81 |
| Grace interest = loan × rate/12 × grace months, spread per month | C92, C93 | grace interest collected with first instalment | Differs (presentation) |
| Grace limit | "max 6 months" note | any grace shorter than term | App wider |
| Extra / early payments | amortization sheet | — | **Missing** (optional) |
| Totals: principal, interest, total due | C95:C97 | present | Match |

---

## 3. Errors in the Excel (do not copy)

1. Sheet 1 F46: **Annual → 2 instalments a year**; bi-weekly → 24 (should be 26).
2. Sheet 1 F48: subtracts grace months from instalments — wrong for non-monthly.
3. Sheet 4 D38: the PASS test uses **D35 (a count) ≥ 80%** instead of D37 (the %); any item count passes.
4. Sheet 6 H20: debt-to-equity second band (≤ 1.6 after ≤ 2) can never be reached.
5. Sheet 6 D27: rating for credit history refers to E28 (years of operation) — typo.
6. Sheet 6 rows 8–12 and Sheet 7 F4–F9: `#REF!` broken links.
7. Sheet 3 row 139: loan amount is entered as a month-1 **inflow** on a row labelled "Loan (Repayment)" — mixes disbursement and repayment.
8. Sheet 3 J79 vs L79: historical acid test × 100, projected not; the projected one divides annual operating cashflow by liabilities — not an acid test.
9. Sheet 3 N138–N143: `#DIV/0!` on empty rows.
10. Sheet 1 H38: FT equivalent divides monthly hours by 56 × 52 (2,912, an annual figure).

---

## 4. Suggested build order

1. **Scoring fidelity (Sheet 2):** Excel weights and points, credit-history auto-score in the 100, mandatory justification, Defaulted stop, pass rule (> 75 or ≥ 75 — DECSI to confirm). Remove the duplicate record-keeping factor.
2. **Decision rule (Sheet 6):** four-factor ACCEPT/REJECT with 0.95 confidence and the > 200,000 / with-collateral conditions, shown next to (or instead of) the 5-pillar scorecard.
3. **Repayment method:** confirm with DECSI whether declining basis means equal instalments (Excel) or equal principal (app), then make DSCR and the schedule use the same instalment.
4. **E&S auto-recommendation** from the checklist answers (with the D37 fix).
5. **Collateral:** product haircut (100% / 50%), guarantor 33% × salary × term, coverage against loan + interest at 80%.
6. **Sheet 1 checks:** purpose split, WC / investment cost tables, excess and negative cash warnings, women-ownership and employment fields.
7. **Sheet 3 build-up:** sales/purchase item tables, VAT/TOT and 30% tax, balance sheet line items, growth rates, seasonality %, negative-month count, net profit margin.

Questions for DECSI: pass mark (> 75 vs ≥ 75); equal instalment vs equal principal; keep the banking pillar and stress test in the decision or show them as advisory only; TOT rate (Excel uses 10%); whether the 5-pillar score should replace or sit beside the Excel decision.
