**Moneii is a Python/SQLite HRIS controls prototype using synthetic data only; no real employee data is used.**

# Moneii: a local HRIS prototype

A portfolio project exploring HR workflows: audit findings review, approvals with separation of duties, benefits exceptions, employee history, job descriptions and wage reference data. Python standard library and SQLite. All people and data are fictional.

**Not for real use.** It is not a payroll service or a secure production system.

## Run it
1. Install Python 3.12 or newer.
2. Download this repository and open a terminal in its folder.
3. Run `python app.py`, then open http://127.0.0.1:8765
4. Sign in with a demo account. Passwords are printed in the terminal on first run.

To reset, stop the server and delete `data/demo.sqlite3`.

## Try the main workflow
As `pat`, create the life event "Jordan Sample moved to Ohio effective 2026-04-01". Sign in as `sam` and approve it. The work location changes and the approval is logged.

## Tests
`python -m unittest discover -s tests -v`

## Known limitations
- Demo sign-in and roles only: no HTTPS, MFA or password reset.
- Tenant isolation is partial: canonical mutations and audit records are tenant-scoped, but legacy workflows and records remain shared. The audit log is editable SQLite.
- Payroll is illustrative: no tax engine, deductions or direct deposit.
- Benefits approvals do not verify evidence or determine legal eligibility.
- The 69 audit findings are imported from a fictional Lindenmoor Tableau dataset, not detected by this app.

See `AGILE_PLAN.md` for the backlog and `SECURITY_AND_YASH_TEST_REPORT.md` for the security review.

## Version 2.1 debugging pass
Fixed: non-numeric hours and non-text employee IDs crashed the request handler with no response; a negative `Content-Length` hung the server; any website could write to the local server (added Host/Origin checks and a JSON Content-Type requirement); connections were never closed; closed benefit cases could be silently reopened via Appealed → Open; multi-week hourly periods and non-14-day salary periods produced unflagged, misleading gross pay (now flagged "Review required"). Benefit review audit events now record the new status. 14 regression tests added in `tests/test_regressions.py`.

## Life Events (Version 3)
The **Life Events** tab takes a plain-language request ("Jordan Sample moved to Ohio effective 2026-04-01"), identifies the event with simple rules (not AI), proposes follow-up tasks, and changes nothing until a *different* named person approves. Approval applies an effective-dated work-location change or a termination date and writes an audit event. The **Activity** tab lists approved moves; **Export Audit CSV** downloads audit events for the authenticated tenant. Unrecognized or incomplete requests are marked "Needs clarification" and create no tasks. Names are unverified demo labels; it makes no tax, benefits or legal determinations.

## Authentication and roles (Version 4)
All `/api/*` routes now require sign-in. Three demo accounts are created on **first run** with random passwords **printed once in the terminal** (stored only as PBKDF2 hashes); to reset, stop the server and delete `data/demo.sqlite3`. Roles: `hr_staff` creates requests, findings reviews and payroll simulations; `approver` decides requests and benefit cases; `admin` can do both but still cannot approve its own request. Requester/approver/reviewer identity now comes from the server-side session, never from form fields. Sessions are HttpOnly, SameSite=Strict cookies (tokens stored hashed, 8h expiry); five failed logins lock a username for five minutes.
**Still not production:** no HTTPS/Secure cookie, MFA, password change/reset, or identity provider; lockout state is in memory; the audit log is still editable SQLite.

## Version 5: staged foundations for milestones 1, 2, 3
- **Security controls (partial):** benefits cases now retain the authenticated creator for new cases; a creator cannot review their own case, even if they are an admin. Approver access to employee master, payroll runs, and general event log is restricted. Existing pre-v5 benefits cases have `created_by=legacy-unknown` and need manual review before relying on their approval histories.
- **Employee History tab:** create and view dated employee record versions (department, position, manager, status, pay rate). These are separate history records; they do **not** yet drive payroll or benefits or update the legacy employee table.
- **Exception Center tab:** create cases by category and source reference, record reviews and event history. It does **not** yet automatically ingest existing Tableau findings, benefits cases, or payroll flags.
- Four additional unit tests were added; 47 tests pass in the supplied local test suite.

### Still blocked for production
The five security release blockers from the v4 report are **not all resolved**. In particular, there is no TLS/Secure cookie or MFA, tenant isolation is partial, there is no externally protected/tamper-proof audit store, and there is no comprehensive row-level access model. This remains a fictional-data demo. The new features are foundation slices, not complete enterprise HRIS implementations.

## Version 7: free occupational and compensation reference sources
The **Job Library & Wages** tab now supports four source pathways. **No public wage records are preloaded**; the tests use synthetic rows only.

1. **O*NET 31.0 Occupation Data:** Admin can import small CSV batches with `O*NET-SOC Code,Title,Description` from the official database. Source version and occupation code are retained. Draft job descriptions are employer-authored and versioned; an author cannot approve their own draft. Other O*NET task/skill files are not yet imported.
2. **BLS OEWS:** Admin can import small batches of the official OEWS all-data CSV containing `OCC_CODE,OCC_TITLE,AREA_TITLE,A_PCT10,A_PCT25,A_MEDIAN,A_PCT75,A_PCT90,A_MEAN`. Year, area, SOC code, annual percentiles and mean are retained. Wage suppression markers are stored as missing, not fabricated values.
3. **BLS Modeled Wage Estimates:** A **normalized import adapter**, not a direct parser for the official MWE download. Prepare CSV with `occupation_code,occupation_title,area,work_level,mean_hourly` after checking official methodology. No estimates are invented.
4. **CareerOneStop:** Optional on-demand salary API lookup; requires separate authorized API access and environment variables `CAREERONESTOP_TOKEN` and `CAREERONESTOP_USER_ID`. Never commit credentials. The live service was **not** contacted in testing.

**Limitations:** Browser import accepts small CSV batches, not whole government datasets. The source importers are prototypes and require field mapping validation against the actual files. There is no automated scheduled update, comprehensive salary matching, or legal pay-equity analysis. BLS estimates are occupational statistics, not precise Payfactors-style compensation survey matches. Keep salary reference data separate from private employee pay. This application remains a fictional-data local demo with unresolved security release blockers.

**Source references and reuse:**
- O*NET Database: https://www.onetcenter.org/database.html ; CC BY 4.0 license https://www.onetcenter.org/license_db.html (credit USDOL/ETA and O*NET 31.0; note modifications).
- BLS OEWS: https://www.bls.gov/oes/tables.htm
- BLS MWE: https://www.bls.gov/mwe/
- CareerOneStop salary API: https://www.careeronestop.org/Developers/WebAPI/Salaries/get-salary-details.aspx (request access and verify usage terms).
