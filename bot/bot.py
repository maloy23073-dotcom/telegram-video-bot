# bot/bot.py
import os
import asyncio
import sqlite3
import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from aiohttp import ClientSession
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo, Update
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler, filters,
    ContextTypes, ConversationHandler
)

# States for ConversationHandler
ASK_TIME, ASK_DURATION = range(2)

DB_PATH = os.environ.get("CALLS_DB", "calls.db")
BOT_TOKEN = os.environ["BOT_TOKEN"]
WEBAPP_URL = os.environ["WEBAPP_URL"].rstrip("/")
SIGNALING_BASE = os.environ.get("SIGNALING_BASE_URL", WEBAPP_URL)
SIGNALING_SECRET = os.environ.get("SIGNALING_SECRET", "please_change")
TZ = ZoneInfo("Europe/Vilnius")
PROXY = os.environ.get("PROXY_URL")  # optional

def init_db():
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    cur = con.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS calls (
        id INTEGER PRIMARY KEY,
        code TEXT UNIQUE,
        creator_id INTEGER,
        start_ts INTEGER,
        duration_min INTEGER,
        created_ts INTEGER,
        active INTEGER DEFAULT 1
    )""")
    con.commit()
    return con

DB = init_db()
scheduler = AsyncIOScheduler()
http_session = None  # aiohttp session

def gen_code():
    return "{:06d}".format(random.randint(0, 999999))

def save_call(code, creator_id, start_ts, duration_min):
    cur = DB.cursor()
    cur.execute("INSERT INTO calls (code, creator_id, start_ts, duration_min, created_ts) VALUES (?,?,?,?,?)",
                (code, creator_id, int(start_ts), duration_min, int(datetime.now(tz=TZ).timestamp())))
    DB.commit()
    return cur.lastrowid

def get_user_calls(user_id):
    cur = DB.cursor()
    cur.execute("SELECT code, datetime(start_ts, 'unixepoch') as start, duration_min, active FROM calls WHERE creator_id=? ORDER BY start_ts", (user_id,))
    return cur.fetchall()

def get_call_by_code(code):
    cur = DB.cursor()
    cur.execute("SELECT id, code, creator_id, start_ts, duration_min, active FROM calls WHERE code=?", (code,))
    return cur.fetchone()

def mark_call_inactive(call_id):
    cur = DB.cursor()
    cur.execute("UPDATE calls SET active=0 WHERE id=?", (call_id,))
    DB.commit()

async def send_5min_warn(call_id, app):
    cur = DB.cursor()
    cur.execute("SELECT code, creator_id, start_ts FROM calls WHERE id=? AND active=1", (call_id,))
    row = cur.fetchone()
    if not row:
        return
    code, creator_id, start_ts = row
    await app.bot.send_message(chat_id=creator_id, text=f"Через 5 минут начнётся ваш видеозвонок (код: {code}). Откройте мини-приложение и введите код.")
    # optionally notify others — creator shares code manually

async def end_call_job(call_id, app):
    cur = DB.cursor()
    cur.execute("SELECT code, creator_id FROM calls WHERE id=? AND active=1", (call_id,))
    row = cur.fetchone()
    if not row:
        return
    code, creator_id = row
    # mark inactive
    mark_call_inactive(call_id)
    # notify signaling server to close the room
    try:
        async with http_session.post(f"{SIGNALING_BASE}/end_room", json={"code": code, "secret": SIGNALING_SECRET}) as r:
            pass
    except Exception as e:
        print("Error calling signaling end_room:", e)
    await app.bot.send_message(chat_id=creator_id, text=f"Время звонка (код {code}) истекло — комната закрыта.")

# Handlers
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = [
        [InlineKeyboardButton("Создать звонок", callback_data="create")],
        [InlineKeyboardButton("Посмотреть созданные", callback_data="list")],
        [InlineKeyboardButton("Удалить звонок ( /delete )", callback_data="delete")],
        [InlineKeyboardButton("Открыть Mini App", web_app=WebAppInfo(url=WEBAPP_URL))]
    ]
    text = "Привет! Я бот для создания видеозвонков. Команды:\n/create — создать\n/list — посмотреть\n/delete <код> — удалить\nТакже можно открыть мини-приложение кнопкой ниже."
    await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb))

async def create_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Укажите время начала звонка в формате `YYYY-MM-DD HH:MM` или `DD.MM.YYYY HH:MM` или просто `HH:MM` (Europe/Vilnius).", parse_mode="Markdown")
    return ASK_TIME

def parse_time(text: str):
    text = text.strip()
    formats = ["%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M", "%H:%M"]
    for fmt in formats:
        try:
            dt = datetime.strptime(text, fmt)
            now = datetime.now(tz=TZ)
            if fmt == "%H:%M":
                dt = dt.replace(year=now.year, month=now.month, day=now.day)
                if dt.replace(tzinfo=TZ) < now:
                    dt = dt + timedelta(days=1)
            dt = dt.replace(tzinfo=TZ)
            return dt
        except:
            continue
    return None

async def create_time_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    dt = parse_time(text)
    if not dt:
        await update.message.reply_text("Не удалось разобрать время. Используйте формат `YYYY-MM-DD HH:MM` или `DD.MM.YYYY HH:MM` или `HH:MM`.", parse_mode="Markdown")
        return ASK_TIME
    context.user_data["call_start_dt"] = dt
    await update.message.reply_text(f"Время принято: {dt.strftime('%Y-%m-%d %H:%M %Z')}. Укажите продолжительность звонка в минутах (целое число).")
    return ASK_DURATION

async def create_duration_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    try:
        minutes = int(text)
        if minutes <= 0:
            raise ValueError
    except:
        await update.message.reply_text("Неверный формат. Введите целое число минут.")
        return ASK_DURATION
    dt = context.user_data["call_start_dt"]
    creator = update.message.from_user.id
    # generate unique code
    code = gen_code()
    while get_call_by_code(code):
        code = gen_code()
    call_id = save_call(code, creator, int(dt.timestamp()), minutes)
    # schedule jobs
    # 5-min warning
    warn_time = dt - timedelta(minutes=5)
    if warn_time > datetime.now(tz=TZ):
        scheduler.add_job(send_5min_warn, "date", run_date=warn_time, args=[call_id, context.application])
    # end job
    end_time = dt + timedelta(minutes=minutes)
    scheduler.add_job(end_call_job, "date", run_date=end_time, args=[call_id, context.application])
    await update.message.reply_text(f"Звонок создан.\nКод: {code}\nДата: {dt.strftime('%Y-%m-%d %H:%M %Z')}\nДлительность: {minutes} мин.\nЗа 5 минут до начала вы получите уведомление.")
    return ConversationHandler.END

async def list_calls(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = get_user_calls(update.message.from_user.id)
    if not rows:
        await update.message.reply_text("У вас нет созданных звонков.")
        return
    out = "Ваши звонки:\n"
    for code, start, dur, active in rows:
        out += f"• Код {code} — {start} — {dur} мин — {'Активен' if active else 'Закрыт'}\n"
    await update.message.reply_text(out)

async def delete_call(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # usage: /delete 123456
    parts = update.message.text.split()
    if len(parts) < 2:
        await update.message.reply_text("Использование: /delete <6-значный код>")
        return
    code = parts[1].strip()
    row = get_call_by_code(code)
    if not row:
        await update.message.reply_text("Код не найден.")
        return
    cid, _, creator_id, _, _, active = row
    if creator_id != update.message.from_user.id:
        await update.message.reply_text("Вы не являетесь создателем этого звонка.")
        return
    # mark inactive and notify signaling
    mark_call_inactive(cid)
    try:
        async with http_session.post(f"{SIGNALING_BASE}/end_room", json={"code": code, "secret": SIGNALING_SECRET}) as r:
            pass
    except Exception as e:
        print("end_room error:", e)
    await update.message.reply_text(f"Звонок {code} удалён/закрыт.")

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Отмена.")
    return ConversationHandler.END

def build_app():
    req_kwargs = {}
    if PROXY:
        req_kwargs['proxy_url'] = PROXY
    app = ApplicationBuilder().token(BOT_TOKEN).request_kwargs(req_kwargs).build()
    conv = ConversationHandler(
        entry_points=[CommandHandler("create", create_start)],
        states={
            ASK_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, create_time_received)],
            ASK_DURATION: [MessageHandler(filters.TEXT & ~filters.COMMAND, create_duration_received)]
        },
        fallbacks=[CommandHandler("cancel", cancel)]
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(conv)
    app.add_handler(CommandHandler("list", list_calls))
    app.add_handler(CommandHandler("delete", delete_call))
    return app

async def main():
    global http_session
    http_session = ClientSession()
    scheduler.start()
    app = build_app()
    print("Bot started")
    await app.run_polling()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
