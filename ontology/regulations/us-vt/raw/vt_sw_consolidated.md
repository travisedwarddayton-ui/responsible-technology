# Vermont Sports Wagering Procedures + 31 V.S.A. Chapter 25 (Sports Wagering)

**Source:** https://liquorandlottery.vermont.gov/sites/liqlot/files/documents/VT%20Sports%20Wagering%20Procedures%2007-19-23.pdf + https://legislature.vermont.gov/statutes/fullchapter/31/025
**Authority:** Vermont Department of Liquor and Lottery (DLL); Board of Liquor and Lottery
**Parent statute:** 31 V.S.A. Chapter 25 (Sports Wagering — Act 63 of 2023, H.127, enacted June 14, 2023; rules adopted under 3 V.S.A. § 835 + 31 V.S.A. § 1303)
**Live operations:** January 11, 2024
**Procedures effective:** July 19, 2023
**Authorized operators (3-bid contract):** DraftKings, FanDuel, Fanatics Sportsbook (mobile-only — no retail/lottery agents)
**Fetched:** 2026-04-28
**Local PDF source:** /tmp/vt_sw_procedures.pdf (501 KB; 56 pages); /tmp/vt_act63.pdf (153 KB; 31 pages)

---

## 31 V.S.A. Chapter 25 — Sports Wagering Statute Index

- § 1301 — Definitions (incl. "prohibited sports bettor" = under 21)
- § 1302 — DLL authority + duties (mandates statewide voluntary SE program)
- § 1303 — Procedures (rule-making authority)
- § 1304 — Sports Wagering Enterprise Fund (revenue deposits)
- § 1305 — Confidentiality (PII, SE list, trade secrets, security records exempt)
- § 1306 — Exemption from Ch. 51 gambling prohibitions
- § 1320 — Operator competitive bidding ($550K fee, ≥20% revenue share)
- § 1321 — Prohibited Activities (no wagers from prohibited bettors / out-of-state)
- § 1322 — Sports Integrity (monitoring + Sports Governing Body sharing)
- § 1323 — Financial Reports access
- § 1324 — Compliance Oversight (suspension/termination)
- § 1325 — Crimes and Penalties
- § 1330–1334 — Fantasy Sports Contests (separate framework, 18+ age)
- **§ 1340 — Responsible Gaming and Problem Gambling** (annual RG plan, 5-year independent review, deposit limits, voluntary SE process, periodic time-on-site pop-up)
- § 1341 — Sports Wagering Enterprise Fund
- § 1341a — Department of Mental Health Problem Gambling Program

---

## DLL Sports Wagering Procedures Index (9 Parts)

- Part I — General Provisions (definitions, oversight)
- Part II — Standards for Sports Wagering (authorized/prohibited events, house rules, tournaments, wager acceptance, voids, promos, exchange wagering)
- Part III — Technical Requirements and Oversight (platform standards, geolocation, server location, system security testing, vulnerability scans)
- Part IV — Sports Wagering Accounts (registration, age/identity, one-account, T&C, RG/PG info, account access, financial transactions, RG limits, self-restriction, suspension, dormancy, AML, PII security)
- Part V — Audit and Internal Control Standards (internal controls, info security, accounting, financial audits, retention, risk management, BSA, AML, integrity monitoring, complaints, **credit prohibition**, ineligible persons, layoffs, reports, data access)
- Part VI — Responsible Gaming (RG Plan, Statewide Voluntary SE Program, Involuntary Exclusion List, Operator Responsibilities)
- Part VII — Advertising and Marketing
- Part VIII — Revenue Share and Payments
- Part IX — Contract Sanctions

---

## Part I §1.23 — Ineligible Person definition

"(a) Any Underage Person; (b) Any Prohibited Sports Bettor; (c) Any Involuntarily-Excluded Person; (d) Any Voluntarily-Excluded Person; (e) Any individual wagering while not in the authorized geographic boundaries within the State of Vermont; (f) Any individual wagering in violation of state, local, or federal law; (g) Any individual wagering on behalf of another; or (h) Other Ineligible Persons as determined by the Department."

