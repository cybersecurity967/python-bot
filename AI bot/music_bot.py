import os
import re
import html
import uuid
import shutil
import asyncio
import logging
import subprocess
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatAction
from telegram.error import Conflict, NetworkError, RetryAfter, TelegramError, TimedOut
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)
from telegram.request import HTTPXRequest
import yt_dlp
import imageio_ffmpeg

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Avvalgi token ochiq qolgani uchun @BotFather orqali /revoke qilib yangi token oling:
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
YTDLP_COOKIES = os.getenv("YTDLP_COOKIES", "").strip()
if not YTDLP_COOKIES:
    default_cookies = os.path.join(BASE_DIR, "cookies.txt")
    if os.path.isfile(default_cookies):
        YTDLP_COOKIES = default_cookies

DOWNLOAD_DIR = os.path.join(BASE_DIR, "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

FFMPEG_EXE = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()

MAX_TG_FILE_MB = 49.5
MAX_TG_FILE_BYTES = int(MAX_TG_FILE_MB * 1024 * 1024)
MAX_RAW_AUDIO_BYTES = 180 * 1024 * 1024
MAX_CACHE_SIZE = 500
MAX_USER_CONCURRENT_DOWNLOADS = 2

SEARCH_CACHE: OrderedDict = OrderedDict()
URL_CACHE: OrderedDict = OrderedDict()

# Qidiruv va og'ir yuklamalar bir-birini to'xtatib qo'ymasligi uchun alohida poollar
SEARCH_EXECUTOR = ThreadPoolExecutor(max_workers=6, thread_name_prefix="yt-search")
DOWNLOAD_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="yt-dl")
DOWNLOAD_SEMAPHORE = asyncio.Semaphore(4)

ACTIVE_CALLBACKS: set[str] = set()
USER_ACTIVE_DOWNLOADS: dict[int, int] = {}

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
URL_RE = re.compile(r"https?://[^\s]+")
IGNORED_EXTS = (".part", ".ytdl", ".temp", ".json", ".vtt", ".srt", ".ass")

# Tarmoq va DNS uzilishlariga qarshi umumiy yt-dlp sozlamalari
COMMON_YDL_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "playlist_items": "1",
    "geo_bypass": True,
    "nocheckcertificate": True,
    "source_address": "0.0.0.0",
    "retries": 3,
    "fragment_retries": 3,
    "extractor_retries": 3,
    "socket_timeout": 15,
    "concurrent_fragment_downloads": 4,
    **({"cookiefile": YTDLP_COOKIES} if YTDLP_COOKIES and os.path.isfile(YTDLP_COOKIES) else {}),
    "http_headers": {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
    },
}


class FileTooLargeError(Exception):
    """Raised immediately when a media stream exceeds Telegram's upload limit."""


def strip_ansi(text: str) -> str:
    """Remove ANSI escape codes from yt-dlp/ffmpeg error strings."""
    return ANSI_RE.sub("", text or "")


def format_error_message(err: Exception) -> str:
    """Return a clean, HTML-escaped short error description."""
    cleaned = strip_ansi(str(err)).strip()
    if len(cleaned) > 150:
        cleaned = cleaned[:147] + "..."
    return html.escape(cleaned or "Noma'lum xatolik")


def clean_url(text: str) -> str | None:
    """Extract and normalize the first HTTP(S) URL from message text."""
    match = URL_RE.search(text)
    if not match:
        return None
    return match.group(0).rstrip(".,!?;:)>]\"'`")


def cache_set(cache: OrderedDict, key: str, value) -> None:
    """Store key/value in an OrderedDict bounded by MAX_CACHE_SIZE."""
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > MAX_CACHE_SIZE:
        cache.popitem(last=False)


def cleanup_files_by_prefix(prefix: str) -> None:
    """Delete any files in DOWNLOAD_DIR matching the given prefix."""
    try:
        for fname in os.listdir(DOWNLOAD_DIR):
            if fname.startswith(prefix):
                try:
                    os.remove(os.path.join(DOWNLOAD_DIR, fname))
                except OSError:
                    pass
    except OSError:
        pass


def cleanup_stale_downloads() -> None:
    """Remove leftover temporary files in DOWNLOAD_DIR on startup."""
    try:
        for fname in os.listdir(DOWNLOAD_DIR):
            full_path = os.path.join(DOWNLOAD_DIR, fname)
            if os.path.isfile(full_path):
                try:
                    os.remove(full_path)
                except OSError:
                    pass
    except OSError:
        pass


