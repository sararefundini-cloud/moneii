# MONEII HRIS v4 | Security review and evidence-based testing

> Snapshot of version 4. Later versions changed some of these areas (see README); the findings below have not been re-verified.

**Scope:** local synthetic-data prototype, Python standard library, SQLite, supplied v4 code. This is not a certification, legal review, or penetration test.

## Test evidence
- Original automated suite: **43/43 passed** (`python -m unittest discover -s tests -v`).
- JavaScript syntax and Python compilation checked; no syntax errors.
- Additional repeatable probe: `python tests/security_performance_probe.py`; results recorded below. No browser load test, multi-user load test, or external security scanner was run.
- No actual payroll tax, banking, benefits-eligibility, or legal correctness verification was performed.

## Yash-style stage timings
Local component measurements using `time.perf_counter_ns`, synthetic data, sequential calls, no HTTP or browser overhead. Results vary with machine load; the SQLite operations ran in one open transaction and **do not include durable commit latency**. Therefore they must not be interpreted as production throughput.

| Stage | Calls | Median ms | P95 ms | Max ms |
|---|---:|---:|---:|---:|
| Payroll calculation | 1000 | 0.0077 | 0.0082 | 0.1424 |
| Read 69 findings | 300 | 0.1603 | 0.1991 | 21.2347 |
| Create benefits case | 200 | 0.0067 | 0.0080 | 0.2020 |
| PBKDF2 password verification | 20 | 50.1369 | 72.6995 | 73.1154 |

**Limitations:** small, local sample; no network round-trip, concurrent clients, representative employee volume, backup/restore, realistic tax rules, or performance service-level objective. Findings are imported from Tableau, not independently detected. Do not extrapolate the figures to production.

## Prioritized security findings

| ID | Severity | Evidence | Risk / remediation |
|---|---|---|---|
| SEC-01 | High | `app.py` GET `/api/benefits/cases` and `/api/benefits/events` check login but no role or case-level authorization. | Any logged-in demo role can read all benefit cases and decision details. Add least-privilege read policies and tenant/record scoping; test negative paths. |
| SEC-02 | High | `app.py` benefits create permits admin; benefits transition permits admin; `benefits.py` has no `created_by` field or requester/approver separation. Probe confirmed same-actor transition is accepted by business logic. | A demo admin can initiate and approve their own benefits exception. Store authenticated creator and block self-approval in backend, including on appeal. |
| SEC-03 | High for any deployment | `app.py` session cookie lacks `Secure`, server is HTTP loopback; `auth.py` notes no TLS/MFA. | Never expose this prototype on a network or use real employee data. Require TLS and Secure cookies, MFA/IdP before pilot. |
| SEC-04 | High | `events`, `benefit_case_events` ordinary SQLite tables, writable by local DB owner. | No tamper resistance. Design protected append-only log, access controls, integrity verification, retention, and recovery. |
| SEC-05 | High | Single SQLite DB and no tenant identifier or tenant-scoped queries. | No multi-company isolation. Add tenant ownership model and adversarial cross-tenant tests before any multi-tenant use. |
| SEC-06 | Medium | `benefits.transition` only requires non-empty strings for authority/evidence. | A fabricated citation can satisfy approval gate. Require plan version, verified evidence attachment, reviewer policy, and counsel-approved rules. |
| SEC-07 | Medium | Login failure tracking is in-memory in `auth.FAILS`; session has absolute 8-hour expiry but no inactivity timeout. | Lockout resets on restart and idle sessions persist. Use durable rate limiting, session inactivity policy, revocation controls. |
| SEC-08 | Medium | `app.py` Host and Origin checks, SameSite cookie; no CSRF token. | Origin checks help but do not replace full CSRF design; reassess with real deployment and reverse proxy. |
| SEC-09 | Medium | Life event parser in `workflow.py` infers events from simple phrases; date defaults to today for relocation. | Human approval is required, but ambiguity could still cause wrong effective-dated records. Require explicit effective date and structured confirmation for sensitive changes. |
| SEC-10 | Medium | `README.md` earlier sections say no authentication, but later v4 section describes demo authentication. UI still calls reviewer 'not authenticated'. | Misleading documentation. Update docs and UI to distinguish demo login from production identity assurance. |

## What worked in the supplied tests
- Unauthenticated API requests rejected; login/logout, role restrictions on selected write routes, lockout, and session identity tests passed.
- Malformed request headers and foreign Host/Origin cases were rejected in supplied regression tests.
- Benefit cases require authority/evidence references for approval and preserve decision transitions in the local database.
- Life-event approval and some segregation-of-duties checks passed.

## Release decision
**Local fictional-data demo only. No pilot or commercial release.** SEC-01 through SEC-05 are release blockers. Passing automated tests is evidence for the cases tested, not proof of overall security. Align subsequent verification with OWASP ASVS 5.0 and WSTG, especially authorization, session management, and data protection.

## Next engineering test cycle
1. Add authenticated `created_by` to benefit cases and prohibit self-approval; add regression tests.
2. Enforce role-scoped read access to benefits, payroll, employees, and events; test every role against every endpoint.
3. Design tenant isolation before expanding to multiple employers.
4. Add explicit expected outcomes, HTTP latency tests, concurrency and persistence/commit measurements.
5. Seek external security and benefits-law review before real data.

## External testing references
- OWASP ASVS 5.0 session management: https://github.com/OWASP/ASVS/blob/master/5.0/en/0x16-V7-Session-Management.md
- OWASP WSTG authorization: https://owasp.github.io/www-project-web-security-testing-guide/latest/4-Web_Application_Security_Testing/05-Authorization/02-Bypassing_Authorization_Schema
