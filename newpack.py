"""Создание стикерпаков и эмодзи-паков через бота: /newpack.

Паки создаются через Bot API на аккаунт пользователя (user_id). Ссылка такого пака всегда
заканчивается на _by_юзернейм_бота: это требование Telegram, обойти его через токен бота нельзя.
"""
import logging
import os
import re
import threading
import time
import zipfile

import emoji as emoji_lib
from telebot import types
from telebot.apihelper import ApiTelegramException

import ui
from bot import bot
from config import MAX_DOWNLOAD, TEMP_DIR
from convert import IMAGE_EXT, PACK_MAX, VIDEO_EXT, ConvError, pack_item
from util import esc, rand, remove_path

TTL = 3600                      # состояние диалога живёт час без активности
ZIP_FILE_CAP = 50 * 1024 * 1024  # один файл внутри архива
ZIP_TOTAL_CAP = 400 * 1024 * 1024
DEFAULT_EMOJI = "\U0001F600"
PACK_RE = re.compile(r"(?:addstickers|addemoji)/([A-Za-z0-9_]+)")
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")

states = {}
_me = {}
Btn = types.InlineKeyboardButton


# ---------- вспомогательное ----------
def bot_username():
    if "u" not in _me:
        _me["u"] = bot.get_me().username
    return _me["u"]


def suffix():
    return f"_by_{bot_username()}"


def kind_by_ext(ext):
    ext = (ext or "").lower()
    if ext == "tgs":
        return "tgs"
    if ext == "gif" or ext in VIDEO_EXT:
        return "video"
    if ext in IMAGE_EXT:
        return "image"
    return None


def capacity(st):
    return PACK_MAX[st["type"]]


def pack_url(st):
    path = "addemoji" if st["type"] == "custom_emoji" else "addstickers"
    return f"https://t.me/{path}/{st['name']}"


def type_label(st):
    if st["type"] == "custom_emoji":
        return "Эмодзи (адаптивные)" if st.get("repaint") else "Эмодзи"
    return "Стикеры"


def emojis_in(text, limit=20):
    out = []
    for e in emoji_lib.emoji_list(text or ""):
        if e["emoji"] not in out:
            out.append(e["emoji"])
    return out[:limit]


def parse_short(text):
    """Из текста пользователя достаёт короткое имя ссылки. Возвращает (имя, ошибка)."""
    t = (text or "").strip()
    m = PACK_RE.search(t)
    if m:
        t = m.group(1)
    t = t.strip().strip("/")
    sfx = suffix()
    if t.lower().endswith(sfx.lower()):
        t = t[: -len(sfx)]
    if not t:
        return None, "Ссылка пустая."
    if not NAME_RE.match(t):
        return None, "Можно только английские буквы, цифры и _, начинать нужно с буквы."
    if "__" in t or t.endswith("_"):
        return None, "Нельзя два подчёркивания подряд, и в конце тоже: дальше идёт _by_."
    if len(t) + len(sfx) > 64:
        return None, f"Слишком длинно: вместе с окончанием {sfx} можно не больше 64 символов."
    return t, None


def is_free(name):
    """True - свободно, False - занято, None - узнать не удалось."""
    try:
        bot.get_sticker_set(name)
        return False
    except ApiTelegramException as e:
        if "STICKERSET_INVALID" in str(e).upper() or "invalid" in str(e).lower():
            return True
        logging.warning("Проверка ссылки: %s", e)
        return None


def _delete(m):
    try:
        bot.delete_message(m.chat.id, m.message_id)
    except Exception:
        pass


# ---------- состояние и карточка ----------
def _new_state(uid, chat_id):
    return {"uid": uid, "chat_id": chat_id, "step": "type", "type": "regular", "repaint": False, "title": None,
            "name": None, "items": [], "card_id": None, "ts": time.time(), "note": None, "emoji_mode": None,
            "emoji_one": None, "emoji_each": [], "zip": None, "seq": 0, "lock": threading.RLock(),
            "last_edit": 0.0, "timer": None, "dir": os.path.join(TEMP_DIR, f"pk_{uid}_{rand(6)}")}


