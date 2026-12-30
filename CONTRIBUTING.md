# Contributing to DBHealth

DBHealth welcomes improvements to database diagnostics, reporting, tests and documentation.

## Development setup

Use Python 3.11 or later and install PostgreSQL server binaries and contrib extensions. The integration tests start disposable local PostgreSQL instances; run them as a non-root user. CI tests PostgreSQL 14 to 18.

```bash
git clone https://github.com/LuisSFGH/DBHealth.git
cd DBHealth
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest
```

The tests use `pg_config --bindir` to locate server binaries. Set `PG_BINDIR` when testing a specific installation. The Oracle tests are skipped unless you [name a disposable database](docs/oracle.md#run-the-tests). Never point the test fixtures at production databases.

## Submit changes

1. Open an issue describing the problem or intended behavior when useful.
2. Create a focused branch from `main`.
3. Add regression or integration tests for changed behavior and update the README or changelog when appropriate.
4. Run the test suite locally, then open a pull request with the motivation, validation results and any limitations.
5. Keep unrelated formatting and changes out of the same pull request.

## Engineering guidelines

- Preserve read-only monitoring behavior. Never automatically execute maintenance, DDL or remediation.
- Use parameterized SQL and safely quoted identifiers; avoid relying on a user-controlled search path.
- Prefer least-privilege monitoring access, bounded waits and explicit handling of missing data and unsupported capabilities.
- Do not label missing measurements as healthy. Maintain accurate coverage, severity and exit codes.
- Distinguish observations, estimates and historical data; describe assumptions and operational costs.
- Keep database-specific logic under the engine package and reusable report/finding logic in the core package.
- Do not expose secrets or sensitive SQL text by default. Use synthetic examples and redact logs, server information and credentials before sharing.
- Document backwards-incompatible changes to CLI options, exit codes and report schemas.

## Reporting bugs

Include the DBHealth, Python and database versions, expected behavior, actual behavior, and a minimal reproduction using non-sensitive test data. Avoid posting credentials, connection strings or production SQL. For security-sensitive issues, do not publish exploit details or private data in a public issue; use a private reporting channel if the repository offers one.
