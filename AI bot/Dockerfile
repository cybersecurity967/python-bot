FROM python:3.11-slim

RUN apt-get update && apt-get install -y ffmpeg git && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chmod -R 777 /app

RUN mkdir -p /tmp/www && echo "Bot is running!" > /tmp/www/index.html

CMD ["sh", "-c", "python3 -m http.server 10000 --directory /tmp/www & python3 music_bot.py"]
