import os
import re
import html
import uuid
import shutil
import asyncio
import subprocess
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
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

# Tokenni shu yerga yozing (yoki Render Environment Variables ga TELEGRAM_TOKEN nomi bilan qo'shing):
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "8942577910:AAGdH8nKorKmvMte6lk7EGez7oY7U2MGf4g")

# Render (Linux) da tizim ffmpeg'ini, kompyuterda esa imageio_ffmpeg'ni avtomatik oladi
FFMPEG_EXE = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()

DOWNLOAD_DIR = "downloads"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

SEARCH_CACHE = {}
URL_CACHE = {}

# Tarmoq, DNS va YouTube himoyasini aylanib o'tish sozlamalari
COMMON_YDL_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "geo_bypass": True,
    "nocheckcertificate": True,
    "source_address": "0.0.0.0",
    "retries": 10,
    "fragment_retries": 10,
    "socket_timeout": 30,
    "extractor_args": {
        "youtube": {
            "player_client": ["ios", "android", "tv", "web"],
        }
    },
}


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Salom! 🎧 Men universal <b>Musiqa va Video</b> yuklovchi botman.\n\n"
        "✨ <b>Imkoniyatlarim:</b>\n"
        "1. Qo'shiq nomini yozing — YouTube'dan topib MP3 qilib beraman.\n"
        "2. Instagram, TikTok, YouTube yoki Pinterest havolasini yuboring — videoni va MP3 audiosini yuklab beraman!",
        parse_mode="HTML",
    )


def download_media_from_url(url: str, uid: str):
    output_tmpl = os.path.join(DOWNLOAD_DIR, f"vid_{uid}.%(ext)s")
    ydl_opts = {
        **COMMON_YDL_OPTS,
        "outtmpl": output_tmpl,
        "ffmpeg_location": FFMPEG_EXE,
        "format": (
            "bestvideo[vcodec^=avc1][height<=720][filesize<42M]+bestaudio[ext=m4a]/"
            "bestvideo[vcodec^=avc1][height<=720][filesize_approx<42M]+bestaudio[ext=m4a]/"
            "best[vcodec^=avc1][height<=1080][ext=mp4]/"
            "bestvideo[height<=720]+bestaudio/"
            "best[ext=mp4]/best"
        ),
        "merge_output_format": "mp4",
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if "entries" in info and info["entries"]:
            info = info["entries"][0]
        title = info.get("title") or "Video"
        duration = int(info.get("duration") or 0)
        width = info.get("width")
        height = info.get("height")

    downloaded_file = None
    for f in os.listdir(DOWNLOAD_DIR):
        if f.startswith(f"vid_{uid}."):
            downloaded_file = os.path.join(DOWNLOAD_DIR, f)
            break

    if not downloaded_file or not os.path.exists(downloaded_file):
        raise Exception("Video faylni yuklab bo'lmadi.")

    return downloaded_file, title, duration, width, height


def search_youtube(query: str, limit: int = 10):
    ydl_opts = {
        **COMMON_YDL_OPTS,
        "format": "bestaudio/best",
        "extract_flat": "in_playlist",
        "default_search": "ytsearch",
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
        entries = info.get("entries", [])
        results = []
        for entry in entries:
            if not entry or not entry.get("id"):
                continue
            results.append({
                "id": entry.get("id"),
                "title": entry.get("title") or "Noma'lum",
                "uploader": entry.get("uploader") or "Noma'lum",
                "duration": int(entry.get("duration") or 0),
                "url": f"https://www.youtube.com/watch?v={entry.get('id')}",
            })
        return results


def download_
