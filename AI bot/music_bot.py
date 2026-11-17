import os
import sys
import re
import html
import uuid
import shutil
import asyncio
import subprocess

# 1. yt-dlp ni import qilishdan OLDIN eng so'nggi versiyaga yangilash
try:
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "-U", "--pre", "yt-dlp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=45,
        check=False,
    )
except Exception:
    pass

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

# Tokenni Render Environment Variables'dan oladi yoki shu yerdagi qiymatni ishlatadi:
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "8942577910:AAGdH8nKorKmvMte6lk7EGez7oY7U2MGf4g")

FFMPEG_EXE = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()
DOWNLOAD_DIR = "downloads"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

SEARCH_CACHE = {}
URL_CACHE = {}

# Qotib qolmasligi uchun tezkor sozlamalar (retries=2, timeout=15)
COMMON_YDL_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "geo_bypass": True,
    "nocheckcertificate": True,
    "source_address": "0.0.0.0",
    "retries": 2,
    "fragment_retries": 2,
    "socket_timeout": 15,
    "extractor_args": {
        "youtube": {
            "player_client": ["android_vr", "tv", "web_embedded"],
        }
    },
}


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Salom! 🎧 Men universal <b>Musiqa va Video</b> yuklovchi botman.\n\n"
        "✨ <b>Imkoniyatlarim:</b>\n"
        "1. Qo'shiq nomini yozing — topib MP3/Audio qilib beraman.\n"
        "2. Instagram, TikTok, YouTube yoki Pinterest havolasini yuboring — videoni va audiosini yuklab beraman!",
        parse_mode="HTML",
    )


