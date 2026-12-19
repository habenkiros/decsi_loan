# Loan Officer

You carry each loan from the customer's first visit to disbursement and follow-up: documents, processing fee, appraisal, committee submission, post-approval papers, signing, and recording the Temenos booking. Read [Getting started](01_getting_started.md) first.

**Your menu:** Home · Loan requests · Collateral · My votes · Consultation queue · Group loans · Post-approval · Monitoring · Collections · Reports · Delegations.

---

## 1. Your tasks at a glance

| Stage | You do | Section |
|-------|--------|---------|
| Customer arrives | Serve them from the consultation queue | §12 |
| Loan assigned to you | Add guarantors, collect documents | §3, §4 |
| Before collateral | Collect the processing fee, then **Proceed to collateral** | §5, §6 |
| After collateral valuation | Complete the 7-sheet appraisal | §7 |
| Appraisal finished | Submit to the approval committee | §8 |
| Committee approved | Conditions, closing papers, agreement, schedule | §9 |
| Signing day | Run the signature session | §10 |
| Booked in Temenos | Confirm disbursement | §11 |
| After disbursement | Monitoring visits, covenants, arrears actions | §13 |

---

## 2. Your loan list

Open **Loan requests**. You see the loans assigned to you. Use **Search**, **Status** and **Date requested**, then **Filter**. The **Status / stage** column shows where each loan is.

When the branch manager assigns a loan to you, you get a notification (bell). Online applications from Digital Apply also arrive here, already assigned.

---

## 3. Add guarantors

1. Open the loan → **Overview** tab → **Guarantors** → **Add guarantor**.
2. Fill in **Full name**, **Mobile number**, **Relationship to applicant** (family member, spouse, friend/neighbour, employer, business partner, salaried guarantor, other), **ID number**, **Address**, **Monthly income (ETB)**.
3. Attach the **Guarantor ID or signed guarantee letter**.
4. Click **Add guarantor**.

Some loan products require a minimum number of guarantors; the loan cannot move on until they are added.

---

## 4. Collect the documents

Open the loan → **Documents** tab.

![Documents tab](screenshots/LO-02_documents_tab.png)

- The yellow **Fulfilment** line says whether the file is ready and lists what is **Missing**.
- Each row shows the **Document**, whether it is **Required** or **Optional** for this product, and its **Status** (*Not on file*, *Requested*, *Verified*, *Needs review*, *Rejected*).

**Upload documents:**

1. Click **Upload / replace files**.
2. For each document you have, click the file box on its row and choose the scan or photo.
3. Click **Upload selected files**.

![Upload documents](screenshots/LO-03_upload_documents.png)

Uploading again on the same row replaces the earlier file. Use clear, complete, upright scans (PDF or photo).

**Document checks.** After upload, each file is checked automatically (readable text, matching names and numbers). If you have the right to check documents you see **View document**, **Verify**, **Reject** and **Re-run checks** on each row. Open the file and compare it with the original before clicking **Verify**. When rejecting, type the reason; the customer or branch must upload a new copy.

**Request a missing document.** Click **Request** on its row. The branch manager is notified and the row shows *Requested* until a file is uploaded.

---

## 5. Collect the processing fee (Ado Pay)

The processing fee panel is on the **Documents** tab. The amount depends on the loan product.

1. Type the customer's **Ado Pay phone number** and click **Request payment**. The customer receives a payment request in the Ado Pay app and approves it with their PIN.
2. When the customer says they have approved it, click **Check payment**.
3. If the customer already paid from the Ado Pay app, type the **transaction reference** from their receipt and verify it.

When the fee is paid, the panel shows the reference. If the customer should not pay, ask the branch manager to **waive** the fee.

> Until DECSI connects Ado Pay, the system runs Ado Pay in **demo mode** and payments are simulated. The page says so.

---

## 6. Proceed to collateral

When every **required** document is on file and the fee is paid or waived, the **Proceed to collateral** button appears on the **Documents** tab. Click it to record that the documents have been reviewed. The branch manager then sends the loan to the engineering head (or, if your bank values collateral through loan officers, you start the collateral valuation yourself — see [Engineer §4–7](06_engineer.md), which works the same way).

---

## 7. The appraisal (7 sheets)

Open the loan → **Appraisal** tab → **Open loan appraisal**. **Appraisal guide** explains each sheet.

The appraisal is a workbook. The sheet buttons at the top (**Sheet 1 … Sheet 7**) show which are complete. On each sheet, fill in the fields, then click **Save** (stay) or **Next** (save and go to the next sheet). Sections marked *optional* can be left closed.

