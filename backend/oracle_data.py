"""Oracle collection identity checks shared by sync and live entry reads."""


class OracleDataConflict(ValueError):
    pass


def unique_records(rows, keys, identity=None):
    """Offset pages may repeat rows while Oracle changes. Never double-upsert.

    Repeated observations of one identity collapse; different Oracle identities
    sharing a local key require reconciliation instead of an arbitrary winner.
    """
    unique = {}
    for original in rows:
        row = dict(original)
        key = tuple(str(row.get(field) or "").strip() for field in keys)
        if not all(key):
            raise OracleDataConflict("Oracle returned an incomplete identifier. Refresh master data or contact the integration administrator.")
        for field, value in zip(keys, key):
            if isinstance(row.get(field), str):
                row[field] = value
        previous = unique.get(key)
        if previous and identity and previous.get(identity) is not None and row.get(identity) is not None and str(previous[identity]) != str(row[identity]):
            raise OracleDataConflict(f"Oracle returned different identities for {' / '.join(key)}. The project/resource key must be reconciled before it can be used.")
        unique[key] = {**(previous or {}), **row}
    return list(unique.values())


def sync_issue(error):
    if isinstance(error, OracleDataConflict):
        return str(error)
    if getattr(error, 'response', None) is not None:
        status = error.response.status_code
        if status in (401, 403):
            return "Oracle access could not be verified. Sign in with an authorized Oracle account and retry the sync."
        return f"Oracle could not complete this sync (HTTP {status}). Retry after checking Oracle availability."
    return "Master data could not be refreshed. Your saved data was preserved; retry the sync or ask the integration administrator to review its server log."
