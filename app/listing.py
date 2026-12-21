"""Bounded read-only pages. SQL fragments are application-owned, values bound separately."""

def page_rows(c, table, where, params, order, limit, offset):
    total = c.execute(f'SELECT COUNT(*) FROM {table} WHERE {where}', params).fetchone()[0]
    offset = min(offset, ((total - 1) // limit) * limit) if total else 0
    rows = [dict(r) for r in c.execute(
        f'SELECT * FROM {table} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?',
        [*params, limit, offset])]
    return {'rows': rows, 'total': total, 'limit': limit, 'offset': offset}