def find_downloaded_file(prefix: str) -> str | None:
    """Fallback lookup for a completed downloaded file matching prefix."""
    try:
        candidates = sorted(os.listdir(DOWNLOAD_DIR))
    except OSError:
        return None
    for fname in candidates:
        if fname.startswith(prefix) and not fname.lower().endswith(IGNORED_EXTS):
            full_path = os.path.join(DOWNLOAD_DIR, fname)
            if os.path.isfile(full_path):
                return full_path
    return None


def resolve_downloaded_file(ydl, info: dict, prefix: str) -> str | None:
    """Resolve the actual downloaded file path from yt-dlp metadata before scanning disk."""
    for dl in info.get("requested_downloads") or []:
        fpath = dl.get("filepath")
        if fpath and os.path.isfile(fpath):
            return fpath

    try:
        prepared = ydl.prepare_filename(info)
        if prepared:
            if os.path.isfile(prepared):
                return prepared
            mp4_path = os.path.splitext(prepared)[0] + ".mp4"
            if os.path.isfile(mp4_path):
                return mp4_path
    except Exception:
        pass

    return find_downloaded_file(prefix)


def make_size_abort_hook(max_bytes: int):
    """Create a yt-dlp progress hook that aborts oversized downloads early."""
    def _hook(d: dict) -> None:
        if d.get("status") != "downloading":
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        downloaded = d.get("downloaded_bytes") or 0
        if total > max_bytes or downloaded > max_bytes:
            size_mb = max(total, downloaded) / (1024 * 1024)
            raise FileTooLargeError(
                f"Fayl hajmi juda katta ({size_mb:.1f} MB). "
                "Telegram botlar 50 MB gacha bo'lgan fayllarni yubora oladi."
            )
    return _hook


def choose_mp3_bitrate(duration_seconds: int) -> str:
    """Pick an MP3 bitrate that fits Telegram's 50 MB limit for longer tracks."""
    if duration_seconds > 2400:
        return "96k"
    if duration_seconds > 1500:
        return "128k"
    return "192k"


async def safe_edit(message, text: str, **kwargs) -> None:
    """Edit a Telegram message ignoring transient or already-deleted errors."""
    if not message:
        return
    try:
        await message.edit_text(text, **kwargs)
    except RetryAfter as e:
        await asyncio.sleep(min(float(e.retry_after), 5.0))
        try:
            await message.edit_text(text, **kwargs)
        except TelegramError:
            pass
    except TelegramError:
        pass


async def safe_delete(message) -> None:
    """Delete a Telegram message without failing if it was already removed."""
    if not message:
        return
    try:
        await message.delete()
    except TelegramError:
        pass


async def keep_chat_action(bot, chat_id: int, action: ChatAction, stop_event: asyncio.Event) -> None:
    """Periodically refresh Telegram chat action while a long operation runs."""
    while not stop_event.is_set():
        try:
            await bot.send_chat_action(chat_id=chat_id, action=action)
        except TelegramError:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=4.0)
        except asyncio.TimeoutError:
            continue


async def run_with_chat_action(bot, chat_id: int, action: ChatAction, coro):
    """Run an awaitable while keeping the given Telegram chat action visible."""
    stop_event = asyncio.Event()
    task = asyncio.create_task(keep_chat_action(bot, chat_id, action, stop_event))
    try:
        return await coro
    finally:
        stop_event.set()
        await task


