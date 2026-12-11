"""Тексты и клавиатуры."""
from telebot import types

from convert import AUDIO_FMT, COVER_FMT, LABELS, TAG_FMT, VIDEO_FMT
from util import esc, fmt_dur, fmt_size, safe_name

Btn = types.InlineKeyboardButton

START_TEXT = (
    "<b>КОНВЕРТЕР</b>\n"
    "Отправь файл, и я предложу, во что его можно превратить.\n\n"
    "<blockquote>"
    "<b>Аудио и голосовые</b>: MP3, M4A, WAV, FLAC, OGG, OPUS, голосовое; теги, название, обложка\n"
    "<b>Видео</b>: MP4, WEBM, MKV, MOV, AVI; аудио, GIF, кружок, стикер, кадр\n"
    "<b>GIF и анимация</b>: видео, стикер, кадр\n"
    "<b>Изображения</b>: PNG, JPG, WEBP, BMP, TIFF, GIF, PDF, ICO, стикер\n"
    "<b>Стикеры и эмодзи</b>: в PNG, JPG, WEBP или видео\n"
    "<b>Стикерпаки</b>: ссылка на пак, и я пришлю архив"
    "</blockquote>\n\n"
    "<i>Бот скачивает файлы до 20 МБ, это ограничение Telegram.</i>"
)

HELP_TEXT = (
    "<b>КАК ПОЛЬЗОВАТЬСЯ</b>\n"
    "<blockquote>"
    "1. Отправь файл, стикер, эмодзи или ссылку на стикерпак.\n"
    "2. Нажми \"Конвертировать\" и выбери формат.\n"
    "3. Для аудио есть раздел \"Теги\": название, автор, альбом, обложка. "
    "Имя файла всегда совпадает с тегами, поэтому в любом плеере песня называется одинаково."
    "</blockquote>\n\n"
    "<b>ОГРАНИЧЕНИЯ</b>\n"
    "<blockquote>"
    "Файл не больше 20 МБ, результат не больше 50 МБ.\n"
    "GIF из видео: до 15 секунд. Видеостикер: до 3 секунд. Кружок: до 60 секунд.\n"
    "Анимированные TGS-стикеры не поддерживаются."
    "</blockquote>"
)

KIND_TITLE = {"audio": "АУДИО", "voice": "ГОЛОСОВОЕ", "video": "ВИДЕО", "anim": "GIF / АНИМАЦИЯ",
              "image": "ИЗОБРАЖЕНИЕ", "pack": "СТИКЕРПАК", "tgs": "АНИМИРОВАННЫЙ СТИКЕР"}


def kb(*rows):
    m = types.InlineKeyboardMarkup()
    for r in rows:
        if r:
            m.row(*r)
    return m


def b(s, text, act):
    return Btn(text, callback_data=f"c:{s['sid']}:{act}")


def close_btn(s):
    return b(s, "Закрыть", "x")


def grid(s, ids, per_row=3):
    btns = [b(s, LABELS[i], f"to:{i}") for i in ids]
    return [btns[i:i + per_row] for i in range(0, len(btns), per_row)]


def kind_key(s):
    if s.get("tgs"):
        return "tgs"
    return "voice" if (s["kind"] == "audio" and s.get("voice")) else s["kind"]


def info_lines(s):
    lines = [f"Файл: {esc(s.get('name') or s['stem'])}"]
    if s.get("ext"):
        lines.append(f"Формат: {esc(s['ext'].upper())}")
    if s.get("width") and s.get("height"):
        lines.append(f"Разрешение: {s['width']}x{s['height']}")
    d = fmt_dur(s.get("duration"))
    if d:
        lines.append(f"Длительность: {d}")
    if s.get("size"):
        lines.append(f"Размер: {fmt_size(s['size'])}")
    return lines


def effective_title(s):
    return s.get("title") or s["stem"]


def tags_name(s):
    t = effective_title(s)
    return safe_name(f"{s['performer']} - {t}" if s.get("performer") else t) + "." + (s.get("ext") or "mp3")


