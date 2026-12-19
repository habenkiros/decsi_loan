# Branch Manager

You run the loan file at branch level: you **create loan requests**, **assign the loan officer**, **send the collateral to engineering**, approve **collateral unlocks**, and **vote** at the branch committee. Read [Getting started](01_getting_started.md) first.

**Your menu:** Home · Loan requests · Collateral · Unlock queue · My votes · Consultation queue · Group loans · Post-approval · Monitoring · Collections · Reports · Delegations.

---

## 1. Your tasks at a glance

| When | You do | Section |
|------|--------|---------|
| A customer wants a loan | Create the loan request | §2 |
| Cooperative manager has approved intake | Assign a loan officer | §3 |
| Documents are complete | Send the loan to the engineering head | §4 |
| An officer asks to correct submitted collateral | Approve or reject the unlock | §5 |
| A loan reaches the branch committee | Vote | [Committee members](07_committee_members.md) |
| Customer cannot pay the processing fee for a good reason | Waive the fee | §6 |
| Agreement signing | Sign as branch manager | §7 |
| Every day | Watch the branch pipeline and reports | §8 |

---

## 2. Create a loan request

![New loan request](screenshots/BM-02_create_loan.png)

1. Open **Loan requests** → **New loan request**.
2. **Customer number:** type the customer's DECSI number and click **Look up**. The name, phone and history are filled in from core banking. Check them with the customer.
3. **Fayda National ID (optional):** type the 12-digit FIN and click **Verify Fayda**. If an OTP is sent to the customer's phone, type it and click **Confirm OTP**.
4. Check or complete:
   - **Applicant name** and **Phone number**
   - **Customer history** — *New* or *Existing* customer
   - **Category** — the loan product, for example *MSME Trade*
   - **Collateral** — the type of security, for example *Building / House*
   - **Amount requested** (ETB)
   - **Reason** — what the loan is for, in the customer's words
5. Click **Create loan request**.

The system gives the loan an ID and opens the **Application documents** page, where you or the loan officer upload the customer's papers (see [Loan Officer §3](03_loan_officer.md)).

The loan now waits for the **Branch Cooperative Manager** to approve intake. Its status chip shows **Pending intake**.

> Customers can also apply online through Digital Apply. Those applications arrive already created; you do not need to create them again.

---

## 3. Assign the loan officer

When the cooperative manager approves intake, the loan status becomes **Approved** and you are notified.

![Loan page after intake approval](screenshots/BM-03_detail_after_intake.png)

1. Open the loan.
2. Click **Assign loan officer** (at the bottom of the loan page).
3. Choose the officer in the list.
4. Click **Save**.

![Assign loan officer](screenshots/BM-04_assign_officer.png)

The officer is notified and the loan appears in their list. To change officer later, use **Reassign loan officer** on the same loan.

---

## 4. Send the loan to engineering

Once the officer has collected the documents and the processing fee (or it is waived), send the collateral for valuation.

1. Open the loan.
2. Click **Send to engineering head**.
3. Confirm with **Send to engineering head**.

![Send to engineering head](screenshots/BM-05_send_engineering.png)

The Engineering Head assigns an engineer, who visits the site and values the collateral. You can follow progress on the loan's **Collateral** tab and in **Collateral** in the menu.

> Depending on the bank's setting, collateral is valued by the engineering team, by the loan officer, or by both. If **Send to engineering head** is not shown, your bank values collateral through the loan officer.

---

## 5. Approve a collateral unlock

After an engineer or officer **submits** a collateral valuation, it is locked so nobody can change the figures. If something must be corrected, they request an **unlock**.

![Unlock queue](screenshots/BM-06_unlock_queue.png)

1. Open **Unlock queue**. Each row shows the loan, who asked and their **reason**.
2. Click the row to review: you see when it was submitted, by whom, and the request.
3. Optionally type a **Supervisor note**.
4. Click **Approve unlock** to allow editing again, or **Reject** to keep it locked.

Approving keeps a copy of the earlier submitted figures in the audit log. Approve only when the reason is clear.

---

## 6. Waive the processing fee

Only the branch manager can waive a loan's processing fee. Open the loan → **Documents** tab → processing fee panel, choose **Waive**, type the reason and confirm. The reason is recorded.

---

## 7. Sign the loan agreement

After committee approval, the loan officer prepares the loan agreement and holds a signing session. When the agreement needs the branch manager's signature, sign on the **signature pad** during that session (see [Loan Officer §9](03_loan_officer.md)). The agreement is complete only when every required person has signed.

---

## 8. Follow the branch

| Where | Use it to |
|-------|-----------|
| **Home** (Manager tab) | Branch pipeline, approval rate, risk watchlist |
| **Loan requests** | All loans in your branch; filter by status and date |
| **Consultation queue** | Customers waiting at the branch and today's appointments |
| **Group loans** | Savings groups and their loan cycles |
| **Post-approval** | Approved loans waiting for conditions, papers or disbursement |
| **Monitoring / Collections** | Disbursed loans, watchlist, arrears (see [Loan Officer §13](03_loan_officer.md)) |
| **Reports** | Pipeline funnel, approval times, document completion, by officer and product |

You can also mark a post-approval file **ready for disbursement** when all blockers are cleared, in the same way as the loan officer.

---

## 9. Troubleshooting

| Problem | What to do |
|---------|------------|
| **New loan request** button missing | Only branch managers and Head Office credit staff can create loans |
| Customer number lookup finds nothing | Check the number. If core banking is unreachable, type the details by hand and tell IT |
| **Assign loan officer** not shown | The cooperative manager has not approved intake yet |
| An officer is missing from the list | The officer's account must have your branch. Ask the administrator |
| **Send to engineering head** shows "already sent" | It was sent; check the **Collateral** tab for the engineer and progress |
| You cannot act on your own loans | You may have handed cover to a colleague (Delegations). You are locked out until the cover ends |
