# Moneii Architecture (Canonical Mutation Layer)

**Status:** Additive layer on top of the existing local demo.  
**Schema version:** 1.0  
**Not production-ready.** Single-tenant, local SQLite, no TLS, no multi-entity rules engine.

---

## 1. Goals

- One immutable `person_id` across hire → leave → terminate → rehire
- All pay/job/placement records are **effective-dated**
- Every state change goes through a single **command handler**
- **Idempotent** mutations via unique `operation_id`
- **Append-only** structured audit log (enforced by SQLite triggers)
- Dependency buffering for out-of-order imports
- Org graph with cycle prevention
- Slow-path reconciliation for data integrity checks

---

## 2. Architecture Diagram

```
Input (API / CSV / future webhook)
        │
        ▼
┌───────────────────────┐
│  Validation + RBAC    │  schema.command_from_dict + role check
└───────────┬───────────┘
            │
            ▼
┌───────────────────────┐
│  Command Queue        │  command_queue.submit()
│  - Idempotency claim  │  applied_operations (UNIQUE)
│  - Dependency buffer  │  pending_commands
└───────────┬───────────┘
            │
            ▼
┌───────────────────────┐
│  Mutation Handlers    │  mutations.apply_mutation()
│  hire / terminate /   │  effective-dated writes
│  compensation / ...   │
└───────────┬───────────┘
            │
            ├──────────────────────────────┐
            ▼                              ▼
┌───────────────────────┐    ┌───────────────────────┐
│  Effective-dated      │    │  Append-only Audit    │
│  Store                │    │  audit_events +       │
│  persons, employments │    │  applied_operations   │
│  compensations, ...   │    │  (triggers block      │
└───────────┬───────────┘    │   UPDATE/DELETE)      │
            │                └───────────────────────┘
            ▼
┌───────────────────────┐
│  Outbound readiness   │  (future) payroll / benefits CDC payloads
└───────────────────────┘

Slow path (on demand / scheduled):
        reconciliation.run_reconciliation()
        → overlapping dates, orphans, open versions after termination
```

---

## 3. Canonical Entities

| Entity | Key | Effective-dated? | Notes |
|--------|-----|------------------|-------|
| Person | `person_id` | No | Immutable identity |
| Employment | `employment_id` | Yes | Status, hire/term dates |
| Position | `position_id` | No | Job definition |
| Placement | `placement_id` | Yes | Job + org + manager |
| OrgUnit | `org_unit_id` | No | Cost center / dept |
| Compensation | `compensation_id` | Yes | Rate, pay type |
| WorkLocation | `location_id` | Yes | Tax jurisdiction |
| BenefitEnrollment | `enrollment_id` | Yes | Plan + coverage |

All versioned records carry: `effective_from`, `effective_to` (nullable = open), `recorded_at`, `recorded_by`.

---

## 4. Mutation Protocol

Every change is a `MutationCommand`:

```json
{
  "operation_id": "op_demo_term_001",
  "op": "terminate_employee",
  "actor_id": "hr_staff_1",
  "effective_from": "2026-03-14",
  "payload": {
    "person_id": "person_xxxxxxxxxxxx",
    "reason_code": "voluntary_resignation",
    "notes": "Final day"
  }
}
```

Supported ops (v1): `hire_employee`, `terminate_employee`, `update_compensation`, `update_work_location`.  
Others are defined in the enum and return “not yet implemented”.

Compensation updates require an effective date and reason code. Audit details include the old and new pay rates; a caller must supply `old_rate` if there is no current compensation version to compare.

Approved hires entered in Life Events use the same checkpoint, with the authenticated tenant, effective date, and reason code included in the mutation and audit event.

### Idempotency

1. Optimistic check: `applied_operations` lookup
2. Hard claim: `INSERT` into `applied_operations` (PRIMARY KEY)
3. On `IntegrityError` → treat as duplicate
4. Claim + mutation + audit happen in the **same transaction**

### Dependency Buffer

If `terminate` / `update_compensation` / etc. references a `person_id` that does not exist yet, the command is stored in `pending_commands` and automatically flushed when a matching `hire_employee` succeeds.

---

## 5. Audit Log

- Table: `audit_events`
- Registry: `applied_operations` (unique `operation_id`)
- Triggers block `UPDATE` and `DELETE` on both tables
- Each event stores optional `before` / `after` JSON snapshots

---

## 6. Org Graph

- Reporting lines live on `placements.reports_to_person_id`
- `org_graph.validate_reports_to()` rejects self-reports and cycles
- Historical queries supported via `as_of` date

---

## 7. API Surface (new)

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/api/mutations` | Submit a mutation command |
| GET  | `/api/mutations/pending` | List buffered commands |
| GET  | `/api/mutations/audit` | Recent structured audit events |
| GET  | `/api/mutations/reconcile` | Run reconciliation report |

All require authentication. Mutation writes require `hr_staff` or `admin`.

---

## 8. Performance Benchmarks (targets)

Measured on local SQLite, single process. Not production numbers.

| Scenario | Target |
|----------|--------|
| Single mutation (hire / terminate) | < 15 ms |
| 50 sequential hires | < 1 s |
| 200 sequential compensation updates | < 3 s |
| Org snapshot 1,000 people | < 100 ms |
| Full reconciliation 1,000 people | < 500 ms |

Run the verification tests to confirm basic correctness; formal timing is left for later instrumentation.

---

## 9. Explicit Trade-offs & Limitations

| Area | Current state |
|------|---------------|
| Tenancy | Single-company demo only |
| Security | Local loopback, basic session cookies, no TLS/MFA |
| Payroll engine | Simulation only — no tax, no statutory deductions |
| Multi-jurisdiction | State field exists; no rules engine |
| Legacy coexistence | Old `employees` table still used by existing UI |
| Wiring | New layer is additive; most UI paths still use direct SQL |
| Append-only strength | Triggers stop SQL UPDATE/DELETE; raw file access can still bypass |
| Scale | Not designed for concurrent multi-writer production load |

---

## 10. File Map

| File | Role |
|------|------|
| `schema.py` | Entities, enums, command envelope |
| `audit_log.py` | Append-only events + operation registry |
| `mutations.py` | Effective-dated apply handlers |
| `command_queue.py` | Single authority, buffer, RBAC, idempotency |
| `org_graph.py` | Reporting lines + cycle detection |
| `reconciliation.py` | Slow-path integrity checks |
| `test_mutations.py` | Verification suite for the new layer |

---

## 11. Migration Stance

The canonical model runs **alongside** the existing demo tables.  
Existing UI and workflows are preserved.  
New code should prefer the command queue for any new state changes.  
A future pass can bridge legacy `employees` rows into `persons` / `employments`.
