"""Обработчики сообщений и кнопок."""
import logging
import re
import threading

from telebot import util

import cards
import guide
import newpack
import packs
import tags
import ui
from bot import bot
from cards import download, send_card, session_from_message, show, show_busy
from config import ADMIN_ID
from convert import LABELS, ConvError, convert
from util import clear_temp, drop_session, esc, folder_stats, get_session, new_job_dir, pending, remove_path

PACK_RE = re.compile(r"(?:addstickers|addemoji)/([a-zA-Z0-9_]+)")
MEDIA = ["audio", "voice", "video", "video_note", "animation", "document", "photo", "sticker"]
_emoji_cache = {}


def bg(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


PRIVATE = ["private"]


def private_only(call):
    """Кнопки работают только в личных сообщениях."""
    return call.message is not None and call.message.chat.type == "private"


@bot.message_handler(func=lambda m: m.chat.type != "private", content_types=util.content_type_media)
def on_group(m):
    """Бот работает только в личке: из групп и каналов уходит."""
    logging.info("Выхожу из чата %s (%s)", m.chat.id, m.chat.type)
    try:
        bot.leave_chat(m.chat.id)
    except Exception as e:
        logging.warning("Не удалось выйти из чата: %s", e)


@bot.my_chat_member_handler()
def on_added(update):
    if update.chat.type != "private" and update.new_chat_member.status in ("member", "administrator"):
        try:
            bot.leave_chat(update.chat.id)
        except Exception as e:
            logging.warning("Не удалось выйти из чата: %s", e)


def log_user(user, action):
    name = f"{user.first_name or 'Пользователь'}" + (f" (@{user.username})" if user.username else "")
    logging.info("%s [%s]: %s", name, user.id, action)


# ---------- команды ----------
@bot.message_handler(commands=["start"], chat_types=PRIVATE)
def on_start(m):
    log_user(m.from_user, "/start")
    bot.send_message(m.chat.id, ui.START_TEXT)


@bot.message_handler(commands=["help"], chat_types=PRIVATE)
def on_help(m):
    owner = m.from_user.id if m.from_user else 0
    bot.send_message(m.chat.id, guide.PAGES["1"][1](), reply_markup=guide.help_kb("1", owner))


@bot.callback_query_handler(func=lambda c: private_only(c) and c.data.startswith("h:"))
def on_help_page(call):
    _, page, owner = call.data.split(":")
    if call.from_user.id != int(owner):
        return bot.answer_callback_query(call.id, "Это меню другого пользователя", show_alert=True)
    bot.answer_callback_query(call.id)
    if page == "x":
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        return
    page = page if page in guide.PAGES else "1"
    try:
        bot.edit_message_text(guide.PAGES[page][1](), call.message.chat.id, call.message.message_id,
                              reply_markup=guide.help_kb(page, owner))
    except Exception:
        pass


@bot.message_handler(commands=["newpack"], chat_types=PRIVATE)
def on_newpack(m):
    log_user(m.from_user, "/newpack")
    pending.pop((m.chat.id, m.from_user.id), None)
    newpack.start(m)


@bot.message_handler(commands=["cancel"], chat_types=PRIVATE)
def on_cancel(m):
    done = newpack.cancel(m.from_user.id)
    done = bool(pending.pop((m.chat.id, m.from_user.id), None)) or done
    bot.reply_to(m, "Отменено." if done else "Отменять нечего.")


@bot.callback_query_handler(func=lambda c: private_only(c) and c.data.startswith("np:"))
def on_newpack_cb(call):
    newpack.on_callback(call)


@bot.message_handler(commands=["cache"], chat_types=PRIVATE)
def on_cache(m):
    if m.from_user.id == ADMIN_ID:
        text, markup = ui.cache_card(*folder_stats())
        bot.reply_to(m, text, reply_markup=markup)


# ---------- входящие файлы ----------
@bot.message_handler(content_types=MEDIA, chat_types=PRIVATE)
def on_media(m):
    if not m.from_user:
        return
    uid = m.from_user.id
    if newpack.take_media(m):
        return
    if m.content_type in ("photo", "document") and tags.take_cover(m):
        return
    pending.pop((m.chat.id, uid), None)
    s = session_from_message(m, uid)
    if s is None:
        if m.content_type == "sticker":
            bot.reply_to(m, "Анимированные стикеры TGS сейчас недоступны на сервере.")
        else:
            bot.reply_to(m, "Этот тип файла не поддерживается. Список форматов: /help")
        return
    log_user(m.from_user, f"отправил {s['kind']} ({s.get('ext')})")
    send_card(s)


@bot.message_handler(content_types=["text"], chat_types=PRIVATE)
def on_text(m):
    if not m.from_user or not m.text:
        return
    if newpack.take_text(m) or tags.take_text(m):
        return
    text = m.text.strip()
    if text.startswith("/"):
        return

    link = PACK_RE.search(text)
    if link:
        log_user(m.from_user, f"запросил пак {link.group(1)}")
        s = packs.open_pack(m, link.group(1), "addemoji" in text)
        if s:
            send_card(s)
        else:
            bot.reply_to(m, "Не удалось найти такой пак. Проверь ссылку.")
        return

    if m.from_user.id == ADMIN_ID and text.lower() == "кэш":
        t, markup = ui.cache_card(*folder_stats())
        bot.reply_to(m, t, reply_markup=markup)
        return

    for ent in m.entities or []:
        if ent.type == "custom_emoji":
            try:
                found = bot.get_custom_emoji_stickers([ent.custom_emoji_id])
            except Exception as e:
                logging.error("Премиум эмодзи: %s", e)
                return
            if found:
                _sticker_card(m, found[0])
            return

    # обычное эмодзи: только короткое сообщение без букв и цифр
    if not m.entities and len(text) <= 10 and not any(c.isalnum() for c in text):
        stk = _plain_emoji(text)
        if stk:
            _sticker_card(m, stk)


def _plain_emoji(emoji):
    if not _emoji_cache:
        try:
            for x in bot.get_sticker_set("AnimatedEmojies").stickers:
                _emoji_cache.setdefault(x.emoji, x)
        except Exception as e:
            logging.error("AnimatedEmojies: %s", e)
    return _emoji_cache.get(emoji)


def _sticker_card(m, sticker):
    class _Msg:  # минимальная обёртка: сессия строится из стикера, а не из сообщения
        content_type = "sticker"
        chat = m.chat
        message_id = m.message_id

    _Msg.sticker = sticker
    s = session_from_message(_Msg, m.from_user.id)
    if s is None:
        bot.reply_to(m, "Анимированные стикеры и эмодзи (TGS) сейчас недоступны на сервере.")
        return
    send_card(s)


# ---------- кнопки ----------
def _run_convert(s, target):
    s["busy"] = True
    show_busy(s, LABELS.get(target, target))
    workdir = new_job_dir()
    try:
        src = download(s, workdir)
        res = convert(s, src, workdir, target)
        cards.deliver(s, res)
        note = f"<b>Готово:</b> {esc(LABELS.get(target, target))}"
    except ConvError as e:
        note = f"<b>Ошибка:</b> {esc(e)}"
    except Exception as e:
        logging.exception("Конвертация: %s", e)
        note = "<b>Ошибка:</b> не удалось выполнить операцию."
    finally:
        remove_path(workdir)
        s["busy"] = False
    show(s, "main", note)


@bot.callback_query_handler(func=lambda c: private_only(c) and c.data.startswith("c:"))
def on_card(call):
    _, sid, act = call.data.split(":", 2)
    s = get_session(sid)
    if not s:
        try:
            bot.edit_message_text("Сообщение устарело. Отправь файл заново.", call.message.chat.id,
                                  call.message.message_id)
        except Exception:
            pass
        return bot.answer_callback_query(call.id)
    if call.from_user.id != s["uid"]:
        return bot.answer_callback_query(call.id, "Это меню другого пользователя", show_alert=True)
    if s.get("busy"):
        return bot.answer_callback_query(call.id, "Подожди, идёт обработка")

    s["card_id"] = call.message.message_id if act != "open" else s.get("card_id")
    head, _, arg = act.partition(":")
    bot.answer_callback_query(call.id)

    if head == "x":
        pending.pop((s["chat_id"], s["uid"]), None)
        drop_session(sid)
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
    elif head == "open":
        send_card(s)
    elif head == "go":
        show(s, arg)
    elif head == "to":
        bg(_run_convert, s, arg)
    elif head == "t":
        tags.ask(s, arg)
    elif head == "tc":
        tags.clear(s, arg)
    elif head == "pc":
        tags.cancel(s)
    elif head == "ta":
        bg(tags.apply, s)
    elif head == "pk":
        bg(packs.run, s, arg)


@bot.callback_query_handler(func=lambda c: private_only(c) and c.data.startswith("admin:"))
def on_admin(call):
    if call.from_user.id != ADMIN_ID:
        return bot.answer_callback_query(call.id, "Нет доступа", show_alert=True)
    bot.answer_callback_query(call.id)
    if call.data == "admin:close":
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        return
    clear_temp()
    text, markup = ui.cache_card(*folder_stats())
    try:
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=markup)
    except Exception:
        pass
