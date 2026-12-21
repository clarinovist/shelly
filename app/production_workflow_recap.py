"""Read-only production recap; exact per-unit/status sums across all filtered rows."""
import json
from decimal import Decimal

from . import production_workflow_store as store

ROLES = ('output', 'material', 'additional', 'afal')


def recap(c, status=None, start_day=None, end_day=None, shift_number=None, product_id=None, limit=25, offset=0):
    filters = dict(kind='production', status=status, start_day=start_day, end_day=end_day,
                   shift_number=shift_number, product_id=product_id)
    page = store.listing(c, **filters, limit=limit, offset=offset)
    page_days = {row['day'] for row in page['rows']}
    where, params = store.filter_sql(**filters)
    totals, days = {}, {}

    def add(target, key, role, quantity):
        bucket = target.setdefault(key, {r: Decimal(0) for r in ROLES} | {'afal_unknown': 0})
        if quantity is None:
            if role == 'afal':
                bucket['afal_unknown'] += 1
        else:
            bucket[role] += Decimal(quantity)

    for row in c.execute('SELECT day,status,payload FROM workflow_documents WHERE ' + where, params):
        if row['status'] == 'cancelled':
            continue
        payload = json.loads(row['payload'])
        measurements = [(line['unit'], line['role'], line['quantity']) for line in payload['lines']]
        if not any(role == 'afal' for _, role, _ in measurements):
            measurements.append(('kg', 'afal', payload.get('afal_kg')))
        for unit, role, quantity in measurements:
            add(totals, (row['status'], unit), role, quantity)
            if row['day'] in page_days:
                add(days, (row['day'], row['status'], unit), role, quantity)

    def values(bucket):
        return {key: format(value.normalize(), 'f') if isinstance(value, Decimal) else value for key, value in bucket.items()}

    return {**page,
            'totals': [{'status': status, 'unit': unit, **values(bucket)} for (status, unit), bucket in totals.items()],
            # Only visible dates, but each subtotal covers ALL matches on that date.
            'days': [{'day': day, 'status': status, 'unit': unit, **values(bucket)} for (day, status, unit), bucket in days.items()]}
