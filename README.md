# Project HRIS: Local Starter (working name: Moneii)

**This is a development demonstration, NOT an operational or secure payroll service.** It does not calculate payroll taxes, transmit wages, verify legal overtime, implement authentication, or protect audit logs against tampering. Use fictional data only. Never expose the server beyond your own computer.

## What is included
- A local Python standard-library HTTP server and SQLite database.
- The **69 real audit findings** from Sara's fictional Lindenmoor Tableau CSV (`data/audit_findings.csv`). These are imported findings, not independently detected violations.
- Filters, detail review, status and notes stored in SQLite, and a basic event history.
- Three clearly fictional employees, gross-pay simulations, flat demo deductions, and post-termination **review flags**. A post-termination payment is not necessarily an overpayment.
- Automated tests and an Agile one-day iteration backlog.

## Run it (Windows, Mac, Linux)
1. Install Python 3.12 or newer from python.org.
2. Extract this ZIP to a folder you control.
3. Open a terminal in the `moneii_starter` folder.
4. Run `python app.py` (on some Windows installations use `py app.py`).
5. Open **http://127.0.0.1:8765** in your browser.
6. Stop the server with Ctrl+C.

No external Python packages or internet access are needed. Data changes are stored in `data/demo.sqlite3`, created on first run. Delete that file while the server is stopped to reset the demo. The CSV seed is preserved.

## Run tests
`python -m unittest discover -s tests -v`

## Important boundaries
- No authentication, authorization, tenant separation, encryption-at-rest, immutable audit logs, or CSRF protection. Local loopback binding is a development convenience, **not production security**.
- No federal/Indiana tax engine, benefit deductions, direct deposit, W-2s, or compliance guarantee.
- Hourly example assumes a **single 40-hour workweek** with a 1.5x overtime multiplier; salary example uses 26 equal periods. Neither is a complete payroll rules engine.
- Flat deductions are illustrative and **not** statutory tax withholding. The displayed remainder is not legally computed net pay.
- A finding marked Resolved is only a workflow status; the underlying employee source record is not changed or revalidated.
- The source CSV includes suggested fixes that must be reviewed rather than automatically applied.
- Avoid entering actual employee data or private information.

## Future architecture
Move to authenticated backend and role/tenant authorization, protected event logs, verified jurisdiction-specific rule engine, effective-dated HR master data, secure integrations, and independent security review before any live use.

See `AGILE_PLAN.md` for the backlog and acceptance criteria.


## Benefits Exception Compliance prototype
Open the **Benefits Exceptions** tab. Create a fictional late enrollment request, review it, and inspect its decision history. Approval requires an authority reference and evidence reference, but **the software does not verify either, does not authenticate reviewers, and does not determine legal eligibility**. Do not use this for real employee decisions or production data. Case history is ordinary local SQLite data and can be altered by anyone with database access.

## Version 2.1 debugging pass
Fixed: non-numeric hours and non-text employee IDs crashed the request handler with no response; a negative `Content-Length` hung the server; any website could write to the local server (added Host/Origin checks and a JSON Content-Type requirement); connections were never closed; closed benefit cases could be silently reopened via Appealed → Open; multi-week hourly periods and non-14-day salary periods produced unflagged, misleading gross pay (now flagged "Review required"). Benefit review audit events now record the new status. 14 regression tests added in `tests/test_regressions.py`.

## Life Events (Version 3)
The **Life Events** tab takes a plain-language request ("Jordan Sample moved to Ohio effective 2026-04-01"), identifies the event with simple rules (not AI), proposes follow-up tasks, and changes nothing until a *different* named person approves. Approval applies an effective-dated work-location change or a termination date and writes an audit event. Unrecognized or incomplete requests are marked "Needs clarification" and create no tasks. Names are unverified demo labels; it makes no tax, benefits or legal determinations.

## Authentication and roles (Version 4)
All `/api/*` routes now require sign-in. Three demo accounts are created on **first run** with random passwords **printed once in the terminal** (stored only as PBKDF2 hashes); to reset, stop the server and delete `data/demo.sqlite3`. Roles: `hr_staff` creates requests, findings reviews and payroll simulations; `approver` decides requests and benefit cases; `admin` can do both but still cannot approve its own request. Requester/approver/reviewer identity now comes from the server-side session, never from form fields. Sessions are HttpOnly, SameSite=Strict cookies (tokens stored hashed, 8h expiry); five failed logins lock a username for five minutes.
**Still not production:** no HTTPS/Secure cookie, MFA, password change/reset, or identity provider; lockout state is in memory; the audit log is still editable SQLite.

## Version 5: staged foundations for milestones 1, 2, 3
- **Security controls (partial):** benefits cases now retain the authenticated creator for new cases; a creator cannot review their own case, even if they are an admin. Approver access to employee master, payroll runs, and general event log is restricted. Existing pre-v5 benefits cases have `created_by=legacy-unknown` and need manual review before relying on their approval histories.
- **Employee History tab:** create and view dated employee record versions (department, position, manager, status, pay rate). These are separate history records; they do **not** yet drive payroll or benefits or update the legacy employee table.
- **Exception Center tab:** create cases by category and source reference, record reviews and event history. It does **not** yet automatically ingest existing Tableau findings, benefits cases, or payroll flags.
- Four additional unit tests were added; 47 tests pass in the supplied local test suite.

### Still blocked for production
The five security release blockers from the v4 report are **not all resolved**. In particular, there is no TLS/Secure cookie or MFA, no multi-tenant isolation, no externally protected/tamper-proof audit store, and no comprehensive row-level access model. This remains a single-company fictional-data demo. The new features are foundation slices, not complete enterprise HRIS implementations.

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
