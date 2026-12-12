"""Конвертация: ffmpeg (аудио/видео) и Pillow (изображения)."""
import gc
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time

from PIL import Image, ImageOps

from config import FFMPEG_TIMEOUT, MAX_JOBS, MAX_UPLOAD, MEM_LIMIT_MB, MEM_WAIT, MIN_FREE_MB
from util import safe_name

try:
    import resource
except ImportError:      # не Linux
    resource = None

try:
    from rlottie_python import LottieAnimation
    TGS_OK = True
except Exception:        # библиотека не установлена или нет сборки под платформу
    LottieAnimation = None
    TGS_OK = False

Image.MAX_IMAGE_PIXELS = 80_000_000     # защита от «бомб» с огромным разрешением
_sem = threading.Semaphore(MAX_JOBS)
NO_MEM = "Не хватило оперативной памяти. Попробуй файл поменьше или повтори позже."


class ConvError(Exception):
    """Ошибка, текст которой можно показать пользователю."""


# ---------- таблицы форматов ----------
AUDIO_FMT = {          # id: (расширение, аргументы кодека)
    "mp3": ("mp3", ["-c:a", "libmp3lame", "-b:a", "192k"]),
    "m4a": ("m4a", ["-c:a", "aac", "-b:a", "192k"]),
    "wav": ("wav", ["-c:a", "pcm_s16le"]),
    "flac": ("flac", ["-c:a", "flac"]),
    "ogg": ("ogg", ["-c:a", "libvorbis", "-q:a", "5"]),
    "opus": ("opus", ["-c:a", "libopus", "-b:a", "96k"]),
    "voice": ("ogg", ["-c:a", "libopus", "-b:a", "32k", "-ac", "1", "-application", "voip"]),
}
VIDEO_FMT = {
    "mp4": ("mp4", ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"]),
    "mkv": ("mkv", ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k"]),
    "mov": ("mov", ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k"]),
    "webm": ("webm", ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "33", "-deadline", "good", "-cpu-used", "5",
                      "-row-mt", "1", "-c:a", "libopus", "-b:a", "96k"]),
    "avi": ("avi", ["-c:v", "mpeg4", "-q:v", "4", "-c:a", "libmp3lame", "-b:a", "160k"]),
}
IMAGE_FMT = ("png", "jpg", "webp", "bmp", "tiff", "gif", "pdf", "ico")
TAG_FMT = {"mp3", "m4a", "flac", "ogg", "opus", "wav"}   # где можно менять теги
COVER_FMT = {"mp3", "m4a", "flac"}                       # где можно менять обложку
AUDIO_EXT = {"mp3", "m4a", "wav", "flac", "ogg", "oga", "opus", "aac", "wma", "amr", "aiff", "aif", "ac3", "mka"}
VIDEO_EXT = {"mp4", "mkv", "mov", "avi", "webm", "flv", "wmv", "m4v", "3gp", "ts", "mpg", "mpeg"}
IMAGE_EXT = {"png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff", "ico", "ppm", "tga"}

LABELS = {"mp3": "MP3", "m4a": "M4A", "wav": "WAV", "flac": "FLAC", "ogg": "OGG", "opus": "OPUS",
          "voice": "Голосовое", "mp4": "MP4", "mkv": "MKV", "mov": "MOV", "webm": "WEBM", "avi": "AVI",
          "png": "PNG", "jpg": "JPG", "webp": "WEBP", "bmp": "BMP", "tiff": "TIFF", "gif": "GIF",
          "pdf": "PDF", "ico": "ICO", "sticker": "Стикер", "note": "Кружок", "frame": "Кадр PNG"}


# ---------- память ----------
def free_mb():
    """Свободная память в МБ с учётом лимита контейнера (cgroup); None, если узнать нельзя."""
    vals = []
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    vals.append(int(line.split()[1]) // 1024)
    except OSError:
        pass
    for lim, cur in (("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
                     ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes")):
        try:
            m = int(open(lim).read().strip())
            if m < 1 << 50:
                vals.append((m - int(open(cur).read().strip())) // (1024 * 1024))
        except (OSError, ValueError):
            pass
    return min(vals) if vals else None


def wait_for_memory():
    """Ждёт, пока на хосте освободится память; если не дождался, отказывает вежливо."""
    end = time.time() + MEM_WAIT
    while True:
        f = free_mb()
        if f is None or f >= MIN_FREE_MB:
            return
        if time.time() > end:
            logging.warning("Мало памяти: свободно %s МБ", f)
            raise ConvError("Сервер сейчас перегружен по памяти. Повтори чуть позже.")
        time.sleep(3)


def _limit_child():
    if resource and MEM_LIMIT_MB:
        lim = MEM_LIMIT_MB * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (lim, lim))


# ---------- ffmpeg ----------
def run_ff(args, timeout=None):
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error"] + args[:-1] + ["-threads", "2"] + args[-1:]
    with _sem:
        wait_for_memory()
        try:
            p = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                               timeout=timeout or FFMPEG_TIMEOUT, preexec_fn=_limit_child if resource else None)
        except subprocess.TimeoutExpired:
            raise ConvError("Обработка заняла слишком много времени и была остановлена.")
        except FileNotFoundError:
            raise ConvError("На сервере не найден ffmpeg.")
        except MemoryError:
            raise ConvError(NO_MEM)
    if p.returncode != 0:
        err = (p.stderr or "")[-500:]
        logging.error("ffmpeg (код %s): %s", p.returncode, err)
        if p.returncode in (-9, -11) or any(x in err for x in ("Cannot allocate memory", "Out of memory", "failed to map segment")):
            raise ConvError(NO_MEM)
        raise ConvError("Не удалось обработать файл. Возможно, формат повреждён или не поддерживается.")


def probe(path):
    """Краткая информация о файле через ffprobe; при сбое возвращает пустые значения."""
    info = {"duration": 0.0, "width": 0, "height": 0, "has_audio": None, "has_video": None, "tags": {}, "vcodec": None}
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                           capture_output=True, text=True, timeout=30)
        data = json.loads(p.stdout or "{}")
    except Exception:
        return info
    streams = data.get("streams", [])
    info["has_audio"] = any(s.get("codec_type") == "audio" for s in streams)
    vids = [s for s in streams if s.get("codec_type") == "video"
            and not s.get("disposition", {}).get("attached_pic")]
    info["has_video"] = bool(vids)
    if vids:
        info["width"], info["height"] = vids[0].get("width", 0), vids[0].get("height", 0)
        info["vcodec"] = vids[0].get("codec_name")
    fmt = data.get("format", {})
    try:
        info["duration"] = float(fmt.get("duration") or 0)
    except ValueError:
        pass
    info["tags"] = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    return info


def _out(workdir, name, ext):
    """Результаты лежат в подпапке, чтобы не совпасть по имени с исходником."""
    folder = os.path.join(workdir, "out")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, f"{safe_name(name)}.{ext}")


def _check(path):
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        raise ConvError("Получился пустой файл.")
    if os.path.getsize(path) > MAX_UPLOAD:
        raise ConvError("Результат больше 50 МБ, Telegram не даёт боту отправить такой файл.")


# ---------- аудио ----------
def to_audio(src, workdir, name, target, info):
    if info.get("has_audio") is False:
        raise ConvError("В файле нет звуковой дорожки.")
    ext, codec = AUDIO_FMT[target]
    out = _out(workdir, name, ext)
    args = ["-i", src, "-vn", "-map", "0:a:0", "-map_metadata", "0"] + codec
    if target == "voice":
        args += ["-ar", "48000"]
    run_ff(args + [out])
    _check(out)
    meta = probe(out)
    return {"path": out, "send": "voice" if target == "voice" else "audio", "duration": int(meta["duration"]),
            "title": info["tags"].get("title"), "performer": info["tags"].get("artist")}


def retag(src, workdir, ext, title, performer, album, cover, drop_cover):
    """Новые теги. Имя файла = «Автор - Название», как и теги, чтобы плееры показывали одно и то же."""
    name = f"{performer} - {title}" if performer else title
    out = _out(workdir, name, ext)
    args = ["-i", src]
    use_cover = bool(cover) and ext in COVER_FMT
    if use_cover:
        args += ["-i", cover]
    args += ["-map", "0:a:0"]
    if use_cover:
        args += ["-map", "1:v:0"]
    elif not drop_cover and ext in COVER_FMT:
        args += ["-map", "0:v?"]
    args += ["-c", "copy", "-map_metadata", "0",
             "-metadata", f"title={title}", "-metadata", f"artist={performer or ''}",
             "-metadata", f"album={album or ''}"]
    if ext == "mp3":
        args += ["-id3v2_version", "3"]
    if (use_cover or not drop_cover) and ext in COVER_FMT:
        args += ["-disposition:v:0", "attached_pic"]
    run_ff(args + [out])
    _check(out)
    return {"path": out, "send": "audio", "duration": int(probe(out)["duration"]), "title": title,
            "performer": performer or None, "name": name}


def make_cover(src_image, dst):
    """Обложка: JPG не больше 1000 px по стороне."""
    try:
        im = ImageOps.exif_transpose(Image.open(src_image))
        im = _flat(im)
        im.thumbnail((1000, 1000))
        im.save(dst, "JPEG", quality=90)
    except Exception:
        raise ConvError("Не удалось прочитать изображение для обложки.")
    return dst


# ---------- видео ----------
_EVEN = "scale=trunc(iw/2)*2:trunc(ih/2)*2"


def to_video(src, workdir, name, target, info, is_gif=False):
    ext, codec = VIDEO_FMT[target]
    out = _out(workdir, name, ext)
    args = ["-i", src, "-map", "0:v:0", "-map", "0:a:0?", "-vf", _EVEN, "-pix_fmt", "yuv420p"] + codec
    run_ff(args + [out])
    _check(out)
    m = probe(out)
    return {"path": out, "send": "animation" if (is_gif and target == "mp4") else "video",
            "duration": int(m["duration"]), "width": m["width"], "height": m["height"]}


def to_gif(src, workdir, name, info):
    out = _out(workdir, name, "gif")
    vf = "fps=15,scale='min(480,iw)':-2:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse"
    run_ff(["-i", src, "-vf", vf, "-loop", "0", out])
    _check(out)
    return {"path": out, "send": "animation"}


def to_note(src, workdir, name, info):
    out = _out(workdir, name, "mp4")
    vf = "crop='min(iw,ih)':'min(iw,ih)',scale=384:384,format=yuv420p"
    run_ff(["-i", src, "-t", "60", "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf, "-c:v", "libx264",
            "-preset", "veryfast", "-crf", "26", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out])
    _check(out)
    return {"path": out, "send": "note", "duration": int(min(probe(out)["duration"], 60))}


def to_video_sticker(src, workdir, name, info):
    """Видеостикер Telegram: webm VP9, до 512 px, до 3 секунд, до 256 КБ, без звука."""
    out = _out(workdir, name, "webm")
    vf = "fps=30,scale=512:512:force_original_aspect_ratio=decrease"
    for crf in ("30", "38", "46"):
        run_ff(["-i", src, "-t", "3", "-an", "-vf", vf, "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p",
                "-b:v", "0", "-crf", crf, out])
        if os.path.exists(out) and os.path.getsize(out) <= 256 * 1024:
            break
    _check(out)
    return {"path": out, "send": "sticker"}


def to_frame(src, workdir, name, info):
    out = _out(workdir, name, "png")
    ss = min(1.0, (info.get("duration") or 0) / 2)
    run_ff(["-ss", f"{ss:.2f}", "-i", src, "-frames:v", "1", out])
    _check(out)
    return {"path": out, "send": "document"}


# ---------- изображения ----------
def _flat(im):
    """Прозрачность заменяется белым фоном (для JPG, BMP, PDF)."""
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, "white")
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return im.convert("RGB")


def to_image(src, workdir, name, target, trim=False):
    wait_for_memory()
    try:
        im = ImageOps.exif_transpose(Image.open(src))
        im.load()
    except MemoryError:
        raise ConvError(NO_MEM)
    except Exception:
        raise ConvError("Не удалось открыть изображение (или оно слишком большое).")
    if trim:
        bbox = im.convert("RGBA").getchannel("A").getbbox()
        if bbox:
            im = im.crop(bbox)
    ext = "jpg" if target == "jpg" else ("webp" if target == "sticker" else target)
    out = _out(workdir, name, ext)
    try:
        if target == "png":
            im.convert("RGBA" if "A" in im.getbands() or im.mode == "P" else "RGB").save(out, "PNG")
        elif target == "jpg":
            _flat(im).save(out, "JPEG", quality=95)
        elif target == "webp":
            im.convert("RGBA").save(out, "WEBP", quality=95)
        elif target == "bmp":
            _flat(im).save(out, "BMP")
        elif target == "tiff":
            im.convert("RGBA" if "A" in im.getbands() else "RGB").save(out, "TIFF")
        elif target == "gif":
            _flat(im).save(out, "GIF")
        elif target == "pdf":
            _flat(im).save(out, "PDF", resolution=100.0)
        elif target == "ico":
            im = im.convert("RGBA")
            im.thumbnail((256, 256))
            im.save(out, "ICO", sizes=[(s, s) for s in (16, 32, 48, 64, 128, 256) if s <= max(im.size)] or [(16, 16)])
        elif target == "sticker":
            im = im.convert("RGBA")
            im.thumbnail((512, 512))
            im.save(out, "WEBP", lossless=True)
    except MemoryError:
        raise ConvError(NO_MEM)
    except Exception as e:
        logging.error("Pillow: %s", e)
        raise ConvError("Не удалось сохранить изображение в этом формате.")
    finally:
        del im
        gc.collect()
    _check(out)
    return {"path": out, "send": "sticker" if target == "sticker" else "document"}


# ---------- TGS (анимированные стикеры и эмодзи) ----------
TGS_TARGETS = ("gif", "webm", "mp4", "frame")


def _tgs_open(src):
    if not TGS_OK:
        raise ConvError("Поддержка TGS не установлена на сервере.")
    try:
        return LottieAnimation.from_tgs(src)
    except Exception:
        raise ConvError("Не удалось прочитать TGS-файл.")


def to_tgs(src, workdir, name, target):
    """Кадры рисуются по одному прямо на диск, поэтому память почти не растёт с длиной анимации."""
    wait_for_memory()
    anim = _tgs_open(src)
    try:
        if target == "frame":
            out = _out(workdir, name, "png")
            n = anim.lottie_animation_get_totalframe()
            anim.render_pillow_frame(n // 2, width=512, height=512).save(out, "PNG")
            _check(out)
            return {"path": out, "send": "document"}

        total = max(1, anim.lottie_animation_get_totalframe())
        fps = anim.lottie_animation_get_framerate() or 30
        step = max(1, round(fps / 30))
        frames = tempfile.mkdtemp(prefix="frames_", dir=workdir)
        white = target == "mp4"           # у MP4 нет прозрачности: фон белый
        for i, fr in enumerate(range(0, total, step)):
            im = anim.render_pillow_frame(fr, width=512, height=512)
            if white:
                bg = Image.new("RGB", im.size, "white")
                bg.paste(im, mask=im.getchannel("A"))
                im = bg
            im.save(os.path.join(frames, f"{i:05d}.png"))
            del im
    except MemoryError:
        raise ConvError(NO_MEM)
    finally:
        try:
            anim.lottie_animation_destroy()
        except Exception:
            pass
        del anim
        gc.collect()

    try:
        return _encode_tgs(frames, f"{fps / step:.3f}", workdir, name, target)
    finally:
        shutil.rmtree(frames, ignore_errors=True)


def _encode_tgs(frames, rate, workdir, name, target):
    pattern = os.path.join(frames, "%05d.png")
    if target == "gif":
        out = _out(workdir, name, "gif")
        vf = "split[a][b];[a]palettegen=reserve_transparent=1[p];[b][p]paletteuse=alpha_threshold=128"
        run_ff(["-framerate", rate, "-i", pattern, "-vf", vf, "-loop", "0", out])
        send = "animation"
    elif target == "webm":
        out = _out(workdir, name, "webm")
        run_ff(["-framerate", rate, "-i", pattern, "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0",
                "-crf", "32", "-deadline", "good", "-cpu-used", "5", "-auto-alt-ref", "0", out])
        send = "document"
    else:
        out = _out(workdir, name, "mp4")
        run_ff(["-framerate", rate, "-i", pattern, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", out])
        send = "video"
    _check(out)
    m = probe(out)
    return {"path": out, "send": send, "duration": int(m["duration"]), "width": m["width"], "height": m["height"]}


# ---------- элементы стикерпаков и эмодзи-паков ----------
PACK_MAX = {"regular": 120, "custom_emoji": 200}
STATIC_LIMIT = 512 * 1024
VIDEO_LIMIT = 256 * 1024
TGS_LIMIT = 64 * 1024


def pack_static(src, workdir, name, emoji):
    """WEBP для набора: стикер - большая сторона ровно 512 px, эмодзи - 100x100 с прозрачными полями."""
    wait_for_memory()
    try:
        im = ImageOps.exif_transpose(Image.open(src))
        im.seek(0) if getattr(im, "is_animated", False) else None
        im = im.convert("RGBA")
    except MemoryError:
        raise ConvError(NO_MEM)
    except Exception:
        raise ConvError("Не удалось открыть изображение.")
    if emoji:
        im.thumbnail((100, 100), Image.LANCZOS)
        canvas = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
        canvas.paste(im, ((100 - im.width) // 2, (100 - im.height) // 2))
        im = canvas
    else:
        k = 512 / max(im.size)
        im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
    out = _out(workdir, name, "webp")
    try:
        im.save(out, "WEBP", lossless=True)
        for q in (92, 80, 65, 50):
            if os.path.getsize(out) <= STATIC_LIMIT:
                break
            im.save(out, "WEBP", quality=q)
    finally:
        del im
        gc.collect()
    if os.path.getsize(out) > STATIC_LIMIT:
        raise ConvError("Картинка не помещается в 512 КБ.")
    return {"path": out, "format": "static"}


def pack_video(src, workdir, name, emoji, info=None):
    """WEBM VP9 для набора: до 3 секунд, 30 кадров/с, без звука, до 256 КБ, с сохранением прозрачности."""
    info = info or probe(src)
    if (src.lower().endswith(".webm") and info.get("vcodec") == "vp9" and info["duration"] <= 3.05
            and os.path.getsize(src) <= VIDEO_LIMIT
            and ((emoji and (info["width"], info["height"]) == (100, 100))
                 or (not emoji and max(info["width"], info["height"]) == 512))):
        out = _out(workdir, name, "webm")
        shutil.copyfile(src, out)           # уже подходит, перекодировать незачем
        return {"path": out, "format": "video"}
    if emoji:
        vf = ("fps=30,scale=100:100:force_original_aspect_ratio=decrease:force_divisible_by=2,"
              "format=yuva420p,pad=100:100:(ow-iw)/2:(oh-ih)/2:color=black@0")
    else:
        vf = ("fps=30,scale='if(gt(iw,ih),512,-2)':'if(gt(iw,ih),-2,512)',format=yuva420p")
    out = _out(workdir, name, "webm")
    pre = ["-c:v", "libvpx-vp9"] if src.lower().endswith(".webm") else []   # декодер с альфа-каналом
    for crf in ("30", "38", "46", "54"):
        run_ff(pre + ["-i", src, "-t", "3", "-an", "-vf", vf, "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p",
                      "-b:v", "0", "-crf", crf, "-deadline", "good", "-cpu-used", "5", "-auto-alt-ref", "0", out])
        if os.path.exists(out) and os.path.getsize(out) <= VIDEO_LIMIT:
            return {"path": out, "format": "video"}
    raise ConvError("Анимация не помещается в 256 КБ.")


def pack_tgs(src, workdir, name, emoji):
    if os.path.getsize(src) <= TGS_LIMIT:
        out = _out(workdir, name, "tgs")
        shutil.copyfile(src, out)
        return {"path": out, "format": "animated"}
    # слишком тяжёлый TGS: рисуем кадры и собираем видео-набор
    tmp = to_tgs(src, workdir, name + "_t", "webm")
    return pack_video(tmp["path"], workdir, name, emoji)


def pack_item(path, kind, workdir, name, emoji):
    """kind: image, video или tgs. Возвращает {path, format} для InputSticker."""
    if kind == "tgs":
        return pack_tgs(path, workdir, name, emoji)
    if kind == "video":
        return pack_video(path, workdir, name, emoji)
    return pack_static(path, workdir, name, emoji)


# ---------- общая точка входа ----------
def convert(s, src, workdir, target):
    """s — сессия, src — скачанный файл, target — id цели. Возвращает dict для отправки."""
    kind, name = s["kind"], s["stem"]
    if s.get("tgs"):
        if target not in TGS_TARGETS:
            raise ConvError("Этот формат недоступен для TGS.")
        return to_tgs(src, workdir, name, target)
    if kind == "image":
        return to_image(src, workdir, name, target, trim=s.get("trim", False))
    info = probe(src)
    if target in AUDIO_FMT:
        if s.get("title") and not info["tags"].get("title"):
            info["tags"]["title"] = s["title"]
            info["tags"]["artist"] = s.get("performer") or ""
        t, p = info["tags"].get("title"), info["tags"].get("artist")
        res = to_audio(src, workdir, f"{p} - {t}" if (t and p) else (t or name), target, info)
        return res
    if kind == "audio":
        raise ConvError("Этот формат недоступен для аудио.")
    is_gif = kind == "anim"
    if target in VIDEO_FMT:
        return to_video(src, workdir, name, target, info, is_gif)
    if target == "gif":
        return to_gif(src, workdir, name, info)
    if target == "note":
        return to_note(src, workdir, name, info)
    if target == "sticker":
        return to_video_sticker(src, workdir, name, info)
    if target == "frame":
        return to_frame(src, workdir, name, info)
    raise ConvError("Неизвестный формат.")
