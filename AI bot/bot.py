import logging
from google import genai
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

TELEGRAM_TOKEN = "8694294500:AAHSJWBktcCB6lk2oBcW3ia4wedkI1H782Q"
GEMINI_API_KEY = "AQ.Ab8RN6LkSRMjat66mSg47WbuUGU3Z_aDGixyDvycX8OB_8Cg8w"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)

ai_client = genai.Client(api_key=GEMINI_API_KEY)

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Salom! Men Mamadaliyev's AI Asisstenti bo'laman. Savolingizni yozing!")

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_message = update.message.text
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")

    try:
        response = ai_client.models.generate_content(
            model="gemini-3.6-flash",
            contents=user_message,
        )
        await update.message.reply_text(response.text)

    except Exception as e:
        print(f"XATOLIK YUZ BERDI: {e}")
        await update.message.reply_text("Kechirasiz, javob tayyorlashda xatolik yuz berdi.")

def main():
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    print("🤖 Bot qayta ishga tushdi...")
    app.run_polling()

if __name__ == "__main__":
    main()