def cancel(uid, notify=True):
    st = states.pop(uid, None)
    if not st:
        return False
    remove_path(st["dir"])
    if notify and st.get("card_id"):
        try:
            bot.edit_message_text("<b>НОВЫЙ ПАК</b>\n<i>Создание отменено.</i>", st["chat_id"], st["card_id"])
        except Exception:
            pass
    return True


def start(m):
    uid = m.from_user.id
    old = states.get(uid)
    if old and old["step"] == "work":
        bot.reply_to(m, "Пак ещё создаётся, подожди окончания.")
        return
    cancel(uid, notify=False)
    st = _new_state(uid, m.chat.id)
    os.makedirs(st["dir"], exist_ok=True)
    states[uid] = st
    text, markup = screen(st)
    st["card_id"] = bot.send_message(m.chat.id, text, reply_markup=markup).message_id


def _kb(*rows):
    return ui.kb(*rows)


def _b(text, act):
    return Btn(text, callback_data=f"np:{act}")


def _head(st):
    lines = [f"Тип: {type_label(st)}"]
    if st.get("title"):
        lines.append(f"Название: {esc(st['title'])}")
    if st.get("name"):
        lines.append(f"Ссылка: {esc(pack_url(st))}")
    return lines


def screen(st):
    step, note = st["step"], st.get("note")
    tail = f"\n\n{note}" if note else ""
    cancel_row = [_b("Отмена", "cancel")]
    n, cap = len(st["items"]), capacity(st)

    if step == "type":
        return ("<b>НОВЫЙ ПАК</b>\n<blockquote>Стикеры: до 120 штук\nЭмодзи: до 200 штук, размер 100x100</blockquote>\n"
                "<i>Что создаём?</i>" + tail,
                _kb([_b("Стикеры", "kind:regular"), _b("Эмодзи", "kind:custom_emoji")], cancel_row))
    if step == "repaint":
        return ("<b>НОВЫЙ ПАК</b>\n<blockquote>Адаптивные эмодзи перекрашиваются под цвет текста. "
                "Подходят однотонные силуэты.</blockquote>\n<i>Какие эмодзи делаем?</i>" + tail,
                _kb([_b("Обычные", "rep:0"), _b("Адаптивные", "rep:1")], cancel_row))
    if step == "title":
        return (f"<b>НОВЫЙ ПАК</b>\n<blockquote>{chr(10).join(_head(st))}</blockquote>\n"
                "<i>Пришли название пака, до 64 символов.</i>" + tail, _kb(cancel_row))
    if step == "link":
        sfx = suffix()
        return (f"<b>НОВЫЙ ПАК</b>\n<blockquote>{chr(10).join(_head(st))}</blockquote>\n"
                f"<i>Пришли ссылку: английские буквы, цифры и _, начинается с буквы. "
                f"Окончание {esc(sfx)} добавится само, этого требует Telegram. "
                f"Например, my_pack станет my_pack{esc(sfx)}.</i>" + tail, _kb(cancel_row))
    if step == "collect":
        rows = [[_b("Готово", "done"), _b("Убрать последний", "undo")],
                [_b("Скопировать пак", "copy"), _b("Очистить", "clear")], cancel_row]
        lines = _head(st) + [f"Файлов: {n} из {cap}"]
        return (f"<b>НОВЫЙ ПАК</b>\n<blockquote>{chr(10).join(lines)}</blockquote>\n"
                "<i>Присылай фото, GIF, видео, стикеры, TGS и ZIP. Порядок как в отправке, "
                "а в ZIP как в архиве, берутся файлы из корня. Ссылка на другой пак скопирует его.</i>" + tail,
                _kb(*rows))
    if step == "password":
        return ("<b>НОВЫЙ ПАК</b>\n<i>Архив защищён паролем. Пришли пароль сообщением.</i>" + tail,
                _kb([_b("Пропустить архив", "skipzip")]))
    if step == "copy":
        return ("<b>НОВЫЙ ПАК</b>\n<i>Пришли ссылку на стикерпак или эмодзи-пак, который нужно скопировать.</i>" + tail,
                _kb([_b("Назад", "back")]))
    if step == "emoji_mode":
        rows = [[_b("Одно для всех", "em:one"), _b("Каждому своё", "em:each")]]
        if any(it.get("emoji") for it in st["items"]):
            rows.append([_b("Как в исходных", "em:src")])
        rows.append([_b("Назад", "back"), _b("Отмена", "cancel")])
        return ("<b>ЭМОДЗИ</b>\n<blockquote>Каждому элементу пака нужно эмодзи: по нему его находят в поиске "
                "и подсказках. Это обычные эмодзи, премиум-эмодзи сюда поставить нельзя.</blockquote>\n"
                "<i>Как задаём?</i>" + tail, _kb(*rows))
    if step == "emoji_one":
        return ("<b>ЭМОДЗИ</b>\n<i>Пришли эмодзи, которое получат все элементы. Можно несколько, до 20.</i>" + tail,
                _kb([_b("Назад", "back")]))
    if step == "emoji_each":
        got = len(st["emoji_each"])
        return (f"<b>ЭМОДЗИ</b>\n<blockquote>Получено: {got} из {n}</blockquote>\n"
                "<i>Пришли эмодзи по порядку через пробел. Несколько эмодзи для одного элемента пиши слитно. "
                "Можно несколькими сообщениями. Если эмодзи не хватит, последнее повторится.</i>" + tail,
                _kb([_b("Готово", "emdone")], [_b("Назад", "back")]))
    if step == "confirm":
        mode = {"one": f"одно для всех: {''.join(st['emoji_one'] or [])}", "each": "своё для каждого",
                "src": "как в исходных"}.get(st["emoji_mode"], "")
        lines = _head(st) + [f"Файлов: {n}", f"Эмодзи: {mode}"]
        return (f"<b>ПРОВЕРКА</b>\n<blockquote>{chr(10).join(lines)}</blockquote>\n"
                "<i>Видео длиннее 3 секунд будут обрезаны до 3. Создаём?</i>" + tail,
                _kb([_b("Создать", "create")], [_b("Изменить эмодзи", "back"), _b("Отмена", "cancel")]))
    if step == "work":
        return (f"<b>СОЗДАНИЕ</b>\n<blockquote>{st.get('progress', 'Начинаю')}</blockquote>\n<i>Подожди, это может занять время.</i>", None)
    if step == "retry":
        return (f"<b>НОВЫЙ ПАК</b>\n<blockquote>{chr(10).join(_head(st))}</blockquote>" + tail,
                _kb([_b("Повторить", "create"), _b("Другая ссылка", "relink")], cancel_row))
    return "<b>НОВЫЙ ПАК</b>", None


