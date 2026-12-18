# What DECSI needs to provide — Loan Hub installation

- **For:** Dedebit Credit and Savings Institution (DECSI): IT infrastructure, core banking and Finance teams
- **From:** Seqela Technologies
- **Purpose:** everything to have ready before the installation day, so the Loan Hub can be installed, tested and piloted without delays.

Tick each item and return this sheet to Seqela.

---

## A. Server

| # | Item | Requirement | Ready |
|---|------|-------------|-------|
| A1 | Server (VM or physical) | 4 vCPU, 8 GB RAM, 100 GB SSD (minimum 2 vCPU · 4 GB · 40 GB) | ☐ |
| A2 | Operating system | Ubuntu 22.04 LTS or RHEL 8/9, x86_64 | ☐ |
| A3 | Software | Docker Engine 24+ with Docker Compose v2, and `openssl` | ☐ |
| A4 | Time | NTP active on the server. Two-factor login codes fail if the clock drifts. | ☐ |
| A5 | Access for installation | An admin account (sudo) for the install session, with a DECSI IT person present | ☐ |

The release comes as one file that contains everything, so the server **does not need internet access**.

## B. Network

| # | Item | Requirement | Ready |
|---|------|-------------|-------|
| B1 | Host name | A DNS name for the system (e.g. `loanhub.decsi.local`) or a fixed IP | ☐ |
| B2 | Inbound | Port **443** (HTTPS) from staff networks and branches. Port 80 is optional and only redirects to 443. | ☐ |
| B3 | Digital Apply (customers) | If customers will apply online: how the site is published from outside DECSI's network (reverse proxy / DMZ) | ☐ |
| B4 | Outbound to core banking | A route from the server to the Temenos **customer details API** | ☐ |
| B5 | Nothing else | The database stays inside the server. No other ports need to be opened. | — |

## C. Core banking (Temenos)

| # | Item | Details | Ready |
|---|------|---------|-------|
| C1 | Customer API address | Base URL of `getCusByCusNo/api/v1.0.0/party/custid/{customer}/custdets` | ☐ |
| C2 | Access to the API | An API key, if one is required, or allow-listing of the Loan Hub server's IP | ☐ |
| C3 | Test customer numbers | 2–3 real customer numbers to check the connection on installation day | ☐ |
| C4 | CBS booking contact | A named person or team who books approved loans in Temenos and gives the loan officer the **Temenos loan account number** | ☐ |

**How disbursement works:**
1. After final approval and Finance approval, the CBS team books the loan in Temenos to the client's core-banking account.
2. The loan officer records the Temenos loan account in the Loan Hub.

There is no payout to mobile wallets. The Loan Hub has no booking, outstanding-balance or transaction API yet. Those links are ready and can be switched on when DECSI provides the APIs.

## D. Security

| # | Item | Details | Ready |
|---|------|---------|-------|
| D1 | TLS certificate | A certificate for the host name in B1, issued by DECSI's CA or a public CA (full chain + private key). Until it arrives, a temporary certificate is used and browsers will show a warning. | ☐ |
| D2 | Staff devices | Each staff member needs a phone with an authenticator app (Google Authenticator, Microsoft Authenticator or similar). Two-factor login is required. | ☐ |
| D3 | INSA / NBE requirements | Any security review or penetration test DECSI must run before go-live, and its schedule | ☐ |

## E. Email and alerts

| # | Item | Details | Ready |
|---|------|---------|-------|
| E1 | SMTP relay | Host, port, user/password (or IP relay) and the sender address (e.g. `noreply@…`) for password resets and notices | ☐ |
| E2 | Alert email | The IT operations address that receives error and health alerts | ☐ |

## F. Backups

| # | Item | Details | Ready |
|---|------|---------|-------|
| F1 | Second backup location | A second disk, NAS or network share mounted on the server. Nightly backups are copied there. | ☐ |
| F2 | Owner | Who checks backups and runs a test restore each quarter | ☐ |

## G. Setup data

Seqela provides Excel templates (`docs/migration_templates/`).

| # | Item | Ready |
|---|------|-------|
| G1 | Districts and branches (names, codes) | ☐ |
| G2 | Staff list: name, username, phone, email, role, branch | ☐ |
| G3 | Loan products: categories, rates, terms, required documents | ☐ |
| G4 | Approval committees and limits by level | ☐ |
| G5 | Pilot branches (2–3) and their go-live date | ☐ |

## H. Services connected later

Each of these works in test mode until DECSI supplies it. It is then a settings change, with no new installation.

| Service | What is needed |
|---------|----------------|
| Ado Pay (application fees) | Merchant account, API URL and keys |
| SMS gateway | Provider URL and API key (OTP and status messages) |
| Fayda national ID | Relying-party onboarding with NIDP |
| Sanctions / PEP screening | Provider and API access |
| Qualified e-signature | Choice of certificate authority or e-sign vendor (pad and SMS OTP signing work until then) |
| Temenos booking / outstanding / transactions | API access when available |

---

## Contacts

| Role | Name | Phone / email |
|------|------|---------------|
| DECSI IT infrastructure lead | | |
| DECSI core banking (Temenos) contact | | |
| DECSI Finance (disbursement approvals) | | |
| DECSI information security | | |
| Seqela project lead | | |
