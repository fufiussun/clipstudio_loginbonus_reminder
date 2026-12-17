import logging
import os
import re
import sqlite3
from datetime import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from telegram import Update
from telegram.error import Forbidden
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

TOKEN = os.environ["BOT_TOKEN"]
DAYS = 20
DB_PATH = os.environ.get("DB_PATH", "reminders.db")
ASK_TIME, ASK_TZ = range(2)

logging.basicConfig(level=logging.INFO)


# ---------- база ----------
def db_exec(query, params=(), fetch=False):
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute(query, params)
        return cur.fetchall() if fetch else None


def init_db():
    folder = os.path.dirname(DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)
    db_exec(
        """CREATE TABLE IF NOT EXISTS reminders (
            chat_id INTEGER PRIMARY KEY,
            hour INTEGER NOT NULL,
            minute INTEGER NOT NULL,
            tz TEXT NOT NULL,
            sent INTEGER NOT NULL DEFAULT 0
        )"""
    )


# ---------- планировщик ----------
def remove_jobs(job_queue, chat_id):
    for job in job_queue.get_jobs_by_name(str(chat_id)):
        job.schedule_removal()


def schedule(job_queue, chat_id, hour, minute, tz):
    remove_jobs(job_queue, chat_id)
    job_queue.run_daily(
        remind,
        time=time(hour, minute, tzinfo=ZoneInfo(tz)),
        chat_id=chat_id,
        name=str(chat_id),
    )


async def remind(context: ContextTypes.DEFAULT_TYPE):
    chat_id = context.job.chat_id
    rows = db_exec("SELECT sent FROM reminders WHERE chat_id=?", (chat_id,), fetch=True)
    if not rows:
        context.job.schedule_removal()
        return

    sent = rows[0][0] + 1
    try:
        await context.bot.send_message(
            chat_id,
            f"🎨 Не забудь зайти в Clip Studio и забрать валюту в логин-бонусе! "
            f"({sent}/{DAYS})",
        )
    except Forbidden:
        # пользователь заблокировал бота — убираем его из базы
        db_exec("DELETE FROM reminders WHERE chat_id=?", (chat_id,))
        context.job.schedule_removal()
        return

    if sent >= DAYS:
        db_exec("DELETE FROM reminders WHERE chat_id=?", (chat_id,))
        context.job.schedule_removal()
        await context.bot.send_message(
            chat_id, "Ты забрал(а) всю валюту! 🙂"
        )
    else:
        db_exec("UPDATE reminders SET sent=? WHERE chat_id=?", (sent, chat_id))


# ---------- диалог ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Я буду напоминать забирать бонус в Clip Studio "
        f"каждый день в течение {DAYS} дней.\n\n"
        "В какое время тебе напоминать? Напиши в формате ЧЧ:ММ, например 09:30"
    )
    return ASK_TIME


async def got_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*", update.message.text)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        await update.message.reply_text("Не понял время 🤔 Попробуй ещё раз, например 09:30")
        return ASK_TIME

    context.user_data["time"] = (int(m.group(1)), int(m.group(2)))
    await update.message.reply_text(
        "Теперь часовой пояс в формате «Регион/Город», например Europe/Moscow, "
        "Asia/Almaty, Asia/Tokyo."
    )
    return ASK_TZ


async def got_tz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tz = update.message.text.strip()
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        await update.message.reply_text("Такой пояс не нашёл. Пример: Europe/Moscow. Попробуй ещё раз.")
        return ASK_TZ

    hour, minute = context.user_data["time"]
    chat_id = update.effective_chat.id
    db_exec(
        "INSERT OR REPLACE INTO reminders (chat_id, hour, minute, tz, sent) VALUES (?,?,?,?,0)",
        (chat_id, hour, minute, tz),
    )
    schedule(context.job_queue, chat_id, hour, minute, tz)
    await update.message.reply_text(
        f"Готово! Буду напоминать каждый день в {hour:02d}:{minute:02d} ({tz}), "
        f"{DAYS} дней подряд. Остановить можно командой /stop."
    )
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Отменено.")
    return ConversationHandler.END


async def stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    db_exec("DELETE FROM reminders WHERE chat_id=?", (chat_id,))
    remove_jobs(context.job_queue, chat_id)
    await update.message.reply_text("Напоминания отключены. Чтобы включить снова, нажми /start")


# ---------- запуск ----------
async def restore_jobs(app: Application):
    for chat_id, hour, minute, tz in db_exec(
        "SELECT chat_id, hour, minute, tz FROM reminders", fetch=True
    ):
        schedule(app.job_queue, chat_id, hour, minute, tz)


def main():
    init_db()
    app = Application.builder().token(TOKEN).post_init(restore_jobs).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            ASK_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_time)],
            ASK_TZ: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_tz)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    app.add_handler(conv)
    app.add_handler(CommandHandler("stop", stop))
    app.run_polling()


if __name__ == "__main__":
    main()
