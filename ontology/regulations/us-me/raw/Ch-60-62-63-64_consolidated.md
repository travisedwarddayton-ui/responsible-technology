# Code of Maine Rules — Sports Wagering (Chapters 60, 62, 63, 64)

**Source:** https://www.maine.gov/dps/sites/maine.gov.dps/files/inline-files/Sports%20Wagering%20Rules%2011.1.23.pdf
**Authority:** Maine Department of Public Safety, Gambling Control Unit (GCU)
**Code citation:** Code Me. R. Title 16 §§ 633/634 (Chapters 50-67)
**Parent statute:** 8 M.R.S. § 1201 et seq. (Maine Sports Wagering Act, 2022; LD 585)
**Effective:** November 1, 2023
**Fetched:** 2026-04-28

---

## Chapter 60 — SPORTS WAGERING ACCOUNTS (mobile-only)

**§60.1** All sports wagering systems shall ensure integrity and confidentiality of patron communications; encryption or secure protocols across public/third-party networks.

**§60.4** Mobile sports wagering shall be made by patrons who have established a sports wagering account.

**§60.5** Account establishment requirements:
  A. Electronic patron file with: legal name; DOB; entire/last-4 SSN/equivalent; account number; residential address (no PO box); email; phone; identity-verification info; verification method; date of verification.
  B. Encrypt: SSN/equivalent; passwords/PINs; credit/debit card numbers, bank account numbers, financial info.
  C. Identity verification per government-issued credential or remote multi-sourced authentication.
  D. **Patron must establish password AND multi-factor authentication or other Director-approved access security feature; advise patron of "strong authentication" login protection.**
  E. **Verify patron is 21 years old or older, NOT on the unauthorized list, or otherwise prohibited.**
  F. Record T&C acceptance.
  G. Record patron's certification of accuracy.
  H. Record acknowledgment that legal age is 21 and patron is prohibited from allowing other persons to use their account; **violation = involuntary unauthorized list placement**.
  I. Notify patron of account establishment via email or regular mail.

**§60.6** Single account per operator/MSP per patron:
  A. Non-transferable
  B. Unique to patron
  C. Distinct from other patron accounts
  D. **Operator must terminate all accounts of duplicate-account violators (incl. proxy); implement detection AND prevention of proxy wagering on the system.**

**§60.7** Funding methods:
  A. Patron's deposit account
  B. Cash or gaming chips at facility lounge
  C. Promotional or bonus credit
  D. Winnings
  E. Operator adjustments with documented patron notification
  F. Other Director-approved means

**§60.8** "An operator or management services provider shall not permit a patron to transfer funds to another patron."

**§60.10** Account adjustments: "All adjustments to sports wagering accounts for amounts of **$250.00 or under** shall be periodically reviewed by audit personnel.  All adjustments over $250.00 shall be authorized by supervisory personnel prior to being entered and such activity shall be reported to the Director monthly."  **UNIQUE LOWEST $250 supervisor-pre-auth threshold in the dataset (vs. typical $500).**

**§60.11** "An operator's sports wagering system must employ a mechanism that can detect and prevent any wagering or withdrawal activity by a patron that would result in a negative balance in that patron's account."

**§60.14** **"Providing credit to patron sports wagering accounts is strictly prohibited."**

**§60.15** **"Sports wagering systems shall require a patron after fifteen minutes of user inactivity, as measured by the electronic wagering system, to re-enter his or her username and password manually or through biometric authentication, or any other method approved by the Department."**  UNIQUE LOWEST 15-minute inactivity timeout in the dataset (vs. TN 30-min).

**§60.16** Account statement on demand: detail for at least the **6 months preceding 24 hours prior to request**; summary statement for past year on request.

**§60.17** **"High risk transactions" with required protections (UNIQUE):**
  A. Modification of contact information
  B. Addition of new funding method or modification of existing funding method
  C. Addition or modification of withdrawal method
  D. Withdrawal of certain amount (operator may set per-patron threshold based on historical activity)
  E. **Activity from an OFAC restricted region**
  Mitigated using biometrics, device fingerprinting, location intelligence, fraud detection.

**§60.18** **"An operator shall maintain a segregated account separate from all other operating accounts to ensure the security of funds held in patron sports wagering accounts.  The balance maintained in the segregated account shall be greater than or equal to the sum of the daily ending cashable balance of all patron sports wagering accounts, funds on game, and pending withdrawals."  Daily attestation to Director.**  UNIQUE daily attestation requirement.

**§60.19** Re-verify identity upon reasonable suspicion of compromise.

**§60.20** Conspicuous, accessible account-closure method.

**§60.21** Operator shall obtain $500,000 bond.

**§60.22** Reserve in cash/letter-of-credit + bond ≥ outstanding sports-wagering account liability.

**§60.25** Daily reserve calculation; **24-hour notification of reserve deficiency** to Unit auditor; reserve must be FDIC/NCUA insured + lawfully operating in Maine.

**§60.26** Sports wagering system shall have access to fraud-monitoring tools:
  A. Real-time monitoring + recurring reports detecting bonus abuse, identity theft, account takeover, bot abuse, fraudulent chargebacks, payment fraud, collusion
  B. Recurring reports at device, account, location levels
  C. Detection of organized fraud groups / fraud rings
  D. Link analysis between locations, accounts, devices
  G. Suspend devices and accounts when deemed highly suspicious
  H. **Suspicious Activity Report (SARs)**
  I. Policy for handling fraudulent-account patrons

**§60.27** Account suspension conditions:
  A. **Patron-requested for specified period not less than 72 HOURS** (matches VA, MA)
  B. Director-required
  C. Operator determines patron is prohibited
  D. Evidence of: illegal activity; negative balance; T&C violation

