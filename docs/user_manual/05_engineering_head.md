# Engineering Head

You manage collateral valuation: you **assign engineers** to loans, **check their valuations** (Engineering QA), approve **unlocks**, and keep the **catalog of building works** and **unit prices** up to date. Read [Getting started](01_getting_started.md) first.

**Your menu:** Home · Catalog · Unit prices · Loans sent for collateral · Engineering QA · Unlock queue · Reports · Delegations.

---

## 1. Assign an engineer

When a branch manager sends a loan for valuation, you are notified.

![Loans sent for collateral](screenshots/EH-01_sent_for_collateral.png)

1. Open **Loans sent for collateral**. Each row shows the loan, branch, collateral type and whether an engineer is assigned.
2. Open the loan and click **Assign engineer**.
3. Choose the engineer and click **Save**.

![Assign engineer](screenshots/EH-02_assign_engineer.png)

The engineer is notified. Use **Reassign engineer** on the loan to change it. Spread the work by area and workload.

---

## 2. Check a valuation (Engineering QA)

When an engineer **submits** a valuation, it appears in **Engineering QA**.

![Engineering QA queue](screenshots/EH-03_qa_queue.png)

1. Open **Engineering QA** and click the loan.
2. The review page shows:
   - **Estimated value** and **coverage** (value compared with the loan amount);
   - who submitted it and when, and the field engineer;
   - **Field readiness** for each asset: photos taken, BOQ lines, land details;
   - **BOQ totals** per building;
   - **Recent field photos** with their GPS position.
3. Open the full **collateral summary**, evidence pack or map if you need more detail.
4. Under **Decision**, write an **Engineering note**, then click **Approve collateral** or **Return for correction**. The note is **required** when returning.

![Engineering QA review](screenshots/EH-04_qa_review.png)

**What to check:**

- Quantities and unit prices are realistic for the area.
- There are photos of the front, side, rear, roof and interior, taken at the site (photo GPS close to the site GPS).
- The owner and title / parcel reference match the documents.
- Coverage meets the bank's minimum (shown on the page).

After approval the loan officer can continue with the appraisal. A returned valuation goes back to the engineer with your note.

---

## 3. Unlock queue

After submission a valuation is locked. If it must be corrected, the engineer or officer requests an **unlock**. Open **Unlock queue**, review the reason, add an optional note and click **Approve unlock** or **Reject**. See [Branch Manager §5](02_branch_manager.md) for the same screen.

---

## 4. Catalog of works

The catalog lists the building works engineers measure in the BOQ (bill of quantities). It has three levels: **main work** (for example *Substructure*), **sub-work**, and **sub-sub-work** (the item measured, with its unit).

![Catalog](screenshots/EH-05_catalog.png)

1. Open **Catalog**.
2. Choose **Main work**, **Sub-work** or **Sub-sub-work**.
3. Click **Add** to create an item, or **Edit** on a row to change it.

Keep names clear and units consistent (m², m³, pcs), because engineers enter quantities against them.

---

## 5. Unit prices

Unit prices are the price per unit of each catalog item, **per woreda**. The system multiplies the engineer's quantities by these prices.

![Unit prices](screenshots/EH-06_unit_prices.png)

1. Open **Unit prices**.
2. Click **Add** (**Add unit price per woreda**) or **Edit** on an existing price.
3. Choose the item, the region / zone / woreda, and enter the price.
4. Save.

Review prices regularly against market rates. Land field visits also suggest a price per m² from past valuations at the branch; engineers must give a reason when their price is far from the suggestion.

---

## 6. Troubleshooting

| Problem | What to do |
|---------|------------|
| A loan is not in **Loans sent for collateral** | The branch manager has not sent it yet |
| An engineer is missing from the list | Their account must have the Engineer / Valuer role. Ask the administrator |
| A valuation is not in Engineering QA | The engineer has not submitted it. Submission is refused until every asset has its photos and BOQ |
| BOQ totals are zero | Unit prices are missing for that woreda. Add them (§5) |
