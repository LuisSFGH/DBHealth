PASSWORD = "Only_for_tests_1"


def execute(conn, statement, parameters=None):
    with conn.cursor() as cursor:
        cursor.execute(statement, parameters or {})
        return cursor.fetchall() if cursor.description else None
