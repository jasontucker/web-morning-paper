import json
import sqlite3
import threading
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS feeds(
  id INTEGER PRIMARY KEY, url TEXT UNIQUE NOT NULL, title TEXT NOT NULL, site TEXT DEFAULT '',
  category TEXT DEFAULT '', kind TEXT NOT NULL DEFAULT 'rss', enabled INTEGER DEFAULT 1,
  errors INTEGER DEFAULT 0, last_error TEXT DEFAULT '', last_ok TEXT, etag TEXT, modified TEXT);
CREATE TABLE IF NOT EXISTS items(
  id TEXT PRIMARY KEY, feed_id INTEGER REFERENCES feeds(id) ON DELETE CASCADE, url TEXT DEFAULT '',
  title TEXT NOT NULL, summary TEXT DEFAULT '', published TEXT NOT NULL, seen TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS items_pub ON items(published);
CREATE TABLE IF NOT EXISTS articles(
  id TEXT PRIMARY KEY, url TEXT UNIQUE NOT NULL, title TEXT NOT NULL, domain TEXT, published TEXT,
  saved TEXT, image INTEGER DEFAULT 0, photo REAL DEFAULT 0, html TEXT, excerpt TEXT, words INTEGER DEFAULT 0,
  partial INTEGER DEFAULT 0, category TEXT DEFAULT '', feed TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS editions(date TEXT PRIMARY KEY, number INTEGER, built TEXT, mode TEXT, note TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS ran(article_id TEXT PRIMARY KEY, date TEXT);
CREATE TABLE IF NOT EXISTS votes(article_id TEXT PRIMARY KEY, vote INTEGER, at TEXT, feed TEXT, category TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS queue(url TEXT PRIMARY KEY, at TEXT, status TEXT DEFAULT 'waiting', reason TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS pins(url TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS signals(source TEXT, kind TEXT, name TEXT, strength REAL DEFAULT 1, date TEXT, why TEXT,
  PRIMARY KEY(source, kind, name));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, started TEXT, finished TEXT, status TEXT, log TEXT);
"""
_lock = threading.RLock()
_conns = {}


def conn():
    path = str(config.DATA_DIR / "newspaper.sqlite")
    with _lock:
        if path not in _conns:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.executescript(SCHEMA)
            for table, col, kind in (("items", "content", "TEXT DEFAULT ''"), ("items", "image", "TEXT DEFAULT ''"),
                                     ("feeds", "favorite", "INTEGER DEFAULT 0"), ("feeds", "rank", "INTEGER DEFAULT 0")):
                if col not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
            _conns[path] = c
        return _conns[path]


def q(sql, *args):
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]


def one(sql, *args):
    rows = q(sql, *args)
    return rows[0] if rows else None


def run(sql, *args):
    with _lock:
        return conn().execute(sql, args)


@contextmanager
def tx():
    with _lock:
        c = conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise


def setting(key):
    r = one("SELECT value FROM settings WHERE key=?", key)
    return json.loads(r["value"]) if r else config.DEFAULTS.get(key)


def settings():
    return {k: setting(k) for k in config.DEFAULTS}


def put_setting(key, value):
    run("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, json.dumps(value))