## Part I §1.58 — Underage Person = "any person under twenty-one (21) years of age."

---

## Part II Section 1.2 — Prohibited Sporting Events / Wager Types

A Sportsbook shall NOT offer wagering on:
- (a) eSports Event not sanctioned/endorsed
- (b) Virtual Sports Event without certified RNG + visualization + approval
- **(c) Any occurrence of injuries OR penalties**
- **(d) Whether officiating decisions will be upheld or reversed after replay review**
- **(e) Any disciplinary proceedings against a participant**
- **(f) Any High School Sports Events or other Youth Sports**
- (g) Any Fantasy Sports Contests except per Subchapter 3
- **(h) Any Sports Event/Type of Wager in which the outcome has already been determined and is publicly known**
- (i) Any Prohibited Sports Events (statutory list)
- **(j) Any pari-mutuel wagering on dog or horse races**
- (k) Other unapproved categories

## Part II §2.9 — Operator must immediately cancel and refund wagers on unauthorized/prohibited events; notify Department promptly

---

## Part III Section 5.0 — Geolocation Requirements

"Mobile Sports Wagers must be initiated, received, and otherwise placed in the authorized geographic boundaries within the State of Vermont and may not be intentionally routed outside the State."

- 5.1 Geolocation services to ensure player in VT + block out-of-state attempts
- 5.2 Triggers: (a) check before first wager after login or upon IP change; (b) recurring checks: **(1) static = 20 min (5 min within 1 mi border)**; **(2) mobile = 70 mph velocity-aware, max 20 min**
- 5.3 Detect software/programs/virtualization/tech that obscures or falsifies location
- 5.4 Geolocation services certified by ITL before deployment

## Part III Section 7.0 — Server Location

"Unless otherwise approved by the Department in writing, a Sportsbook must place its primary server responsible for the acceptance and storage of Sports Wagers in secure locations in the state of Vermont and which, upon request, shall be accessible by the Department."

- 7.1 Other technology/servers approved by Department
- 7.2 Cloud/internet hosting for duplicate or non-transactional data only with written approval

## Part III Section 8.0 — System Security Testing

"Each Sportsbook shall, within ninety (90) calendar days after commencing operations in Vermont, and annually thereafter, have system security testing of the Mobile Sports Wagering Platform conducted by a third-party contractor experienced in security procedures…"

- 8.1 Coverage: network/application/code review/wireless/policy/governance/operational effectiveness
- 8.2 Includes: vulnerability assessment + penetration test + firewall rules review + GLI-33 security control assessment + cloud Service Provider tenant assessment + info security/payment/geolocation services evaluation
- 8.3(c) **Third-party contractor must have 3+ years experience** performing system security testing on Mobile Sports Wagering Platforms
- 8.4 **Full report to Department within 30 calendar days** of assessment
- 8.5 Within-1-year prior assessment reuse permitted (ISO/IEC 27001/27017/27018, NIST CSF, PCI-DSS)
- 8.6 Remediation/risk mitigation plan + completion documentation

## Part III Section 9.0 — Quarterly Vulnerability Scans

"Internal and external network vulnerability scans shall be run at least quarterly and after any significant change."

- 9.1 Re-scans until "Medium Risk" (CVSS 4.0 or Higher) vulnerabilities resolved or accepted via formal risk acceptance program (joins KY CVSS 4.0+)

---

## Part IV Section 1.0 — Account Requirements

- §1.1 Natural person ONLY — no beneficiary, custodian, joint trust, corporation, partnership, entity
- §1.2 Required PII: full legal name, DOB, principal residential address (no PO Box), SSN/SSN-4/equiv government ID
- §1.3 Underage = registration denied; player consents to monitoring + recording
- §1.5 Encrypted storage of govt ID, passwords/PINs/credentials, debit/bank account numbers
- §1.6 **MFA required for credential/registration/financial-account changes** (joins NC)
- §1.7 No fees to maintain or administer Sports Wagering Account

