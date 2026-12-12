import html
import logging
import os
import random
import re
import shutil
import string
import threading
import time

from config import TEMP_DIR, TTL

# sid -> данные сессии (один отправленный файл), (chat_id, user_id) -> ожидание ввода текста/фото
sessions = {}
pending = {}


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=False)


def rand(n=6, chars=string.ascii_lowercase + string.digits):
    return "".join(random.choice(chars) for _ in range(n))


def remove_path(path):
    if not path or not os.path.exists(path):
        return
    try:
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            os.remove(path)
    except Exception:
        pass


def clear_temp():
    if os.path.isdir(TEMP_DIR):
        for name in os.listdir(TEMP_DIR):
            remove_path(os.path.join(TEMP_DIR, name))


def new_job_dir():
    path = os.path.join(TEMP_DIR, "job_" + rand(8))
    os.makedirs(path, exist_ok=True)
    return path


_BAD = re.compile(r'[\x00-\x1f<>:"/\\|?*]')


def safe_name(s, default="file", limit=100):
    """Имя файла без запрещённых символов."""
    s = re.sub(r"\s+", " ", _BAD.sub("_", s or "")).strip(" .")
    return s[:limit].strip(" .") or default


def fmt_size(n):
    if not n:
        return "неизвестно"
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{n:.0f} {unit}" if unit == "Б" else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024


def fmt_dur(sec):
    if not sec:
        return None
    sec = int(sec)
    h, rest = divmod(sec, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def new_session(**data):
    data["sid"] = rand(6)
    data["ts"] = time.time()
    sessions[data["sid"]] = data
    return data


def get_session(sid):
    s = sessions.get(sid)
    if s:
        s["ts"] = time.time()
    return s


def session_dir(s):
    """Папка сессии для обложки; живёт, пока жива сессия."""
    path = os.path.join(TEMP_DIR, "sess_" + s["sid"])
    os.makedirs(path, exist_ok=True)
    return path


def drop_session(sid):
    s = sessions.pop(sid, None)
    remove_path(os.path.join(TEMP_DIR, "sess_" + sid))
    for key, p in list(pending.items()):
        if p.get("sid") == sid:
            del pending[key]
    return s


def _cleanup_loop():
    while True:
        try:
            now = time.time()
            for sid, s in list(sessions.items()):
                if now - s["ts"] > TTL:
                    drop_session(sid)
            for key, p in list(pending.items()):
                if now - p.get("ts", 0) > TTL:
                    pending.pop(key, None)
            if os.path.isdir(TEMP_DIR):
                for name in os.listdir(TEMP_DIR):
                    path = os.path.join(TEMP_DIR, name)
                    if name.startswith("pk_"):
                        continue        # ими управляет newpack
                    if name.startswith("sess_"):
                        if name[5:] not in sessions:
                            remove_path(path)
                    elif now - os.path.getmtime(path) > TTL:
                        remove_path(path)
        except Exception as e:
            logging.error(f"Ошибка очистки: {e}")
        time.sleep(30)


def start_cleanup():
    threading.Thread(target=_cleanup_loop, daemon=True).start()


def folder_stats():
    count, size = 0, 0
    for root, _, files in os.walk(TEMP_DIR):
        for f in files:
            try:
                size += os.path.getsize(os.path.join(root, f))
                count += 1
            except OSError:
                pass
    return count, size / (1024 * 1024)
