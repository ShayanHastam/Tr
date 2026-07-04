"""
Database layer for the Trading OS Discord bot.
Uses SQLite (file: data/trading.db). Simple, dependency-free, and
directly connectable from Power BI (via the built-in SQLite ODBC driver)
or exportable to Excel/CSV with /export.
"""
import sqlite3
import os
import json
from datetime import datetime

DB_PATH = os.path.join(os.path.dirname(__file__), "data", "trading.db")


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_conn()
    c = conn.cursor()

    c.executescript("""
    CREATE TABLE IF NOT EXISTS trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket TEXT UNIQUE,
        symbol TEXT,
        side TEXT,               -- BUY / SELL
        volume REAL,
        open_time TEXT,          -- ISO8601
        close_time TEXT,         -- ISO8601
        open_price REAL,
        close_price REAL,
        sl REAL,
        tp REAL,
        profit REAL,
        commission REAL,
        swap REAL,
        rr REAL,
        journaled INTEGER DEFAULT 0,
        source TEXT DEFAULT 'mt5_import',
        discord_user_id TEXT,
        created_at TEXT
    );

    CREATE TABLE IF NOT EXISTS journal (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trade_id INTEGER NOT NULL,
        entry_reason TEXT,
        exit_reason TEXT,
        setup TEXT,
        setup_quality INTEGER,     -- 1-10
        discipline INTEGER,        -- 1-10
        execution INTEGER,         -- 1-10
        followed_plan INTEGER,     -- 0/1
        stress INTEGER,            -- 1-10
        confidence INTEGER,        -- 1-10
        fomo INTEGER,              -- 0/1
        revenge INTEGER,           -- 0/1
        overtrading INTEGER,       -- 0/1
        patience INTEGER,          -- 0/1 (waited for setup)
        notes TEXT,
        created_at TEXT,
        FOREIGN KEY (trade_id) REFERENCES trades(id)
    );

    CREATE TABLE IF NOT EXISTS tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trade_id INTEGER NOT NULL,
        tag TEXT NOT NULL,
        FOREIGN KEY (trade_id) REFERENCES trades(id)
    );

    CREATE TABLE IF NOT EXISTS screenshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trade_id INTEGER NOT NULL,
        stage TEXT,     -- before / during / after
        url TEXT,
        created_at TEXT,
        FOREIGN KEY (trade_id) REFERENCES trades(id)
    );

    CREATE TABLE IF NOT EXISTS backtests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trade_date TEXT,
        symbol TEXT,
        setup TEXT,
        result TEXT,      -- WIN / LOSS / BE
        rr REAL,
        screenshot_url TEXT,
        notes TEXT,
        discord_user_id TEXT,
        created_at TEXT
    );

    CREATE TABLE IF NOT EXISTS notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content TEXT,
        category TEXT,     -- rule / mistake / lesson / experience
        discord_user_id TEXT,
        created_at TEXT
    );

    CREATE TABLE IF NOT EXISTS checklist_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trade_id INTEGER,
        answers_json TEXT,
        approved INTEGER,
        discord_user_id TEXT,
        created_at TEXT
    );

    CREATE TABLE IF NOT EXISTS news_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT,
        currency TEXT,
        impact TEXT,        -- HIGH / MEDIUM / LOW
        event_time TEXT,    -- ISO8601 UTC
        reminded_60 INTEGER DEFAULT 0,
        reminded_30 INTEGER DEFAULT 0,
        reminded_15 INTEGER DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    );
    """)
    conn.commit()
    conn.close()


# ---------- settings helpers ----------
def set_setting(key, value):
    conn = get_conn()
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )
    conn.commit()
    conn.close()


def get_setting(key, default=None):
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def now_iso():
    return datetime.utcnow().isoformat()
