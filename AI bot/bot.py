import os
import asyncio
import logging
from google import genai
from telegram import Update
from telegram.constants import ChatAction
from telegram.error import Conflict, NetworkError, RetryAfter, TelegramError, TimedOut
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters
from telegram.request import HTTPXRequest

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def load_env_file(env_path: str) -> None:
    """Load key=value pairs from a .env file without overriding existing env vars."""
    if not os.path.isfile(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip("\"'")
                if key and key not in os.environ:
                    os.environ[key] = val
    except OSError:
        pass


load_env_file(os.path.join(BASE_DIR, ".env"))

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

MAX_TG_LEN = 4096
AI_TIMEOUT_SECONDS = 60.0


def split_message(text: str, limit: int = MAX_TG_LEN) -> list[str]:
    """Split a long response into Telegram-safe chunks at natural boundaries."""
    text = text.strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    chunks = []
    while text:
        if len(text) <= limit:
            chunks.append(text)
            break
        cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = text.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut])
        text = text[cut:].lstrip()
    return chunks


async def keep_typing(bot, chat_id: int, stop_event: asyncio.Event) -> None:
    """Keep the Telegram typing indicator alive while Gemini generates a response."""
    while not stop_event.is_set():
        try:
            await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        except TelegramError:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=4.0)
        except asyncio.TimeoutError:
            continue


async def safe_reply(message, text: str) -> None:
    """Send a reply handling Telegram flood limits gracefully."""
    try:
        await message.reply_text(text)
    except RetryAfter as e:
        await asyncio.sleep(min(float(e.retry_after), 5.0))
        await message.reply_text(text)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    await update.message.reply_text(
        "Salom! Men Mamadaliyev's AI Assistenti bo'laman. Savolingizni yozing!"
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text or not update.effective_chat:
        return

    user_message = update.message.text.strip()
    if not user_message:
        return

    if not ai_client:
        await update.message.reply_text("⚠️ GEMINI_API_KEY muhit o'zgaruvchisi sozlanmagan.")
        return

    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(
        keep_typing(context.bot, update.effective_chat.id, stop_typing)
    )

    try:
        response = await asyncio.wait_for(
            ai_client.aio.models.generate_content(
                model="gemini-2.5-flash",
                contents=user_message,
            ),
            timeout=AI_TIMEOUT_SECONDS,
        )
        answer = (getattr(response, "text", None) or "").strip()
        if not answer:
            await safe_reply(
                update.message,
                "Kechirasiz, bo'sh javob qaytdi. Savolni boshqacharoq yozib ko'ring.",
            )
            return

        for part in split_message(answer):
            await safe_reply(update.message, part)

    except asyncio.TimeoutError:
        logger.warning("Gemini API javob berishi kechikdi (%ss taymaut).", AI_TIMEOUT_SECONDS)
        await safe_reply(
            update.message,
            "⏳ AI javobi biroz kechikdi. Iltimos, savolni qisqaroq qilib qayta yuboring.",
        )
    except Exception as e:
        logger.error("XATOLIK YUZ BERDI: %s", e, exc_info=True)
        await safe_reply(
            update.message,
            "Kechirasiz, javob tayyorlashda vaqtinchalik xatolik yuz berdi. Birozdan so'ng qayta urinib ko'ring.",
        )
    finally:
        stop_typing.set()
        await typing_task


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log Telegram update errors cleanly without crashing polling."""
    err = context.error
    if isinstance(err, Conflict):
        logger.error("Telegram Conflict: bir xil token bilan boshqa bot nusxasi ishlamoqda!")
    elif isinstance(err, (NetworkError, TimedOut)):
        logger.warning("Tarmoq/taymaut xatosi: %s", err)
    else:
        logger.exception("Kutilmagan xatolik:", exc_info=err)


def main():
    if not TELEGRAM_TOKEN:
        logger.error("TELEGRAM_TOKEN topilmadi!")
        return

    request = HTTPXRequest(
        connection_pool_size=64,
        connect_timeout=20.0,
        read_timeout=60.0,
        write_timeout=60.0,
        pool_timeout=30.0,
    )
    get_updates_request = HTTPXRequest(
        connect_timeout=20.0,
        read_timeout=60.0,
        write_timeout=20.0,
        pool_timeout=10.0,
    )
    app = (
        Application.builder()
        .token(TELEGRAM_TOKEN)
        .request(request)
        .get_updates_request(get_updates_request)
        .concurrent_updates(32)
        .build()
    )
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_error_handler(error_handler)

    logger.info("Bot ishga tushdi...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()