def download_media_from_url(url: str, uid: str):
    """Download video/photo from a social media or YouTube URL."""
    prefix = f"vid_{uid}."
    output_tmpl = os.path.join(DOWNLOAD_DIR, f"vid_{uid}.%(ext)s")
    ydl_opts = {
        **COMMON_YDL_OPTS,
        "outtmpl": output_tmpl,
        "ffmpeg_location": FFMPEG_EXE,
        "format": (
            "bestvideo[vcodec^=avc1][height<=720][filesize<42M]+bestaudio[ext=m4a]/"
            "bestvideo[vcodec^=avc1][height<=720][filesize_approx<42M]+bestaudio[ext=m4a]/"
            "best[vcodec^=avc1][height<=720][ext=mp4][filesize<48M]/"
            "best[vcodec^=avc1][height<=720][ext=mp4]/"
            "best[ext=mp4][height<=720][filesize<48M]/"
            "bestvideo[height<=720][filesize<42M]+bestaudio/"
            "best[ext=mp4]/best"
        ),
        "merge_output_format": "mp4",
        "progress_hooks": [make_size_abort_hook(MAX_TG_FILE_BYTES)],
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if not info:
                raise RuntimeError("Media ma'lumotlarini olib bo'lmadi.")
            if "entries" in info and info["entries"]:
                info = next((e for e in info["entries"] if e), None)
                if not info:
                    raise RuntimeError("Havolada media topilmadi.")

            title = (info.get("title") or "Video").strip() or "Video"
            duration = int(info.get("duration") or 0)
            width = int(info["width"]) if info.get("width") else None
            height = int(info["height"]) if info.get("height") else None
            downloaded_file = resolve_downloaded_file(ydl, info, prefix)

        if not downloaded_file:
            raise RuntimeError("Video faylni yuklab bo'lmadi.")

        return downloaded_file, title, duration, width, height
    except Exception:
        cleanup_files_by_prefix(prefix)
        raise


def search_youtube(query: str, limit: int = 10) -> list[dict]:
    """Search YouTube videos quickly without downloading media."""
    clean_query = " ".join(query.split())[:150]
    if not clean_query:
        return []

    ydl_opts = {
        **COMMON_YDL_OPTS,
        "extract_flat": "in_playlist",
        "ignoreerrors": True,
        "default_search": "ytsearch",
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{clean_query}", download=False) or {}
        entries = info.get("entries") or []
        results = []
        for entry in entries:
            if not entry:
                continue
            vid_id = entry.get("id")
            if not vid_id or len(str(vid_id)) != 11:
                continue
            if entry.get("_type") not in (None, "url"):
                continue
            if entry.get("ie_key") not in (None, "Youtube"):
                continue
            results.append({
                "id": vid_id,
                "title": (entry.get("title") or "Noma'lum").strip() or "Noma'lum",
                "uploader": (entry.get("uploader") or "Noma'lum").strip() or "Noma'lum",
                "duration": int(entry.get("duration") or 0),
                "url": f"https://www.youtube.com/watch?v={vid_id}",
            })
        return results


def download_mp3_by_url(url: str, uid: str):
    """Download audio from URL and convert to MP3 within Telegram's size limit."""
    raw_prefix = f"raw_{uid}."
    raw_tmpl = os.path.join(DOWNLOAD_DIR, f"raw_{uid}.%(ext)s")
    mp3_file = os.path.join(DOWNLOAD_DIR, f"music_{uid}.mp3")

    ydl_opts = {
        **COMMON_YDL_OPTS,
        "format": "bestaudio/best",
        "outtmpl": raw_tmpl,
        "ffmpeg_location": FFMPEG_EXE,
        "progress_hooks": [make_size_abort_hook(MAX_RAW_AUDIO_BYTES)],
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if not info:
                raise RuntimeError("Audio ma'lumotlarini olib bo'lmadi.")
            if "entries" in info and info["entries"]:
                info = next((e for e in info["entries"] if e), None)
                if not info:
                    raise RuntimeError("Havolada audio topilmadi.")

            title = (info.get("title") or "Musiqa").strip() or "Musiqa"
            performer = (info.get("uploader") or "Noma'lum").strip() or "Noma'lum"
            duration = int(info.get("duration") or 0)
            downloaded_raw = resolve_downloaded_file(ydl, info, raw_prefix)

        if not downloaded_raw:
            raise RuntimeError("Audio fayl yuklanmadi.")

        if downloaded_raw.lower().endswith(".mp3") and os.path.getsize(downloaded_raw) <= MAX_TG_FILE_BYTES:
            shutil.move(downloaded_raw, mp3_file)
            return mp3_file, title, performer, duration

        bitrate = choose_mp3_bitrate(duration)
        cmd = [
            FFMPEG_EXE,
            "-y",
            "-threads", "2",
            "-i", downloaded_raw,
            "-vn",
            "-ar", "44100",
            "-ac", "2",
            "-b:a", bitrate,
            mp3_file,
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        if proc.returncode != 0 or not os.path.exists(mp3_file):
            lines = strip_ansi(proc.stderr or "").strip().splitlines()
            err_detail = lines[-1] if lines else "FFmpeg konvertatsiya xatosi"
            raise RuntimeError(err_detail)

        return mp3_file, title, performer, duration
    except Exception:
        if os.path.exists(mp3_file):
            try:
                os.remove(mp3_file)
            except OSError:
                pass
        raise
    finally:
        cleanup_files_by_prefix(raw_prefix)


async def send_media_reply(
    bot,
    chat_id: int,
    downloaded_file: str,
    title: str,
    duration: int,
    width: int | None,
    height: int | None,
    uid: str,
    file_size_mb: float,
) -> None:
    """Send downloaded photo, document, or video with appropriate Telegram method."""
    safe_title = html.escape(title[:80])
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🎵 MP3 (Audio) holatida yuklash", callback_data=f"url_mp3:{uid}")]
    ])

    is_image = downloaded_file.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
    action = ChatAction.UPLOAD_PHOTO if is_image else ChatAction.UPLOAD_VIDEO

    async def _upload():
        with open(downloaded_file, "rb") as media:
            if is_image:
                if file_size_mb > 9.5:
                    await bot.send_document(
                        chat_id=chat_id,
                        document=media,
                        caption=f"🖼 <b>{safe_title}</b>",
                        parse_mode="HTML",
                    )
                else:
                    await bot.send_photo(
                        chat_id=chat_id,
                        photo=media,
                        caption=f"🖼 <b>{safe_title}</b>",
                        parse_mode="HTML",
                    )
            else:
                await bot.send_video(
                    chat_id=chat_id,
                    video=media,
                    duration=duration or None,
                    width=width,
                    height=height,
                    supports_streaming=True,
                    caption=f"🎬 <b>{safe_title}</b>",
                    parse_mode="HTML",
                    reply_markup=keyboard,
                )

    await run_with_chat_action(bot, chat_id, action, _upload())


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    await update.message.reply_text(
        "Salom! 🎧 Men universal <b>Musiqa va Video</b> yuklovchi botman.\n\n"
        "✨ <b>Imkoniyatlarim:</b>\n"
        "1. Qo'shiq nomini yozing — YouTube'dan topib MP3 qilib beraman.\n"
        "2. Instagram, TikTok, YouTube yoki Pinterest havolasini yuboring — videoni va MP3 audiosini yuklab beraman!",
        parse_mode="HTML",
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text or not update.effective_chat:
        return

    text = update.message.text.strip()
    if not text:
        return

    chat_id = update.effective_chat.id
    user_id = update.effective_user.id if update.effective_user else chat_id

    url = clean_url(text)
    if url:
        if USER_ACTIVE_DOWNLOADS.get(user_id, 0) >= MAX_USER_CONCURRENT_DOWNLOADS:
            await update.message.reply_text(
                "⏳ Sizda hozir faol yuklamalar ketmoqda. Ular tugashini kuting."
            )
            return

        uid = uuid.uuid4().hex[:8]
        cache_set(URL_CACHE, uid, {"url": url, "title": "Audio"})
        msg = await update.message.reply_text("📥 Video yuklab olinmoqda, biroz kuting...")

        USER_ACTIVE_DOWNLOADS[user_id] = USER_ACTIVE_DOWNLOADS.get(user_id, 0) + 1
        uploaded = False
        try:
            loop = asyncio.get_running_loop()
            async with DOWNLOAD_SEMAPHORE:
                downloaded_file, title, duration, width, height = await loop.run_in_executor(
                    DOWNLOAD_EXECUTOR, download_media_from_url, url, uid
                )

            cache_set(URL_CACHE, uid, {"url": url, "title": title})

            file_size_mb = os.path.getsize(downloaded_file) / (1024 * 1024)
            if file_size_mb > MAX_TG_FILE_MB:
                await safe_edit(
                    msg,
                    f"⚠️ Fayl hajmi juda katta ({file_size_mb:.1f} MB). "
                    "Telegram botlar 50 MB gacha bo'lgan fayllarni yubora oladi.",
                )
                return

            await safe_edit(msg, "📤 Telegramga yuborilmoqda...")
            await send_media_reply(
                context.bot,
                chat_id,
                downloaded_file,
                title,
                duration,
                width,
                height,
                uid,
                file_size_mb,
            )
            uploaded = True
        except FileTooLargeError as e:
            await safe_edit(msg, f"⚠️ {e}")
        except Exception as e:
            logger.warning("URL yuklash xatosi (%s): %s", url, e)
            await safe_edit(
                msg,
                f"❌ Videoni yuklashda xatolik yuz berdi:\n<code>{format_error_message(e)}</code>",
                parse_mode="HTML",
            )
        finally:
            USER_ACTIVE_DOWNLOADS[user_id] = max(0, USER_ACTIVE_DOWNLOADS.get(user_id, 1) - 1)
            if USER_ACTIVE_DOWNLOADS[user_id] == 0:
                USER_ACTIVE_DOWNLOADS.pop(user_id, None)
            cleanup_files_by_prefix(f"vid_{uid}.")

        if uploaded:
            await safe_delete(msg)
        return

    msg = await update.message.reply_text(
        f"🔍 «<b>{html.escape(text[:100])}</b>» bo'yicha qidirilmoqda...",
        parse_mode="HTML",
    )
    try:
        loop = asyncio.get_running_loop()
        results = await run_with_chat_action(
            context.bot,
            chat_id,
            ChatAction.TYPING,
            loop.run_in_executor(SEARCH_EXECUTOR, search_youtube, text, 10),
        )

        if not results:
            await safe_edit(msg, "😔 Hech narsa topilmadi. Boshqa nom bilan qidirib ko'ring.")
            return

        search_uid = uuid.uuid4().hex[:8]
        cache_set(SEARCH_CACHE, search_uid, results)

        text_lines = ["🎧 <b>Qidiruv natijalari (MP3 uchun raqamni tanlang):</b>\n"]
        keyboard = []
        row = []

        for idx, item in enumerate(results, start=1):
            if item["duration"] > 0:
                mins, secs = divmod(item["duration"], 60)
                dur_str = f"{mins}:{secs:02d}"
            else:
                dur_str = "--:--"

            title_clean = html.escape(item["title"][:45])
            text_lines.append(f"{idx}. <b>{title_clean}</b> ({dur_str})")

            row.append(
                InlineKeyboardButton(str(idx), callback_data=f"dl_music:{search_uid}:{idx - 1}")
            )
            if len(row) == 5:
                keyboard.append(row)
                row = []
        if row:
            keyboard.append(row)

        await safe_edit(
            msg,
            "\n".join(text_lines),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
    except Exception as e:
        logger.warning("Qidiruv xatosi (%s): %s", text, e)
        await safe_edit(
            msg,
            f"❌ Qidiruvda xatolik yuz berdi:\n<code>{format_error_message(e)}</code>",
            parse_mode="HTML",
        )


async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.message:
        return

    chat_id = query.message.chat_id
    user_id = query.from_user.id if query.from_user else chat_id
    data = query.data or ""

    target_url = None
    display_title = "Audio"

    if data.startswith("dl_music:"):
        parts = data.split(":")
        if len(parts) != 3:
            await query.answer()
            return
        search_uid = parts[1]
        try:
            idx = int(parts[2])
        except ValueError:
            await query.answer()
            return

        results = SEARCH_CACHE.get(search_uid)
        if not results or idx < 0 or idx >= len(results):
            await query.answer("⚠️ Qidiruv natijalari eskirgan. Qaytadan qidiring.", show_alert=True)
            return
        target_url = results[idx]["url"]
        display_title = results[idx]["title"]

    elif data.startswith("url_mp3:"):
        parts = data.split(":")
        if len(parts) != 2:
            await query.answer()
            return
        url_uid = parts[1]
        cached = URL_CACHE.get(url_uid)
        if not cached:
            await query.answer("⚠️ Havola eskirgan. Ssilkani qaytadan yuboring.", show_alert=True)
            return
        if isinstance(cached, dict):
            target_url = cached.get("url")
            display_title = cached.get("title") or "Audio"
        else:
            target_url = cached
    else:
        await query.answer()
        return

    callback_key = f"{chat_id}:{data}"
    if callback_key in ACTIVE_CALLBACKS:
        await query.answer("⏳ Bu audio allaqachon tayyorlanmoqda, biroz kuting...")
        return

    if USER_ACTIVE_DOWNLOADS.get(user_id, 0) >= MAX_USER_CONCURRENT_DOWNLOADS:
        await query.answer("⏳ Avvalgi yuklamalaringiz tugashini kuting.", show_alert=True)
        return

    await query.answer()
    ACTIVE_CALLBACKS.add(callback_key)
    USER_ACTIVE_DOWNLOADS[user_id] = USER_ACTIVE_DOWNLOADS.get(user_id, 0) + 1

    uid = uuid.uuid4().hex[:8]
    status_msg = await query.message.reply_text(
        f"⏳ <b>{html.escape(display_title[:45])}</b> MP3 formatga o'tkazilmoqda...",
        parse_mode="HTML",
    )

    mp3_file = None
    uploaded = False
    try:
        loop = asyncio.get_running_loop()
        async with DOWNLOAD_SEMAPHORE:
            mp3_file, title, performer, duration = await loop.run_in_executor(
                DOWNLOAD_EXECUTOR, download_mp3_by_url, target_url, uid
            )

        file_size_mb = os.path.getsize(mp3_file) / (1024 * 1024)
        if file_size_mb > MAX_TG_FILE_MB:
            await safe_edit(
                status_msg,
                f"⚠️ Audio hajmi juda katta ({file_size_mb:.1f} MB). "
                "Telegram botlar 50 MB gacha bo'lgan audiolarni yubora oladi.",
            )
            return

        await safe_edit(status_msg, "📤 Audio Telegramga yuborilmoqda...")

        async def _send_audio():
            with open(mp3_file, "rb") as audio:
                await context.bot.send_audio(
                    chat_id=chat_id,
                    audio=audio,
                    title=title[:64],
                    performer=performer[:64],
                    duration=duration or None,
                    caption=f"🎵 <b>{html.escape(title[:80])}</b>",
                    parse_mode="HTML",
                )

        await run_with_chat_action(context.bot, chat_id, ChatAction.UPLOAD_VOICE, _send_audio())
        uploaded = True
    except FileTooLargeError as e:
        await safe_edit(status_msg, f"⚠️ {e}")
    except subprocess.TimeoutExpired:
        await safe_edit(status_msg, "❌ Audio konvertatsiya juda uzoq cho'zildi. Qaytadan urinib ko'ring.")
    except Exception as e:
        logger.warning("Audio yuklash xatosi (%s): %s", target_url, e)
        await safe_edit(
            status_msg,
            f"❌ Audio yuklashda xatolik:\n<code>{format_error_message(e)}</code>",
            parse_mode="HTML",
        )
    finally:
        ACTIVE_CALLBACKS.discard(callback_key)
        USER_ACTIVE_DOWNLOADS[user_id] = max(0, USER_ACTIVE_DOWNLOADS.get(user_id, 1) - 1)
        if USER_ACTIVE_DOWNLOADS[user_id] == 0:
            USER_ACTIVE_DOWNLOADS.pop(user_id, None)
        if mp3_file and os.path.exists(mp3_file):
            try:
                os.remove(mp3_file)
            except OSError:
                pass

    if uploaded:
        await safe_delete(status_msg)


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
    if not TELEGRAM_TOKEN or TELEGRAM_TOKEN == "BU_YERGA_YANGI_TOKENINGIZNI_YOZING":
        print("❌ XATOLIK: TELEGRAM_TOKEN kiritilmagan! Tokenni kiriting.")
        return

    cleanup_stale_downloads()

    request = HTTPXRequest(
        connection_pool_size=64,
        connect_timeout=30.0,
        read_timeout=180.0,
        write_timeout=180.0,
        media_write_timeout=180.0,
        pool_timeout=60.0,
    )
    get_updates_request = HTTPXRequest(
        connect_timeout=20.0,
        read_timeout=60.0,
        write_timeout=20.0,
        pool_timeout=10.0,
    )
    app = (
        ApplicationBuilder()
        .token(TELEGRAM_TOKEN)
        .request(request)
        .get_updates_request(get_updates_request)
        .concurrent_updates(32)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_error_handler(error_handler)

    print("✅ Bot muvaffaqiyatli ishga tushdi! To'xtatish uchun Ctrl+C bosing.")
    try:
        app.run_polling(drop_pending_updates=True)
    finally:
        SEARCH_EXECUTOR.shutdown(wait=False)
        DOWNLOAD_EXECUTOR.shutdown(wait=False)


if __name__ == "__main__":
    main()