def _push(st):
    text, markup = screen(st)
    try:
        bot.edit_message_text(text, st["chat_id"], st["card_id"], reply_markup=markup)
    except ApiTelegramException as e:
        if "not modified" not in str(e):
            logging.warning("Карточка пака: %s", e)


def refresh(st, force=False):
    """Обновляет карточку, но не чаще раза в секунду: файлов может прийти пачкой."""
    with st["lock"]:
        wait = 1.2 - (time.time() - st["last_edit"])
        if not force and wait > 0:
            if not st["timer"]:
                st["timer"] = threading.Timer(wait, _fire, (st,))
                st["timer"].start()
            return
        st["last_edit"], st["timer"] = time.time(), None
    _push(st)


def _fire(st):
    st["timer"] = None
    if states.get(st["uid"]) is st:
        refresh(st, True)


def _go(st, step, note=None):
    st["step"], st["note"] = step, note
    refresh(st, True)


# ---------- приём файлов ----------
def _item_from_message(m):
    ct = m.content_type
    if ct == "sticker":
        s = m.sticker
        kind, ext = ("tgs", "tgs") if s.is_animated else (("video", "webm") if s.is_video else ("image", "webp"))
        return dict(kind=kind, ext=ext, file_id=s.file_id, size=s.file_size, emoji=s.emoji)
    if ct == "photo":
        p = m.photo[-1]
        return dict(kind="image", ext="jpg", file_id=p.file_id, size=p.file_size)
    if ct in ("animation", "video"):
        v = getattr(m, ct)
        ext = (v.file_name or "").rsplit(".", 1)[-1].lower() if v.file_name and "." in v.file_name else "mp4"
        return dict(kind="video", ext=ext, file_id=v.file_id, size=v.file_size)
    if ct == "video_note":
        return dict(kind="video", ext="mp4", file_id=m.video_note.file_id, size=m.video_note.file_size)
    if ct == "document":
        d = m.document
        ext = d.file_name.rsplit(".", 1)[-1].lower() if d.file_name and "." in d.file_name else ""
        mime = d.mime_type or ""
        if ext == "zip" or mime in ("application/zip", "application/x-zip-compressed"):
            return dict(kind="zip", file_id=d.file_id, size=d.file_size)
        kind = kind_by_ext(ext)
        if not kind and mime == "application/x-tgsticker":
            kind, ext = "tgs", "tgs"
        if not kind and mime.startswith("image/") and "svg" not in mime:
            kind, ext = "image", ext or mime.split("/")[1]
        if not kind and mime.startswith("video/"):
            kind, ext = "video", ext or "mp4"
        if kind:
            return dict(kind=kind, ext=ext or "bin", file_id=d.file_id, size=d.file_size)
    return None