## Part IV Section 2.0 — Age and Identity Verification

- §2.3(a) **Exact-match required: last name + DOB + government ID number** before deposits/withdrawals/wagering
- §2.4 Reasonable measures via: 3 dynamic knowledge-based questions OR phone+email match OR valid govt ID OR historical behavioral/device/location verification OR Department-approved
- §2.7 Re-verify on reasonable suspicion of compromise

## Part IV Section 3.0 — One Account per Sportsbook

## Part IV Section 6.0 — Account Access

- §6.3 **MFA option mandatory; MFA REQUIRED for credential reset/forgotten-credential retrieval**
- §6.5 Mobile platform must EITHER continuously display current VT time + time-on-site OR **pop-up notification at least every 30 minutes** when player has not logged out (UNIQUE 30-min RG cadence)
- §6.6 **Account lock after 3 consecutive failed access attempts in 30-minute period + MFA to unlock** (joins TN 3-fail pattern)

## Part IV Section 7.0 — Financial Transactions

- §7.2(b) **"The Sports Wagering Account shall not be funded using a credit card"** — explicit credit-card-funding ban (joins TN, MA)
- §7.3 **When lifetime deposits exceed $2,500 (and every year thereafter), Sportsbook shall prevent any wagering until the player immediately acknowledges that the player has met the deposit threshold and may elect to establish responsible gaming limits or close the account, and the player has received disclosures from the Sportsbook concerning problem gambling resources** — UNIQUE $2,500 lifetime-deposit RG-acknowledgment intervention threshold
- §7.4(a) **Temporary block after 5 consecutive failed EFT attempts within 10-minute period**
- §7.4(b) **Suspend account after 5 ADDITIONAL consecutive failed EFT attempts within 10-minute period** (UNIQUE 2-tier EFT block — block then suspend)
- §7.5(a) Cannot restrict patron from withdrawing own funds OR Winnings from wagers placed using own funds
- §7.5(c) **Honor withdrawal request within 7 calendar days** (UNIQUE 7-CALENDAR-day SLA — between NC's 5 and AZ's 7-post-verification)
- §7.5(d)(2) Fraud-investigation hold: written status update to player every 14 calendar days (joins NC 14-day pattern)
- §7.6 **$500 supervisor pre-auth threshold** (joins WV/PA/CT/IL/CO/TN/MA/MD/KY/OH/NC)

## Part IV Section 9.0 — Responsible Gaming Limits

- §9.3 Decreases (more restrictive) effective immediately or at clearly-indicated point; **increases (less restrictive) only after time period of previous limit has expired** (joins VA/OH/NC)

## Part IV Section 10.0 — Self-Restriction Process

- §10.1 Self-restriction period **must not be less than 72 hours** (joins VA/MA/ME/KY/OH/NC)

## Part IV Section 13.0 — Dormant Accounts

- "Any Sports Wagering Account with no player-initiated activity for at least three (3) years shall be closed.  When a Sports Wagering Account is closed the Sportsbook shall issue any funds, less processing fees, to the player."

---

## Part V Section 14.0 — Prohibition of Credit Extension

"An Internal Control System shall include controls relating to not allowing the acceptance of a Sports Wager or deposit of funds into a Sports Wagering Account that is derived from the extension of credit by affiliates or agents of the Sportsbook…"

- §14.1 **Credit providers such as small amount credit contracts (PAYDAY LENDING) must not be advertised or marketed to players** — VT explicitly names "payday lending" (most explicit predatory-loan ban in dataset)
- §14.2 Player must not be referred to credit provider to finance Sports Wagering activity
- §14.3 PII not provided to any credit provider

VT joins PA, DE, TN, VA, MA, ME, NC = **8th explicit-credit-prohibition state**.

