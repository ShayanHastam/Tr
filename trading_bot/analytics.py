"""
Analytics engine: pure functions that turn rows of trades (+journal) into
the stats shown by /stats, /setup, /review, /tags.
"""
from collections import defaultdict
from datetime import datetime
import database as db


def _parse_dt(s):
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y.%m.%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def fetch_trades(where="", params=()):
    conn = db.get_conn()
    q = "SELECT * FROM trades" + (f" WHERE {where}" if where else "")
    rows = conn.execute(q, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def fetch_journal_for(trade_id):
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM journal WHERE trade_id=? ORDER BY id DESC LIMIT 1", (trade_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def core_stats(trades):
    """Win rate, profit factor, expectancy, drawdown, R multiples, etc."""
    if not trades:
        return None

    profits = [t["profit"] or 0.0 for t in trades]
    wins = [p for p in profits if p > 0]
    losses = [p for p in profits if p < 0]

    total = len(trades)
    win_rate = (len(wins) / total * 100) if total else 0
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else float("inf") if gross_win > 0 else 0
    avg_win = (gross_win / len(wins)) if wins else 0
    avg_loss = (gross_loss / len(losses)) if losses else 0
    expectancy = (win_rate / 100 * avg_win) - ((1 - win_rate / 100) * avg_loss)

    # equity curve & drawdown
    equity = 0
    peak = 0
    max_dd = 0
    curve = []
    for p in profits:
        equity += p
        curve.append(equity)
        peak = max(peak, equity)
        dd = peak - equity
        max_dd = max(max_dd, dd)

    return {
        "total_trades": total,
        "win_rate": round(win_rate, 1),
        "profit_factor": round(profit_factor, 2) if profit_factor != float("inf") else "∞",
        "expectancy": round(expectancy, 2),
        "gross_profit": round(sum(profits), 2),
        "largest_win": round(max(profits), 2) if profits else 0,
        "largest_loss": round(min(profits), 2) if profits else 0,
        "max_drawdown": round(max_dd, 2),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "equity_curve": curve,
    }


def monthly_profit(trades):
    buckets = defaultdict(float)
    for t in trades:
        dt = _parse_dt(t.get("close_time"))
        if not dt:
            continue
        key = dt.strftime("%Y-%m")
        buckets[key] += t.get("profit") or 0.0
    return dict(sorted(buckets.items()))


def by_day_of_week(trades):
    days = defaultdict(lambda: {"count": 0, "wins": 0, "profit": 0.0})
    names = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه"]
    for t in trades:
        dt = _parse_dt(t.get("close_time"))
        if not dt:
            continue
        name = names[dt.weekday()]
        days[name]["count"] += 1
        days[name]["profit"] += t.get("profit") or 0.0
        if (t.get("profit") or 0) > 0:
            days[name]["wins"] += 1
    for d in days.values():
        d["win_rate"] = round(d["wins"] / d["count"] * 100, 1) if d["count"] else 0
    return dict(days)


def by_session(trades):
    """UTC-hour based session split: Asian 0-7, London 7-13, NY 13-21, Late 21-24."""
    sessions = defaultdict(lambda: {"count": 0, "wins": 0, "profit": 0.0})
    for t in trades:
        dt = _parse_dt(t.get("open_time") or t.get("close_time"))
        if not dt:
            continue
        h = dt.hour
        if 0 <= h < 7:
            s = "آسیا"
        elif 7 <= h < 13:
            s = "لندن"
        elif 13 <= h < 21:
            s = "نیویورک"
        else:
            s = "لندن/نیویورک (اواخر روز)"
        sessions[s]["count"] += 1
        sessions[s]["profit"] += t.get("profit") or 0.0
        if (t.get("profit") or 0) > 0:
            sessions[s]["wins"] += 1
    for s in sessions.values():
        s["win_rate"] = round(s["wins"] / s["count"] * 100, 1) if s["count"] else 0
    return dict(sessions)


def by_symbol(trades):
    syms = defaultdict(lambda: {"count": 0, "wins": 0, "profit": 0.0})
    for t in trades:
        s = t["symbol"]
        syms[s]["count"] += 1
        syms[s]["profit"] += t.get("profit") or 0.0
        if (t.get("profit") or 0) > 0:
            syms[s]["wins"] += 1
    for s in syms.values():
        s["win_rate"] = round(s["wins"] / s["count"] * 100, 1) if s["count"] else 0
    return dict(syms)


def psychology_breakdown(trade_ids):
    """Win rate split by FOMO / revenge / overtrading / confidence, needs journal rows."""
    conn = db.get_conn()
    if not trade_ids:
        return {}
    q_marks = ",".join("?" * len(trade_ids))
    rows = conn.execute(
        f"""SELECT j.*, t.profit FROM journal j
            JOIN trades t ON t.id = j.trade_id
            WHERE j.trade_id IN ({q_marks})""",
        trade_ids,
    ).fetchall()
    conn.close()
    rows = [dict(r) for r in rows]

    def split(flag_key):
        flagged = [r for r in rows if r.get(flag_key)]
        clean = [r for r in rows if not r.get(flag_key)]

        def wr(group):
            if not group:
                return None
            wins = sum(1 for g in group if (g["profit"] or 0) > 0)
            return round(wins / len(group) * 100, 1)

        return {"count_flagged": len(flagged), "win_rate_flagged": wr(flagged),
                "count_clean": len(clean), "win_rate_clean": wr(clean)}

    return {
        "fomo": split("fomo"),
        "revenge": split("revenge"),
        "overtrading": split("overtrading"),
        "followed_plan": split("followed_plan"),
        "patience": split("patience"),
    }


def tags_for_trades(trade_ids):
    conn = db.get_conn()
    if not trade_ids:
        return {}
    q_marks = ",".join("?" * len(trade_ids))
    rows = conn.execute(f"SELECT trade_id, tag FROM tags WHERE trade_id IN ({q_marks})", trade_ids).fetchall()
    conn.close()
    m = defaultdict(list)
    for r in rows:
        m[r["trade_id"]].append(r["tag"])
    return dict(m)


def trades_with_tag(tag):
    conn = db.get_conn()
    rows = conn.execute(
        """SELECT t.* FROM trades t JOIN tags g ON g.trade_id = t.id
           WHERE lower(g.tag) = lower(?)""",
        (tag,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def generate_review(trades):
    """Rule-based 'coach' insights - real analysis on the stored data, no external AI call."""
    insights = []
    if len(trades) < 5:
        insights.append("داده کافی نیست؛ حداقل ۵ معامله ژورنال‌شده لازم است تا تحلیل معنادار شود.")
        return insights

    syms = by_symbol(trades)
    if syms:
        worst = min(syms.items(), key=lambda kv: kv[1]["profit"])
        best = max(syms.items(), key=lambda kv: kv[1]["profit"])
        if worst[1]["profit"] < 0:
            insights.append(f"بیشترین ضررت روی **{worst[0]}** بوده (مجموع {round(worst[1]['profit'],2)}).")
        if best[1]["profit"] > 0:
            insights.append(f"بهترین عملکردت روی **{best[0]}** بوده (مجموع {round(best[1]['profit'],2)}, وین‌ریت {best[1]['win_rate']}%).")

    days = by_day_of_week(trades)
    if days:
        worst_day = min(days.items(), key=lambda kv: kv[1]["win_rate"])
        best_day = max(days.items(), key=lambda kv: kv[1]["win_rate"])
        insights.append(f"بهترین روز معاملاتی‌ات **{best_day[0]}** (وین‌ریت {best_day[1]['win_rate']}%) و بدترین **{worst_day[0]}** (وین‌ریت {worst_day[1]['win_rate']}%) است.")

    sessions = by_session(trades)
    if sessions:
        best_s = max(sessions.items(), key=lambda kv: kv[1]["win_rate"])
        insights.append(f"بهترین سشن تو **{best_s[0]}** با وین‌ریت {best_s[1]['win_rate']}% است.")

    trade_ids = [t["id"] for t in trades]
    psych = psychology_breakdown(trade_ids)
    fomo = psych.get("fomo")
    if fomo and fomo["count_flagged"] >= 3:
        insights.append(f"معاملات همراه با FOMO ({fomo['count_flagged']} معامله) وین‌ریت {fomo['win_rate_flagged']}% دارند در مقابل {fomo['win_rate_clean']}% در حالت عادی.")
    revenge = psych.get("revenge")
    if revenge and revenge["count_flagged"] >= 3:
        insights.append(f"معاملات Revenge Trading ({revenge['count_flagged']} معامله) وین‌ریت {revenge['win_rate_flagged']}% دارند — نشانه نیاز به استراحت بعد از باخت.")
    plan = psych.get("followed_plan")
    if plan and plan["count_clean"] >= 3:
        insights.append(f"وقتی طبق پلن معامله نکردی، وین‌ریت {plan['win_rate_clean']}% بوده در مقابل {plan['win_rate_flagged']}% وقتی طبق پلن بودی.")

    # consecutive loss impact
    sorted_trades = sorted(trades, key=lambda t: t.get("close_time") or "")
    streak = 0
    after_two_losses = []
    for i, t in enumerate(sorted_trades):
        p = t.get("profit") or 0
        if p < 0:
            streak += 1
        else:
            streak = 0
        if streak >= 2 and i + 1 < len(sorted_trades):
            after_two_losses.append(sorted_trades[i + 1].get("profit") or 0)
    if len(after_two_losses) >= 3:
        wr_after = round(sum(1 for p in after_two_losses if p > 0) / len(after_two_losses) * 100, 1)
        insights.append(f"بعد از دو باخت متوالی، وین‌ریت معامله بعدی‌ات {wr_after}% است (روی {len(after_two_losses)} نمونه).")

    return insights
