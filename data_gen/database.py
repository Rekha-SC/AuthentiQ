"""
database.py — one safe way to open a SQLite database, used by every script.

Why not just sqlite3.connect()?
    A plain connection must be committed and closed by hand. If an error
    happens halfway, it can stay open and leave a half-written file.
    open_database() handles that for us:
      - everything succeeds -> changes are COMMITTED (saved), then closed
      - anything fails      -> changes are ROLLED BACK (undone), then closed
    So a database is never left half-built.
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def open_database(database_path: Path):
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row      # rows can be read by column name: row["name"]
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
    with open_database(database_path) as connection:
        first_row = connection.execute(sql_query, parameters).fetchone()
        return first_row[0] if first_row else None
