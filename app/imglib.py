#!/usr/bin/env python3
"""图片浏览器的图像解码与元数据模块。

- 常规格式：Pillow（JPEG/PNG/WebP/GIF/BMP/TIFF/ICO/PPM/TGA/JPEG2000 等）
- 高效格式：pillow-heif（HEIC/HEIF/AVIF，随包附带）
- 相机 RAW：LibRaw 编译的 rawtool（CR2/CR3/NEF/ARW/RAF/RW2/ORF/PEF/DNG 等）
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

VERSION = "1.0.7"

STANDARD_EXTS = {
    "jpg", "jpeg", "jpe", "jfif",
    "png", "webp", "gif", "bmp", "dib",
    "tif", "tiff", "heic", "heif", "hif", "avif",
    "ico", "ppm", "pgm", "pbm", "pnm", "tga",
    "jp2", "j2k", "jpf", "jpx", "pcx", "dds", "psd",
}
RAW_EXTS = {
    "cr2", "cr3", "crw", "crw2",
    "nef", "nrw", "arw", "srf", "sr2",
    "raf", "rw2", "raw", "orf", "pef",
    "dng", "srw", "rwl", "3fr", "fff", "iiq",
    "mos", "mrw", "erf", "kdc", "mef", "dcr", "k25",
    "x3f", "gpr", "cap", "bay", "rwz",
}
ALL_EXTS = STANDARD_EXTS | RAW_EXTS
# 浏览器/飞牛 WebView 可以直接解码并显示原始文件的格式；其余格式由服务端渲染全分辨率 JPEG。
DIRECT_VIEW_EXTS = {
    "jpg", "jpeg", "jpe", "jfif",
    "png", "webp", "gif", "bmp", "dib", "ico", "avif",
}
FULL_RENDER_MAX_SIDE = 12000
FULL_RENDER_QUALITY = 95

MIME_TYPES = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "jpe": "image/jpeg", "jfif": "image/jpeg",
    "png": "image/png", "webp": "image/webp", "gif": "image/gif",
    "bmp": "image/bmp", "dib": "image/bmp",
    "tif": "image/tiff", "tiff": "image/tiff",
    "heic": "image/heic", "heif": "image/heif", "hif": "image/heif", "avif": "image/avif",
    "ico": "image/x-icon", "tga": "image/x-tga",
    "jp2": "image/jp2", "j2k": "image/jp2", "jpf": "image/jp2", "jpx": "image/jp2",
    "psd": "image/vnd.adobe.photoshop", "pcx": "image/x-pcx", "dds": "image/x-dds",
}

PIL_AVAILABLE = False
PIL_VERSION = ""
HEIF_AVAILABLE = False
HEIF_VERSION = ""
HEIF_ERROR = ""
PIL_ERROR = ""

try:
    from PIL import Image, ImageFile, ImageOps, UnidentifiedImageError
    from PIL import ExifTags
    try:
        from pillow_heif import register_heif_opener
        import pillow_heif
        register_heif_opener()
        HEIF_AVAILABLE = True
        HEIF_VERSION = str(getattr(pillow_heif, "__version__", ""))
    except Exception as exc:  # pillow-heif 是可选增强，缺失时不阻断基础图片浏览
        HEIF_ERROR = f"{type(exc).__name__}: {exc}"
    Image.MAX_IMAGE_PIXELS = 500_000_000
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    PIL_AVAILABLE = True
    PIL_VERSION = str(Image.__version__)
except Exception as exc:  # pragma: no cover - 打包缺依赖时给出明确诊断
    PIL_ERROR = f"{type(exc).__name__}: {exc}"
    Image = None  # type: ignore
    ImageFile = None  # type: ignore
    ImageOps = None  # type: ignore
    UnidentifiedImageError = Exception  # type: ignore
    ExifTags = None  # type: ignore


def file_ext(path: str | os.PathLike[str]) -> str:
    return Path(path).suffix.lower().lstrip(".")


def is_image_name(name: str | os.PathLike[str]) -> bool:
    return file_ext(name) in ALL_EXTS


def is_raw_name(name: str | os.PathLike[str]) -> bool:
    return file_ext(name) in RAW_EXTS


def kind_for_name(name: str | os.PathLike[str]) -> str:
    return "raw" if is_raw_name(name) else "image"


def mime_for_name(name: str | os.PathLike[str]) -> str:
    return MIME_TYPES.get(file_ext(name), "application/octet-stream")


def capabilities(rawtool_path: str | None = None) -> dict[str, Any]:
    raw_ok = bool(rawtool_path and Path(rawtool_path).is_file() and os.access(rawtool_path, os.X_OK))
    raw_version = "LibRaw 0.21.4" if raw_ok else ""
    return {
        "pillow": {"available": PIL_AVAILABLE, "version": PIL_VERSION, "error": PIL_ERROR},
        "heif": {"available": HEIF_AVAILABLE, "version": HEIF_VERSION, "error": HEIF_ERROR},
        "raw": {
            "available": raw_ok,
            "decoder": raw_version,
            "formats": sorted(e.upper() for e in RAW_EXTS),
        },
        "standard_formats": sorted(e.upper() for e in STANDARD_EXTS),
    }


def _atomic_output_path(dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", suffix=dst.suffix or ".tmp", dir=str(dst.parent))
    os.close(fd)
    return Path(tmp_name)


def _composite_to_rgb(img: "Image.Image") -> "Image.Image":
    """将带透明通道的图像铺到深色底上，避免 JPEG 透明区域变黑/出错。"""
    if img.mode == "RGB":
        return img
    has_alpha = img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)
    if has_alpha:
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (17, 19, 24))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return img.convert("RGB")


def _save_resized_jpeg(img: "Image.Image", dst: Path, max_side: int, quality: int) -> tuple[int, int]:
    max_side = max(64, int(max_side))
    rgb = _composite_to_rgb(img)
    if max(rgb.size) > max_side:
        rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    tmp = _atomic_output_path(dst)
    try:
        rgb.save(tmp, format="JPEG", quality=int(quality), optimize=False, progressive=True)
        os.replace(tmp, dst)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return rgb.size


def _save_full_jpeg(img: "Image.Image", dst: Path, max_side: int, quality: int) -> tuple[int, int]:
    """输出全分辨率高质量 JPEG：不主动缩小（仅在超过安全上限时等比限制），关闭色度抽样。"""
    rgb = _composite_to_rgb(img)
    max_side = max(64, int(max_side))
    if max(rgb.size) > max_side:
        rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    tmp = _atomic_output_path(dst)
    try:
        rgb.save(
            tmp,
            format="JPEG",
            quality=int(quality),
            subsampling=0,
            optimize=False,
            progressive=True,
        )
        os.replace(tmp, dst)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return rgb.size


def _apply_raw_flip(img: "Image.Image", flip: int) -> "Image.Image":
    # LibRaw flip: 0 无，3 旋转 180°，5 逆时针 90°，6 顺时针 90°
    if flip == 3:
        return img.transpose(Image.Transpose.ROTATE_180)
    if flip == 5:
        return img.transpose(Image.Transpose.ROTATE_90)
    if flip == 6:
        return img.transpose(Image.Transpose.ROTATE_270)
    return img


def _raw_concurrency() -> int:
    try:
        value = int(os.environ.get("PICTURE_BROWSER_RAW_CONCURRENCY", "2"))
    except (TypeError, ValueError):
        value = 2
    return max(1, min(4, value))


# 解码一张 RAW 可能占用数百 MB 内存；限制并发进程数，避免一次打开很多 RAW 时把 NAS 内存打满。
_RAWTOOL_SEMAPHORE = threading.BoundedSemaphore(_raw_concurrency())


def _run_rawtool(rawtool: str, args: list[str], timeout: int) -> subprocess.CompletedProcess:
    with _RAWTOOL_SEMAPHORE:
        try:
            return subprocess.run(
                [rawtool] + args,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("RAW 解码超时，已停止本次处理") from exc


def raw_probe(rawtool: str, src: Path, timeout: int = 30) -> dict[str, Any]:
    proc = _run_rawtool(rawtool, ["probe", str(src)], timeout)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip() or f"rawtool exit {proc.returncode}"
        raise RuntimeError(f"无法解析 RAW 文件：{detail}")
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace"))
    except Exception as exc:
        raise RuntimeError(f"RAW 元数据解析失败：{exc}") from exc
    if not isinstance(data, dict) or not data.get("ok"):
        raise RuntimeError("RAW 元数据解析失败：返回格式异常")
    return data


def _make_raw_embedded(rawtool: str, src: Path, dst: Path, max_side: int, quality: int, flip: int) -> tuple[int, int]:
    work = _atomic_output_path(dst.parent / ".rawembed.bin")
    try:
        proc = _run_rawtool(rawtool, ["thumb", str(src), str(work)], timeout=30)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.decode("utf-8", "replace").strip() or "rawtool thumb failed")
        with Image.open(work) as im:
            im.load()
            im = _apply_raw_flip(im, flip)
            return _save_resized_jpeg(im, dst, max_side, quality)
    finally:
        try:
            work.unlink()
        except OSError:
            pass


def _make_raw_rendered(rawtool: str, src: Path, dst: Path, max_side: int, quality: int) -> tuple[int, int]:
    work = _atomic_output_path(dst.parent / ".rawrender.ppm")
    try:
        proc = _run_rawtool(rawtool, ["render", str(src), str(work), "half"], timeout=180)
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", "replace").strip() or f"rawtool exit {proc.returncode}"
            raise RuntimeError(f"RAW 解码失败：{detail}")
        with Image.open(work) as im:
            im.load()
            return _save_resized_jpeg(im, dst, max_side, quality)
    finally:
        try:
            work.unlink()
        except OSError:
            pass


def make_raw_thumb(src: Path, dst: Path, rawtool: str, max_side: int = 480, quality: int = 80) -> tuple[int, int, dict[str, Any]]:
    info = raw_probe(rawtool, src)
    flip = int(info.get("flip") or 0)
    tw, th = int(info.get("thumb_width") or 0), int(info.get("thumb_height") or 0)
    if info.get("thumb_ok") and tw >= 200 and th >= 150:
        try:
            size = _make_raw_embedded(rawtool, src, dst, max_side, quality, flip)
            return size[0], size[1], info
        except Exception:
            pass
    size = _make_raw_rendered(rawtool, src, dst, max_side, quality)
    return size[0], size[1], info


def make_raw_preview(src: Path, dst: Path, rawtool: str, max_side: int = 3200, quality: int = 88) -> tuple[int, int, dict[str, Any]]:
    info = raw_probe(rawtool, src)
    flip = int(info.get("flip") or 0)
    tw, th = int(info.get("thumb_width") or 0), int(info.get("thumb_height") or 0)
    # 内嵌大图预览：Canon / Nikon / Fuji / OM-1 等通常有接近原始尺寸的 JPEG，
    # 直接使用既快又保持相机色彩；小尺寸缩略图（Sony 1616、DJI 960 等）则回退解码 RAW。
    if info.get("thumb_ok") and info.get("thumb_format") == "jpeg" and tw >= 2400 and th >= 1500:
        try:
            size = _make_raw_embedded(rawtool, src, dst, max_side, quality, flip)
            return size[0], size[1], info
        except Exception:
            pass
    try:
        size = _make_raw_rendered(rawtool, src, dst, max_side, quality)
        return size[0], size[1], info
    except Exception:
        # 解码失败时退回内嵌缩略图，至少让用户能看到画面。
        if info.get("thumb_ok"):
            size = _make_raw_embedded(rawtool, src, dst, max_side, quality, flip)
            return size[0], size[1], info
        raise


def _raw_thumb_is_full(info: dict[str, Any]) -> bool:
    """判断相机内嵌 JPEG 是否接近传感器全尺寸（至少 90%），避免把小预览当原图。"""
    if not info.get("thumb_ok") or info.get("thumb_format") != "jpeg":
        return False
    try:
        tw, th = int(info.get("thumb_width") or 0), int(info.get("thumb_height") or 0)
        w, h = int(info.get("width") or 0), int(info.get("height") or 0)
    except (TypeError, ValueError):
        return False
    if min(tw, th, w, h) <= 0:
        return False
    return min(tw, th) >= min(w, h) * 0.9 and max(tw, th) >= max(w, h) * 0.9


def make_raw_full(src: Path, dst: Path, rawtool: str, quality: int = FULL_RENDER_QUALITY) -> tuple[int, int]:
    """RAW 全分辨率原图：先用 LibRaw 全尺寸 + 高质量去马赛克解码；
    只有解码失败时才退回相机内嵌的接近全尺寸 JPEG（内嵌图压缩率通常偏高，不能当作首选原图）。"""
    info = raw_probe(rawtool, src)
    flip = int(info.get("flip") or 0)
    decode_error: Exception | None = None

    # 1) LibRaw 全尺寸解码（half=full，rawtool 对 full 使用 DHT 高质量去马赛克）。
    #    这是真正从传感器数据重建的原图，细节和解析力明显高于内嵌预览。
    work = _atomic_output_path(dst.parent / ".rawfullrender.ppm")
    try:
        proc = _run_rawtool(rawtool, ["render", str(src), str(work), "full"], timeout=600)
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", "replace").strip() or f"rawtool exit {proc.returncode}"
            raise RuntimeError(f"RAW 全尺寸解码失败：{detail}")
        with Image.open(work) as im:
            im.load()
            return _save_full_jpeg(im, dst, FULL_RENDER_MAX_SIDE, quality)
    except Exception as exc:
        decode_error = exc
    finally:
        try:
            work.unlink()
        except OSError:
            pass

    # 2) 兜底：仅有相机内嵌的全尺寸 JPEG 可用时，用它避免完全无法查看原图。
    if _raw_thumb_is_full(info):
        work = _atomic_output_path(dst.parent / ".rawfull.bin")
        try:
            proc = _run_rawtool(rawtool, ["thumb", str(src), str(work)], timeout=60)
            if proc.returncode == 0:
                with Image.open(work) as im:
                    im.load()
                    im = _apply_raw_flip(im, flip)
                    return _save_full_jpeg(im, dst, FULL_RENDER_MAX_SIDE, quality)
        except Exception:
            pass
        finally:
            try:
                work.unlink()
            except OSError:
                pass

    raise RuntimeError(str(decode_error) if decode_error else "RAW 全尺寸解码失败")


def make_pillow_full(src: Path, dst: Path, quality: int = FULL_RENDER_QUALITY) -> tuple[int, int]:
    """HEIC / TIFF / PSD 等格式全尺寸解码并转成高质量 JPEG。"""
    if not PIL_AVAILABLE:
        raise RuntimeError(f"Pillow 不可用：{PIL_ERROR}")
    with Image.open(src) as im:
        try:
            im.seek(0)
        except Exception:
            pass
        try:
            im = ImageOps.exif_transpose(im)
        except Exception:
            pass
        im.load()
        return _save_full_jpeg(im, dst, FULL_RENDER_MAX_SIDE, quality)


def make_pillow_image(src: Path, dst: Path, max_side: int, quality: int, thumb: bool) -> tuple[int, int]:
    if not PIL_AVAILABLE:
        raise RuntimeError(f"Pillow 不可用：{PIL_ERROR}")
    with Image.open(src) as im:
        try:
            im.seek(0)
        except Exception:
            pass
        if thumb and im.format in ("JPEG", "MPO"):
            try:
                im.draft("RGB", (max_side, max_side))
            except Exception:
                pass
        elif im.format in ("JPEG", "MPO") and max_side <= 3600:
            try:
                im.draft("RGB", (max_side, max_side))
            except Exception:
                pass
        try:
            im = ImageOps.exif_transpose(im)
        except Exception:
            pass
        im.load()
        return _save_resized_jpeg(im, dst, max_side, quality)


def generate_thumb(src: Path, dst: Path, rawtool: str | None = None, max_side: int = 480) -> tuple[int, int]:
    if is_raw_name(src):
        if not rawtool:
            raise RuntimeError("RAW 解码组件缺失")
        w, h, _ = make_raw_thumb(src, dst, rawtool, max_side, 80)
        return w, h
    return make_pillow_image(src, dst, max_side, 80, True)


def generate_preview(src: Path, dst: Path, rawtool: str | None = None, max_side: int = 3200) -> tuple[int, int]:
    if is_raw_name(src):
        if not rawtool:
            raise RuntimeError("RAW 解码组件缺失")
        w, h, _ = make_raw_preview(src, dst, rawtool, max_side, 88)
        return w, h
    return make_pillow_image(src, dst, max_side, 88, False)


def generate_full_render(src: Path, dst: Path, rawtool: str | None = None) -> tuple[int, int]:
    """按需生成全分辨率 JPEG，供浏览器无法直接解码的格式（RAW/HEIC/TIFF/PSD 等）查看原图。"""
    if is_raw_name(src):
        if not rawtool:
            raise RuntimeError("RAW 解码组件缺失")
        return make_raw_full(src, dst, rawtool, FULL_RENDER_QUALITY)
    return make_pillow_full(src, dst, FULL_RENDER_QUALITY)


def _format_shutter(value: Any) -> str:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return ""
    if x <= 0:
        return ""
    if x >= 1:
        return f"{x:.1f}".rstrip("0").rstrip(".") + " s"
    inv = int(round(1.0 / x))
    if inv >= 1000:
        inv = int(round(inv / 100.0) * 100)
    elif inv >= 100:
        inv = int(round(inv / 10.0) * 10)
    return f"1/{inv} s"


def _format_aperture(value: Any) -> str:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return ""
    if x <= 0:
        return ""
    return f"f/{x:g}"


def _format_focal(value: Any) -> str:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return ""
    if x <= 0:
        return ""
    return f"{x:g} mm"


def _format_iso(value: Any) -> str:
    if isinstance(value, (tuple, list)):
        value = value[0] if value else ""
    try:
        x = int(round(float(value)))
    except (TypeError, ValueError):
        return ""
    if x <= 0:
        return ""
    return f"ISO {x}"


def _normalize_exif_date(value: Any) -> str:
    text = str(value or "").strip().strip("\x00")
    if not text:
        return ""
    # EXIF: 2024:05:01 12:30:00 -> 2024-05-01 12:30:00
    parts = text.split(" ")
    head = parts[0].replace(":", "-")
    return " ".join([head] + parts[1:]).strip()


def _clean_exif_text(value: Any) -> str:
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8", "replace")
        except Exception:
            return ""
    return str(value or "").replace("\x00", "").strip()


def raw_metadata(src: Path, rawtool: str) -> dict[str, Any]:
    info = raw_probe(rawtool, src)
    width = int(info.get("width") or 0)
    height = int(info.get("height") or 0)
    flip = int(info.get("flip") or 0)
    if flip in (5, 6) and width and height:
        width, height = height, width
    make = _clean_exif_text(info.get("normalized_make") or info.get("make"))
    model = _clean_exif_text(info.get("normalized_model") or info.get("model"))
    camera = " ".join(x for x in (make, model) if x).strip()
    fmt = file_ext(src).upper() or "RAW"
    return {
        "format": fmt,
        "format_label": f"{fmt} RAW",
        "width": width,
        "height": height,
        "megapixels": round(width * height / 1_000_000, 1) if width and height else 0,
        "camera": camera,
        "make": make,
        "model": model,
        "lens": _clean_exif_text(info.get("lens")),
        "iso": _format_iso(info.get("iso")),
        "aperture": _format_aperture(info.get("aperture")),
        "shutter": _format_shutter(info.get("shutter")),
        "focal": _format_focal(info.get("focal")),
        "taken_at": _clean_exif_text(info.get("timestamp")),
        "orientation": flip,
        "decoder": _clean_exif_text(info.get("decoder")) or "LibRaw",
        "raw": True,
        "embedded_thumb": bool(info.get("thumb_ok")),
        "embedded_thumb_width": int(info.get("thumb_width") or 0),
        "embedded_thumb_height": int(info.get("thumb_height") or 0),
        "flip": flip,
    }


def _exif_value(exif: Any, key: int) -> Any:
    try:
        return exif.get(key)
    except Exception:
        return None


def pillow_metadata(src: Path) -> dict[str, Any]:
    if not PIL_AVAILABLE:
        raise RuntimeError(f"Pillow 不可用：{PIL_ERROR}")
    with Image.open(src) as im:
        fmt = str(im.format or file_ext(src).upper() or "IMAGE")
        width, height = im.size
        exif = None
        try:
            exif = im.getexif()
        except Exception:
            exif = None
        ifd = {}
        if exif is not None:
            try:
                from PIL import ExifTags as _ET
                ifd = exif.get_ifd(_ET.IFD.Exif) or {}
            except Exception:
                ifd = {}
        orientation = _exif_value(exif, 274) if exif is not None else 1
        try:
            orientation = int(orientation or 1)
        except Exception:
            orientation = 1
        if orientation in (5, 6, 7, 8):
            width, height = height, width
        make = _clean_exif_text(_exif_value(exif, 271) if exif is not None else "")
        model = _clean_exif_text(_exif_value(exif, 272) if exif is not None else "")
        camera = " ".join(x for x in (make, model) if x).strip()
        lens = _clean_exif_text(ifd.get(42036) or (_exif_value(exif, 42036) if exif is not None else ""))
        date = _normalize_exif_date(ifd.get(36867) or ifd.get(36868) or (_exif_value(exif, 306) if exif is not None else ""))
        iso = ifd.get(34855) or ifd.get(34867) or (_exif_value(exif, 34855) if exif is not None else "")
        exposure = ifd.get(33434)
        fnumber = ifd.get(33437)
        focal = ifd.get(37386)
        label = "JPEG" if fmt in ("JPEG", "MPO") else fmt
        if fmt == "MPO":
            label = "JPEG"
        return {
            "format": label,
            "format_label": label,
            "width": width,
            "height": height,
            "megapixels": round(width * height / 1_000_000, 1) if width and height else 0,
            "camera": camera,
            "make": make,
            "model": model,
            "lens": lens,
            "iso": _format_iso(iso),
            "aperture": _format_aperture(fnumber),
            "shutter": _format_shutter(exposure),
            "focal": _format_focal(focal),
            "taken_at": date,
            "orientation": orientation,
            "decoder": f"Pillow {PIL_VERSION}",
            "raw": False,
        }


def read_metadata(src: Path, rawtool: str | None = None) -> dict[str, Any]:
    if is_raw_name(src):
        if not rawtool:
            raise RuntimeError("RAW 解码组件缺失")
        data = raw_metadata(src, rawtool)
    else:
        data = pillow_metadata(src)
    st = src.stat()
    data.update({
        "name": src.name,
        "ext": file_ext(src),
        "kind": kind_for_name(src),
        "size": st.st_size,
        "mtime": int(st.st_mtime),
        "mtime_ns": st.st_mtime_ns,
    })
    return data


def cache_clear(cache_dir: Path) -> dict[str, int]:
    """清空缩略图/预览缓存，返回删除的文件数与释放的字节数。"""
    removed = 0
    freed = 0
    if not cache_dir.exists():
        return {"removed": 0, "freed": 0}
    for sub in ("thumbs", "previews", "renders", "tmp"):
        target = cache_dir / sub
        if target.is_dir():
            for p in target.rglob("*"):
                if p.is_file():
                    try:
                        freed += p.stat().st_size
                        p.unlink()
                        removed += 1
                    except OSError:
                        pass
            for p in sorted(target.rglob("*"), reverse=True):
                if p.is_dir():
                    try:
                        p.rmdir()
                    except OSError:
                        pass
            target.mkdir(parents=True, exist_ok=True)
    return {"removed": removed, "freed": freed}


def cache_prune(cache_dir: Path, max_bytes: int = 2 * 1024 * 1024 * 1024) -> int:
    """缓存超过上限时按最近访问时间清理最旧文件，返回删除数量。"""
    files: list[tuple[float, int, Path]] = []
    total = 0
    for sub in ("thumbs", "previews", "renders"):
        target = cache_dir / sub
        if not target.is_dir():
            continue
        for p in target.rglob("*.jpg"):
            try:
                st = p.stat()
                files.append((st.st_atime, st.st_size, p))
                total += st.st_size
            except OSError:
                pass
    if total <= max_bytes:
        return 0
    files.sort(key=lambda x: x[0])
    target_total = int(max_bytes * 0.8)
    removed = 0
    for _, size, p in files:
        if total <= target_total:
            break
        try:
            p.unlink()
            total -= size
            removed += 1
        except OSError:
            pass
    return removed