def render(s, screen="main", note=None):
    """Возвращает (текст, клавиатура) для экрана карточки."""
    title = KIND_TITLE[kind_key(s)]
    k = s["kind"]
    tail = ""
    if note:
        tail = f"\n\n{note}"

    if k == "pack":
        lines = [f"Название: {esc(s['pack_title'])}", f"Стикеров: {s['count']}"]
        return (f"<b>{title}</b>\n<blockquote>{chr(10).join(lines)}</blockquote>\n"
                f"<i>Что положить в архив: PNG, MP4 и GIF (для анимированных) или оригиналы.</i>{tail}",
                kb([b(s, "PNG и MP4", "pk:conv"), b(s, "Оригиналы", "pk:orig")], [close_btn(s)]))

    if s.get("too_big"):
        return (f"<b>{title}</b>\n<blockquote>{chr(10).join(info_lines(s))}</blockquote>\n\n"
                "Файл больше 20 МБ. Telegram не позволяет ботам скачивать такие файлы.",
                kb([close_btn(s)]))

    if screen == "main":
        rows = [[b(s, "Конвертировать", "go:conv")]]
        if k == "audio" and (s.get("ext") in TAG_FMT):
            rows[0].append(b(s, "Теги", "go:tags"))
        rows.append([close_btn(s)])
        return (f"<b>{title}</b>\n<blockquote>{chr(10).join(info_lines(s))}</blockquote>\n"
                f"<i>Выбери действие.</i>{tail}", kb(*rows))

    if screen == "conv":
        back = [b(s, "‹ Назад", "go:main"), close_btn(s)]
        if k == "audio":
            rows = grid(s, ["mp3", "m4a", "wav", "flac", "ogg", "opus"]) + [[b(s, "Голосовое", "to:voice")]]
            text = "Выбери формат."
        elif k == "video":
            rows = [[b(s, "В видео", "go:vid"), b(s, "В аудио", "go:aud")],
                    [b(s, "GIF", "to:gif"), b(s, "Кружок", "to:note")],
                    [b(s, "Стикер", "to:sticker"), b(s, "Кадр PNG", "to:frame")]]
            text = "Выбери, что получить."
        elif s.get("tgs"):
            rows = grid(s, ["gif", "webm", "mp4"]) + [[b(s, "Кадр PNG", "to:frame")]]
            text = "Выбери формат. WEBM сохраняет прозрачность полностью, GIF только простую, у MP4 фон белый."
        elif k == "anim":
            rows = grid(s, ["mp4", "webm", "mkv"]) + [[b(s, "Стикер", "to:sticker"), b(s, "Кружок", "to:note")],
                                                      [b(s, "Кадр PNG", "to:frame")]]
            text = "Выбери формат."
        else:
            rows = grid(s, ["png", "jpg", "webp", "bmp", "tiff", "gif", "pdf", "ico"], 4) + [[b(s, "Стикер", "to:sticker")]]
            text = "Выбери формат."
        return f"<b>КОНВЕРТАЦИЯ</b>\n<i>{text}</i>{tail}", kb(*rows, back)

    if screen == "vid":
        return ("<b>В ВИДЕО</b>\n<i>Выбери формат.</i>" + tail,
                kb(*grid(s, list(VIDEO_FMT)), [b(s, "‹ Назад", "go:conv"), close_btn(s)]))
    if screen == "aud":
        return ("<b>В АУДИО</b>\n<i>Выбери формат.</i>" + tail,
                kb(*grid(s, [i for i in AUDIO_FMT if i != "voice"]), [b(s, "Голосовое", "to:voice")],
                   [b(s, "‹ Назад", "go:conv"), close_btn(s)]))

    if screen == "tags":
        cover = "новая" if s.get("cover") else ("убрана" if s.get("drop_cover") else "как в файле")
        lines = [f"Название: {esc(effective_title(s))}",
                 f"Автор: {esc(s.get('performer') or 'нет')}",
                 f"Альбом: {esc(s.get('album') or 'нет')}"]
        can_cover = s.get("ext") in COVER_FMT
        if can_cover:
            lines.append(f"Обложка: {cover}")
        rows = [[b(s, "Название", "t:title"), b(s, "Автор", "t:performer")],
                [b(s, "Альбом", "t:album")] + ([b(s, "Обложка", "t:cover")] if can_cover else []),
                [b(s, "Без автора", "tc:performer"), b(s, "Без альбома", "tc:album")]]
        if can_cover:
            rows.append([b(s, "Без обложки", "tc:cover")])
        rows += [[b(s, "Применить", "ta")], [b(s, "‹ Назад", "go:main"), close_btn(s)]]
        return (f"<b>ТЕГИ</b>\n<blockquote>{chr(10).join(lines)}</blockquote>\n"
                f"<i>Имя файла будет: {esc(tags_name(s))}</i>{tail}", kb(*rows))

    return render(s, "main", note)


def busy_text(s, target):
    return f"<b>ОБРАБОТКА</b>\n<blockquote>Формат: {esc(LABELS.get(target, target))}</blockquote>\n<i>Подожди немного.</i>"


def prompt_kb(s):
    return kb([b(s, "Отмена", "pc")])


PROMPTS = {"title": "Отправь новое название.", "performer": "Отправь имя автора.",
           "album": "Отправь название альбома.", "cover": "Отправь картинку для обложки (фото или файл)."}


def cache_card(count, size_mb):
    return (f"<b>КЭШ</b>\n<blockquote>Файлов: {count}\nРазмер: {size_mb:.2f} МБ</blockquote>",
            kb([Btn("Очистить", callback_data="admin:clear"), Btn("Закрыть", callback_data="admin:close")]))
