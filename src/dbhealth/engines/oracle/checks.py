"""The Oracle checks and what the login needs for each. Needs no driver."""

from dbhealth.engines.oracle import indexes, queries, recovery, tablespaces

_MODULES = {
    "queries": queries,
    "indexes": indexes,
    "tablespaces": tablespaces,
    "recovery": recovery,
}
CHECKS = {name: module.check for name, module in _MODULES.items()}
VIEWS = {name: module.VIEWS for name, module in _MODULES.items()}


def grants(check: str, login: str) -> str:
    """Generate SQL for the canonical SESSION_USER, preserving identifier case."""
    quoted = '"' + login.replace('"', '""') + '"'
    return " ".join(f"GRANT SELECT ON {view} TO {quoted};" for view in VIEWS[check])
