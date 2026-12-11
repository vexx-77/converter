"""Редактирование тегов аудио: ввод значений и применение."""
import logging
import os
import time

import ui
from bot import bot
from cards import deliver, download, show, show_busy
from convert import ConvError, make_cover, retag
from util import esc, new_job_dir, pending, remove_path, session_dir, get_session

LIMIT = 200


def ask(s, field):
    """Просит прислать значение поля; сама карточка превращается в подсказку."""
    pending[(s["chat_id"], s["uid"])] = {"sid": s["sid"], "field": field, "ts": time.time()}
    text = f"<b>ТЕГИ</b>\n<i>{ui.PROMPTS[field]}</i>"
    try:
        bot.edit_message_text(text, s["chat_id"], s["card_id"], reply_markup=ui.prompt_kb(s))
    except Exception as e:
        logging.warning("Не удалось показать подсказку: %s", e)


def cancel(s):
    pending.pop((s["chat_id"], s["uid"]), None)
    show(s, "tags")


def clear(s, field):
    if field == "cover":
        remove_path(s.get("cover"))
        s["cover"], s["drop_cover"] = None, True
    else:
        s[field] = None
    show(s, "tags")


def _delete(m):
    try:
        bot.delete_message(m.chat.id, m.message_id)
    except Exception:
        pass


def take_text(m):
    """Текст пользователя в ответ на подсказку. Возвращает True, если сообщение использовано."""
    p = pending.get((m.chat.id, m.from_user.id))
    if not p or p["field"] == "cover":
        return False
    s = get_session(p["sid"])
    if not s:
        pending.pop((m.chat.id, m.from_user.id), None)
        return False
    value = " ".join((m.text or "").split())[:LIMIT]
    if not value:
        return True
    del pending[(m.chat.id, m.from_user.id)]
    s[p["field"]] = value
    _delete(m)
    show(s, "tags")
    return True


def take_cover(m):
    """Картинка для обложки (фото или файл-изображение)."""
    p = pending.get((m.chat.id, m.from_user.id))
    if not p or p["field"] != "cover":
        return False
    s = get_session(p["sid"])
    if not s:
        pending.pop((m.chat.id, m.from_user.id), None)
        return False
    file_id = m.photo[-1].file_id if m.content_type == "photo" else m.document.file_id
    del pending[(m.chat.id, m.from_user.id)]
    folder = session_dir(s)
    raw = os.path.join(folder, "cover_src")
    try:
        info = bot.get_file(file_id)
        with open(raw, "wb") as f:
            f.write(bot.download_file(info.file_path))
        remove_path(s.get("cover"))
        s["cover"] = make_cover(raw, os.path.join(folder, "cover.jpg"))
        s["drop_cover"] = False
        note = None
    except ConvError as e:
        note = f"<b>Ошибка:</b> {esc(e)}"
    except Exception as e:
        logging.error("Обложка: %s", e)
        note = "<b>Ошибка:</b> не удалось скачать картинку."
    finally:
        remove_path(raw)
    _delete(m)
    show(s, "tags", note)
    return True


def apply(s):
    """Записывает теги и отправляет новый файл; имя файла строится из тегов."""
    s["busy"] = True
    show_busy(s, "Теги")
    workdir = new_job_dir()
    note = None
    try:
        src = download(s, workdir)
        title = ui.effective_title(s)
        res = retag(src, workdir, s["ext"], title, s.get("performer"), s.get("album"),
                    s.get("cover"), s.get("drop_cover"))
        sent = deliver(s, res)
        s["title"] = title
        s["file_id"] = sent.audio.file_id if sent.audio else s["file_id"]
        s["name"] = os.path.basename(res["path"])
        s["stem"] = res["name"]
        s["size"] = sent.audio.file_size if sent.audio else s.get("size")
        remove_path(s.get("cover"))
        s["cover"], s["drop_cover"] = None, False
        note = "<b>Готово:</b> новый файл отправлен"
    except ConvError as e:
        note = f"<b>Ошибка:</b> {esc(e)}"
    except Exception as e:
        logging.exception("Теги: %s", e)
        note = "<b>Ошибка:</b> не удалось сохранить теги."
    finally:
        remove_path(workdir)
        s["busy"] = False
    show(s, "tags", note)