def _append(st, items, extra_note=None):
    with st["lock"]:
        free = capacity(st) - len(st["items"])
        take = items[: max(0, free)]
        st["items"].extend(take)
        notes = []
        if len(items) > len(take):
            notes.append(f"Набор заполнен: максимум {capacity(st)}, лишние файлы пропущены.")
        if extra_note:
            notes.append(extra_note)
        st["note"] = "\n".join(notes) or None
    refresh(st)


def take_media(m):
    """Файл от пользователя. True - сообщение занято диалогом создания пака."""
    st = states.get(m.from_user.id) if m.from_user else None
    if not st:
        return False
    st["ts"] = time.time()
    if st["step"] != "collect":
        bot.reply_to(m, "Сейчас бот ждёт другой ответ. Следуй подсказке в карточке или нажми Отмена.")
        return True
    it = _item_from_message(m)
    if it is None:
        st["note"] = "<b>Пропущено:</b> этот тип файла не подходит для пака."
        refresh(st)
        return True
    if it.get("size") and it["size"] > MAX_DOWNLOAD:
        st["note"] = "<b>Пропущено:</b> файл больше 20 МБ, Telegram не даёт боту его скачать."
        refresh(st)
        return True
    if it["kind"] == "zip":
        threading.Thread(target=_add_zip, args=(st, it), daemon=True).start()
    else:
        _append(st, [it])
    return True


def take_text(m):
    """Текст в диалоге. True - сообщение занято диалогом."""
    st = states.get(m.from_user.id) if m.from_user else None
    if not st or not m.text:
        return False
    st["ts"] = time.time()
    step, text = st["step"], m.text.strip()
    if step == "title":
        _delete(m)
        if not text or len(text) > 64:
            return _go(st, "title", "<b>Ошибка:</b> название должно быть от 1 до 64 символов.") or True
        st["title"] = text
        _go(st, "link")
    elif step == "link":
        _delete(m)
        short, err = parse_short(text)
        if err:
            return _go(st, "link", f"<b>Ошибка:</b> {esc(err)}") or True
        full = short + suffix()
        free = is_free(full)
        if free is False:
            return _go(st, "link", f"<b>Ошибка:</b> ссылка {esc(full)} уже занята, пришли другую.") or True
        st["name"] = full
        _go(st, "collect")
    elif step == "password":
        _delete(m)
        _try_password(st, text)
    elif step == "copy":
        _delete(m)
        mt = PACK_RE.search(text)
        if not mt:
            return _go(st, "copy", "<b>Ошибка:</b> не вижу ссылку на пак.") or True
        _copy_pack(st, mt.group(1))
    elif step == "collect":
        mt = PACK_RE.search(text)
        ents = [e for e in (m.entities or []) if e.type == "custom_emoji"]
        if mt:
            _delete(m)
            _copy_pack(st, mt.group(1))
        elif ents:
            try:
                found = bot.get_custom_emoji_stickers([e.custom_emoji_id for e in ents])
            except Exception as e:
                logging.error("Премиум-эмодзи: %s", e)
                found = []
            items = [dict(kind="tgs" if s.is_animated else ("video" if s.is_video else "image"),
                          ext="tgs" if s.is_animated else ("webm" if s.is_video else "webp"),
                          file_id=s.file_id, size=s.file_size, emoji=s.emoji) for s in found]
            _delete(m)
            _append(st, items)
        else:
            st["note"] = "<b>Подсказка:</b> присылай файлы, ZIP или ссылку на пак."
            refresh(st)
    elif step == "emoji_one":
        _delete(m)
        found = emojis_in(text)
        if not found:
            return _go(st, "emoji_one", "<b>Ошибка:</b> не нашёл эмодзи, пришли ещё раз.") or True
        st["emoji_one"], st["emoji_mode"] = found, "one"
        _go(st, "confirm")
    elif step == "emoji_each":
        _delete(m)
        groups = [emojis_in(tok) for tok in text.split()]
        groups = [g for g in groups if g]
        if not groups:
            return _go(st, "emoji_each", "<b>Ошибка:</b> не нашёл эмодзи.") or True
        st["emoji_each"].extend(groups)
        st["emoji_mode"] = "each"
        if len(st["emoji_each"]) >= len(st["items"]):
            _go(st, "confirm")
        else:
            _go(st, "emoji_each")
    else:
        return False
    return True


# ---------- ZIP ----------
def _zip_class():
    try:
        import pyzipper
        return pyzipper.AESZipFile
    except ImportError:
        return zipfile.ZipFile


def _read_zip(st, path, password):
    """Возвращает (статус, данные): ok / password / badpass / error."""
    try:
        zf = _zip_class()(path)
    except Exception:
        return "error", "Это не ZIP или архив повреждён."
    with zf:
        cand = []
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if info.is_dir() or "/" in name or name.startswith((".", "__MACOSX")):
                continue
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            kind = kind_by_ext(ext)
            if kind:
                cand.append((info, kind, ext))
        if not cand:
            return "error", "В корне архива нет подходящих файлов (фото, GIF, видео, TGS). Папки не учитываются."
        if any(i.flag_bits & 1 for i, _, _ in cand) and not password:
            return "password", None
        if password:
            zf.setpassword(password.encode("utf-8"))
        items, skipped, total = [], 0, 0
        free = capacity(st) - len(st["items"])
        for info, kind, ext in cand[: max(0, free)]:
            if info.file_size > ZIP_FILE_CAP or total + info.file_size > ZIP_TOTAL_CAP:
                skipped += 1
                continue
            with st["lock"]:
                st["seq"] += 1
                dst = os.path.join(st["dir"], f"z{st['seq']:04d}.{ext}")
            try:
                with zf.open(info) as src, open(dst, "wb") as out:
                    got = 0
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        got += len(chunk)
                        if got > ZIP_FILE_CAP:
                            raise ValueError("файл слишком большой")
                        out.write(chunk)
                total += got
                items.append(dict(kind=kind, ext=ext, path=dst, size=got, emoji=None))
            except RuntimeError:
                remove_path(dst)
                return "badpass", None
            except NotImplementedError:
                remove_path(dst)
                return "error", "Архив зашифрован методом AES, а нужной библиотеки на сервере нет."
            except Exception as e:
                logging.warning("Файл из архива: %s", e)
                remove_path(dst)
                skipped += 1
        left = len(cand) - len(items) - skipped
        note = f"Из архива пропущено файлов: {skipped}." if skipped else None
        if left > 0:
            note = (note + " " if note else "") + "Остальные не поместились в набор."
        return "ok", (items, note)


def _finish_zip(st, status, data, path):
    if status == "ok":
        items, note = data
        remove_path(path)
        st["zip"] = None
        st["step"] = "collect"
        _append(st, items, note)
    elif status == "password":
        st["zip"] = {"path": path, "attempts": 0}
        _go(st, "password")
    elif status == "badpass":
        _bad_password(st, path)
    else:
        remove_path(path)
        st["zip"] = None
        st["step"] = "collect"
        st["note"] = f"<b>Ошибка:</b> {esc(data)}"
        refresh(st, True)


def _bad_password(st, path):
    z = st["zip"] or {"path": path, "attempts": 0}
    z["attempts"] += 1
    st["zip"] = z
    if z["attempts"] >= 3:
        remove_path(path)
        st["zip"] = None
        _go(st, "collect", "<b>Ошибка:</b> неверный пароль, архив пропущен.")
    else:
        _go(st, "password", "<b>Ошибка:</b> пароль не подошёл, попробуй ещё раз.")


def _add_zip(st, it):
    st["note"] = "Читаю архив."
    refresh(st)
    path = os.path.join(st["dir"], f"zip_{rand(5)}.zip")
    try:
        info = bot.get_file(it["file_id"])
        with open(path, "wb") as f:
            f.write(bot.download_file(info.file_path))
    except Exception as e:
        logging.error("Скачивание ZIP: %s", e)
        st["note"] = "<b>Ошибка:</b> не удалось скачать архив."
        refresh(st, True)
        return
    status, data = _read_zip(st, path, None)
    _finish_zip(st, status, data, path)


def _try_password(st, password):
    z = st["zip"]
    if not z or not os.path.exists(z["path"]):
        return _go(st, "collect")
    status, data = _read_zip(st, z["path"], password)
    _finish_zip(st, status, data, z["path"])


# ---------- копирование пака ----------
def _copy_pack(st, name):
    try:
        ss = bot.get_sticker_set(name)
    except Exception:
        return _go(st, "copy", "<b>Ошибка:</b> не нашёл такой пак.")
    if getattr(ss, "sticker_type", "regular") == "mask":
        return _go(st, "copy", "<b>Ошибка:</b> маски скопировать нельзя.")
    items = [dict(kind="tgs" if s.is_animated else ("video" if s.is_video else "image"),
                  ext="tgs" if s.is_animated else ("webm" if s.is_video else "webp"),
                  file_id=s.file_id, size=s.file_size, emoji=s.emoji) for s in ss.stickers]
    st["step"] = "collect"
    _append(st, items, f"Скопировано из пака {esc(ss.title or name)}: {len(items)}.")


# ---------- эмодзи ----------
def emoji_lists(st):
    n, mode = len(st["items"]), st["emoji_mode"]
    if mode == "one":
        return [list(st["emoji_one"])] * n
    if mode == "each":
        lst = st["emoji_each"] or [[DEFAULT_EMOJI]]
        return [list(lst[i] if i < len(lst) else lst[-1]) for i in range(n)]
    out, last = [], [DEFAULT_EMOJI]
    for it in st["items"]:
        if it.get("emoji"):
            last = emojis_in(it["emoji"]) or [it["emoji"]]
        out.append(list(last))
    return out


# ---------- создание ----------
def _tg_error(e):
    d = ((getattr(e, "result_json", None) or {}).get("description") or str(e)).lower()
    if "occupied" in d or "already" in d:
        return "taken", "эта ссылка уже занята"
    if "peer_id_invalid" in d or "user not found" in d or "user_id_invalid" in d:
        return "other", "Telegram не нашёл твой аккаунт. Напиши боту /start и повтори"
    if "name is invalid" in d or "stickerset_invalid" in d:
        return "taken", "Telegram не принял ссылку"
    return "other", d


