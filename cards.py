"""Сессии файлов, карточки с меню, скачивание и отправка результатов."""
import logging
import os

from telebot import types
from telebot.apihelper import ApiTelegramException

import ui
from bot import bot
from config import MAX_DOWNLOAD
from convert import AUDIO_EXT, IMAGE_EXT, TGS_OK, VIDEO_EXT
from util import new_session, safe_name

MIME_AUDIO = {"audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/aac": "aac",
              "audio/ogg": "ogg", "audio/opus": "opus", "audio/flac": "flac", "audio/x-flac": "flac",
              "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav"}


def _ext(name, mime=None, default=None):
    if name and "." in name:
        return name.rsplit(".", 1)[-1].lower()
    if mime:
        if mime in MIME_AUDIO:
            return MIME_AUDIO[mime]
        if "/" in mime:
            return mime.split("/", 1)[1].split("+")[0].lower()
    return default


def _stem(name, default):
    return safe_name(os.path.splitext(name)[0], default) if name else default


def session_from_message(m, uid):
    """Создаёт сессию для присланного файла или возвращает None, если тип не поддерживается."""
    ct = m.content_type
    base = dict(uid=uid, chat_id=m.chat.id, msg_id=m.message_id, card_id=None, cover=None, drop_cover=False,
                title=None, performer=None, album=None, voice=False, trim=False)
    if ct == "audio":
        a = m.audio
        ext = _ext(a.file_name, a.mime_type, "mp3")
        stem = _stem(a.file_name, safe_name(a.title or "audio"))
        s = dict(kind="audio", file_id=a.file_id, size=a.file_size, duration=a.duration, name=a.file_name,
                 stem=stem, ext=ext, title=a.title, performer=a.performer)
    elif ct == "voice":
        v = m.voice
        s = dict(kind="audio", file_id=v.file_id, size=v.file_size, duration=v.duration, name="voice.ogg",
                 stem="voice", ext="ogg", voice=True)
    elif ct == "video":
        v = m.video
        s = dict(kind="video", file_id=v.file_id, size=v.file_size, duration=v.duration, width=v.width,
                 height=v.height, name=v.file_name, stem=_stem(v.file_name, "video"), ext=_ext(v.file_name, v.mime_type, "mp4"))
    elif ct == "video_note":
        v = m.video_note
        s = dict(kind="video", file_id=v.file_id, size=v.file_size, duration=v.duration, width=v.length,
                 height=v.length, name="circle.mp4", stem="circle", ext="mp4")
    elif ct == "animation":
        a = m.animation
        s = dict(kind="anim", file_id=a.file_id, size=a.file_size, duration=a.duration, width=a.width,
                 height=a.height, name=a.file_name, stem=_stem(a.file_name, "animation"), ext=_ext(a.file_name, a.mime_type, "mp4"))
    elif ct == "photo":
        p = m.photo[-1]
        s = dict(kind="image", file_id=p.file_id, size=p.file_size, width=p.width, height=p.height,
                 name="photo.jpg", stem="photo", ext="jpg")
    elif ct == "sticker":
        st = m.sticker
        if st.is_animated:
            if not TGS_OK:
                return None
            s = dict(kind="anim", file_id=st.file_id, size=st.file_size, width=st.width, height=st.height,
                     name="sticker.tgs", stem="sticker", ext="tgs", tgs=True)
        elif st.is_video:
            s = dict(kind="anim", file_id=st.file_id, size=st.file_size, width=st.width, height=st.height,
                     name="sticker.webm", stem="sticker", ext="webm")
        else:
            s = dict(kind="image", file_id=st.file_id, size=st.file_size, width=st.width, height=st.height,
                     name="sticker.webp", stem="sticker", ext="webp", trim=True)
    elif ct == "document":
        d = m.document
        ext = _ext(d.file_name, d.mime_type)
        mime = d.mime_type or ""
        common = dict(file_id=d.file_id, size=d.file_size, name=d.file_name, stem=_stem(d.file_name, "file"), ext=ext)
        if ext == "tgs" or mime == "application/x-tgsticker":
            if not TGS_OK:
                return None
            s = dict(kind="anim", tgs=True, **common)
        elif mime == "image/gif" or ext == "gif":
            s = dict(kind="anim", **common)
        elif mime.startswith("video/") or ext in VIDEO_EXT:
            s = dict(kind="video", **common)
        elif mime.startswith("audio/") or ext in AUDIO_EXT:
            s = dict(kind="audio", **common)
        elif (mime.startswith("image/") and "svg" not in mime) or ext in IMAGE_EXT:
            s = dict(kind="image", **common)
        else:
            return None
    else:
        return None
    s.update({k: v for k, v in base.items() if k not in s})
    s["too_big"] = bool(s.get("size") and s["size"] > MAX_DOWNLOAD)
    return new_session(**s)


