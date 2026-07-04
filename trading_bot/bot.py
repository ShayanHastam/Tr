# -*- coding: utf-8 -*-
"""
Trading OS Discord Bot
======================
یک بات دیسکورد که مرکز فرماندهی معامله‌گری شخصی توست: ژورنال نیمه‌خودکار،
چک‌لیست ورود، بک‌تست، آمار حرفه‌ای، تحلیل روانشناسی، تگ‌گذاری، یادداشت‌ها،
هشدار اخبار و گزارش شبانه خودکار.

راه‌اندازی: فایل README.md را بخوان.
"""
import os
import io
import json
import asyncio
from datetime import datetime, timedelta

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

import database as db
import mt5_import
import analytics as an

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = os.getenv("GUILD_ID")  # optional: for instant (non-global) slash command sync

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def trade_summary_line(t):
    profit = t["profit"] or 0
    rr = ""
    emoji = "🟢" if profit > 0 else ("🔴" if profit < 0 else "⚪")
    return f"{emoji} **{t['symbol']}** {t['side'] or ''} — {profit:+.2f} (ticket {t['ticket']})"


def yn(v):
    return "بله" if v else "خیر"


# ---------------------------------------------------------------------------
# Modals
# ---------------------------------------------------------------------------
class JournalModal(discord.ui.Modal, title="ثبت ژورنال معامله"):
    entry_reason = discord.ui.TextInput(label="دلیل ورود؟", style=discord.TextStyle.paragraph, required=True)
    exit_reason = discord.ui.TextInput(label="دلیل خروج؟", style=discord.TextStyle.paragraph, required=False)
    setup = discord.ui.TextInput(label="ستاپ (مثلا FVG, MSS, OB)", required=False)
    quality_plan = discord.ui.TextInput(
        label="کیفیت ستاپ(1-10) , طبق پلن؟(بله/خیر)",
        placeholder="مثال: 8, بله", required=False,
    )
    notes = discord.ui.TextInput(label="نکات مهم / یادداشت", style=discord.TextStyle.paragraph, required=False)

    def __init__(self, trade_id):
        super().__init__()
        self.trade_id = trade_id

    async def on_submit(self, interaction: discord.Interaction):
        quality, followed = None, None
        if self.quality_plan.value:
            parts = [p.strip() for p in self.quality_plan.value.split(",")]
            if len(parts) >= 1 and parts[0].isdigit():
                quality = int(parts[0])
            if len(parts) >= 2:
                followed = 1 if parts[1] in ("بله", "yes", "y", "1") else 0

        conn = db.get_conn()
        conn.execute(
            """INSERT INTO journal
            (trade_id, entry_reason, exit_reason, setup, setup_quality, followed_plan, notes, created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (self.trade_id, self.entry_reason.value, self.exit_reason.value, self.setup.value,
             quality, followed, self.notes.value, db.now_iso()),
        )
        conn.execute("UPDATE trades SET journaled=1 WHERE id=?", (self.trade_id,))
        if self.setup.value:
            for tag in [s.strip() for s in self.setup.value.split() if s.strip()]:
                conn.execute("INSERT INTO tags (trade_id, tag) VALUES (?, ?)", (self.trade_id, tag))
        conn.commit()
        conn.close()
        await interaction.response.send_message("✅ ژورنال ثبت شد. حالا می‌تونی با /psychology روانشناسی این معامله رو هم ثبت کنی.", ephemeral=True)


class PsychologyModal(discord.ui.Modal, title="روانشناسی معامله"):
    stress = discord.ui.TextInput(label="میزان استرس (1-10)", required=False)
    confidence = discord.ui.TextInput(label="میزان اعتمادبه‌نفس (1-10)", required=False)
    flags = discord.ui.TextInput(
        label="FOMO/Revenge/Overtrading/Patience",
        placeholder="بله/خیر,بله/خیر,بله/خیر,بله/خیر", required=False,
    )

    def __init__(self, trade_id):
        super().__init__()
        self.trade_id = trade_id

    async def on_submit(self, interaction: discord.Interaction):
        f = [p.strip() for p in (self.flags.value or "").split(",")]
        def b(i):
            return 1 if (len(f) > i and f[i] in ("بله", "yes", "1")) else 0

        conn = db.get_conn()
        existing = conn.execute("SELECT id FROM journal WHERE trade_id=?", (self.trade_id,)).fetchone()
        if existing:
            conn.execute(
                """UPDATE journal SET stress=?, confidence=?, fomo=?, revenge=?, overtrading=?, patience=?
                   WHERE trade_id=?""",
                (int(self.stress.value) if self.stress.value.isdigit() else None,
                 int(self.confidence.value) if self.confidence.value.isdigit() else None,
                 b(0), b(1), b(2), b(3), self.trade_id),
            )
        else:
            conn.execute(
                """INSERT INTO journal (trade_id, stress, confidence, fomo, revenge, overtrading, patience, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (self.trade_id,
                 int(self.stress.value) if self.stress.value.isdigit() else None,
                 int(self.confidence.value) if self.confidence.value.isdigit() else None,
                 b(0), b(1), b(2), b(3), db.now_iso()),
            )
        conn.commit()
        conn.close()
        await interaction.response.send_message("✅ اطلاعات روانشناسی ثبت شد.", ephemeral=True)


class BacktestModal(discord.ui.Modal, title="ثبت بک‌تست"):
    trade_date = discord.ui.TextInput(label="تاریخ (YYYY-MM-DD)", required=True)
    symbol = discord.ui.TextInput(label="نماد", required=True)
    setup = discord.ui.TextInput(label="ستاپ", required=False)
    result_rr = discord.ui.TextInput(label="نتیجه , RR", placeholder="WIN, 2.5", required=True)
    notes = discord.ui.TextInput(label="یادداشت", style=discord.TextStyle.paragraph, required=False)

    async def on_submit(self, interaction: discord.Interaction):
        parts = [p.strip() for p in self.result_rr.value.split(",")]
        result = parts[0].upper() if parts else None
        try:
            rr = float(parts[1]) if len(parts) > 1 else None
        except ValueError:
            rr = None
        conn = db.get_conn()
        conn.execute(
            """INSERT INTO backtests (trade_date, symbol, setup, result, rr, notes, discord_user_id, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (self.trade_date.value, self.symbol.value, self.setup.value, result, rr,
             self.notes.value, str(interaction.user.id), db.now_iso()),
        )
        conn.commit()
        conn.close()
        await interaction.response.send_message("✅ بک‌تست ثبت شد.", ephemeral=True)


class NoteModal(discord.ui.Modal, title="یادداشت جدید"):
    category = discord.ui.TextInput(label="دسته (rule/mistake/lesson/experience)", required=False)
    content = discord.ui.TextInput(label="متن یادداشت", style=discord.TextStyle.paragraph, required=True)

    async def on_submit(self, interaction: discord.Interaction):
        conn = db.get_conn()
        conn.execute(
            "INSERT INTO notes (content, category, discord_user_id, created_at) VALUES (?,?,?,?)",
            (self.content.value, self.category.value or "note", str(interaction.user.id), db.now_iso()),
        )
        conn.commit()
        conn.close()
        await interaction.response.send_message("✅ یادداشت ذخیره شد.", ephemeral=True)


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
class PendingSelect(discord.ui.Select):
    def __init__(self, trades):
        options = [
            discord.SelectOption(label=f"{t['symbol']} {t['side'] or ''} {t['profit']:+.2f}", value=str(t["id"]))
            for t in trades[:25]
        ]
        super().__init__(placeholder="یک معامله را برای ژورنال انتخاب کن...", options=options)

    async def callback(self, interaction: discord.Interaction):
        trade_id = int(self.values[0])
        await interaction.response.send_modal(JournalModal(trade_id))


class PendingView(discord.ui.View):
    def __init__(self, trades):
        super().__init__(timeout=300)
        if trades:
            self.add_item(PendingSelect(trades))


class ChecklistView(discord.ui.View):
    QUESTIONS = [
        "نقدینگی گرفته شده؟",
        "MSS تشکیل شده؟",
        "FVG معتبر وجود دارد؟",
        "روند تایم بالاتر همسو است؟",
        "خبر مهم نزدیک نیست؟",
    ]

    def __init__(self, user_id):
        super().__init__(timeout=180)
        self.user_id = user_id
        self.answers = {}
        for i, q in enumerate(self.QUESTIONS):
            self.add_item(self._make_button(i, q))

    def _make_button(self, idx, question):
        btn = discord.ui.Button(label=question, style=discord.ButtonStyle.secondary, row=idx // 1 if idx < 4 else 4)

        async def cb(interaction: discord.Interaction):
            if interaction.user.id != self.user_id:
                await interaction.response.send_message("این چک‌لیست برای تو نیست.", ephemeral=True)
                return
            self.answers[idx] = not self.answers.get(idx, False)
            btn.style = discord.ButtonStyle.success if self.answers[idx] else discord.ButtonStyle.secondary
            await interaction.response.edit_message(view=self)

        btn.callback = cb
        return btn

    @discord.ui.button(label="✅ بررسی نهایی", style=discord.ButtonStyle.primary, row=4)
    async def finish(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("این چک‌لیست برای تو نیست.", ephemeral=True)
            return
        approved = all(self.answers.get(i, False) for i in range(len(self.QUESTIONS)))
        conn = db.get_conn()
        conn.execute(
            "INSERT INTO checklist_log (answers_json, approved, discord_user_id, created_at) VALUES (?,?,?,?)",
            (json.dumps(self.answers), int(approved), str(self.user_id), db.now_iso()),
        )
        conn.commit()
        conn.close()
        text = "🟢 **Trade Approved**" if approved else "🟡 همه شرایط تایید نشدند — با احتیاط یا اصلاً وارد نشو."
        await interaction.response.edit_message(content=text, view=None)
        self.stop()


class NightlyReviewButton(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="📝 Start Review", style=discord.ButtonStyle.primary, custom_id="start_review_btn")
    async def start_review(self, interaction: discord.Interaction, button: discord.ui.Button):
        trades = an.fetch_trades("journaled = 0")
        if not trades:
            await interaction.response.send_message("همه معاملات امروز ژورنال شده‌اند. 👏", ephemeral=True)
            return
        await interaction.response.send_message(
            f"🟡 {len(trades)} معامله بررسی‌نشده داری:\n" + "\n".join(trade_summary_line(t) for t in trades[:15]),
            view=PendingView(trades), ephemeral=True,
        )


# ---------------------------------------------------------------------------
# Slash commands
# ---------------------------------------------------------------------------
@bot.event
async def on_ready():
    db.init_db()
    bot.add_view(NightlyReviewButton())
    try:
        if GUILD_ID:
            guild = discord.Object(id=int(GUILD_ID))
            bot.tree.copy_global_to(guild=guild)
            await bot.tree.sync(guild=guild)
        else:
            await bot.tree.sync()
    except Exception as e:
        print(f"[sync error] {e}")
    print(f"✅ Logged in as {bot.user}")
    if not nightly_report_task.is_running():
        nightly_report_task.start()
    if not news_reminder_task.is_running():
        news_reminder_task.start()


@bot.tree.command(name="pending", description="معاملات امروز که هنوز ژورنال نشده‌اند را نشان بده")
async def pending(interaction: discord.Interaction):
    trades = an.fetch_trades("journaled = 0")
    if not trades:
        await interaction.response.send_message("🟢 همه معاملات ژورنال شده‌اند.", ephemeral=True)
        return
    lines = "\n".join(trade_summary_line(t) for t in trades[:15])
    await interaction.response.send_message(
        f"🟡 {len(trades)} معامله امروز هنوز بررسی نشده‌اند:\n{lines}",
        view=PendingView(trades),
    )


@bot.tree.command(name="checklist", description="چک‌لیست قبل از ورود به معامله")
async def checklist(interaction: discord.Interaction):
    await interaction.response.send_message("چک‌لیست ورود را کامل کن:", view=ChecklistView(interaction.user.id))


@bot.tree.command(name="backtest", description="ثبت یک بک‌تست جدید")
async def backtest(interaction: discord.Interaction):
    await interaction.response.send_modal(BacktestModal())


@bot.tree.command(name="note", description="ثبت یادداشت (قانون، اشتباه، درس‌آموخته)")
async def note(interaction: discord.Interaction):
    await interaction.response.send_modal(NoteModal())


@bot.tree.command(name="psychology", description="ثبت وضعیت روانشناسی برای یک معامله (با ticket)")
@app_commands.describe(ticket="شماره تیکت معامله در MT5")
async def psychology(interaction: discord.Interaction, ticket: str):
    conn = db.get_conn()
    row = conn.execute("SELECT id FROM trades WHERE ticket=?", (ticket,)).fetchone()
    conn.close()
    if not row:
        await interaction.response.send_message("معامله‌ای با این تیکت پیدا نشد.", ephemeral=True)
        return
    await interaction.response.send_modal(PsychologyModal(row["id"]))


@bot.tree.command(name="setup_stats", description="آمار یک ستاپ خاص را نشان بده (مثال: FVG)")
@app_commands.describe(tag="نام ستاپ/تگ")
async def setup_stats(interaction: discord.Interaction, tag: str):
    trades = an.trades_with_tag(tag)
    stats = an.core_stats(trades)
    if not stats:
        await interaction.response.send_message(f"معامله‌ای با تگ `{tag}` پیدا نشد.", ephemeral=True)
        return
    embed = discord.Embed(title=f"📈 آمار ستاپ: {tag}", color=0x2ecc71)
    embed.add_field(name="تعداد معاملات", value=stats["total_trades"])
    embed.add_field(name="وین‌ریت", value=f"{stats['win_rate']}%")
    embed.add_field(name="Profit Factor", value=stats["profit_factor"])
    embed.add_field(name="سود کل", value=stats["gross_profit"])
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="tags_search", description="سرچ معاملات بر اساس چند تگ (با کاما جدا کن)")
@app_commands.describe(tags="مثال: London,Win")
async def tags_search(interaction: discord.Interaction, tags: str):
    wanted = [t.strip().lower() for t in tags.split(",") if t.strip()]
    conn = db.get_conn()
    rows = conn.execute("SELECT trade_id, tag FROM tags").fetchall()
    conn.close()
    by_trade = {}
    for r in rows:
        by_trade.setdefault(r["trade_id"], set()).add(r["tag"].lower())
    matching_ids = [tid for tid, tagset in by_trade.items() if set(wanted).issubset(tagset)]
    if not matching_ids:
        await interaction.response.send_message("معامله‌ای با این تگ‌ها پیدا نشد.", ephemeral=True)
        return
    trades = an.fetch_trades(f"id IN ({','.join('?' * len(matching_ids))})", matching_ids)
    lines = "\n".join(trade_summary_line(t) for t in trades[:20])
    await interaction.response.send_message(f"نتایج جستجوی `{tags}`:\n{lines}")


@bot.tree.command(name="stats", description="آمار کامل عملکرد معاملاتی")
async def stats_cmd(interaction: discord.Interaction):
    trades = an.fetch_trades()
    s = an.core_stats(trades)
    if not s:
        await interaction.response.send_message("هنوز معامله‌ای ثبت نشده.", ephemeral=True)
        return
    embed = discord.Embed(title="📊 آمار حرفه‌ای", color=0x3498db)
    embed.add_field(name="Total Trades", value=s["total_trades"])
    embed.add_field(name="Win Rate", value=f"{s['win_rate']}%")
    embed.add_field(name="Profit Factor", value=s["profit_factor"])
    embed.add_field(name="Expectancy", value=s["expectancy"])
    embed.add_field(name="Max Drawdown", value=s["max_drawdown"])
    embed.add_field(name="Largest Win", value=s["largest_win"])
    embed.add_field(name="Largest Loss", value=s["largest_loss"])
    embed.add_field(name="Gross Profit", value=s["gross_profit"])
    mp = an.monthly_profit(trades)
    if mp:
        last_month = list(mp.items())[-1]
        embed.add_field(name=f"سود ماه {last_month[0]}", value=round(last_month[1], 2))
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="review", description="تحلیل هوشمند (قانون‌محور) روی کل داده‌های معاملاتی‌ات")
async def review(interaction: discord.Interaction):
    await interaction.response.defer()
    trades = an.fetch_trades("journaled = 1")
    insights = an.generate_review(trades)
    embed = discord.Embed(title="🤖 مربی معاملاتی — تحلیل عملکرد", color=0x9b59b6,
                           description="\n\n".join(f"• {i}" for i in insights))
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="mt5_import", description="ایمپورت تاریخچه معاملات از فایل CSV خروجی MT5")
@app_commands.describe(file="فایل CSV خروجی History از MT5")
async def mt5_import_cmd(interaction: discord.Interaction, file: discord.Attachment):
    await interaction.response.defer(ephemeral=True)
    content = await file.read()
    trades = mt5_import.parse_mt5_csv(content)
    if not trades:
        await interaction.followup.send("هیچ معامله‌ای در فایل پیدا نشد. فرمت خروجی MT5 را چک کن (باید CSV با هدر باشد).")
        return
    inserted, skipped = mt5_import.save_trades(trades, discord_user_id=str(interaction.user.id))
    await interaction.followup.send(f"✅ {inserted} معامله جدید اضافه شد. {skipped} مورد تکراری بود (رد شد).")


@bot.tree.command(name="mt5_sync_live", description="تلاش برای اتصال زنده به MT5 (فقط اگر بات روی همان کامپیوتر MT5 اجرا شود)")
async def mt5_sync_live(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    ok, result = mt5_import.try_live_sync()
    if not ok:
        await interaction.followup.send(result)
        return
    inserted, skipped = mt5_import.save_trades(result, discord_user_id=str(interaction.user.id))
    await interaction.followup.send(f"✅ اتصال زنده موفق. {inserted} معامله جدید اضافه شد, {skipped} تکراری بود.")


@bot.tree.command(name="addnews", description="ثبت دستی یک خبر اقتصادی برای هشدار")
@app_commands.describe(title="عنوان خبر", currency="ارز (مثال USD)", impact="HIGH/MEDIUM/LOW",
                        event_time="زمان به فرمت YYYY-MM-DD HH:MM (UTC)")
async def addnews(interaction: discord.Interaction, title: str, currency: str, impact: str, event_time: str):
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO news_events (title, currency, impact, event_time) VALUES (?,?,?,?)",
        (title, currency.upper(), impact.upper(), event_time.replace(" ", "T")),
    )
    conn.commit()
    conn.close()
    await interaction.response.send_message(f"✅ خبر ثبت شد: {title} ({currency.upper()}) در {event_time} UTC")


@bot.tree.command(name="news", description="اخبار مهم اقتصادی امروز را نشان بده")
async def news_cmd(interaction: discord.Interaction):
    conn = db.get_conn()
    today = datetime.utcnow().date().isoformat()
    rows = conn.execute(
        "SELECT * FROM news_events WHERE event_time LIKE ? ORDER BY event_time", (f"{today}%",)
    ).fetchall()
    conn.close()
    if not rows:
        await interaction.response.send_message(
            "امروز خبری در دیتابیس ثبت نشده. با /addnews می‌تونی دستی اضافه کنی، "
            "یا یک فید اقتصادی (مثل Finnhub / TradingEconomics) رو در news_feed.py وصل کن."
        )
        return
    lines = []
    for r in rows:
        emoji = "🔴" if r["impact"] == "HIGH" else ("🟠" if r["impact"] == "MEDIUM" else "🟡")
        lines.append(f"{emoji} {r['currency']} — {r['title']} — {r['event_time']}")
    await interaction.response.send_message("\n".join(lines))


@bot.tree.command(name="export", description="خروجی CSV از تمام معاملات برای Excel/Power BI")
async def export_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    trades = an.fetch_trades()
    if not trades:
        await interaction.followup.send("داده‌ای برای خروجی گرفتن نیست.")
        return
    buf = io.StringIO()
    headers = list(trades[0].keys())
    buf.write(",".join(headers) + "\n")
    for t in trades:
        buf.write(",".join(str(t[h]).replace(",", " ") if t[h] is not None else "" for h in headers) + "\n")
    buf.seek(0)
    file = discord.File(io.BytesIO(buf.getvalue().encode("utf-8")), filename="trades_export.csv")
    await interaction.followup.send("📊 خروجی معاملات:", file=file)


@bot.tree.command(name="setchannel", description="تعیین کانال گزارش شبانه خودکار")
async def setchannel(interaction: discord.Interaction):
    db.set_setting("nightly_channel_id", interaction.channel_id)
    await interaction.response.send_message(f"✅ گزارش شبانه از این به بعد در همین کانال ارسال می‌شود.", ephemeral=True)


# ---------------------------------------------------------------------------
# Background tasks
# ---------------------------------------------------------------------------
@tasks.loop(minutes=1)
async def nightly_report_task():
    now = datetime.utcnow()
    # Runs once when UTC hour/minute matches the configured nightly hour (default 22:00 local -> set NIGHTLY_HOUR_UTC in .env)
    target_hour = int(os.getenv("NIGHTLY_HOUR_UTC", "18"))  # default ~10pm in UTC+3/4 zones; adjust in .env
    if now.hour != target_hour or now.minute != 0:
        return
    channel_id = db.get_setting("nightly_channel_id")
    if not channel_id:
        return
    channel = bot.get_channel(int(channel_id))
    if not channel:
        return

    today = now.date().isoformat()
    trades_today = an.fetch_trades("close_time LIKE ?", (f"{today}%",))
    journaled = [t for t in trades_today if t["journaled"]]
    pending_list = [t for t in trades_today if not t["journaled"]]

    text = (
        f"🌙 **گزارش شبانه**\n"
        f"امروز {len(trades_today)} معامله انجام دادی.\n"
        f"{len(journaled)} معامله ژورنال شده‌اند.\n"
        f"{len(pending_list)} معامله هنوز بررسی نشده‌اند."
    )
    await channel.send(text, view=NightlyReviewButton())


@tasks.loop(minutes=1)
async def news_reminder_task():
    conn = db.get_conn()
    now = datetime.utcnow()
    rows = conn.execute("SELECT * FROM news_events WHERE event_time > ?", (now.isoformat(),)).fetchall()
    channel_id = db.get_setting("nightly_channel_id")
    channel = bot.get_channel(int(channel_id)) if channel_id else None

    for r in rows:
        try:
            event_time = datetime.fromisoformat(r["event_time"])
        except ValueError:
            continue
        minutes_left = (event_time - now).total_seconds() / 60

        for threshold, field in ((60, "reminded_60"), (30, "reminded_30"), (15, "reminded_15")):
            if threshold - 1 <= minutes_left <= threshold and not r[field]:
                if channel:
                    await channel.send(f"⏰ **{threshold} دقیقه** تا خبر پرتاثیر: 🔴 {r['currency']} — {r['title']}")
                conn.execute(f"UPDATE news_events SET {field}=1 WHERE id=?", (r["id"],))
    conn.commit()
    conn.close()


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("DISCORD_TOKEN در فایل .env تنظیم نشده. README.md را ببین.")
    bot.run(TOKEN)
