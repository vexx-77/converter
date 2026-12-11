import telebot

from config import TOKEN

if not TOKEN:
    raise SystemExit("Не задана переменная окружения TOKEN")

bot = telebot.TeleBot(TOKEN, parse_mode="HTML", threaded=True, num_threads=8)
