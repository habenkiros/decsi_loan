# Engineer / Valuer

You visit the collateral site, register each pledged asset with its GPS position, measure it (BOQ), take photos, and submit the valuation. Read [Getting started](01_getting_started.md) first.

**Your menu:** Home · Catalog · Unit prices · Collateral · Engineering QA · Reports · Delegations.

Use a **tablet or phone** on site: the field visit uses the device's GPS and camera. GPS and camera work only on the secure (**https://**) address.

---

## 1. Your loans

![Collateral dashboard](screenshots/ENG-01_dashboard.png)

Open **Collateral**. It lists the loans assigned to you: loan ID, applicant, collateral type, amount, branch and **pipeline** stage. Use **Search** to find one. Click a loan's action to open it.

For each loan the work is: **Register** the assets → **Field visit** for each asset → **Summary** → **Submit**.

---

## 2. Register the collateral

![Register collateral](screenshots/ENG-02_register.png)

**Pledge basis — who owns it?**

- **Borrower is the owner**, or
- **Power of Attorney (someone else owns the collateral)** — then type the **POA grantor** (owner) and **attorney** names.

Click **Save pledge basis**.

**Register a building:**

1. **Building name** (for example *Two-storey shop and house*), **construction type**, **floors**.
2. **Owner / POA grantor**, **Title / certificate no.**, **Kebele / site**.
3. **Region**, **Zone**, **City / Woreda** (choose in this order; each list fills after the one before). The woreda decides which unit prices are used.
4. **GPS registration** — the position of the property:
   - On site, click **Use device GPS**; or
   - type the **Latitude** and **Longitude**; or
   - paste a pair copied from Google Maps or a handheld GPS into **Paste pair (lat, lon)**.

   In Ethiopia, latitude is between 3 and 15 and longitude between 33 and 48 (Mekelle is about 13.4969, 39.4769). A map pin alone is not enough — record real coordinates.
5. Click **Register building**.

Land, vehicles, machinery and livestock are registered from the loan's collateral pages in the same way (**Land**, **Other collateral**, **Livestock**).

---

## 3. Building field visit

Open the building's **Field visit**. It has four steps; the step numbers are at the top. **Save** keeps your work; **Next →** saves and moves on.

### Step 1 — Site and building details

![Field visit step 1](screenshots/ENG-03_fv1_site.png)

Check the building details and the **site GPS**. Stand at the property and use **Use device GPS**, or type the coordinates. If GPS is weak, tick the weak-GPS acknowledgement and write how you confirmed the location.

### Step 2 — Bill of quantities (BOQ)

![Field visit step 2](screenshots/ENG-04_fv2_boq.png)

For each work item from the catalog, enter the **quantity** you measured. The system multiplies it by the woreda's unit price and shows the line totals.

### Step 3 — Photos

![Field visit step 3](screenshots/ENG-05_fv3_photos.png)

Take **five photos**: **Front / facade**, **Side**, **Rear**, **Roof**, **Interior**. For each:

1. Choose the **photo type**.
2. Click **Take photo (rear camera)** on a tablet or phone, **Choose from gallery**, or **Use laptop webcam**.
3. Check the GPS shown; click **Refresh GPS** if needed.
4. Click **Save photo**.

Each photo stores its GPS position. Photos taken far from the site are flagged for the reviewer. The valuation cannot be submitted until all five photos are saved.

### Step 4 — Review

Check the building's estimate (BOQ total, photos, GPS). Go back to fix anything.

---

## 4. Land field visit

1. Open **Land** → **Field visit**.
2. Enter the **land size (sqm)** and the **unit price per sqm**. **Use suggestion** fills the price from past valuations at the branch; if your price is far from it, type the **reason for changing the suggested price**.
3. The page shows the **coverage** against the amount asked.
4. Record the **plot site GPS** as for a building.
5. **Save** and **Next →**.

---

## 5. Summary and submit

![Collateral summary](screenshots/ENG-06_summary.png)

Open **Summary**. It shows:

- **Field visit readiness** for each asset (what is still missing);
- **Collateral coverage & adequacy**: immovable and movable value, and the bank's policy (minimum coverage, photo distance warning);
- **Location verification maps**: the site pin, the customer's declared address and each photo's position;
- **Exports & dossier**: **Evidence pack** (print/PDF), dossier (JSON or ZIP with photos).

When everything is ready, click **Submit collateral**. If something is missing, the message says what, for example *Building "…": 3/5 photos*.

After submission the valuation is **locked** and goes to **Engineering QA** for the Engineering Head. If it is returned, read the note, correct and submit again. If you need to change a submitted valuation, request an **unlock** from the loan's collateral page with a reason; the branch manager or engineering head approves it.

---

## 6. Working without network (offline)

On sites with poor coverage:

1. Before leaving, open the loan's summary or field visit and click **Download for offline**.
2. Work on site as usual; your entries and photos are kept on the device.
3. Back in coverage, click **Sync now**. **Retry abandoned** resends anything that failed.

Good to know:

- If your sign-in timed out while you were away, the bar says **Signed out** and shows **Sign in**. Sign in, come back to the page, and click **Sync now**. Nothing is lost while you wait.
- Photos keep the time they were taken, not the time they were uploaded.
- On a shared tablet, each officer uploads only their own captures. Captures left by a colleague wait until that colleague signs in on the tablet.
- The bar shows how much storage offline work uses. **Not protected** means the browser could clear unsent captures if the phone runs out of space: install the app to the Home Screen and sync often.

**Phone offline setup** and the **Tablet field checklist** (links on the Collateral page) explain how to prepare a phone or tablet, including installing the security certificate needed for GPS on the bank's network.

![Phone offline setup](screenshots/ENG-07_offline_setup.png)

---

## 7. Troubleshooting

| Problem | What to do |
|---------|------------|
| **Use device GPS** does nothing | Use the **https://** address and allow location in the browser. Otherwise type the coordinates |
| Camera does not open | Allow camera access in the browser, or use **Choose from gallery** |
| Woreda list is empty | Choose the region and zone first |
| BOQ totals are zero | No unit prices for this woreda — tell the Engineering Head |
| **Submit collateral** refused | Read the message: missing photos, BOQ or GPS |
| Cannot edit after submit | The valuation is locked — request an unlock |