def _call(fn):
    """Вызов с повтором при ограничении частоты Telegram (ошибка 429)."""
    for attempt in range(6):
        try:
            return fn()
        except ApiTelegramException as e:
            wait = ((getattr(e, "result_json", None) or {}).get("parameters") or {}).get("retry_after")
            if getattr(e, "error_code", None) == 429 and wait and attempt < 5:
                time.sleep(min(int(wait) + 1, 120))
                continue
            raise


def _input(path, fmt, emojis):
    return types.InputSticker(sticker=open(path, "rb"), emoji_list=emojis, format=fmt)


def _progress(st, text):
    st["progress"] = text
    refresh(st)


def _prepare(st, workdir):
    """Скачивает и приводит все файлы к формату наборов. Возвращает (готовые, ошибки)."""
    emojis = emoji_lists(st)
    emoji_pack = st["type"] == "custom_emoji"
    ready, errors = [], []
    total = len(st["items"])
    for i, it in enumerate(st["items"]):
        _progress(st, f"Подготовка файлов: {i + 1} из {total}")
        try:
            path = it.get("path")
            if not path or not os.path.exists(path):
                info = bot.get_file(it["file_id"])
                path = os.path.join(workdir, f"d{i:04d}.{it['ext']}")
                with open(path, "wb") as f:
                    f.write(bot.download_file(info.file_path))
            res = pack_item(path, it["kind"], workdir, f"p{i:04d}", emoji_pack)
            ready.append((i + 1, res["path"], res["format"], emojis[i]))
        except ConvError as e:
            errors.append((i + 1, str(e)))
        except Exception as e:
            logging.exception("Файл %s для пака: %s", i + 1, e)
            errors.append((i + 1, "не удалось обработать"))
    return ready, errors


def create(st):
    st["step"], st["progress"], st["note"] = "work", "Начинаю", None
    refresh(st, True)
    workdir = os.path.join(st["dir"], "work")
    os.makedirs(workdir, exist_ok=True)
    try:
        if is_free(st["name"]) is False:
            return _fail(st, "taken", "эта ссылка уже занята")
        ready, errors = _prepare(st, workdir)
        if not ready:
            return _fail(st, "other", "ни один файл не удалось подготовить")
        first, rest = ready[:50], ready[50:]
        files = []
        try:
            def make_first():
                stickers = []
                for _, path, fmt, em in first:
                    s = _input(path, fmt, em)
                    files.append(s.sticker)
                    stickers.append(s)
                return bot.create_new_sticker_set(
                    st["uid"], st["name"], st["title"], stickers=stickers, sticker_type=st["type"],
                    needs_repainting=True if (st["type"] == "custom_emoji" and st.get("repaint")) else None)
            _progress(st, f"Загрузка в Telegram: {len(first)} из {len(ready)}")
            _call(make_first)
        except ApiTelegramException as e:
            kind, text = _tg_error(e)
            return _fail(st, kind, text)
        finally:
            for f in files:
                try:
                    f.close()
                except Exception:
                    pass
        added = len(first)
        for n, path, fmt, em in rest:
            try:
                def add_one():
                    s = _input(path, fmt, em)
                    try:
                        return bot.add_sticker_to_set(st["uid"], st["name"], em, sticker=s)
                    finally:
                        s.sticker.close()
                _call(add_one)
                added += 1
            except ApiTelegramException as e:
                errors.append((n, _tg_error(e)[1]))
            _progress(st, f"Загрузка в Telegram: {added} из {len(ready)}")
            time.sleep(0.4)
        _done(st, added, errors)
    except Exception as e:
        logging.exception("Создание пака: %s", e)
        _fail(st, "other", "непредвиденная ошибка, попробуй ещё раз")
    finally:
        remove_path(workdir)


def _fail(st, kind, text):
    st["step"] = "retry"
    st["note"] = f"<b>Ошибка:</b> {esc(text)}."
    refresh(st, True)