**§60.28** During suspension: prevent wagering, deposits (except clearing negative balance), withdrawals (unless cleared and reasons permit), account changes, permanent closure.  Display suspension status, restrictions, lifting course.

**§60.29** Suspension lifted when: time period expires; Director authorizes; patron no longer prohibited; operator investigates and lifts.

---

## Chapter 62 — GEOLOCATION AND REMOTE ACCESS

**§62.1** Mobile operators only accept wagers from patrons "affirmatively located as being physically present in the State of Maine at the time of their wager."

**§62.2** Geolocation system to detect physical location, monitor + block unauthorized access.

**§62.3 Geolocation timing and verification frequency:**
  A. Dynamic monitoring throughout patron session.
  B. System shall trigger:
    (1) Geolocation check prior to first bet
    (2) Recurring periodic checks if session > 1 wager:
      (a) **Static connections: recheck every 20 min, or 5 min if within 1 mile of border** (matches TN)
      (b) **Mobile connections: recheck intervals based on patron proximity to border with assumed 65 mph velocity OR demonstrated average roadway/path velocity; interval shall not exceed 20 minutes** (UNIQUE velocity-aware geofence cadence)
    (3) Upon IP change → geolocation check before next wager
    (4) **Immediate recheck if location momentarily lost mid-session (preceded by successful check); 5 rechecks within 5 min permitted; thereafter wagering must cease.  Static (non-mobile) access only.**
    (5) If all rechecks exhausted and location still inconclusive, may permit current round of play before terminating session.

**§62.4** Geolocation supplier provides real-time data to Director.

**§62.6** Geolocation system requires **ITL certification before use**; Director may issue updates.

---

## Chapter 63 — RESPONSIBLE WAGERING PROGRAM

**§63.1** RG program element of license application; maintained for life of operator; amendments require Director approval ≥30 days before effective date.

**§63.2** Unauthorized list requirements:
  A. Policy + commitment + training + certification of implementation at licensure
  B. Process for individuals to request placement on unauthorized list:
    (1) In person at GCU office, licensed facility, OR
    (2) Affiliate office of Problem Gambling Services Provider of Maine CDC, OR
    (3) Via GCU/operator-website link to problem gambling service provider for virtual request
  C. Procedure to satisfy/close prior wagers and accounts before SE acceptance
  D. Procedure for removing SE persons from facility / cancelling mobile wagers
  E. **Procedures preventing promo/communications to unauthorized-list, account-restricted, or opt-out persons**
  F. **Clear and conspicuous display on operator website/app/ads: "unlawful for a person under 21 to wager on sports in Maine"**
  G. Comprehensive RG training for employees + annual refresher
  H. **Unauthorized-list term options: 1, 3, or 5 years; AUTOMATIC TERMINATION on expiration (last day of month of original request)**  UNIQUE — distinct from CO/LA which require petition for removal.
  I. **Procedures for interception of sports wagering winnings to pay child support debt** (per 8 M.R.S. § 1217 — UNIQUE in dataset)
  J. **After completion of 1/3/5 year term, person may request LIFETIME exclusion; lifetime requires 10-year waiting period before removal request in writing to Director**  UNIQUE.

**§63.3** GCU maintains official unauthorized list; notifies operators of additions/deletions via password-protected email or fax; full list distributed monthly.

**§63.4** Restriction requirements:
  A. Policy + commitment + training + certification
  B. Process to prevent restricted-individual wagering; provide additional RG resources
  C. Restrictions offered for: amounts wagering; time from wagering; deposit amounts; **session-times**

**§63.5** RG plan shall make information available + legible on operator website/app/ads including **publication of the 1-800 GAMBLER helpline.**

**§63.6** **"The height of the font used for responsible wagering messaging must be at least the same size as the majority of the text used in the operator's webpage or profile page."**  UNIQUE explicit RG-message font-size requirement.

**§63.7** Director-furnished info confidential.

**§63.8** Unauthorized-list info confidential (no disclosure except as required).

---

## Chapter 64 — ADVERTISING AND PROMOTIONS

**§64.1** Operators retain copy of all ads + log (when/how/with whom) for **5 years**.  Disclose to Director on request.  Disclose all social media platforms; identify every account.  Maintain targeting parameter records.

**§64.3 Standards:**
  A. Inaccurate/misleading statements re likelihood of winning prohibited
  B. Guarantees of success/riches/winnings prohibited
  C. **Depictions of alcohol and tobacco use prohibited** (UNIQUE)
  D. Cartoon characters, professional/Olympic athletes, celebrities, entertainers, images, symbols, language designed to appeal to under-21 prohibited
  E. Depictions of persons under 21 engaged in sports wagering prohibited
  F. **Sports wagering NOT advertised on Maine college/university campus targeted at under-21 audience (general available advertising excepted)**
  G. Flyers/handouts/in-person signups not for under-21
  H. No SW logo/brand on clothing/toys/games for sale in Maine intended for under-21
  I. **Required disclaimer: "Persons under 21 years of age may not participate in sports wagering" PLUS 1-800 GAMBLER hotline phone number**
  J. No minor-endorsement implication
  K. **No targeting of patrons with gambling addiction, including those with restrictions or formal exclusion**

**§64.4** Operator responsible for content/conduct of advertising on its behalf (incl. affiliates).

**§64.6** Promotion/bonus T&Cs:
  A. Full, accurate, clear, concise, transparent, non-misleading
  B. Material terms in close proximity to headline claim
  C. Disclose if patron must risk own money / has conditions on own money
  D. **"Not be described as risk free if the patron needs to incur any loss or risk the patron's own money to use or withdraw winnings from the risk-free bet"**
  E. **No restriction on withdrawing patron's own funds or winnings from own-funds bets**

**§64.7** Free play / sign-on bonuses NOT credited toward AGR calculation.
