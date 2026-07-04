"""
MT5 connection module.

Two ways to get trades in:

1) LIVE (only works if this bot runs on the same Windows PC as your MT5
   terminal, with the `MetaTrader5` pip package installed and the terminal
   logged in). Use /mt5_sync_live.

2) FILE IMPORT (works anywhere, any OS): In MT5 -> Toolbox -> History tab ->
   right click -> "Report" -> Save as Report -> choose CSV. Then upload that
   file to Discord and run /mt5_import with the attachment. This is the
   recommended path for most users since Discord bots are usually hosted on
   a server/VPS, not your trading PC.
"""
import csv
import io
from datetime import datetime

import database as db

# Common column name variants across brokers/MT5 versions/languages.
COLUMN_MAP = {
    "ticket": ["ticket", "order", "position", "deal"],
    "symbol": ["symbol"],
    "side": ["type"],
    "volume": ["volume", "size", "lots"],
    "open_time": ["open time", "time"],
    "close_time": ["close time"],
    "open_price": ["open price", "price"],
    "close_price": ["close price", "price.1"],
    "sl": ["s/l", "sl"],
    "tp": ["t/p", "tp"],
    "commission": ["commission"],
    "swap": ["swap"],
    "profit": ["profit"],
}


def _find_col(headers, names):
    lower = [h.strip().lower() for h in headers]
    for n in names:
        if n in lower:
            return lower.index(n)
    return None


def parse_mt5_csv(file_bytes: bytes):
    """
    Parses an MT5 'History' report exported as CSV.
    Returns a list of trade dicts ready for insertion.
    Skips rows that don't look like closed deals (best-effort, since MT5
    report formats vary a lot between broker terminals).
    """
    text = file_bytes.decode("utf-8-sig", errors="ignore")
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        return []

    headers = rows[0]
    col_idx = {}
    for key, variants in COLUMN_MAP.items():
        col_idx[key] = _find_col(headers, variants)

    trades = []
    for row in rows[1:]:
        if not row or len(row) < 3:
            continue
        try:
            ticket = row[col_idx["ticket"]].strip() if col_idx["ticket"] is not None else None
            symbol = row[col_idx["symbol"]].strip() if col_idx["symbol"] is not None else None
            if not ticket or not symbol:
                continue
            side_raw = row[col_idx["side"]].strip().lower() if col_idx["side"] is not None else ""
            side = "BUY" if "buy" in side_raw else ("SELL" if "sell" in side_raw else side_raw.upper())

            def f(key):
                idx = col_idx.get(key)
                if idx is None or idx >= len(row) or row[idx].strip() == "":
                    return None
                try:
                    return float(row[idx].replace(" ", "").replace(",", ""))
                except ValueError:
                    return None

            trade = {
                "ticket": ticket,
                "symbol": symbol,
                "side": side,
                "volume": f("volume"),
                "open_time": row[col_idx["open_time"]].strip() if col_idx["open_time"] is not None else None,
                "close_time": row[col_idx["close_time"]].strip() if col_idx["close_time"] is not None else None,
                "open_price": f("open_price"),
                "close_price": f("close_price"),
                "sl": f("sl"),
                "tp": f("tp"),
                "commission": f("commission") or 0.0,
                "swap": f("swap") or 0.0,
                "profit": f("profit") or 0.0,
            }
            trades.append(trade)
        except (IndexError, ValueError):
            continue

    return trades


def save_trades(trades, discord_user_id=None):
    """Insert trades, skipping ones already stored (matched by ticket)."""
    conn = db.get_conn()
    inserted, skipped = 0, 0
    for t in trades:
        existing = conn.execute(
            "SELECT id FROM trades WHERE ticket=?", (t["ticket"],)
        ).fetchone()
        if existing:
            skipped += 1
            continue
        conn.execute(
            """INSERT INTO trades
            (ticket, symbol, side, volume, open_time, close_time, open_price,
             close_price, sl, tp, profit, commission, swap, journaled, source,
             discord_user_id, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0,'mt5_import',?,?)""",
            (
                t["ticket"], t["symbol"], t["side"], t["volume"], t["open_time"],
                t["close_time"], t["open_price"], t["close_price"], t["sl"], t["tp"],
                t["profit"], t["commission"], t["swap"], discord_user_id, db.now_iso(),
            ),
        )
        inserted += 1
    conn.commit()
    conn.close()
    return inserted, skipped


def try_live_sync():
    """
    Attempts a live pull via the official MetaTrader5 python package.
    Only works on Windows with the MT5 terminal installed & logged in on
    the SAME machine running this bot. Returns (ok, message_or_trades).
    """
    try:
        import MetaTrader5 as mt5
    except ImportError:
        return False, (
            "پکیج MetaTrader5 نصب نیست یا این سرور روی همان کامپیوتری که "
            "MT5 روی آن نصب است اجرا نمی‌شود. برای اتصال زنده، بات را روی "
            "همان ویندوزی که ترمینال MT5 باز است اجرا کن و دستور "
            "`pip install MetaTrader5` را بزن. در غیر این صورت از /mt5_import "
            "با فایل CSV خروجی History استفاده کن."
        )

    if not mt5.initialize():
        return False, f"اتصال به MT5 برقرار نشد: {mt5.last_error()}"

    deals = mt5.history_deals_get(datetime(2000, 1, 1), datetime.utcnow())
    mt5.shutdown()
    if deals is None:
        return False, "هیچ معامله‌ای در تاریخچه MT5 پیدا نشد."

    trades = []
    for d in deals:
        if d.entry != 1:  # 1 = DEAL_ENTRY_OUT (closing deal)
            continue
        trades.append({
            "ticket": str(d.ticket),
            "symbol": d.symbol,
            "side": "BUY" if d.type == 0 else "SELL",
            "volume": d.volume,
            "open_time": None,
            "close_time": datetime.utcfromtimestamp(d.time).isoformat(),
            "open_price": None,
            "close_price": d.price,
            "sl": None,
            "tp": None,
            "commission": d.commission,
            "swap": d.swap,
            "profit": d.profit,
        })
    return True, trades
