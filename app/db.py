"""One small adapter over SQLite and Postgres.

Use `with tx() as db:` for every unit of work: it commits on success and rolls
back on any exception. SQL is written with `?` and translated for Postgres.
"""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from . import config

IS_POSTGRES = config.DATABASE_URL.startswith(("postgres://", "postgresql://"))
_pool = None


class Database:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql: str, params: tuple = ()):
        return self._conn.execute(sql.replace("?", "%s") if IS_POSTGRES else sql, params)

    def lock_user(self, user_id: str) -> None:
        """Serialise cart and order changes per user. SQLite already locks the whole database."""
        if IS_POSTGRES:
            self.execute("SELECT id FROM users WHERE id=? FOR UPDATE", (user_id,))

    def one(self, sql: str, params: tuple = ()) -> dict | None:
        row = self.execute(sql, params).fetchone()
        return dict(row) if row else None

    def all(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(r) for r in self.execute(sql, params).fetchall()]


def _postgres_pool():
    global _pool
    if _pool is None:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        # check= replaces connections that a serverless Postgres closed while idle.
        _pool = ConnectionPool(
            config.DATABASE_URL, min_size=1, max_size=8, open=True,
            check=ConnectionPool.check_connection, kwargs={"row_factory": dict_row},
        )
    return _pool


@contextmanager
def tx():
    if IS_POSTGRES:
        with _postgres_pool().connection() as conn:
            yield Database(conn)
        return
    conn = sqlite3.connect(config.DATABASE_URL.removeprefix("sqlite:///"), timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    # IMMEDIATE takes the write lock up front, so check-then-write is race free.
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield Database(conn)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init() -> None:
    """Create tables and load the dataset once."""
    schema = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    schema = "\n".join(line.split("--")[0] for line in schema.splitlines())
    with tx() as db:
        for statement in filter(str.strip, schema.split(";")):
            db.execute(statement)
        if db.one("SELECT COUNT(*) AS n FROM dishes")["n"] == 0:
            _seed(db)


def _seed(db: Database) -> None:
    load = lambda name: json.loads((config.ROOT / "data" / name).read_text(encoding="utf-8"))
    for r in load("restaurants.json"):
        expected = f"{r['cuisine']} favourites in {r['city']}, cooked fresh."
        db.execute(
            "INSERT INTO restaurants VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (r["id"], r["name"], r["city"], r["cuisine"], r["description"],
             int(r["description"].strip() != expected), r["lat"], r["lng"], r["rating"],
             r["open_hours"], int(r["is_open"]), r["price_band"]))
    rows = [(d["id"], d["restaurant_id"], d["name"], d["veg_type"], int(d["jain_friendly"]),
             d["spice_level"], ",".join(d["allergens"]), d["price"], d["prep_minutes"], d["rating"])
            for d in load("dishes.json")]
    # Batches keep first boot fast when the database is across a network.
    for i in range(0, len(rows), 250):
        batch = rows[i:i + 250]
        db.execute("INSERT INTO dishes VALUES " + ",".join(["(?,?,?,?,?,?,?,?,?,?)"] * len(batch)),
                   tuple(v for row in batch for v in row))
