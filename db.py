"""Database connections for TicketTidy.

Local work uses a plain SQLite file, exactly like before. When the
two environment variables below are set (on Render), the app talks
to the Turso database over the network instead, with Turso's
official `libsql` Python client. Either way the code that uses the
connection sees the same thing: rows you can read by column name
or by position, `?` placeholders, executescript, commit, close
and lastrowid — so no query in the app has to change.

Environment variables (set them in the Render dashboard; never
put the token in the repo, in a file, or in a chat message):

- TURSO_DATABASE_URL — the database URL, like
  libsql://tickettidy-melanie-kennon.aws-us-east-1.turso.io
- TURSO_AUTH_TOKEN — a database token, Read & Write, never expiring.

If either one is missing, the app falls back to the local SQLite
file, so local development keeps working with nothing set.
"""

import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB_PATH = os.path.join(BASE_DIR, "helpdesk.db")


def turso_settings():
    """Return (url, token) when Turso is configured, else None."""
    url = os.environ.get("TURSO_DATABASE_URL", "").strip()
    token = os.environ.get("TURSO_AUTH_TOKEN", "").strip()
    if url and token:
        return url, token
    return None


def using_turso():
    """True when the app will talk to Turso instead of a local file."""
    return turso_settings() is not None


class Row(tuple):
    """A row that reads like sqlite3.Row: row["title"] or row[0].

    The libsql client returns plain tuples, so this wraps them to
    give the app the same by-name access it already uses.
    """

    def __new__(cls, values, columns):
        self = super().__new__(cls, tuple(values))
        self._columns = tuple(columns)
        return self

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                index = self._columns.index(key)
            except ValueError:
                raise IndexError("no such column: %r" % (key,))
            return super().__getitem__(index)
        return super().__getitem__(key)

    def keys(self):
        return list(self._columns)


class _Cursor:
    """Wraps a libsql cursor so it behaves like a sqlite3 cursor."""

    def __init__(self, cursor):
        self._cursor = cursor
        # Remember the column labels as they were when the query
        # ran; on a network connection they can drift by fetch time.
        self._description = cursor.description

    @property
    def description(self):
        return self._cursor.description

    @property
    def lastrowid(self):
        return getattr(self._cursor, "lastrowid", None)

    def _wrap(self, row):
        if row is None:
            return None
        columns = [
            d[0] for d in (self._description or self._cursor.description or [])
        ]
        return Row(row, columns)

    def fetchone(self):
        return self._wrap(self._cursor.fetchone())

    def fetchall(self):
        return [self._wrap(r) for r in self._cursor.fetchall()]

    def fetchmany(self, size=None):
        if size is None:
            rows = self._cursor.fetchmany()
        else:
            rows = self._cursor.fetchmany(size)
        return [self._wrap(r) for r in rows]

    def __iter__(self):
        return iter(self.fetchall())


class _Connection:
    """Wraps a libsql connection so it behaves like sqlite3."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=()):
        return _Cursor(self._conn.execute(sql, params))

    def executemany(self, sql, seq):
        return _Cursor(self._conn.executemany(sql, seq))

    def executescript(self, sql):
        self._conn.executescript(sql)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def connect(db_path=None):
    """Open a database connection.

    Turso when TURSO_DATABASE_URL and TURSO_AUTH_TOKEN are both set,
    otherwise a local SQLite file (db_path, or the default file next
    to this module). The path is ignored in Turso mode.
    """
    settings = turso_settings()
    if settings is not None:
        import libsql

        url, token = settings
        return _Connection(libsql.connect(database=url, auth_token=token))
    path = db_path or DEFAULT_DB_PATH
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn
