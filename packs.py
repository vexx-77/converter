"""Скачивание стикерпаков и эмодзи-паков архивом."""
import logging
import os
import time
import zipfile

from bot import bot
from cards import _edit, reply_params, show
from convert import TGS_OK, ConvError, probe, to_image, to_tgs, to_video
from util import esc, new_job_dir, new_session, remove_path, safe_name

ZIP_PART = 45 * 1024 * 1024    # запас до лимита отправки в 50 МБ


def open_pack(m, name, is_emoji):
    """Создаёт сессию-карточку для пака или возвращает None, если пак не найден."""
    try:
        st = bot.get_sticker_set(name)
    except Exception as e:
        logging.error("Пак %s: %s", name, e)
        return None
    valid = [x for x in st.stickers if TGS_OK or not x.is_animated]
    return new_session(kind="pack", uid=m.from_user.id, chat_id=m.chat.id, msg_id=m.message_id, card_id=None,
                       pack_name=name, pack_title=st.title or name, count=len(valid),
                       skipped=len(st.stickers) - len(valid), is_emoji=is_emoji, stem=name)


def run(s, mode):
    s["busy"] = True
    workdir = new_job_dir()
    skipped, files = 0, []
    try:
        st = bot.get_sticker_set(s["pack_name"])
        items = [x for x in st.stickers if TGS_OK or not x.is_animated]
        total, last = len(items), 0.0
        for i, stk in enumerate(items, 1):
            try:
                files.append(_one(stk, i, workdir, mode))
            except Exception as e:
                skipped += 1
                logging.error("Стикер %s: %s", i, e)
            if time.time() - last > 1.5 or i == total:
                last = time.time()
                pct = f"{i / total * 100:.0f}"
                _edit(s, f"<b>ОБРАБОТКА</b>\n<blockquote>Обработано: {i} из {total} ({pct}%)</blockquote>")
        if not files:
            raise ConvError("Не удалось обработать ни одного стикера.")
        _send_zips(s, files, workdir)
        note = "<b>Готово:</b> архив отправлен" + (f"\nПропущено стикеров: {skipped}" if skipped else "")
    except ConvError as e:
        note = f"<b>Ошибка:</b> {esc(e)}"
    except Exception as e:
        logging.exception("Пак: %s", e)
        note = "<b>Ошибка:</b> не удалось собрать архив. Возможно, он слишком большой."
    finally:
        remove_path(workdir)
        s["busy"] = False
    show(s, "main", note)


def _one(stk, idx, workdir, mode):
    info = bot.get_file(stk.file_id)
    ext = os.path.splitext(info.file_path)[1] or (".tgs" if stk.is_animated else ".webm" if stk.is_video else ".webp")
    raw = os.path.join(workdir, f"raw_{idx}{ext}")
    with open(raw, "wb") as f:
        f.write(bot.download_file(info.file_path))
    name = f"{idx:03d}"
    if mode == "orig":
        return raw, name + ext
    if stk.is_animated:
        res = to_tgs(raw, workdir, name, "gif")
    elif stk.is_video:
        res = to_video(raw, workdir, name, "mp4", probe(raw))
    else:
        res = to_image(raw, workdir, name, "png", trim=True)
    remove_path(raw)
    return res["path"], os.path.basename(res["path"])


def _send_zips(s, files, workdir):
    base = safe_name(s["pack_title"], "pack")
    parts, cur, size = [], [], 0
    for path, arc in files:
        n = os.path.getsize(path)
        if cur and size + n > ZIP_PART:
            parts.append(cur)
            cur, size = [], 0
        cur.append((path, arc))
        size += n
    parts.append(cur)
    for i, part in enumerate(parts, 1):
        zname = os.path.join(workdir, f"{base}.zip" if len(parts) == 1 else f"{base}_часть{i}.zip")
        with zipfile.ZipFile(zname, "w", zipfile.ZIP_STORED) as zf:
            for path, arc in part:
                zf.write(path, arc)
        with open(zname, "rb") as f:
            bot.send_document(s["chat_id"], f, reply_parameters=reply_params(s))
        remove_path(zname)
