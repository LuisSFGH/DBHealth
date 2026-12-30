"""Query results as dictionaries."""


def fetch(conn, statement: str, parameters: dict | None = None) -> list[dict]:
    with conn.cursor() as cursor:
        cursor.execute(statement, parameters or {})
        names = [column[0].lower() for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor]