![Appraisal sheet 1](screenshots/LO-04_appraisal_sheet1.png)

### Sheet 1 — Basic info & loan request

- **Core banking lookup:** the customer number is already there. Click **Look up & fill** to bring in the customer's details. Empty fields fill automatically. If banking data differs from what is typed, choose **Accept selected banking values** or **Accept all banking values**.
- **Fayda National ID:** type the 12-digit **Fayda FIN** (and **OTP** if sent) and click **Verify & fill** to take the official name, date of birth and address from Fayda.
- **Import & sources:** **Re-import from documents** reads names and numbers from the uploaded documents into empty fields.
- **Personal (client):** TIN, gender, age, marital status, education, spouse, father and grandfather names.
- **Business activity & staff:** description, address, start date, form of ownership, economic sector, subsector, employees (full-time, part-time, seasonal), family members employed, peak and low sales months, number of owners.
- **Purpose / investment lines:** what the money buys — description, quantity × unit price.
- **Loan request:** term in months, repayment frequency (monthly, quarterly…), rate.

### Sheet 2 — Business & character assessment

- **NBE credit:** whether the NBE credit report was obtained, date received, number of loans repaid, maximum score.
- **Live account transactions:** click **Refresh banking transactions** to read the customer's account history from core banking (average monthly credits, turnover compared with the instalment, bounced payments, negative-balance days).
- **Credit score / bureau summary:** bureau score and band, active loans, total outstanding and monthly debt service, defaults or restructures ever, thin file.
- **Existing loans / leases:** each current loan with purpose, status and repayment record.

### Sheet 3 — Cash-flow analysis

![Appraisal sheet 3](screenshots/LO-05_appraisal_sheet3.png)

- **Monthly totals:** monthly business income and expenses, other income and expenses, and the **proposed instalment**. These are required.
- **Monthly P&L breakdown** (optional): sales, cost of goods, salaries, rent, utilities, transport, other, taxes.
- **Stress test:** how far sales can drop and costs rise (in %) while the customer can still pay.
- **Balance sheet & key ratios** (larger businesses): current assets and liabilities, inventory, total assets and liabilities, equity.
- **12-month cash-flow grid:** for seasonal businesses. **Seed grid from monthly averages** fills it to start from.

After saving, **Computed cashflow & annual capacity** shows whether the customer can afford the instalment.

### Sheet 4 — Environmental & social (E&S) assessment

Answer each question **Yes / No / N/A** in the sections: exposure & compliance, enterprise & sub-project, environmental aspects, occupational health & safety, health & sanitation. Then set the **risk category** (Low, Medium, High), the **eligibility decision** (*PASS*, *PASS WITH ACTION POINTS*, *REJECT*), and who **screened**, **checked** and **approved** it.

### Sheet 5 — Collateral worksheet

Shows the collateral value from the engineer's valuation and the coverage against the loan amount. You normally only review it.

### Sheet 6 — Summary & decision

![Appraisal sheet 6](screenshots/LO-06_appraisal_sheet6.png)

- **Decision snapshot:** the credit score out of 100 and its band (*Strong*, *Acceptable*, *Weak*, *Unacceptable*), with positive indicators, warning indicators and **required actions**.
- **Officer checklist:** confirm each item.
- **Recommendation & terms:** choose **Approve**, **Decline** or **Escalate / further review**; enter the **recommended amount**, **term (months)** and **rate (%)**; write the **recommendation comment**, **strengths**, **weaknesses** and optional **notes for committee**.
- **Key risks & mitigations:** each risk with severity (Low, Medium, High) and how it is reduced.
- **Conditions precedent & covenants:** conditions that must be met before disbursement, and covenants to monitor afterwards. These appear later in post-approval (§9).

Finishing Sheet 6 **locks** the appraisal so the committee sees fixed figures. If changes are needed later, the committee returns the loan to you and it unlocks.

### Sheet 7 — Repayment schedule (optional)

A draft schedule for the committee pack. The final schedule is confirmed in post-approval.

> **Corporate loans** use the *Corporate* appraisal (statement highlights, balance sheet and ratios carry more weight). The sheets are similar; follow the guide on screen.

---

## 8. Submit to the approval committee

Open the loan → **Committee** tab.

