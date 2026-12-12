# Linux VPS (Ubuntu / Debian) ga o'rnatish qo'llanmasi

## 1-usul: Docker Compose bilan (Eng oson va tavsiya etiladi)

1. Serverga SSH orqali kiring va Docker o'rnating (agar o'rnatilmagan bo'lsa):
```bash
sudo apt update && sudo apt install -y git curl
curl -fsSL https://get.docker.com | sudo sh
```

2. Loyihani serverga yuklang (`AI bot` papkasiga kiring):
```bash
git clone https://github.com/cybersecurity967/python-bot.git /opt/music-bot
cd "/opt/music-bot/AI bot"
```

3. `.env` faylini yarating va Telegram bot tokeningizni kiriting:
```bash
cp .env.example .env
nano .env
```
`TELEGRAM_TOKEN=...` qatoriga `@BotFather` dan olingan yangi tokenni yozing va saqlang (`Ctrl+O`, `Enter`, `Ctrl+X`).

4. Botni ishga tushiring:
```bash
docker compose up -d --build
```

5. Loglarni tekshirish va boshqarish:
```bash
docker compose logs -f
docker compose restart
docker compose down
```

---

## 2-usul: Docker siz (`systemd` + Python venv)

1. Kerakli paketlarni o'rnating:
```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip ffmpeg git
```

2. Loyihani klonlang va virtual muhit yarating:
```bash
git clone https://github.com/cybersecurity967/python-bot.git /opt/music-bot
python3 -m venv /opt/music-bot/venv
/opt/music-bot/venv/bin/pip install --upgrade pip
/opt/music-bot/venv/bin/pip install -r "/opt/music-bot/AI bot/requirements.txt"
```

3. `.env` faylini sozlang:
```bash
cp "/opt/music-bot/AI bot/.env.example" "/opt/music-bot/AI bot/.env"
nano "/opt/music-bot/AI bot/.env"
```

4. `systemd` servisini yoqing:
```bash
sudo cp "/opt/music-bot/AI bot/music-bot.service" /etc/systemd/system/music-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now music-bot
```

5. Status va loglarni ko'rish:
```bash
sudo systemctl status music-bot
sudo journalctl -u music-bot -f
```

---

## Eslatma: YouTube bot-tekshiruvi chiqsa (`Sign in to confirm you're not a bot`)
Brauzerdan YouTube cookies ni eksport qilib, serverdagi `/opt/music-bot/AI bot/cookies.txt` fayliga joylashtiring. Bot uni avtomatik taniydi (Docker Compose ishlatayotgan bo'lsangiz, `docker-compose.yml` dagi `volumes:` qatorini ochib `docker compose up -d` qiling).
