"""Connect approved relocations to tenant-scoped mutations and list activity."""
import hashlib
import json

import command_queue
import workflow


def states(db):
    return {employee['id']: employee for employee in workflow.employees(db)}


def record_hire(db, request_id, actor, tenant_id):
    request = db.execute(
        'SELECT * FROM requests WHERE id = ?', (request_id,)
    ).fetchone()
    if request['kind'] != 'hire' or request['status'] != 'Approved':
        return

    params = json.loads(request['params'])
    scope = hashlib.sha256(tenant_id.encode('utf-8')).hexdigest()[:16]
    person_id = f"person_{scope}_hire_{request_id}"
    result = command_queue.submit_canonical(
        db,
        {
            'operation_id': f'activity-hire-{scope}-{request_id}',
            'op': 'hire_employee',
            'effective_from': params['date'],
            'payload': {
                'person_id': person_id,
                'legal_name': params['legal_name'],
                'reason_code': params['reason_code'],
            },
        },
        actor_id=actor,
        tenant_id=tenant_id,
        role='hr_staff',
    )
    if result['status'] not in ('applied', 'duplicate'):
        raise ValueError(
            result.get('error') or f"Change was not applied: {result['status']}"
        )


def record_relocation(db, request_id, actor, tenant_id, before):
    request = db.execute(
        'SELECT * FROM requests WHERE id = ?', (request_id,)
    ).fetchone()
    if request['kind'] != 'relocation' or request['status'] != 'Approved':
        return

    employee = before[request['employee_id']]
    params = json.loads(request['params'])
    scope = hashlib.sha256(tenant_id.encode('utf-8')).hexdigest()[:16]
    person_id = f"person_{scope}_{request['employee_id']}"

    def submit(operation_id, op, effective_from, payload):
        result = command_queue.submit_canonical(
            db,
            {
                'operation_id': operation_id,
                'op': op,
                'effective_from': effective_from,
                'payload': payload,
            },
            actor_id=actor,
            tenant_id=tenant_id,
            role='hr_staff',
        )
        if result['status'] not in ('applied', 'duplicate'):
            raise ValueError(
                result.get('error') or f"Change was not applied: {result['status']}"
            )

    if not db.execute(
        'SELECT 1 FROM persons WHERE tenant_id = ? AND person_id = ?',
        (tenant_id, person_id),
    ).fetchone():
        submit(
            f'activity-link-{scope}-{request["employee_id"]}',
            'hire_employee',
            '2000-01-01',
            {
                'person_id': person_id,
                'legal_name': employee['name'],
                'state': employee['work_state'],
            },
        )

    submit(
        f'activity-relocation-{scope}-{request_id}',
        'update_work_location',
        params.get('date') or request['decided_at'][:10],
        {'person_id': person_id, 'state': params['state']},
    )


def record_termination(db, request_id, actor, tenant_id, before):
    request = db.execute(
        'SELECT * FROM requests WHERE id = ?', (request_id,)
    ).fetchone()
    if request['kind'] != 'termination' or request['status'] != 'Approved':
        return

    employee = before[request['employee_id']]
    params = json.loads(request['params'])
    scope = hashlib.sha256(tenant_id.encode('utf-8')).hexdigest()[:16]
    person_id = f"person_{scope}_{request['employee_id']}"

    def submit(operation_id, op, effective_from, payload):
        result = command_queue.submit_canonical(
            db,
            {
                'operation_id': operation_id,
                'op': op,
                'effective_from': effective_from,
                'payload': payload,
            },
            actor_id=actor,
            tenant_id=tenant_id,
            role='hr_staff',
        )
        if result['status'] not in ('applied', 'duplicate'):
            raise ValueError(
                result.get('error') or f"Change was not applied: {result['status']}"
            )

    if not db.execute(
        'SELECT 1 FROM persons WHERE tenant_id = ? AND person_id = ?',
        (tenant_id, person_id),
    ).fetchone():
        submit(
            f'activity-link-{scope}-{request["employee_id"]}',
            'hire_employee',
            '2000-01-01',
            {
                'person_id': person_id,
                'legal_name': employee['name'],
                'state': employee['work_state'],
            },
        )

    submit(
        f'activity-termination-{scope}-{request_id}',
        'terminate_employee',
        params['date'],
        {'person_id': person_id, 'reason_code': params['reason_code']},
    )


def record_compensation_change(db, request_id, actor, tenant_id, before):
    request = db.execute(
        'SELECT * FROM requests WHERE id = ?', (request_id,)
    ).fetchone()
    if request['kind'] != 'pay_change' or request['status'] != 'Approved':
        return

    employee = before[request['employee_id']]
    params = json.loads(request['params'])
    scope = hashlib.sha256(tenant_id.encode('utf-8')).hexdigest()[:16]
    person_id = f"person_{scope}_{request['employee_id']}"
    frequency = 'annual' if params['pay_type'] == 'salary' else 'hourly'

    def submit(operation_id, op, effective_from, payload):
        result = command_queue.submit_canonical(
            db,
            {
                'operation_id': operation_id,
                'op': op,
                'effective_from': effective_from,
                'payload': payload,
            },
            actor_id=actor,
            tenant_id=tenant_id,
            role='hr_staff',
        )
        if result['status'] not in ('applied', 'duplicate'):
            raise ValueError(
                result.get('error') or f"Change was not applied: {result['status']}"
            )

    if not db.execute(
        'SELECT 1 FROM persons WHERE tenant_id = ? AND person_id = ?',
        (tenant_id, person_id),
    ).fetchone():
        submit(
            f'activity-link-{scope}-{request["employee_id"]}',
            'hire_employee',
            '2000-01-01',
            {
                'person_id': person_id,
                'legal_name': employee['name'],
                'state': employee['work_state'],
                'pay_type': employee['pay_type'],
                'rate': employee['rate'],
                'frequency': frequency,
            },
        )

    submit(
        f'activity-compensation-{scope}-{request_id}',
        'update_compensation',
        params['date'],
        {
            'person_id': person_id,
            'pay_type': params['pay_type'],
            'frequency': frequency,
            'old_rate': params['old_rate'],
            'rate': params['new_rate'],
            'reason_code': params['reason_code'],
        },
    )


def listing(db, tenant_id):
    return [
        dict(row) for row in db.execute(
            '''
            SELECT p.legal_name AS name, old.state AS before, new.state AS after,
                   new.effective_from AS effective, new.recorded_by AS by,
                   new.recorded_at AS at
            FROM work_locations_v2 new
            JOIN work_locations_v2 old
              ON old.tenant_id = new.tenant_id
             AND old.person_id = new.person_id
             AND old.effective_to = new.effective_from
             AND old.location_id != new.location_id
            JOIN persons p
              ON p.tenant_id = new.tenant_id
             AND p.person_id = new.person_id
            WHERE new.tenant_id = ?
            ORDER BY new.recorded_at DESC
            LIMIT 100
            ''',
            (tenant_id,),
        )
    ]