1. Check the routing: the system shows **which committee levels** will vote, based on the loan amount — your recommended amount from Sheet 6, or the amount requested if you have not set one (for example *Branch approval committee*, then *District*).
2. Optionally add a note for the committee.
3. Click **Submit to approval committee**.

![Committee tab](screenshots/LO-07_committee_tab.png)

The status becomes **Pending committee**. The tab shows the current level, the voters and the votes as they come in.

| Result | What you do |
|--------|-------------|
| **Committee approved** | The amount approved is shown. Click **Open post-approval track** (§9) |
| **Returned to loan officer** | Read the committee's feedback, click **Open appraisal to fix**, correct it, then **Resubmit to approval committee** |
| **Committee declined** | The loan stops. Inform the customer |

---

## 9. Post-approval: from approval to "ready for disbursement"

Open **Post-approval** in the menu (or the loan → **Open post-approval track**). The top of the page lists in plain words **what is still blocking disbursement**. Work through it in this order.

![Post-approval page](screenshots/LO-08_post_approval.png)

### 9.1 Conditions precedent

Each condition from Sheet 6 is listed with its owner and whether it is required. When it is met, type a short **evidence note** (for example "Insurance policy NIC-2231 received") and click **Mark fulfilled**. **Reopen** undoes it.

### 9.2 Closing pack (legal papers)

**Requirements:** the ticked boxes show what this loan needs — collateral restriction, power of attorney (if the collateral belongs to someone else), digital agreement signatures, title search, mortgage registration, notary/stamp duty, own contribution. Bank-wide rules are fixed; you can add extra requirements for one loan and click **Save requirements**.

**Collateral restriction (government letter):**

1. Open **Upload restriction**.
2. Fill in the **restriction / title reference**, **issuing office**, **plot / parcel**, **location**, **issue date**, **expiry** (if any) and **notes**.
3. Attach the **scan / photo** and click **Upload restriction**.
4. After checking the original, click **Verify** on the uploaded paper (or **Reject** with a reason).

**Prohibition request letter:** click **Generate letter (PDF)** to print DECSI's letter asking the land office to bar sale or transfer of the property. It does not replace the government restriction paper.

**Additional legal papers:** for title search, mortgage registration or notary receipts, choose the **Type**, enter the **reference number** and **issuing office**, attach the file and click **Upload**.

### 9.3 Loan agreement

1. Under **Loan agreement**, tick whether the **guarantor** and the **branch manager** must also sign.
2. Click **Generate agreement**. The agreement is created from the approved terms.
3. Use **Print** or **PDF** for a paper copy, and **Signature pad** for the signing session (§10).

If the terms change after someone has signed, the earlier signatures are cancelled; regenerate and sign again.

### 9.4 Legal clearance

The **Legal Officer** reviews the papers and clears the file (see [Legal Officer](10_legal_officer.md)). You do not need to do anything, but the file cannot be marked ready until Legal has cleared it.

### 9.5 Repayment schedule

Check the schedule (date, payment, principal, interest, balance for each period). **Regenerate** recalculates it from the approved amount, term and rate. Click **Confirm schedule**. You can confirm only when the other blockers are cleared. Once confirmed, the customer can see the schedule in Digital Apply.

### 9.6 Mark ready for disbursement

When the blocker list is empty, type optional **Notes** and click **Mark ready for disbursement**. The Finance Manager is notified to approve.

For loans paid out in parts, use **Add tranche** (amount and note) before marking ready.

---

## 10. The signing session

Open the agreement's **Signature pad**.

![Signature session](screenshots/LO-09_sign_agreement.png)

For each signer (borrower, loan officer, branch manager, guarantor if required):

1. Choose the **Role**.
2. Type the **Signer name**, the **typed name** and, for the borrower or guarantor, their **ID number**.
3. The signer reads the declaration and ticks it.
4. The signer signs on the pad with a finger or stylus. **Clear pad** starts again.
5. Click **Save this signature**.

The page shows *Signature recorded* for each role and *Agreement is fully signed* when all are done.

**Signer not present?** Use **Send OTP + sign link**: enter the signer's name, phone and ID number. They receive a one-time code and a link to sign on their own phone.

---

## 11. Confirm disbursement (record the Temenos booking)

After the Finance Manager approves, the loan shows **Ready for disbursement** and **Finance approved**.

![Confirm disbursement](screenshots/LO-10_confirm_disbursement.png)