def download_media_from_url(url: str, uid: str):
    output_tmpl = os.path.join(DOWNLOAD_DIR, f"vid_{uid}.%(ext)s")
    ydl_opts = {
        **COMMON_YDL_OPTS,
        "outtmpl": output_tmpl,
        "ffmpeg_location": FFMPEG_EXE,
        "format": (
            "best[vcodec^=avc1][height<=720][ext=mp4]/"
            "bestvideo[vcodec^=avc1][height<=720][filesize<40M]+bestaudio[ext=m4a]/"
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


def download_audio_fast(url: str, uid: str, fallback_query: str = ""):
    raw_tmpl = os.path.join(DOWNLOAD_DIR, f"audio_{uid}.%(ext)s")

    # m3u8 (sekin) oqimlarni chetlab o'tib, to'g'ridan-to'g'ri m4a/mp3 tortish
    ydl_opts = {
        **COMMON_YDL_OPTS,
        "format": "bestaudio[ext=m4a][protocol^=http]/bestaudio[ext=mp3][protocol^=http]/bestaudio[protocol^=http]/bestaudio/best",
        "outtmpl": raw_tmpl,
        "ffmpeg_location": FFMPEG_EXE,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if "entries" in info and info["entries"]:
                info = info["entries"][0]
            title = info.get("title") or fallback_query or "Musiqa"
            performer = info.get("uploader") or "Noma'lum"
            duration = int(info.get("duration") or 0)
    except Exception as yt_err:
        # Agar YouTube Render IP'sini bloklasa, avtomatik SoundCloud'dan tortadi
        if not fallback_query:
            raise yt_err
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"scsearch1:{fallback_query}", download=True)
            entries = info.get("entries", [])
            if not entries:
                raise yt_err
            info = entries[0]
            title = info.get("title") or fallback_query
            performer = info.get("uploader") or "Noma'lum"
            duration = int(info.get("duration") or 0)

    downloaded_file = None
    for f in os.listdir(DOWNLOAD_DIR):
        if f.startswith(f"audio_{uid}."):
            downloaded_file = os.path.join(DOWNLOAD_DIR, f)
            break

    if not downloaded_file or not os.path.exists(downloaded_file):
        raise Exception("Audio fayl yuklanmadi.")

    # Agar fayl tayyor .m4a yoki .mp3 bo'lsa, FFmpeg bilan vaqt yo'qotmasdan darhol qaytaramiz
    if downloaded_file.lower().endswith((".m4a", ".mp3")):
        return downloaded_file, title, performer, duration

    # Faqat boshqa format (.webm/.opus) bo'lsagina tezkor 128k MP3 ga o'tkazamiz
    mp3_file = os.path.join(DOWNLOAD_DIR, f"music_{uid}.mp3")
    cmd = [
        FFMPEG_EXE,
        "-y",
        "-i", downloaded_file,
        "-vn",
        "-ar", "44100",
        "-ac", "2",
        "-b:a", "128k",
        mp3_file,
    ]
    subprocess.run(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=60,
        check=True,
    )

    try:
        os.remove(downloaded_file)
    except Exception:
        pass

    return mp3_file, title, performer, duration


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    text = update.message.text.strip()
    chat_id = update.effective_chat.id

    url_match = re.search(r"https?://[^\s]+", text)
    if url_match:
        url = url_match.group(0)
        uid = uuid.uuid4().hex[:8]
        URL_CACHE[uid] = url

        msg = await update.message.reply_text("📥 Video yuklab olinmoqda, biroz kuting...")
        downloaded_file = None

        try:
            loop = asyncio.get_running_loop()
            downloaded_file, title, duration, width, height = await asyncio.wait_for(
                loop.run_in_executor(None, download_media_from_url, url, uid),
                timeout=90.0,
            )

            file_size_mb = os.path.getsize(downloaded_file) / (1024 * 1024)
            if file_size_mb > 49.5:
                await msg.edit_text(
                    f"⚠️ Video hajmi juda katta ({file_size_mb:.1f} MB). "
                    "Telegram botlar 50 MB gacha bo'lgan videolarni yubora oladi."
                )
                return

            await msg.edit_text("📤 Video Telegramga yuborilmoqda...")

            safe_title = html.escape(title[:80])
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("🎵 MP3 (Audio) holatida yuklash", callback_data=f"url_mp3:{uid}")]
            ])

            with open(downloaded_file, "rb") as media:
                if downloaded_file.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                    await context.bot.send_photo(
                        chat_id=chat_id,
                        photo=media,
                        caption=f"🖼 <b>{safe_title}</b>",
                        parse_mode="HTML",
                    )
                else:
                    await context.bot.send_video(
                        chat_id=chat_id,
                        video=media,
                        duration=duration or None,
                        width=width or None,
                        height=height or None,
                        supports_streaming=True,
                        caption=f"🎬 <b>{safe_title}</b>",
                        parse_mode="HTML",
                        reply_markup=keyboard,
                    )
            await msg.delete()

        except asyncio.TimeoutError:
            await msg.edit_text("⚠️ Yuklash vaqti cho'zilib ketdi. Qaytadan urinib ko'ring.")
        except Exception as e:
            err_msg = html.escape(str(e)[:150])
            await msg.edit_text(
                f"❌ Videoni yuklashda xatolik yuz berdi:\n<code>{err_msg}</code>",
                parse_mode="HTML",
            )
        finally:
            if downloaded_file and os.path.exists(downloaded_file):
                try:
                    os.remove(downloaded_file)
                except Exception:
                    pass
        return

    msg = await update.message.reply_text(f"🔍 «{html.escape(text)}» bo'yicha qidirilmoqda...")
    try:
        loop = asyncio.get_running_loop()
        results = await asyncio.wait_for(
            loop.run_in_executor(None, search_youtube, text, 10),
            timeout=30.0,
        )

        if not results:
            await msg.edit_text("😔 Hech narsa topilmadi. Boshqa nom bilan qidirib ko'ring.")
            return

        SEARCH_CACHE[chat_id] = results
        text_lines = ["🎧 <b>Qidiruv natijalari (Yuklash uchun raqamni tanlang):</b>\n"]
        keyboard = []
        row = []

        for idx, item in enumerate(results, start=1):
            mins, secs = divmod(item["duration"], 60)
            dur_str = f"{mins}:{secs:02d}"
            title_clean = html.escape(item["title"][:45])
            text_lines.append(f"{idx}. <b>{title_clean}</b> ({dur_str})")

            row.append(InlineKeyboardButton(str(idx), callback_data=f"dl_music:{idx - 1}"))
            if len(row) == 5:
                keyboard.append(row)
                row = []
        if row:
            keyboard.append(row)

        await msg.edit_text(
            "\n".join(text_lines),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
    except Exception as e:
        err_msg = html.escape(str(e)[:150])
        await msg.edit_text(f"❌ Qidiruvda xatolik yuz berdi: {err_msg}")


async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    chat_id = query.message.chat_id
    data = query.data
    uid = uuid.uuid4().hex[:8]

    target_url = None
    display_title = "Audio"

    if data.startswith("dl_music:"):
        idx = int(data.split(":")[1])
        results = SEARCH_CACHE.get(chat_id)
        if not results or idx >= len(results):
            await query.message.reply_text("⚠️ Qidiruv natijalari eskirgan. Qaytadan qidiring.")
            return
        target_url = results[idx]["url"]
        display_title = results[idx]["title"]

    elif data.startswith("url_mp3:"):
        url_uid = data.split(":")[1]
        target_url = URL_CACHE.get(url_uid)
        if not target_url:
            await query.message.reply_text("⚠️ Havola eskirgan. Ssilkani qaytadan yuboring.")
            return
    else:
        return

    status_msg = await query.message.reply_text(
        f"⏳ <b>{html.escape(display_title[:45])}</b> yuklab olinmoqda...",
        parse_mode="HTML",
    )

    audio_file = None
    try:
        loop = asyncio.get_running_loop()
        audio_file, title, performer, duration = await asyncio.wait_for(
            loop.run_in_executor(None, download_audio_fast, target_url, uid, display_title),
            timeout=90.0,
        )

        await status_msg.edit_text("📤 Audio Telegramga yuborilmoqda...")

        with open(audio_file, "rb") as audio:
            await context.bot.send_audio(
                chat_id=chat_id,
                audio=audio,
                title=title,
                performer=performer,
                duration=duration or None,
                caption=f"🎵 <b>{html.escape(title[:80])}</b>",
                parse_mode="HTML",
            )
        await status_msg.delete()
    except asyncio.TimeoutError:
        await status_msg.edit_text("⚠️ Serverda yuklash vaqti cho'zilib ketdi. Boshqa variantni tanlab ko'ring.")
    except Exception as e:
        err_msg = html.escape(str(e)[:150])
        await status_msg.edit_text(f"❌ Audio yuklashda xatolik: {err_msg}")
    finally:
        if audio_file and os.path.exists(audio_file):
            try:
                os.remove(audio_file)
            except Exception:
                pass


def main():
    if not TELEGRAM_TOKEN or TELEGRAM_TOKEN == "BU_YERGA_TOKENINGIZNI_YOZING":
        print("❌ XATOLIK: TELEGRAM_TOKEN kiritilmagan!")
        return

    request = HTTPXRequest(
        connect_timeout=30.0,
        read_timeout=180.0,
        write_timeout=180.0,
        pool_timeout=60.0,
    )
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).request(request).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(button_callback))

    print("✅ Bot muvaffaqiyatli ishga tushdi!")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
