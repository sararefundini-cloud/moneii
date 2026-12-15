# Project HRIS | Agile delivery plan

**Cadence:** one-day iterations (not formal Scrum sprints). Each day: choose a small goal, implement, test, demo, record failures, review next priority. Weekly architecture and security checkpoint. Dates are deliberately uncommitted until the repository is established.

## Product goal
Security-first HR and payroll operations for small businesses, with explainable exceptions, reconciliation, and protected employee records. Current deliverable is a **local demonstration**, not a commercial HRIS.

## Definition of done
- Feature has written acceptance criteria and uses clearly identified synthetic or authorized data.
- Automated tests pass; failures and limitations are reported, not concealed.
- Unauthorized access and data-flow risks are considered; sensitive features are not released without appropriate controls.
- Demo is repeatable and instructions are updated.
- Code is committed after owner review; never commit secrets or real employee data.

## Day-by-day backlog (estimates, not promises)
| Day | Goal | Acceptance criteria | Status |
|---|---|---|---|
| 1 | Import Tableau findings and review queue | All 69 findings imported once; severity counts 26/34/9; search/filter and status notes persist | Built in starter |
| 2 | Integrity rules catalog | Each rule has ID, inputs, severity and test cases; no unreviewed automatic fixes | Planned |
| 3 | Employee master schema | Effective dates, manager/position references, validated employee changes | Planned |
| 4 | Identity and authorization | Real identity provider, least privilege, negative access tests | Planned |
| 5 | Durable audit design | Separate protected append-only event storage, tamper-evidence and retention plan | Planned |
| 6 | Payroll workweek model | Pay periods/workweeks, hourly/salary calculations, explicit rules version | Planned |
| 7 | Termination controls | Final-pay review flag, approved exceptions, no auto-recovery | Planned |
| 8 | Payroll approvals | Segregation of duties, no self-approval, idempotent finalization | Planned |
| 9 | Benefits reconciliation | Election vs deduction exceptions, policy and jurisdiction review | Planned |
| 10 | Evidence report | Reproducible performance/accuracy/security test report with known limitations | Planned |

## Release gates
- **Demo gate:** synthetic data only, local host, working tests, limitations documented.
- **Pilot gate:** threat model, authenticated access, tenant isolation, backup restore tests, security review, legal/privacy review.
- **Live payroll gate:** independently verified tax and wage rules, banking/payment integrations, compliance counsel, incident response, security audit and ongoing operations.

## Risks and mitigations
1. Payroll rules change and vary by jurisdiction: version rules and validate against authoritative sources before real use.
2. False positives in data-quality findings: human investigation and evidence before correction.
3. Sensitive records exposed: never use real records in the starter; production needs tenant isolation and access controls.
4. Overly broad scope: complete one vertical workflow before adding modules.
5. Misleading security claims: publish test evidence and explicitly label unimplemented controls.

## First owner review
Run the app; open Integrity Center; review a finding; simulate a terminated employee's payroll; inspect Event History; run the tests. Record defects and prioritize next iteration.


## Benefits Exception Compliance: prototype delivered
- [x] Track all requests, including denied and withdrawn, with case IDs.
- [x] Separate reported reasons from documented approval authority.
- [x] Block approval without authority and evidence references.
- [x] Preserve review transitions in a case-event history.
- [ ] Production authentication, role-based approval permissions and tamper-resistant audit storage.
- [ ] Legal review of plan-specific rules, special enrollment, cafeteria plan changes, appeals and retention.
- [ ] Integration with benefit elections and payroll (no automatic enrollment on approval).

## Version 5 staged implementation
1. Security hardening: **partially implemented** (benefits self-review blocked; narrower read roles). Remaining: tenant isolation, TLS/IdP, protected audit, complete access matrix.
2. Effective-dated employee master: **prototype implemented** with new history tab, validated insert and no same-date overwrite. Remaining: authoritative effective-date resolution, retroactive corrections, linkage to payroll/benefits, approvals.
3. Unified exception engine: **prototype implemented** with new tab and event history. Remaining: source synchronization, evidence attachments, permissions per case, deadlines and escalation, immutable retention.

## Free compensation reference integration (Version 7)
- [x] O*NET occupation reference import and job-description draft/approval backend.
- [x] BLS OEWS small-batch annual wage percentile import.
- [x] Normalized BLS MWE adapter with work-level labels.
- [x] Opt-in CareerOneStop API connector requiring external credentials.
- [x] UI for reference import, occupation search, draft job descriptions and wage browsing.
- [ ] Load and validate actual full public datasets; no real source rows have been imported in this release.
- [ ] Add secure bulk ingestion, scheduled updates, SOC mapping validation, and licensed-source review.
- [ ] Complete production security requirements before any real employee compensation data.
