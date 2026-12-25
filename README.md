# Moneii

**An HRIS data-control engine for high-risk workforce changes.**

Moneii focuses on the integrity checks that should happen before HR events change employee state—not on being another broad CRUD suite. Its canonical mutation path applies tenant, job-description, level-fit, and leave/termination controls, then records effective-dated state and audit context.

This is a local Python/SQLite prototype built and tested with fictional data. It is not a production HRIS, payroll system, or source of legal or employment advice.

## Why I Built This

Anonymized enterprise HRIS failure patterns point to a gap between recording an HR change and checking whether it is safe to apply:

- **Stale-JD rubber-stamping:** hires or pay changes proceed against a job description that is missing, inactive, incomplete, or—where the pay-change gate applies—over a year out of review.
- **Promotion-backfill level mismatch:** promotion history is backfilled without a reviewed source event or a job level that matches the hire level.
- **Role evolution without baseline corruption:** responsibilities change over time, but the original job description still needs to remain intact as a reference point.
- **Leave/termination collisions:** a termination date overlaps scheduled leave, creating a risk of wage clawbacks and downstream correction work.

These are anonymized problem patterns represented with synthetic test data, not claims about any named employer. Moneii makes the relevant checks explicit in the write path and requires a reason when a supported override is used.

## Write-Path Overview

```mermaid
flowchart LR
    A["HR Event Request"] --> B["mutations.py Preflight"]
    B --> C["Tenant, Leave & JD Gates"]
    C -->|Policy violation| D["Blocked<br/>Structured Error + Policy Reason"]
    C -->|Checks pass or documented override| E["Passed / Overridden<br/>Versioned State + Audit Log"]
```

## Write-Path Control Matrix

| Control | What the write path checks | Result |
|---|---|---|
| Tenant Isolation | Canonical mutations scope records and audit events to the tenant from the authenticated session. | Cross-tenant reads or writes are rejected. |
| JD Staleness Gate (`JD_REVIEW_REQUIRED`) | Relevant writes need a matching, active, complete JD review. Compensation changes also require the review to be no more than 365 days old. | Missing or invalid reviews block the write with a policy code and reason. |
| Backfill Gate (`JD_REVIEW_REQUIRED`) | A promotion backfill must have a reviewed `source_event`; when supplied, it must match the request. | An unreviewed or mismatched backfill is blocked. |
| Level-Fit Gate (`JD_LEVEL_MISMATCH`) | On hires that provide both values, the requested hire level must match the reviewed job level. | A mismatch is blocked rather than silently accepted. |
| Role-Evolution Versioning | A change to a reviewed role snapshot creates a new evolution version instead of rewriting the baseline job description. | The baseline remains available alongside the versioned evolution history. |
| Leave/Termination Conflict | Termination checks for scheduled, upcoming, or active leave that ends on or after the effective termination date. | The termination is blocked unless an explicit override includes a reason. |

Supported overrides do not erase the policy finding: the reason and overridden checks or conflicts are included in the resulting mutation and its audit context.

## Typical HR CRUD Suite vs. Moneii

This is a contrast in product focus, not a feature-by-feature claim about every HRIS vendor.

| Dimension | Typical CRUD-first HR suite | Moneii |
|---|---|---|
| Focus | Broad employee-record workflows and data entry. | Controls around whether high-risk HR changes should be applied. |
| Stale JD protection | Often depends on process reminders or manual review. | Checks review status and, for compensation changes, review age before applying relevant writes. |
| Level-mismatch checks | May store levels without comparing them at the write boundary. | Compares provided hire and reviewed job levels; blocks mismatches. |
| Role evolution | Editing a current record can obscure what changed over time. | Preserves the baseline JD and records role-evolution versions. |
| Leave/termination collisions | Separate workflows may leave overlaps for follow-up. | Checks applicable leave before termination and requires a reasoned override to proceed. |
| Audit proof | General activity history may show edits without policy context. | Records mutation and override context alongside versioned state. The local SQLite audit log is editable and is not tamper-proof. |

## Run Locally

Requires Python 3.12 or newer.

```bash
python app.py
```

Open <http://127.0.0.1:8765> and use a demo account. On first run, demo passwords are printed in the terminal. The application uses fictional data only; deleting `data/demo.sqlite3` resets the local demo.

## Tests

```bash
python -m unittest discover -s tests -v
```

**Current result: 101 tests passing.**

## Roadmap

1. **Data Integrity Center UI** — make control findings and blocked writes easier to triage.
2. **Employee Timeline & Diff View** — inspect effective-dated changes and compare versions.
3. **CSV Migration Preflight** — surface data-quality and policy issues before importing records.

## Prototype Boundaries

Moneii is not production-ready. Tenant isolation is implemented for canonical mutations, while legacy workflows and records are not fully tenant-scoped. Authentication and the SQLite audit log are demo-grade; the audit log is not externally protected or tamper-proof. Payroll and benefits features are illustrative and do not determine pay, eligibility, or legal compliance.
