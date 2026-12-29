"""
database.py — one safe way to open a SQLite database, used by every script.

open_database():
    everything succeeds -> changes are COMMITTED (saved), then closed
    anything fails      -> changes are ROLLED BACK (undone), then closed
    So a database is never left half-built.

insert_rows():
    Writes a list of dicts to a table. The SQL is built from the dict keys,
    so no INSERT statement has to be typed out by hand for every table.
    With conflict_columns it becomes an "upsert": an existing row is updated
    instead of duplicated, so every step is safe to run again.
"""
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


@contextmanager
def open_database(database_path: Path):
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row             # rows can be read by column name: row["name"]
    connection.execute("PRAGMA foreign_keys = ON")   # SQLite only enforces REFERENCES when asked to
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def fetch_all(database_path: Path, sql_query: str, parameters: tuple = ()) -> list[sqlite3.Row]:
    """Run a read-only query and return every row."""
    with open_database(database_path) as connection:
        return connection.execute(sql_query, parameters).fetchall()


def fetch_value(database_path: Path, sql_query: str, parameters: tuple = ()):
    """Run a query that returns one value (e.g. a COUNT) and return it."""
    rows = fetch_all(database_path, sql_query, parameters)
    return rows[0][0] if rows else None


def insert_rows(connection, table_name: str, rows: list[dict], conflict_columns: tuple[str, ...] = ()) -> None:
    """Insert all rows in one batch. Table and column names come from our own code, never
    from user input; the VALUES are passed as :named parameters, so this is safe from SQL injection."""
    if not rows:
        return
    column_names = list(rows[0])
    insert_sql = (f"INSERT INTO {table_name} ({', '.join(column_names)}) "
                  f"VALUES ({', '.join(':' + column_name for column_name in column_names)})")
    if conflict_columns:
        update_assignments = ", ".join(f"{column_name} = excluded.{column_name}"
                                       for column_name in column_names if column_name not in conflict_columns)
        insert_sql += f" ON CONFLICT ({', '.join(conflict_columns)}) DO UPDATE SET {update_assignments}"
    connection.executemany(insert_sql, rows)


def in_memory_copy(database_path: Path) -> sqlite3.Connection:
    """A private copy of a database held in memory, for checks that must not touch real data.
    sqlite3's backup() copies the whole database in one call."""
    memory_connection = sqlite3.connect(":memory:")
    # closing() really CLOSES the file. A plain "with sqlite3.connect(...)" only commits and leaves
    # the file open, which Windows then refuses to delete or move ("used by another process").
    with closing(sqlite3.connect(database_path)) as disk_connection:
        disk_connection.backup(memory_connection)
    memory_connection.row_factory = sqlite3.Row
    memory_connection.execute("PRAGMA foreign_keys = ON")
    return memory_connection
