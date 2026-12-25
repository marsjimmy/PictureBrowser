#!/usr/bin/env python3
"""图片浏览器 · 飞牛 fnOS Web 服务（仅监听 127.0.0.1，由统一网关对外提供访问）。"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import http.client
import json
import logging
import mimetypes
import os
import re
import secrets
import shlex
import signal
import socket
import sys
import threading
import time
import urllib.parse
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import imglib  # noqa: E402

APP_ID = "PictureBrowser"
APP_NAME = "图片浏览器"
VERSION = imglib.VERSION
STATIC_DIR = BASE_DIR / "static"

DEFAULT_DATA_DIR = Path(os.environ.get("PICTURE_BROWSER_DATA_DIR") or (BASE_DIR / "data"))
DATA_DIR = DEFAULT_DATA_DIR
CONFIG_FILE = Path(os.environ.get("PICTURE_BROWSER_CONFIG_FILE") or (DATA_DIR / "config.json"))
CACHE_DIR = Path(os.environ.get("PICTURE_BROWSER_CACHE_DIR") or (DATA_DIR / "cache"))
RAWTOOL = os.environ.get("PICTURE_BROWSER_RAWTOOL") or ""

FORBIDDEN_DIRS = {"/", "/proc", "/sys", "/dev", "/etc", "/root", "/run", "/boot"}
SENSITIVE_PREFIXES = ("/proc", "/sys", "/dev", "/etc", "/root", "/run", "/boot", "/var/apps")
JUNK_DIRS = {
    "@eaDir", "#recycle", "$RECYCLE.BIN", "lost+found", "@Recycle", "@Recently-Snapshot",
    ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd",
    "@appdata", "@appconf", "@appcenter", "@apphome", "@appmeta", "@appshare", "@apptemp",
}
SORT_KEYS = {"mtime", "name", "size"}
ORDERS = {"asc", "desc"}
MAX_LIST_LIMIT = 500
MAX_RECURSIVE_FILES = 20000
MAX_REQUEST_BODY = 256 * 1024
CACHE_PRUNE_THRESHOLD = 2 * 1024 * 1024 * 1024

LOG = logging.getLogger("picturebrowser")

_DECODE_SEM = threading.BoundedSemaphore(2)
_CONFIG_LOCK = threading.RLock()
_CACHE_LOCK = threading.Lock()
_META_LOCK = threading.Lock()
_META_CACHE: "OrderedDict[tuple[str, int, int], dict[str, Any]]" = OrderedDict()
_META_CACHE_MAX = 512
_PRUNE_COUNTER = 0


def _now() -> float:
    return time.time()


def resolve_rawtool() -> str:
    candidates = []
    if RAWTOOL:
        candidates.append(RAWTOOL)
    candidates.extend([
        str(BASE_DIR.parent / "bin" / "rawtool"),
        str(BASE_DIR / "bin" / "rawtool"),
        str(BASE_DIR / "rawtool"),
    ])
    for c in candidates:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return c
    return ""


def _split_paths(value: str) -> list[str]:
    out = []
    for part in str(value or "").split(":"):
        part = part.strip()
        if part:
            out.append(part)
    return out


def _is_sensitive_path(resolved: Path) -> bool:
    """系统敏感路径与应用内部目录，禁止作为图库或通过软链接访问。"""
    text = str(resolved)
    for prefix in SENSITIVE_PREFIXES:
        if text == prefix or text.startswith(prefix + "/"):
            return True
    return any(part.startswith("@app") for part in resolved.parts)


def _app_username() -> str:
    return (os.environ.get("TRIM_USERNAME") or "picturebrowser").strip() or "picturebrowser"


def _normalize_dir_path(raw: str) -> Path:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("目录不能为空")
    if "\x00" in text or any(ord(ch) < 32 for ch in text):
        raise ValueError("目录包含非法字符")
    if not text.startswith("/"):
        raise ValueError("请填写 NAS 上的绝对路径，例如 /vol1/1000/照片")
    if ".." in Path(text).parts:
        raise ValueError("目录路径不能包含 ..")
    # 保留用户看到的词法路径（不展开目录自身及路径中的软链接），
    # 但用解析后的真实路径做存在性、敏感目录和可读性检查。
    lexical = Path(os.path.abspath(os.path.normpath(text)))
    try:
        resolved = lexical.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ValueError(f"目录不存在：{text}") from exc
    except OSError as exc:
        raise ValueError(f"无法访问目录：{text}（{exc}）") from exc
    if not resolved.is_dir():
        raise ValueError(f"不是文件夹：{text}")
    if _is_sensitive_path(resolved):
        raise ValueError("为了系统安全，不能把该目录设为图库")
    if not os.access(resolved, os.R_OK | os.X_OK):
        raise ValueError(f"应用没有读取权限：{text}")
    return lexical


class _UnixHTTPConnection(http.client.HTTPConnection):
    """通过本机 Unix Socket 访问飞牛开放 API。"""

    def __init__(self, socket_path: str, timeout: float = 2.5):
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


_AUTH_LOCK = threading.Lock()
_AUTH_CACHE: dict[str, Any] = {"expires": 0.0, "paths": [], "source": "none"}


def _trim_api_socket() -> Path:
    return Path(os.environ.get("PICTURE_BROWSER_TRIM_API_SOCKET") or "/var/run/trim_open_gateway_apiscope.socket")


def _trim_api_token() -> str:
    return (os.environ.get("TRIM_API_TOKEN") or "").strip()


def _fnos_shared_folders_from_api() -> list[str] | None:
    """向飞牛开放 API 查询当前应用被授权访问的共享文件夹；不可用或失败时返回 None。"""
    token = _trim_api_token()
    sock_path = _trim_api_socket()
    if not token:
        return None
    try:
        if not sock_path.exists():
            return None
    except OSError:
        return None
    payload = {
        "reqId": secrets.token_hex(8),
        "req": "trim.file.getSharedAccessibleFolders",
        "appName": APP_ID,
        "data": {},
    }
    body = json.dumps(payload).encode("utf-8")
    conn = _UnixHTTPConnection(str(sock_path), timeout=2.5)
    try:
        conn.request("POST", "/api/v1/trimapp", body=body, headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
            "Connection": "close",
        })
        resp = conn.getresponse()
        raw = resp.read(2_000_000)
        if resp.status != 200:
            LOG.info("飞牛开放 API 返回 HTTP %s", resp.status)
            return None
        data = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(data, dict) or data.get("code") != 0:
            LOG.info("飞牛开放 API 查询授权目录失败：%s", (data or {}).get("msg") if isinstance(data, dict) else "返回格式异常")
            return None
        inner = data.get("data")
        if isinstance(inner, dict) and isinstance(inner.get("paths"), list):
            return [str(item).strip() for item in inner["paths"] if isinstance(item, str) and str(item).strip()]
        return []
    except Exception as exc:  # 开放 API 只是自动发现渠道，失败不能影响页面启动和手动添加图库
        LOG.info("无法通过飞牛开放 API 读取授权目录：%s", exc)
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _settings_conf_paths() -> list[str]:
    """兼容旧版飞牛：从应用 settings.conf 中提取可能保存的授权文件夹路径。"""
    candidates: list[Path] = []
    override = (os.environ.get("PICTURE_BROWSER_SETTINGS_CONF") or "").strip()
    if override:
        candidates.append(Path(override))
    else:
        etc = (os.environ.get("TRIM_PKGETC") or "").strip()
        if etc:
            candidates.append(Path(etc) / "settings.conf")
        appdest = (os.environ.get("TRIM_APPDEST") or "").strip()
        if appdest:
            candidates.append(Path(appdest).parent / "etc" / "settings.conf")
        appname = (os.environ.get("TRIM_APPNAME") or APP_ID).strip() or APP_ID
        candidates.append(Path("/var/apps") / appname / "etc" / "settings.conf")
        for vol in ("/vol1", "/vol2", "/vol3", "/vol4", "/vol5"):
            candidates.append(Path(vol) / "@appconf" / appname / "settings.conf")
    out: list[str] = []
    seen_files: set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen_files:
            continue
        seen_files.add(key)
        try:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            if not re.search(r"path|dir|auth|access|folder|data", name, re.I):
                continue
            for match in re.finditer(r"(/(?:[^\s,;:'\"\[\]{}]+))", value):
                raw = match.group(1).rstrip("/")
                if not raw.startswith(("/vol", "/mnt/", "/media/", "/home/", "/srv/", "/tmp/")):
                    continue
                if "/@" in raw:
                    continue
                out.append(raw)
    return out


def _system_roots_extra(force: bool = False) -> tuple[list[str], str]:
    """返回飞牛系统授权目录与来源。优先动态调用开放 API，失败时退回环境变量 / settings.conf。"""
    now = time.time()
    if not force:
        with _AUTH_LOCK:
            if now < float(_AUTH_CACHE.get("expires") or 0):
                return list(_AUTH_CACHE.get("paths") or []), str(_AUTH_CACHE.get("source") or "none")
    api_paths = _fnos_shared_folders_from_api()
    source = ""
    paths: list[str] = []
    if api_paths is not None and api_paths:
        paths.extend(api_paths)
        source = "api"
    env_paths = _split_paths(os.environ.get("TRIM_DATA_ACCESSIBLE_PATHS") or "")
    if env_paths:
        paths.extend(env_paths)
        source = (source + "+env") if source else "env"
    if not paths:
        conf_paths = _settings_conf_paths()
        if conf_paths:
            paths.extend(conf_paths)
            source = "settings.conf"
    dedup: list[str] = []
    seen: set[str] = set()
    for item in paths:
        item = item.strip()
        if item and item not in seen:
            seen.add(item)
            dedup.append(item)
    ttl = 5.0 if dedup else 2.0
    with _AUTH_LOCK:
        _AUTH_CACHE.update({"expires": now + ttl, "paths": dedup, "source": source or "none"})
    return dedup, source or "none"


def env_roots_raw() -> list[str]:
    out: list[str] = []
    for name in ("PICTURE_BROWSER_ROOTS", "TRIM_DATA_SHARE_PATHS"):
        out.extend(_split_paths(os.environ.get(name) or ""))
    return out


def default_config() -> dict[str, Any]:
    return {"libraries": [], "default_sort": "mtime", "default_order": "desc"}


def load_config() -> dict[str, Any]:
    with _CONFIG_LOCK:
        cfg = default_config()
        try:
            if CONFIG_FILE.is_file():
                raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    libs = raw.get("libraries")
                    if isinstance(libs, list):
                        cleaned = []
                        seen = set()
                        for item in libs:
                            if isinstance(item, str) and item.strip().startswith("/") and "\x00" not in item:
                                key = item.strip()
                                if key not in seen:
                                    seen.add(key)
                                    cleaned.append(key)
                        cfg["libraries"] = cleaned[:50]
                    if raw.get("default_sort") in SORT_KEYS:
                        cfg["default_sort"] = raw["default_sort"]
                    if raw.get("default_order") in ORDERS:
                        cfg["default_order"] = raw["default_order"]
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            LOG.warning("读取配置失败，使用默认配置：%s", exc)
        return cfg


def save_config(cfg: dict[str, Any]) -> None:
    with _CONFIG_LOCK:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_name(f".config-{os.getpid()}-{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, CONFIG_FILE)


def _root_display_name(path: Path) -> str:
    if path.as_posix() == "/vol1/1000":
        return "我的文件"
    name = path.name or path.as_posix()
    return name


def get_roots(force_auth: bool = False) -> list[dict[str, Any]]:
    """返回当前允许浏览的根目录：系统授权目录 + 配置的图库目录。"""
    cfg = load_config()
    result: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(raw: str, rtype: str) -> None:
        try:
            resolved = _normalize_dir_path(raw)
        except ValueError:
            return
        key = str(resolved)
        if key in seen:
            return
        seen.add(key)
        result.append({
            "path": key,
            "name": _root_display_name(resolved),
            "type": rtype,
            "readable": True,
        })

    for item in env_roots_raw():
        add(item, "system")
    extra_roots, _ = _system_roots_extra(force=force_auth)
    for item in extra_roots:
        add(item, "system")
    # 未配置任何目录时，尝试使用飞牛默认用户目录（有权限才显示）。
    if not result:
        for candidate in ("/vol1/1000", "/vol2/1000"):
            if Path(candidate).is_dir() and os.access(candidate, os.R_OK | os.X_OK):
                add(candidate, "auto")
    for item in cfg.get("libraries", []):
        add(item, "library")
    return result


def _path_allowed(path: Path, roots: list[Path] | None = None) -> bool:
    """判断路径是否位于图库范围内。

    - 真实路径落在某个根目录内：允许。
    - 路径的词法位置在根目录内，但本身是软链接（例如授权的照片目录下有一个
      指向其他盘/其他文件夹的软链接子目录）：只要目标不是系统敏感路径，也允许，
      是否真正可读再由操作系统权限决定（本应用只读）。
    """
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    if _is_sensitive_path(resolved):
        return False
    if roots is None:
        roots = [Path(r["path"]) for r in get_roots()]
    for root in roots:
        try:
            root_r = root.resolve(strict=True)
        except OSError:
            continue
        if resolved == root_r or root_r in resolved.parents:
            return True
    try:
        lexical = Path(os.path.abspath(os.path.normpath(str(path))))
    except (OSError, ValueError):
        return False
    for root in roots:
        try:
            root_abs = Path(os.path.abspath(os.path.normpath(str(root))))
        except (OSError, ValueError):
            continue
        if lexical == root_abs or root_abs in lexical.parents:
            # 只放行“授权目录下的软链接文件夹”及其内部路径；
            # 直接指向授权目录外的软链接文件仍然禁止，避免绕过目录授权读取零散文件。
            cur = lexical
            while True:
                try:
                    if cur != root_abs and cur.is_symlink():
                        target = cur.resolve(strict=True)
                        if target.is_dir():
                            return True
                except (OSError, RuntimeError):
                    break
                if cur == root_abs or cur.parent == cur:
                    break
                cur = cur.parent
            return False
    return False


def build_permission_help(paths: list[str] | str) -> dict[str, Any]:
    """生成子文件夹缺少应用读取权限时的诊断信息与修复命令。"""
    if isinstance(paths, str):
        paths = [paths] if paths else []
    clean: list[str] = []
    seen: set[str] = set()
    for item in paths:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            clean.append(text)
    app_user = _app_username()
    fix_command = ""
    if clean:
        quoted = " ".join(shlex.quote(p) for p in clean[:30])
        fix_command = (
            f"sudo setfacl -R -m u:{app_user}:rX {quoted} && "
            f"sudo setfacl -R -d -m u:{app_user}:rX {quoted}"
        )
    return {
        "code": "FOLDER_PERMISSION",
        "app_user": app_user,
        "paths": clean,
        "fix_command": fix_command,
        "steps": [
            "在飞牛「文件管理」找到该文件夹 → 右键「详细信息」→「权限」→ 添加权限 → 应用 → 图片浏览器 → 勾选读取和遍历 → 应用于「此文件夹、全部子文件夹和文件」。",
            "或者在 SSH 中执行修复命令，一次性给应用账号补充读取权限并设置默认继承。",
        ],
    }


def _acl_error(message: str, path: str, is_acl: bool = True) -> PermissionError:
    err = PermissionError(message)
    err.pb_path = str(path)
    err.pb_is_acl = bool(is_acl)
    return err


def resolve_dir(raw: str) -> Path:
    roots = [Path(r["path"]) for r in get_roots()]
    if not roots:
        raise PermissionError("还没有可访问的图库目录，请先在设置里添加目录或到飞牛系统设置中授权文件夹")
    try:
        p = _normalize_dir_path(raw)
    except ValueError as exc:
        msg = str(exc)
        raise _acl_error(msg, raw, "没有读取权限" in msg or "无法访问" in msg) from exc
    if not _path_allowed(p, roots):
        raise _acl_error("只能访问已授权或图库设置中的目录", raw, False)
    return p


def resolve_image(raw: str, roots: list[Path] | None = None) -> Path:
    text = str(raw or "").strip()
    if not text or "\x00" in text:
        raise ValueError("缺少图片路径")
    if not text.startswith("/") or ".." in Path(text).parts:
        raise ValueError("图片路径不合法")
    p = Path(text)
    try:
        resolved = p.resolve(strict=True)
    except FileNotFoundError as exc:
        raise FileNotFoundError("图片不存在") from exc
    except OSError as exc:
        raise OSError(f"无法访问图片：{exc}") from exc
    if not resolved.is_file():
        raise ValueError("目标不是文件")
    if not imglib.is_image_name(resolved):
        raise ValueError("不支持的文件格式")
    if roots is None:
        roots = [Path(r["path"]) for r in get_roots()]
    if not _path_allowed(p, roots):
        raise _acl_error("只能访问已授权或图库设置中的目录", text, False)
    if not os.access(resolved, os.R_OK):
        raise _acl_error("应用没有读取该图片的权限", text, True)
    return Path(os.path.abspath(os.path.normpath(text)))


def _url_for(endpoint: str, path: Path, mtime_ns: int | None = None, **extra: Any) -> str:
    params = {"path": str(path)}
    if mtime_ns is not None:
        params["v"] = str(mtime_ns)
    params.update({k: str(v) for k, v in extra.items() if v is not None})
    return f"api/{endpoint}?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def build_state() -> dict[str, Any]:
    cfg = load_config()
    roots = get_roots(force_auth=True)
    rawtool = resolve_rawtool()
    authed = any(r.get("type") == "system" for r in roots)
    fnos_env = any(os.environ.get(k) for k in ("TRIM_SYS_VERSION", "TRIM_APPNAME", "TRIM_PKGVAR", "TRIM_APPDEST"))
    with _AUTH_LOCK:
        auth_source = str(_AUTH_CACHE.get("source") or "none")
    return {
        "ok": True,
        "app": APP_NAME,
        "app_id": APP_ID,
        "version": VERSION,
        "roots": roots,
        "default_path": roots[0]["path"] if roots else "",
        "libraries": cfg.get("libraries", []),
        "default_sort": cfg.get("default_sort", "mtime"),
        "default_order": cfg.get("default_order", "desc"),
        "capabilities": imglib.capabilities(rawtool),
        "rawtool": bool(rawtool),
        "fnos_env": fnos_env,
        "system_authorized": authed,
        "auth_source": auth_source,
        "open_api_ready": bool(_trim_api_token()) and _trim_api_socket().exists(),
        "app_user": _app_username(),
        "extensions": {
            "standard": sorted(imglib.STANDARD_EXTS),
            "raw": sorted(imglib.RAW_EXTS),
        },
    }


def _is_junk_dir(name: str) -> bool:
    return not name or name.startswith(".") or name in JUNK_DIRS


def _dir_entries(path: Path) -> tuple[list[dict[str, Any]], int]:
    dirs: list[dict[str, Any]] = []
    image_count = 0
    try:
        entries = list(os.scandir(path))
    except PermissionError as exc:
        raise _acl_error("应用没有读取该文件夹的权限", str(path), True) from exc
    except OSError as exc:
        raise ValueError(f"无法读取文件夹：{exc}") from exc
    for entry in entries:
        name = entry.name
        try:
            if entry.is_dir(follow_symlinks=True):
                if _is_junk_dir(name):
                    continue
                child = Path(entry.path)
                if not _path_allowed(child):
                    continue
                dirs.append({
                    "name": name,
                    "path": os.path.abspath(str(child)),
                    "type": "dir",
                })
            elif entry.is_file(follow_symlinks=True) and imglib.is_image_name(name):
                if entry.is_symlink() and not _path_allowed(Path(entry.path)):
                    continue
                image_count += 1
        except OSError:
            continue
    dirs.sort(key=lambda x: x["name"].casefold())
    return dirs[:500], image_count


def tree_payload(raw_path: str) -> dict[str, Any]:
    roots = get_roots()
    if not raw_path:
        return {
            "path": "",
            "parent": "",
            "roots": roots,
            "dirs": [{"name": r["name"], "path": r["path"], "type": "root", "badge": "系统授权" if r["type"] == "system" else ("自动发现" if r["type"] == "auto" else "图库")} for r in roots],
            "image_count": 0,
        }
    path = resolve_dir(raw_path)
    dirs, image_count = _dir_entries(path)
    parent = ""
    try:
        p = path.parent
        if p != path and _path_allowed(p, [Path(r["path"]) for r in roots]):
            parent = os.path.abspath(str(p))
    except OSError:
        parent = ""
    return {"path": str(path), "parent": parent, "dirs": dirs, "image_count": image_count, "roots": roots}


def _scan_images(root: Path, recursive: bool) -> tuple[list[Path], bool]:
    files: list[Path] = []
    truncated = False
    if not recursive:
        try:
            with os.scandir(root) as it:
                for entry in it:
                    if len(files) >= MAX_RECURSIVE_FILES:
                        truncated = True
                        break
                    try:
                        if not entry.is_file(follow_symlinks=True):
                            continue
                        if not imglib.is_image_name(entry.name):
                            continue
                        p = Path(entry.path)
                        if entry.is_symlink() and not _path_allowed(p):
                            continue
                        files.append(p)
                    except OSError:
                        continue
        except PermissionError as exc:
            raise _acl_error("应用没有读取该文件夹的权限", str(root), True) from exc
        except OSError as exc:
            raise ValueError(f"无法读取文件夹：{exc}") from exc
        return files, truncated

    visited_real: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        try:
            real = os.path.realpath(dirpath)
        except OSError:
            dirnames[:] = []
            continue
        if real in visited_real:
            dirnames[:] = []
            continue
        visited_real.add(real)
        dirnames[:] = sorted([
            d for d in dirnames
            if not _is_junk_dir(d) and _path_allowed(Path(dirpath) / d)
        ])
        for fname in filenames:
            if len(files) >= MAX_RECURSIVE_FILES:
                truncated = True
                break
            if not imglib.is_image_name(fname):
                continue
            p = Path(dirpath) / fname
            try:
                if not p.is_file():
                    continue
                if p.is_symlink() and not _path_allowed(p):
                    continue
                files.append(p)
            except OSError:
                continue
        if truncated:
            break
    return files, truncated


def list_payload(raw_path: str, *, offset: int, limit: int, sort: str, order: str, kind: str, recursive: bool, query: str) -> dict[str, Any]:
    root = resolve_dir(raw_path)
    files, truncated = _scan_images(root, recursive)
    if kind in ("raw", "image"):
        files = [p for p in files if imglib.kind_for_name(p) == kind]
    q = str(query or "").strip().casefold()
    if q:
        files = [p for p in files if q in p.name.casefold()]

    infos: list[dict[str, Any]] = []
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        infos.append({
            "name": p.name,
            "path": str(p),
            "ext": imglib.file_ext(p),
            "kind": imglib.kind_for_name(p),
            "size": st.st_size,
            "mtime": int(st.st_mtime),
            "mtime_ns": st.st_mtime_ns,
            "_stat": st,
        })

    sort_key = sort if sort in SORT_KEYS else "mtime"
    reverse = (order if order in ORDERS else ("desc" if sort_key == "mtime" else "asc")) == "desc"
    if sort_key == "name":
        infos.sort(key=lambda x: (x["name"].casefold(), x["name"]), reverse=reverse)
    elif sort_key == "size":
        infos.sort(key=lambda x: (x["size"], x["name"].casefold()), reverse=reverse)
    else:
        infos.sort(key=lambda x: (x["mtime_ns"], x["name"].casefold()), reverse=reverse)

    total = len(infos)
    limit = max(1, min(int(limit or 200), MAX_LIST_LIMIT))
    offset = max(0, int(offset or 0))
    page = infos[offset:offset + limit]
    items = []
    for it in page:
        mtime_ns = it.pop("mtime_ns")
        it.pop("_stat", None)
        it.update({
            "thumb": _url_for("thumb", Path(it["path"]), mtime_ns),
            "preview": _url_for("preview", Path(it["path"]), mtime_ns),
            "render": _url_for("render", Path(it["path"]), mtime_ns),
            "original": _url_for("original", Path(it["path"]), mtime_ns),
            "direct_view": it["ext"] in imglib.DIRECT_VIEW_EXTS,
        })
        items.append(it)

    return {
        "ok": True,
        "path": str(root),
        "name": root.name,
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(items) < total,
        "truncated": truncated,
        "items": items,
    }


def _cache_path(kind: str, src: Path, extra: str) -> tuple[Path, str]:
    st = src.stat()
    raw_key = f"{VERSION}|{kind}|{src}|{st.st_mtime_ns}|{st.st_size}|{extra}"
    key = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()
    sub = {"thumb": "thumbs", "preview": "previews", "full": "renders"}.get(kind, "previews")
    return CACHE_DIR / sub / key[:2] / f"{key}.jpg", key


def get_cached_image(kind: str, src: Path, max_side: int) -> tuple[Path, str]:
    global _PRUNE_COUNTER
    extra = "full" if kind == "full" else str(max_side)
    dst, key = _cache_path(kind, src, extra)
    if dst.is_file() and dst.stat().st_size > 0:
        return dst, key
    with _DECODE_SEM:
        if dst.is_file() and dst.stat().st_size > 0:
            return dst, key
        dst.parent.mkdir(parents=True, exist_ok=True)
        work = dst.with_name(f".work-{os.getpid()}-{threading.get_ident()}-{key[:8]}.jpg")
        try:
            if kind == "thumb":
                imglib.generate_thumb(src, work, resolve_rawtool() or None, max_side)
            elif kind == "full":
                imglib.generate_full_render(src, work, resolve_rawtool() or None)
            else:
                imglib.generate_preview(src, work, resolve_rawtool() or None, max_side)
            os.replace(work, dst)
        finally:
            try:
                work.unlink()
            except OSError:
                pass
    _PRUNE_COUNTER += 1
    if _PRUNE_COUNTER % 200 == 0:
        try:
            imglib.cache_prune(CACHE_DIR, CACHE_PRUNE_THRESHOLD)
        except Exception:
            pass
    return dst, key


def get_metadata_cached(src: Path) -> dict[str, Any]:
    st = src.stat()
    cache_key = (str(src), st.st_mtime_ns, st.st_size)
    with _META_LOCK:
        hit = _META_CACHE.get(cache_key)
        if hit is not None:
            _META_CACHE.move_to_end(cache_key)
            return hit
    meta = imglib.read_metadata(src, resolve_rawtool() or None)
    meta["thumb"] = _url_for("thumb", src, st.st_mtime_ns)
    meta["preview"] = _url_for("preview", src, st.st_mtime_ns)
    meta["render"] = _url_for("render", src, st.st_mtime_ns)
    meta["original"] = _url_for("original", src, st.st_mtime_ns)
    meta["direct_view"] = imglib.file_ext(src) in imglib.DIRECT_VIEW_EXTS
    meta["animated"] = imglib.file_ext(src) in ("gif", "webp")
    meta["can_decode_direct"] = imglib.file_ext(src) in ("gif",)
    with _META_LOCK:
        _META_CACHE[cache_key] = meta
        _META_CACHE.move_to_end(cache_key)
        while len(_META_CACHE) > _META_CACHE_MAX:
            _META_CACHE.popitem(last=False)
    return meta


def check_access() -> dict[str, Any]:
    """扫描所有图库目录，找出应用账号实际没有读取/遍历权限的子文件夹。"""
    roots = get_roots(force_auth=True)
    issues: list[dict[str, Any]] = []
    checked = 0
    truncated = False
    deadline = time.time() + 15.0
    max_checked = 20000
    max_issues = 200

    def add_issue(path: str, reason: str) -> None:
        nonlocal truncated
        if len(issues) >= max_issues:
            truncated = True
            return
        issues.append({"path": path, "reason": reason})

    for root in roots:
        root_path = Path(root["path"])
        stack = [os.path.abspath(str(root_path))]
        while stack:
            if time.time() > deadline or checked >= max_checked:
                truncated = True
                break
            current = stack.pop()
            checked += 1
            cur_path = Path(current)
            if not os.access(cur_path, os.R_OK | os.X_OK):
                add_issue(current, "应用没有读取/进入该文件夹的权限")
                continue
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        name = entry.name
                        if _is_junk_dir(name):
                            continue
                        try:
                            child = Path(os.path.abspath(entry.path))
                            if entry.is_dir(follow_symlinks=False):
                                if _path_allowed(child):
                                    stack.append(str(child))
                            elif entry.is_dir(follow_symlinks=True):
                                # 软链接目录：检查目标是否在允许范围且应用可读
                                if _path_allowed(child) and not os.access(child, os.R_OK | os.X_OK):
                                    add_issue(str(child), "软链接目录指向的目标没有读取权限")
                        except OSError:
                            continue
            except OSError as exc:
                add_issue(current, f"无法读取文件夹：{exc}")
        if truncated and (len(issues) >= max_issues or time.time() > deadline or checked >= max_checked):
            break
    help_info = build_permission_help([it["path"] for it in issues])
    return {
        "ok": True,
        "roots": [r["path"] for r in roots],
        "checked": checked,
        "truncated": truncated,
        "issues": issues,
        "app_user": help_info["app_user"],
        "fix_command": help_info["fix_command"],
        "steps": help_info["steps"],
    }


def save_settings(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("请求格式不正确")
    cfg = load_config()
    if "libraries" in payload:
        libs = payload.get("libraries")
        if not isinstance(libs, list):
            raise ValueError("libraries 必须是数组")
        if len(libs) > 50:
            raise ValueError("最多添加 50 个图库目录")
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in libs:
            if not isinstance(item, str):
                raise ValueError("图库目录必须是路径字符串")
            resolved = _normalize_dir_path(item)
            if str(resolved).startswith("/var/apps/") or any(part.startswith("@app") for part in resolved.parts):
                raise ValueError("不能把飞牛应用内部目录设为图库")
            key = str(resolved)
            if key not in seen:
                seen.add(key)
                cleaned.append(key)
        cfg["libraries"] = cleaned
    if payload.get("default_sort") in SORT_KEYS:
        cfg["default_sort"] = payload["default_sort"]
    if payload.get("default_order") in ORDERS:
        cfg["default_order"] = payload["default_order"]
    save_config(cfg)
    return build_state()


class Handler(BaseHTTPRequestHandler):
    server_version = "PictureBrowser/1.0"
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        super().setup()
        try:
            self.connection.settimeout(60)
        except OSError:
            pass

    def log_message(self, fmt: str, *args: Any) -> None:
        LOG.info("%s - %s", self.address_string(), fmt % args)

    # ---------- 基础发送 ----------
    def _send_bytes(self, status: int, body: bytes, content_type: str, *, headers: dict[str, str] | None = None,
                    cache_control: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        if headers:
            for k, v in headers.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD" and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def send_json(self, status: int, data: dict[str, Any]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def send_error_json(self, status: int, message: str, extra: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"ok": False, "error": message}
        if extra:
            for key, value in extra.items():
                if key not in ("ok", "error"):
                    payload[key] = value
        self.send_json(status, payload)

    def _send_file(self, path: Path, content_type: str, *, cache_control: str, extra_headers: dict[str, str] | None = None,
                   attachment_name: str | None = None, inline_name: str | None = None) -> None:
        try:
            st = path.stat()
            size = st.st_size
        except OSError:
            self.send_error_json(404, "文件不存在或已被移动")
            return
        headers = dict(extra_headers or {})
        headers["Accept-Ranges"] = "bytes"
        disposition_name = attachment_name if attachment_name is not None else inline_name
        if disposition_name is not None:
            # 同时提供 ASCII 兼容名和 UTF-8 文件名：避免浏览器把 /api/original 保存成无后缀的 "original"。
            quoted = urllib.parse.quote(disposition_name, safe="")
            name_path = Path(disposition_name)
            ascii_stem = name_path.stem.encode("ascii", "ignore").decode("ascii").replace('"', "").strip() or "image"
            ascii_suffix = name_path.suffix.encode("ascii", "ignore").decode("ascii").replace('"', "")
            ascii_name = ascii_stem + ascii_suffix
            disposition = "attachment" if attachment_name is not None else "inline"
            headers["Content-Disposition"] = f'{disposition}; filename="{ascii_name}"; filename*=UTF-8\'\'{quoted}'
        else:
            headers.setdefault("X-Content-Type-Options", "nosniff")

        start = 0
        end = size - 1
        status = 200
        rng = self.headers.get("Range")
        if rng and size > 0:
            m = re.match(r"^bytes=(\d*)-(\d*)$", rng.strip())
            if not m:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            s, e = m.group(1), m.group(2)
            if s == "" and e == "":
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if s == "":
                length = int(e)
                if length <= 0:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                start = max(0, size - length)
                end = size - 1
            else:
                start = int(s)
                end = int(e) if e else size - 1
                if start >= size or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, size - 1)
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        length = max(0, end - start + 1) if size > 0 else 0
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache_control)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command == "HEAD" or length <= 0:
            return
        try:
            with path.open("rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(262144, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---------- 鉴权 ----------
    def _authorized(self) -> bool:
        expected = getattr(self.server, "ui_token", "")
        if not expected:
            return False
        auth = self.headers.get("Authorization") or ""
        token = ""
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        if not token:
            token = self.headers.get("X-UI-Token") or ""
        if not token:
            token = self.headers.get("X-PictureBrowser-Token") or ""
        if not token:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            token = (qs.get("key") or qs.get("token") or [""])[0]
        return bool(token) and hmac.compare_digest(token, expected)

    # ---------- 路由 ----------
    def do_GET(self) -> None:
        self._route("GET")

    def do_HEAD(self) -> None:
        self._route("HEAD")

    def do_POST(self) -> None:
        self._route("POST")

    def do_OPTIONS(self) -> None:
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD, POST")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _route(self, method: str) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        if path in ("/", "/index.html"):
            if not self._authorized():
                self._send_bytes(401, b"Unauthorized", "text/plain; charset=utf-8")
                return
            self._serve_static("index.html")
            return

        if path == "/favicon.ico":
            self._send_bytes(204, b"", "image/x-icon")
            return

        if path.startswith("/static/"):
            if not self._authorized():
                self._send_bytes(401, b"Unauthorized", "text/plain; charset=utf-8")
                return
            rel = path[len("/static/"):]
            self._serve_static(rel)
            return

        if path == "/healthz":
            self.send_json(200, {"ok": True, "app": APP_NAME, "version": VERSION})
            return

        if not self._authorized():
            self.send_error_json(401, "未授权：请通过飞牛应用入口访问")
            return

        try:
            if path == "/api/state":
                if method == "HEAD":
                    self.send_json(200, {})
                    return
                self.send_json(200, build_state())
                return
            if path == "/api/tree":
                if method == "HEAD":
                    self.send_json(200, {})
                    return
                raw = (qs.get("path") or [""])[0]
                self.send_json(200, {"ok": True, **tree_payload(raw)})
                return
            if path == "/api/list":
                if method == "HEAD":
                    self.send_json(200, {})
                    return
                raw = (qs.get("path") or [""])[0]
                payload = list_payload(
                    raw,
                    offset=int((qs.get("offset") or ["0"])[0] or 0),
                    limit=int((qs.get("limit") or ["200"])[0] or 200),
                    sort=(qs.get("sort") or ["mtime"])[0],
                    order=(qs.get("order") or [""])[0],
                    kind=(qs.get("filter") or ["all"])[0],
                    recursive=(qs.get("recursive") or ["0"])[0] in ("1", "true", "yes"),
                    query=(qs.get("q") or [""])[0],
                )
                self.send_json(200, payload)
                return
            if path == "/api/info":
                raw = (qs.get("path") or [""])[0]
                src = resolve_image(raw)
                meta = get_metadata_cached(src)
                self.send_json(200, {"ok": True, **meta})
                return
            if path in ("/api/thumb", "/api/preview"):
                if method == "POST":
                    self.send_error_json(405, "Method Not Allowed")
                    return
                raw = (qs.get("path") or [""])[0]
                src = resolve_image(raw)
                if path.endswith("thumb"):
                    try:
                        size = int((qs.get("size") or ["480"])[0])
                    except ValueError:
                        size = 480
                    size = max(160, min(size, 800))
                    dst, key = get_cached_image("thumb", src, size)
                else:
                    try:
                        max_side = int((qs.get("max") or ["3200"])[0])
                    except ValueError:
                        max_side = 3200
                    max_side = max(1200, min(max_side, 6000))
                    dst, key = get_cached_image("preview", src, max_side)
                etag = f'"{key}"'
                inm = (self.headers.get("If-None-Match") or "").strip()
                if inm == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send_file(dst, "image/jpeg", cache_control="private, max-age=86400", extra_headers={"ETag": etag})
                return
            if path == "/api/render":
                if method == "POST":
                    self.send_error_json(405, "Method Not Allowed")
                    return
                raw = (qs.get("path") or [""])[0]
                src = resolve_image(raw)
                try:
                    dst, key = get_cached_image("full", src, 0)
                except Exception as exc:
                    LOG.warning("全分辨率渲染失败：path=%s err=%s", src, exc)
                    self.send_error_json(500, f"生成全分辨率原图失败：{exc}")
                    return
                etag = f'"{key}"'
                inm = (self.headers.get("If-None-Match") or "").strip()
                if inm == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send_file(dst, "image/jpeg", cache_control="private, max-age=86400", extra_headers={"ETag": etag})
                return
            if path == "/api/original":
                raw = (qs.get("path") or [""])[0]
                src = resolve_image(raw)
                download = (qs.get("download") or ["0"])[0] in ("1", "true")
                self._send_file(
                    src,
                    imglib.mime_for_name(src),
                    cache_control="private, max-age=60",
                    extra_headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox"},
                    attachment_name=src.name if download else None,
                    inline_name=src.name if not download else None,
                )
                return
            if path == "/api/access/check":
                if method != "POST":
                    self.send_error_json(405, "请使用 POST 检查目录权限")
                    return
                self.send_json(200, check_access())
                return
            if path == "/api/cache/clear" and method == "POST":
                result = imglib.cache_clear(CACHE_DIR)
                with _META_LOCK:
                    _META_CACHE.clear()
                self.send_json(200, {"ok": True, **result})
                return
            if path == "/api/settings":
                if method != "POST":
                    self.send_error_json(405, "请使用 POST 保存设置")
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if length < 0 or length > MAX_REQUEST_BODY:
                    self.send_error_json(400, "请求内容过大")
                    return
                raw_body = self.rfile.read(length) if length else b"{}"
                try:
                    payload = json.loads(raw_body.decode("utf-8"))
                except Exception:
                    self.send_error_json(400, "请求 JSON 格式不正确")
                    return
                state = save_settings(payload)
                self.send_json(200, {"ok": True, "state": state})
                return
            self.send_error_json(404, "接口不存在")
        except PermissionError as exc:
            extra = None
            if getattr(exc, "pb_is_acl", False):
                extra = build_permission_help(getattr(exc, "pb_path", ""))
                LOG.warning("目录/文件权限不足：path=%s app_user=%s msg=%s",
                            getattr(exc, "pb_path", ""), _app_username(), exc)
            self.send_error_json(403, str(exc), extra)
        except FileNotFoundError as exc:
            self.send_error_json(404, str(exc))
        except ValueError as exc:
            self.send_error_json(400, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # pragma: no cover - 最后兜底，避免线程直接崩溃无响应
            LOG.exception("处理请求失败 %s: %s", self.path, exc)
            try:
                self.send_error_json(500, f"处理失败：{exc}")
            except Exception:
                pass

    def _serve_static(self, rel: str) -> None:
        rel = rel.lstrip("/")
        if not rel or ".." in Path(rel).parts:
            self.send_error_json(400, "静态资源路径不合法")
            return
        candidate = (STATIC_DIR / rel).resolve()
        try:
            if not str(candidate).startswith(str(STATIC_DIR.resolve()) + os.sep) and candidate != STATIC_DIR.resolve():
                self.send_error_json(403, "禁止访问")
                return
        except OSError:
            self.send_error_json(403, "禁止访问")
            return
        if not candidate.is_file():
            self.send_error_json(404, "静态资源不存在")
            return
        ctype = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        if candidate.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif candidate.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif candidate.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        self._send_file(candidate, ctype, cache_control="no-cache")


def resolve_token(cli_token: str | None = None) -> str:
    token = (cli_token or os.environ.get("PICTURE_BROWSER_UI_TOKEN") or "").strip()
    token_file = os.environ.get("PICTURE_BROWSER_TOKEN_FILE") or os.environ.get("UI_TOKEN_FILE") or ""
    if not token and token_file:
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
    if not token:
        token_file_path = DATA_DIR / "ui-token.txt"
        try:
            if token_file_path.is_file():
                token = token_file_path.read_text(encoding="utf-8").strip()
            if not token:
                token_file_path.parent.mkdir(parents=True, exist_ok=True)
                token = secrets.token_urlsafe(32)
                token_file_path.write_text(token + "\n", encoding="utf-8")
                os.chmod(token_file_path, 0o600)
        except OSError:
            token = secrets.token_urlsafe(32)
    return token


class PictureServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    ui_token = ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="图片浏览器 Web 服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18766)
    parser.add_argument("--token", default="")
    parser.add_argument("--log-level", default=os.environ.get("PICTURE_BROWSER_LOG_LEVEL", "INFO"))
    args = parser.parse_args(argv)

    logging.basicConfig(level=getattr(logging, str(args.log_level).upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    global DATA_DIR, CONFIG_FILE, CACHE_DIR
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for sub in ("thumbs", "previews", "renders", "tmp"):
        (CACHE_DIR / sub).mkdir(parents=True, exist_ok=True)

    token = resolve_token(args.token or None)
    rawtool = resolve_rawtool()
    LOG.info("图片浏览器 %s 启动：http://%s:%s（rawtool=%s, pillow=%s, heif=%s）",
             VERSION, args.host, args.port, rawtool or "缺失", imglib.PIL_AVAILABLE, imglib.HEIF_AVAILABLE)

    server = PictureServer((args.host, args.port), Handler)
    server.ui_token = token

    def _stop(signum: int, _frame: Any) -> None:
        LOG.info("收到信号 %s，正在停止", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
    except ValueError:
        pass
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())