def _done(st, added, errors):
    lines = [f"Тип: {type_label(st)}", f"Название: {esc(st['title'])}", f"Добавлено: {added} из {len(st['items'])}"]
    if errors:
        lines.append("Не добавлены: " + "; ".join(f"№{n}: {esc(r)}" for n, r in errors[:10]) +
                     (f" и ещё {len(errors) - 10}" if len(errors) > 10 else ""))
    markup = _kb([Btn("Открыть пак", url=pack_url(st))])
    try:
        bot.edit_message_text(f"<b>ПАК СОЗДАН</b>\n<blockquote>{chr(10).join(lines)}</blockquote>\n"
                              f"{esc(pack_url(st))}", st["chat_id"], st["card_id"], reply_markup=markup)
    except Exception as e:
        logging.warning("Итог пака: %s", e)
    states.pop(st["uid"], None)
    remove_path(st["dir"])


# ---------- кнопки ----------
def on_callback(call):
    uid = call.from_user.id
    st = states.get(uid)
    if not st or st.get("card_id") != call.message.message_id:
        bot.answer_callback_query(call.id, "Сообщение устарело. Начни заново: /newpack", show_alert=True)
        return
    st["ts"] = time.time()
    act = call.data[3:]
    head, _, arg = act.partition(":")
    if st["step"] == "work" and head != "cancel":
        return bot.answer_callback_query(call.id, "Идёт создание, подожди")
    if st["step"] == "work":
        return bot.answer_callback_query(call.id, "Остановить создание нельзя", show_alert=True)
    bot.answer_callback_query(call.id)

    if head == "cancel":
        cancel(uid)
    elif head == "kind":
        st["type"] = arg
        _go(st, "repaint" if arg == "custom_emoji" else "title")
    elif head == "rep":
        st["repaint"] = arg == "1"
        _go(st, "title")
    elif head == "done":
        if not st["items"]:
            return bot.answer_callback_query(call.id, "Добавь хотя бы один файл", show_alert=True)
        _go(st, "emoji_mode")
    elif head == "undo":
        with st["lock"]:
            if st["items"]:
                remove_path(st["items"].pop().get("path"))
        _go(st, "collect")
    elif head == "clear":
        with st["lock"]:
            for it in st["items"]:
                remove_path(it.get("path"))
            st["items"].clear()
        _go(st, "collect")
    elif head == "copy":
        _go(st, "copy")
    elif head == "skipzip":
        if st["zip"]:
            remove_path(st["zip"]["path"])
            st["zip"] = None
        _go(st, "collect")
    elif head == "em":
        if arg == "src":
            st["emoji_mode"] = "src"
            _go(st, "confirm")
        else:
            st["emoji_each"] = []
            _go(st, "emoji_one" if arg == "one" else "emoji_each")
    elif head == "emdone":
        if not st["emoji_each"]:
            return bot.answer_callback_query(call.id, "Пришли хотя бы одно эмодзи", show_alert=True)
        _go(st, "confirm")
    elif head == "back":
        prev = {"confirm": "emoji_mode", "emoji_mode": "collect", "emoji_one": "emoji_mode",
                "emoji_each": "emoji_mode", "copy": "collect"}
        _go(st, prev.get(st["step"], "collect"))
    elif head == "relink":
        st["name"] = None
        _go(st, "link")
    elif head == "create":
        threading.Thread(target=create, args=(st,), daemon=True).start()


# ---------- уборка ----------
def _sweep():
    while True:
        time.sleep(60)
        try:
            now = time.time()
            for uid, st in list(states.items()):
                if st["step"] != "work" and now - st["ts"] > TTL:
                    cancel(uid)
            if os.path.isdir(TEMP_DIR):
                live = {os.path.basename(s["dir"]) for s in states.values()}
                for name in os.listdir(TEMP_DIR):
                    path = os.path.join(TEMP_DIR, name)
                    if name.startswith("pk_") and name not in live and now - os.path.getmtime(path) > 2 * TTL:
                        remove_path(path)
        except Exception as e:
            logging.error("Уборка паков: %s", e)


def start_sweeper():
    threading.Thread(target=_sweep, daemon=True).start()
