# Getting started (all staff)

This chapter is for **everyone who uses the staff hub**. It covers signing in, the screen layout, finding a loan, notifications, delegations and Help. Then read the chapter for your role.

---

## 1. Open the staff hub

Open your browser (Chrome, Edge or Firefox) and go to the address your IT team gave you, followed by `/hub/login/`, for example:

`https://10.10.16.155:8443/hub/login/`

Customers use a different address (Digital Apply). Never give customers the staff hub address.

---

## 2. Sign in

![Staff sign-in page](screenshots/GS-01_login.png)

1. Type your **username** and **password**.
2. Click **Sign in**.
3. **First sign-in only:** the system asks you to set up two-factor authentication (§3).
4. **Every later sign-in:** enter the 6-digit code from your authenticator app.

| Rule | Detail |
|------|--------|
| Wrong password | After **5** wrong attempts your account is locked for **15 minutes**. Ask your administrator if you need it unlocked sooner |
| Forgot password | Click **Forgot password?** on the sign-in page. A reset link is sent to your email (only if your administrator has set up email) |
| Change password | While signed in, open `/hub/password-change/`. Use at least **10** characters |
| Idle sign-out | After **30 minutes** without activity you are signed out. A warning appears 2 minutes before |

Never share your password or your authenticator codes, even with colleagues or IT staff.

---

## 3. Set up two-factor authentication (first sign-in)

![Two-factor setup](screenshots/GS-02_mfa_setup.png)

1. Install an authenticator app on your phone: **Google Authenticator** or **Microsoft Authenticator**.
2. In the app, tap **+** and choose **Scan a QR code**.
3. Scan the QR code shown on the screen.
4. Type the 6-digit code the app shows and confirm.

From now on, enter a new code from the app every time you sign in. If you change or lose your phone, ask your administrator to reset two-step sign-in for your account.

---

## 4. The screen layout

![Staff hub home page](screenshots/GS-03_home.png)

| Area | What it does |
|------|--------------|
| **Top bar — search** | Type a name, loan ID or phone number and press Enter to find a loan. Press **/** on the keyboard to jump to the search box |
| **Top bar — your name** | Shows who is signed in and your role |
| **Bell** | Notifications. A number shows unread ones (§6) |
| **Moon / sun** | Switch between light and dark display |
| **Book** | Help — this manual |
| **Door (arrow)** | Sign out. Always sign out on shared computers |
| **Left menu** | Your work areas. The menu shows **only what your role uses** |
| **Collapse menu** | Narrows the left menu to icons to give more room |
| **Assist** (bottom right) | Assistant for questions about loans and the system |

On a phone or small screen, the left menu is hidden behind the **☰** button at the top.

### The home page

The home page shows the **Credit Intelligence** dashboard for loans in your scope (your branch, district, or the loans assigned to you):

- **Tabs** across the top: **Overview**, **Insights**, **Officer**, **Manager**, **Portfolio**, **Collateral**, **Assistant**.
- **Your workbench** — quick buttons to your main lists.
- **Figure cards** — approved amounts, pipeline, approval rate, average credit score, risk-flagged share.
- **Risk watchlist**, **Pipeline status**, **Score band distribution** and **Loans by branch** further down.

Coloured banners at the top tell you about things that need you, for example delegation requests waiting for approval.

---

## 5. Find and open a loan

**Option 1 — search:** type the customer name, loan ID or phone in the top search box and press Enter.

**Option 2 — list:** open **Loan requests** (or your role's queue) in the left menu.

![Loan requests list](screenshots/GS-05_loan_list.png)

- Filter by **Search**, **Status** (Pending, Approved, Rejected) and **Date requested**, then click **Filter**.
- Click a row to open the loan.

### The loan page

![Loan page](screenshots/GS-06_loan_detail.png)

| Part | What it shows |
|------|---------------|
| **Header** | Loan ID, customer, branch, assigned officer and status chips: intake, **Fayda KYC**, **Document check**, **AML / sanctions** |
| **Loan requested / Loan approved** | The amount asked for and, after the decision, the amount approved |
| **Risk strip** | Credit score band and E&S (environmental and social) risk once the appraisal is done |
| **Tabs** | **Overview** (customer and request), **Documents**, **Collateral**, **Appraisal**, **Committee**, **Compliance**. You see only the tabs your role uses |
| **Action buttons** | The next step for your role, for example **Assign loan officer** or **Proceed to collateral** |

Chip colours: green = done, yellow = waiting, red = problem.

---

## 6. Notifications

The **bell** shows a number when something needs your attention: a loan assigned to you, a loan returned, a vote waiting, a document requested, a new online application. Click the bell to see the list and open each item.

---

## 7. Delegations — when you are away

If you will be away, a colleague can cover part of your work for a set period.

![Delegations page](screenshots/GS-07_delegations.png)

**To request cover:**

1. Open **Delegations** in the left menu.
2. Under **Request delegation**, choose the **Proposed delegate** (the colleague who will cover).
3. Tick the **scopes** to hand over. You only see the powers you currently hold, for example **Committee voting** or **Loan officer appraisal / documents**.
4. Set **Starts** and **Ends** date and time, and a **Reason**.
5. Click **Submit request**.

What happens next:

- The request stays **Pending** until an administrator **approves** it.
- While the cover is active, **you cannot do those tasks yourself** — you are locked out of them until the end date. This prevents two people acting on the same file.
- The colleague sees a yellow banner **Acting by delegation: [your name]**. Everything they do is recorded as done on your behalf.
- To end cover early, ask an administrator to **revoke** it.

---

## 8. Good practice

- Sign out when you leave your desk; lock your computer.
- Check the **customer number** before creating or approving anything: it links the loan to the right customer in core banking.
- Write clear notes when you return, reject or decline something — the next person reads them.
- Upload clear scans; blurred documents are rejected by the document checks.
- If a button you expect is missing, the loan is probably at a different stage or assigned to someone else. Check the status chips first.

---

## 9. Troubleshooting

| Problem | What to do |
|---------|------------|
| "Please enter a correct username and password" | Check Caps Lock. After 5 failures, wait 15 minutes or ask your administrator |
| Two-factor code rejected | Make sure your phone's time is set automatically. Use the newest code |
| A menu item is missing | Your role does not use it. Ask your administrator if your role is wrong |
| "You do not have access" | The loan is outside your branch/district, or not assigned to you |
| Signed out unexpectedly | Idle timeout after 30 minutes. Sign in again; saved work is kept |
| Page looks broken | Refresh the page (F5). Use a current Chrome, Edge or Firefox |