def reply_params(s):
    return types.ReplyParameters(message_id=s["msg_id"], allow_sending_without_reply=True)


def send_card(s, screen="main", note=None):
    text, markup = ui.render(s, screen, note)
    sent = bot.send_message(s["chat_id"], text, reply_markup=markup, reply_parameters=reply_params(s))
    s["card_id"] = sent.message_id
    return sent


def _edit(s, text, markup=None):
    try:
        bot.edit_message_text(text, s["chat_id"], s["card_id"], reply_markup=markup)
    except ApiTelegramException as e:
        if "not modified" not in str(e):
            logging.warning("Не удалось обновить карточку: %s", e)


def show(s, screen="main", note=None):
    text, markup = ui.render(s, screen, note)
    _edit(s, text, markup)


def show_busy(s, label):
    _edit(s, ui.busy_text(s, label))


def download(s, workdir):
    info = bot.get_file(s["file_id"])
    ext = os.path.splitext(info.file_path)[1] or f".{s.get('ext') or 'bin'}"
    path = os.path.join(workdir, "src" + ext)
    with open(path, "wb") as f:
        f.write(bot.download_file(info.file_path))
    return path


def attach_open(sent, uid):
    """К результату добавляется кнопка, открывающая меню действий уже для него."""
    try:
        ns = session_from_message(sent, uid)
        if ns:
            bot.edit_message_reply_markup(sent.chat.id, sent.message_id,
                                          reply_markup=ui.kb([ui.b(ns, "Действия", "open")]))
    except Exception as e:
        logging.warning("Не удалось добавить кнопку к результату: %s", e)


def deliver(s, res):
    """Отправляет результат конвертации ответом на исходное сообщение."""
    chat, rp, kind = s["chat_id"], reply_params(s), res["send"]
    with open(res["path"], "rb") as f:
        if kind == "audio":
            sent = bot.send_audio(chat, f, duration=res.get("duration") or None, title=res.get("title"),
                                  performer=res.get("performer"), reply_parameters=rp)
        elif kind == "voice":
            sent = bot.send_voice(chat, f, duration=res.get("duration") or None, reply_parameters=rp)
        elif kind == "video":
            sent = bot.send_video(chat, f, duration=res.get("duration") or None, width=res.get("width") or None,
                                  height=res.get("height") or None, supports_streaming=True, reply_parameters=rp)
        elif kind == "animation":
            sent = bot.send_animation(chat, f, duration=res.get("duration") or None, width=res.get("width") or None,
                                      height=res.get("height") or None, reply_parameters=rp)
        elif kind == "note":
            sent = bot.send_video_note(chat, f, duration=res.get("duration") or None, length=384, reply_parameters=rp)
        elif kind == "sticker":
            sent = bot.send_sticker(chat, f, reply_parameters=rp)
        else:
            sent = bot.send_document(chat, f, reply_parameters=rp)
    if kind in ("audio", "voice", "video", "animation", "document"):
        attach_open(sent, s["uid"])
    return sent
