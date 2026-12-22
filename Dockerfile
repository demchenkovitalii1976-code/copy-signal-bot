FROM python:3.12-slim
WORKDIR /app
COPY bot.py config.json ./
ENV BOT_DB=/data/bot.db PYTHONUNBUFFERED=1
RUN mkdir -p /data
CMD ["python3", "bot.py"]