## Part V Section 15.0 — Ineligible Persons

- §15.2 **If Sportsbook establishes by reasonable measures that individual is prohibited (Ineligible Person), MUST cancel a Sports Wager AND confiscate the funds** — joins NC .0423(c)

## Part V Section 16.0 — Layoff Wagers

- §16.1 Layoff Sportsbook must disclose identity to accepting Sportsbook
- §16.3 **Layoff wagers must be reported to Department**

---

## Part VI Section 1.0 — Responsible Gaming Plan

"Prior to conducting a Sportsbook in Vermont, each operator must submit a Responsible Gaming Plan **to the Department AND the Department of Mental Health**" — UNIQUE dual-agency RG plan filing.

- §1.2 **Independent RG Plan review at least every 5 years** by Department-approved third party (joins KY 5-year cadence); operator may be required to pay

## Part VI Section 2.0 — Statewide Voluntary Self-Exclusion Program

- §2.1(b) Patron must agree NOT to petition Department for removal during specified period
- §2.2 **A holder of a joint bank account may also request to have the name of someone whom they share the joint account placed on the SE List** when documentary evidence provided — UNIQUE joint-account co-enrollment
- §2.4 Operator may seek payment of pre-enrollment debt
- §2.5 Operators ensure SE persons do not receive direct marketing/telemarketing/player-club/targeted promo

## Part VI Section 3.0 — Involuntary Exclusion List

Commissioner may add: collusion/cheating/unlawful, threat to safety, threat to themselves, disruption history, **on another jurisdiction's exclusion list**, court-ordered, gambling felons, unfair-practice risk

## Part VI Section 4.0 — Operator Responsibilities

- §4.1 SE/IE lists accessed only by authorized individuals
- §4.4 **Operator's internal management system must update at least every 72 hours** with SE/IE list adds/removes (joins NC .0606(a))
- §4.5(a) Prevent SE/IE persons from opening new account
- §4.5(b) Identify and suspend SE/IE accounts
- §4.5(c) Promptly notify Department if SE/IE attempts/places wager
- §4.5(d) **Determine amount wagered/lost by SE/IE; pay to Department within 45 calendar days** — UNIQUE 45-day remit-to-Department SLA
- §4.5(e) **Deny winnings derived from SE/IE wagering; pay withheld winnings to Department within 45 calendar days** — UNIQUE 45-day winnings remit-to-Department SLA
- §4.5(g) Refund remaining balance to SE/IE
- §4.5(h) No targeted promo/marketing to SE/IE

---

## Part VII Section 1.0 — Advertising and Marketing Generally

- §1.1(c) Cannot include/depict: (1) Underage Persons (except live footage of pro athletes); **(2) Students; (3) Schools or colleges; (4) School or college settings**
- §1.1(d) Cannot state/imply endorsement by Underage Persons, colleges, college athletic associations
- §1.1(e) Cannot target Underage Persons, Ineligible Persons, problem gamblers, vulnerable individuals
- §1.1(f) Direct phone/mail/email = opt-out mechanism

## Part VII Section 3.0 — Limitation on Representations About Winnings

"An advertisement is misleading if it makes representations about average winnings without equally prominently representing the **average net winnings of all players**." (joins NC .0906)

## Part VII Section 4.0 — No Promotional Activities at Schools or Colleges

- §4.1 **Postsecondary school IN VT shall not permit Sports Wagering ads on school property** (mass-media exception) — UNIQUE school-side compliance obligation
- §4.2 Operator shall not advertise targeting college/university campus area (mass-media exception)

## Part VII Section 6.0 — Promotional Inducements

- §6.1(b) Cannot describe as "free" unless free; must disclose if player risks own money
- §6.1(c) Cannot describe as "risk-free" if player must incur loss or risk own money (joins ME, MA, OH, NC)
- §6.2 **No promotional inducement, bonus, or credit shall exceed a value set by the Department** — UNIQUE Department-set promo value cap
