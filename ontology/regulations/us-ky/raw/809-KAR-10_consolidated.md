# 809 KAR Chapter 10 — Sports Wagering (Kentucky)

**Source:** https://apps.legislature.ky.gov/law/kar/titles/809/010/ + https://www.law.cornell.edu/regulations/kentucky/809-KAR-10-*
**Authority:** Kentucky Horse Racing and Gaming Corporation (KHRGC; formerly Kentucky Horse Racing Commission, KHRC)
**Parent statute:** KRS Chapter 230 (Horse Racing and Sports Wagering); KRS 230.802-230.815 (Sports Wagering Act, 2023; HB 551 / Acts c. 147)
**Effective:** Ordinary regulations filed Dec 11, 2023; effective April 2, 2024; amendments effective July 1, 2024
**Fetched:** 2026-04-28

---

## Chapter Structure
- **809 KAR 10:001** — General provisions / Definitions
- **809 KAR 10:002** — License application
- **809 KAR 10:003** — Technical requirements and oversight (geolocation, server location, integrity assessments)
- **809 KAR 10:004** — Sports wagering account requirements + dormant + RG limits
- **809 KAR 10:005** — Licensed premises
- **809 KAR 10:006** — Audit, internal controls, AML, integrity monitoring, credit restrictions
- **809 KAR 10:007** — Self-exclusion list + responsible gaming programs + advertising

---

## §809 KAR 10:003 — Technical Requirements and Oversight

### Section 1. Sports Wagering Standards
**(1)** Licensee shall operate per KHRGC license conditions (KRS 230.290(2),(3)) and **GLI-33 Standards**.
**(2)** Sports wagering system shall meet GLI-33 + KAR Title 809; failure may trigger discipline.

### Section 2. Testing and Certification
- Pre-operations + annual ITL certification required.
- Licensee bears all costs.
- Source-code access required.

### Section 4. Change Management
- Per KHRGC license conditions + **GLI-CMP Guide**
- Quarterly change reports to corporation
- **Annual full re-certification** by ITL

### Section 5. Geolocation Requirements
**Mobile sports wagers shall be initiated, received, and otherwise placed in the authorized geographic boundaries within the Commonwealth of Kentucky.**
**(1)** Geolocation/geofencing per KRS 230.805; monitor + block unauthorized attempts.
**(2)** Triggers:
  (a) Geolocation check prior to first wager after login OR upon IP change
  (b) Recurring periodic checks:
    1. **Static connections: at least every 20 minutes, or 5 minutes if within 1 mile of border**
    2. **Mobile connections: based on patron's proximity to border with assumed travel velocity of 70 miles per hour or demonstrated average roadway/path velocity, not to exceed 20 minutes** (UNIQUE: 70 mph; ME uses 65 mph)
**(3)** Detect software/programs/virtualization/other tech that could obscure or falsify physical location.
**(4)** Geolocation services certified by ITL.

### Section 6. Data Security
Per KRS 230.805; internet/cloud-based hosting permitted; disclosure as required by law.

### Section 7. Location of Servers, Security, and Cloud Storage
**A licensee shall maintain in secure locations in the Commonwealth its primary servers used to transmit information for purposes of accepting or settling of wagers on a sporting event placed by patrons in the Commonwealth.**
**(1)** All other technology/servers approved by corporation.
**(2)** Cloud-based hosting of duplicate or non-transactional data may be approved on good cause.

### Section 8. Integrity and Security Assessments
**(1)** **Within 90 calendar days after commencing operations + annually thereafter** — third-party integrity/security assessment.  Coverage:
  (a) Network vulnerability
  (b) Application vulnerability
  (c) Application code
  (d) Wireless security
  (e) Security policy/processes
  (f) Security and privacy program management
  (g) Technology infrastructure + security controls
  (h) Security organization + governance
  (i) Operational effectiveness