1. Ask the **CBS team** to book the loan in **Temenos** to the client's own DECSI account. They give you the **Temenos loan account (arrangement) number** and, usually, a **transaction reference**.
2. Open the loan's **Post-approval** page → **Disbursement**.
3. Type the **Temenos loan account (arrangement) no.** (required) and the **Temenos transaction reference** (optional), plus an optional note.
4. Click **Confirm disbursement (CBS)** and confirm.

The loan becomes **Disbursed** and the Temenos account is saved on it. The button is greyed out if the loan has no customer number. A Temenos account number can be used on only one loan; if it is refused, check the number with the CBS team.

---

## 12. Consultation queue and group loans

### 12.1 Consultation queue (walk-in customers)

![Consultation queue](screenshots/LO-11_consultation_queue.png)

- **Add walk-in customer:** type **Full name**, **Mobile number**, **DECSI customer number** (if any), **loan type**, **what they need**, and tick **Priority** with a reason for elderly or disabled customers. Click **Give ticket**. The customer gets a ticket number.
- **At the desk:** type your **Desk** (for example *Desk 2*) and click **Call next customer**, or click **Call** on a particular ticket. The customer moves to your desk; record the result when finished. **More** on a ticket lets you change its place or remove it, with a reason.
- **Waiting line:** filter by **Loan type** and **Eligibility** (*fast-track: good repayment history*, *existing customer*, *new customer*, *advisory*), sort by calling order, arrival time or loan type.
- **Appointments today**, **Finished today** and **Changes today** show the rest of the day. **Reports and export** gives waiting-time figures.

Customers can also book from Digital Apply (**Book a consultation**) and appear in the line or under appointments.

### 12.2 Group loans (savings groups)

![Group page](screenshots/LO-12_group_detail.png)

1. **Create the group:** **Group loans** → **New group** → **Name**, **Branch**, **Kebele**, **Meeting day**, **Formed on**, **Notes** → **Create group**.
2. **Add members:** on the group page, for each member enter **full name**, **phone**, **customer number**, **Fayda FIN**, **role** (leader, secretary, treasurer, member), **business activity**, **savings balance**, then add.
3. **Start an application:** choose the **product** (must be a group or solidarity product), **purpose**, **term (months)**, **annual rate %**, **officer**, and the **amount for each member**. Start it.
4. **Group appraisal:** for each member enter monthly **income**, **expenses**, existing **debt** and the **recommended amount**; the page shows whether each member's instalment is within capacity. Click **Record signature** for each member's **joint guarantee**. Tick the **group cohesion** checks, choose a **recommendation** and write a comment. Upload shared group documents (bylaws, meeting minutes) under **Shared group documents**. Save, then submit when complete.

   **Group collateral cover** compares members' savings and collateral with the amounts asked. If it is below the product's minimum, add collateral or reduce amounts.

![Group application](screenshots/LO-13_group_application.png)

---

## 13. After disbursement: monitoring and collections

**Monitoring** lists disbursed loans in your scope (*All booked* or *Watchlist only*). Open a loan to:

- **Add to watchlist** (with a reason) or **Remove from watchlist**.
- Mark each **covenant** **Complied** or reopen it.
- **Record visit** in the visit diary with date and notes.

**Collections** lists loans past due (*Past due / NPL*) or all booked loans. Open a loan to:

- Update the **Arrears status** and **Save status**.
- **Record action:** *Reminder*, *Demand notice*, *Collection visit* or *Legal referral*, with notes.
- **Workout / reschedule:** enter the **proposed amount**, **proposed term (months)** and proposal, then **Submit request** for approval.
- **Write-off:** request with amount and reason.

Repayments are **posted in core banking**, not in Loan Hub. Approving a workout or write-off records the decision; the CBS team posts it.

---

## 14. Troubleshooting

| Problem | What to do |
|---------|------------|
| **Proceed to collateral** not shown | A required document is missing, or the fee is not paid/waived. Read the **Fulfilment** line |
| Document stuck on *Needs review* | Open it, compare with the original, then **Verify** or **Reject** |
| Customer did not receive the Ado Pay request | Check the phone number; click **Send a new request**; or use the transaction reference |
| Appraisal is **locked** | It was finished or submitted. Ask the committee to return it if you must change it |
| **Submit to approval committee** greyed out, with a message | Read the message: usually collateral not approved by engineering, or risk review needed first |
| **Confirm schedule** does nothing | Other blockers remain (papers not verified, signatures missing, Legal not cleared). Read the blocker list |
| **Confirm disbursement** greyed out | The loan has no customer number, or Finance has not approved |
| Temenos account refused | Already used on another loan — check the number with the CBS team |
