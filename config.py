import logging
import os
import signal
import sys

try:
    import static_ffmpeg
    static_ffmpeg.add_paths()
except Exception as e:  # ffmpeg может быть установлен в системе
    print(f"static_ffmpeg: {e}", file=sys.stderr)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMP_DIR = os.path.join(BASE_DIR, "temp")
LOG_DIR = os.path.join(BASE_DIR, "app", "data")

TOKEN = os.getenv("TOKEN")


def _int_env(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


ADMIN_ID = _int_env("ADMIN_ID", 0)
MAX_JOBS = max(1, _int_env("MAX_JOBS", 2))          # одновременных запусков ffmpeg
FFMPEG_TIMEOUT = _int_env("FFMPEG_TIMEOUT", 300)    # секунд на одну операцию

MEM_LIMIT_MB = _int_env("MEM_LIMIT_MB", 2048)       # потолок памяти одного процесса ffmpeg, 0 - без лимита
MIN_FREE_MB = _int_env("MIN_FREE_MB", 400)          # не начинать тяжёлую задачу, если свободно меньше
MEM_WAIT = _int_env("MEM_WAIT", 90)                 # сколько секунд ждать освобождения памяти

TTL = 900                          # жизнь сессий и временных файлов, сек
MAX_DOWNLOAD = 20 * 1024 * 1024    # лимит Bot API на скачивание
MAX_UPLOAD = 50 * 1024 * 1024      # лимит Bot API на отправку


def setup_logging():
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(TEMP_DIR, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(os.path.join(LOG_DIR, "logs.log"), encoding="utf-8"),
            logging.FileHandler(os.path.join(BASE_DIR, "logs.txt"), encoding="utf-8"),
        ],
    )
    signal.signal(signal.SIGINT, lambda sig, frame: os._exit(0))