**(2)** Scope: vulnerability assessment + penetration test + firewall rules + security control assessment per **GLI-33 + ISO/IEC + NIST CSF + PCI-DSS or equivalent**.
**(4)** Full report to corporation within **30 calendar days** after assessment.
**(5)** Reuse of within-1-year assessments allowed if from same contractor + accepted standards.

### Section 9. Quarterly Vulnerability Scans
- **Quarterly** internal + external network scans + after any significant change.
- Re-scans until all **"Medium Risk" (CVSS 4.0 or Higher)** vulnerabilities resolved or accepted via formal risk acceptance program.
- Verification + remediation plan submitted to commission within **30 calendar days** of running scan.

---

## §809 KAR 10:004 — Sports Wagering Accounts

### Account Registration
- Patrons register per KRS 230.805.
- All registration policies subject to corporation approval.
- Authentication credentials (username + password OR secure alternative).
- **Natural persons only — no entities or joint accounts.**

### Age & Identity Verification
- **Electronic verification before wagering** via commission-approved independent reference company OR alternative commission-approved processes.
- Underage registration denied.

### One Account Per Person
- "Commercially and technologically reasonable means" to prevent multiple accounts within KY.
- Accounts allowed across different jurisdictions.

### Financial Controls
- Deposits limited to **daily, weekly, monthly basis** (operator-defined per RG plan).
- **Withdrawals must be honored within 5 business days.**
- **Account adjustments under $500 — supervisory review periodic.  Adjustments over $500 — supervisory pre-authorization required.**
- **5 consecutive failed EFT attempts within 10 minute period — temporary block** (matches CO/WV/MA pattern).

### Dormant Accounts
- Accounts with no log-in activity for at least **2 years** may be closed (UNIQUE LOWEST in dataset; vs. typical 3-5 years).
- Holders have at least **6 months** to claim remaining funds after notification.

### Responsible Gaming
- Account holders may request **breaks from wagering for not less than 72 hours** (matches VA/MA/ME).

---

## §809 KAR 10:006 — Audit, Internal Controls, Credit Restrictions

### Key Sections (operator IC framework):
- **Section 1**: Internal controls submitted for KHRC approval
- **Section 2**: Information security responsibilities — mandated security departments
- **Section 3**: Accounting records maintained 5 years per GAAP
- **Section 4**: Annual financial audit due within 90 days of fiscal year end
- **Sections 5-19** cover: record retention; reserve funds; risk management; taxation; **suspicious transaction reporting; AML monitoring; integrity monitoring**; personal data security; complaint procedures; **credit restrictions**; prohibited patrons; layoff wagers; data access; independent audits

---

## §809 KAR 10:007 — Self-Exclusion List + Responsible Gaming + Advertising

### Section 1: Self-Exclusion List
- Each licensee develops **corporation-approved SE list** for "individuals who wish to be **temporarily or permanently** excluded from gambling."
- Lists contain identifying info of SE individuals at licensed premises AND online (web/mobile/phone).
- Public notice required at race/sports book locations + websites/apps; "information about consequences of self-exclusion."
- **Information submitted to corporation weekly through online portal.**
- **Corporation maintains comprehensive list, updated monthly to all licensees.**
- SE info **exempt from disclosure under Kentucky Open Records Act**.
- Each licensee establishes own SE policy: identification, verification, employee training, technology.
- **Policies reviewed biennially** for compliance and effectiveness.

### Section 2: Responsible Gaming Program
- Posting in conspicuous place on website/app + every licensed premises: sign with toll-free helpline.
- Corporation-approved disclosures about problem gambling dangers.
- Information for patrons re gambling problems.
- Notification that underage gambling is criminal.
- Honor all patron SE requests.
- **Independent third-party review every 5 years** at licensee's expense.

### Section 3: Advertising and Marketing
- Prohibition on "false or misleading advertising or marketing."
- Representations about winnings must be "accurate, not misleading, and capable of substantiation."
- **No advertising at elementary, middle, or high school activities.**
- Mass media exceptions allowed if not specifically targeted to schools.
