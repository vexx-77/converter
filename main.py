import logging

from config import setup_logging

setup_logging()

from bot import bot          # noqa: E402
import handlers              # noqa: E402,F401  (регистрирует обработчики)
from util import clear_temp, start_cleanup  # noqa: E402

if __name__ == "__main__":
    clear_temp()
    start_cleanup()
    logging.info("Бот запущен.")
    bot.infinity_polling(timeout=20, long_polling_timeout=30)
