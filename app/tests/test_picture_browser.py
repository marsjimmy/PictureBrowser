#!/usr/bin/env python3
"""图片浏览器自动化测试：解码、元数据、HTTP 接口与飞牛统一网关。

运行：
    python3 -m unittest discover -s app/tests -v
可选环境变量：
    PICTURE_BROWSER_TEST_RAW_DIR=/path/to/raw-samples   RAW 样本目录（缺省 /tmp/rawsamples）
    PICTURE_BROWSER_TEST_RAW_PREVIEW=0                  只测 RAW 元数据与缩略图，跳过全尺寸预览
"""
from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = APP_DIR.parent
ABI = f"cp{sys.version_info.major}{sys.version_info.minor}"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
PYLIB = APP_DIR / "pylib" / ABI
if PYLIB.is_dir() and str(PYLIB) not in sys.path:
    sys.path.insert(0, str(PYLIB))

TOKEN = "test-token-0123456789abcdef0123456789abcdef"


def _make_standard_image(path: Path, size=(160, 100), color=(40, 120, 220), **save_kwargs) -> Path:
    from PIL import Image

    img = Image.new("RGB", size, color)
    # 画一个白色圆，确保缩放后不是纯色空白图。
    px = img.load()
    cx, cy, r = size[0] // 2, size[1] // 2, max(4, min(size) // 4)
    for y in range(max(0, cy - r), min(size[1], cy + r + 1)):
        for x in range(max(0, cx - r), min(size[0], cx + r + 1)):
            if (x - cx) ** 2 + (y - cy) ** 2 <= r * r:
                px[x, y] = (245, 245, 245)
    img.save(path, **save_kwargs)
    return path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_request(host: str, port: int, path: str, *, method: str = "GET", headers: dict | None = None, body: bytes | None = None):
    conn = http.client.HTTPConnection(host, port, timeout=120)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def _api_get(port: int, path: str, *, token: str | None = TOKEN, headers: dict | None = None,
             method: str = "GET", body: bytes | None = None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + token
    return _http_request("127.0.0.1", port, path, method=method, headers=h, body=body)


def _api_json(port: int, path: str, **kwargs):
    status, headers, data = _api_get(port, path, **kwargs)
    return status, headers, json.loads(data.decode("utf-8")) if data else None


def _gateway_request(sock_path: Path, raw_request: bytes) -> tuple[int, dict, bytes]:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(120)
    sock.connect(str(sock_path))
    try:
        sock.sendall(raw_request)
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        sock.close()
    raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split()[1])
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    if headers.get("transfer-encoding", "").lower() == "chunked":
        out = bytearray()
        rest = body
        while rest:
            size_line, _, rest = rest.partition(b"\r\n")
            n = int(size_line.split(b";")[0], 16)
            if n == 0:
                break
            out += rest[:n]
            rest = rest[n + 2:]
        body = bytes(out)
    return status, headers, body


class ImglibTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import imglib
        cls.imglib = imglib
        cls.tmp = Path(tempfile.mkdtemp(prefix="pb-unit-"))
        cls.rawtool = str(APP_DIR / "bin" / "rawtool")
        if not Path(cls.rawtool).is_file():
            found = shutil.which("rawtool") or ""
            if found:
                cls.rawtool = found

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _samples(self) -> list[Path]:
        d = self.tmp / "formats"
        d.mkdir(exist_ok=True)
        files = [
            _make_standard_image(d / "sample.jpg", quality=88),
            _make_standard_image(d / "sample.png"),
            _make_standard_image(d / "sample.webp"),
            _make_standard_image(d / "sample.bmp"),
            _make_standard_image(d / "sample.tiff"),
            _make_standard_image(d / "sample.ico", sizes=[(64, 64)]),
            _make_standard_image(d / "sample.ppm"),
        ]
        # 动图 GIF：两帧，验证只取首帧也能生成缩略图。
        from PIL import Image
        gif = d / "sample.gif"
        f1 = Image.new("RGB", (90, 60), (200, 60, 60))
        f2 = Image.new("RGB", (90, 60), (60, 60, 200))
        f1.save(gif, save_all=True, append_images=[f2], duration=200, loop=0)
        files.append(gif)
        if self.imglib.HEIF_AVAILABLE:
            import pillow_heif
            for ext in ("heic", "avif"):
                target = d / f"sample.{ext}"
                try:
                    pillow_heif.from_pillow(Image.new("RGB", (96, 64), (40, 150, 120))).save(target)
                    files.append(target)
                except Exception:
                    pass
        return files

    def test_standard_formats_thumb_preview_and_metadata(self):
        out = self.tmp / "out"
        out.mkdir(exist_ok=True)
        for src in self._samples():
            with self.subTest(src=src.name):
                self.assertTrue(self.imglib.is_image_name(src))
                self.assertEqual(self.imglib.kind_for_name(src), "image")
                tw, th = self.imglib.generate_thumb(src, out / (src.stem + ".thumb.jpg"))
                self.assertLessEqual(max(tw, th), 480)
                self.assertGreater(min(tw, th), 0)
                pw, ph = self.imglib.generate_preview(src, out / (src.stem + ".preview.jpg"))
                self.assertLessEqual(max(pw, ph), 3200)
                self.assertGreater(min(pw, ph), 0)
                from PIL import Image
                for p in (out / (src.stem + ".thumb.jpg"), out / (src.stem + ".preview.jpg")):
                    with Image.open(p) as im:
                        self.assertEqual(im.format, "JPEG")
                        self.assertEqual(im.mode, "RGB")
                        im.verify()
                meta = self.imglib.read_metadata(src, self.rawtool)
                self.assertFalse(meta["raw"])
                self.assertGreater(meta["width"], 0)
                self.assertGreater(meta["height"], 0)
                self.assertIn("Pillow", meta["decoder"])

    def test_exif_orientation_and_camera_metadata(self):
        from PIL import Image, ExifTags
        src = self.tmp / "rotated_camera.jpg"
        im = Image.new("RGB", (120, 70), (20, 30, 40))
        # 右半部分涂红，便于确认缩略图尺寸确实按方向旋转。
        for x in range(60, 120):
            for y in range(70):
                im.putpixel((x, y), (220, 40, 40))
        exif = Image.Exif()
        exif[271] = "TestMake"
        exif[272] = "TestCam X1"
        exif[274] = 6  # 顺时针旋转 90°
        exif[306] = "2024:05:01 12:30:00"
        ifd = exif.get_ifd(ExifTags.IFD.Exif)
        ifd[33437] = 2.8
        ifd[33434] = 0.004
        ifd[34855] = 400
        ifd[37386] = 50.0
        ifd[36867] = "2024:05:01 12:30:00"
        im.save(src, quality=90, exif=exif)
        meta = self.imglib.read_metadata(src, self.rawtool)
        self.assertEqual((meta["width"], meta["height"]), (70, 120))
        self.assertEqual(meta["camera"], "TestMake TestCam X1")
        self.assertEqual(meta["orientation"], 6)
        self.assertEqual(meta["taken_at"], "2024-05-01 12:30:00")
        self.assertEqual(meta["aperture"], "f/2.8")
        self.assertEqual(meta["shutter"], "1/250 s")
        self.assertEqual(meta["iso"], "ISO 400")
        self.assertEqual(meta["focal"], "50 mm")
        dst = self.tmp / "rotated_thumb.jpg"
        w, h = self.imglib.generate_thumb(src, dst)
        self.assertEqual((w, h), (70, 120))
        with Image.open(dst) as t:
            self.assertEqual(t.size, (70, 120))

    def test_transparent_png_is_composited_on_dark_background(self):
        from PIL import Image
        src = self.tmp / "alpha.png"
        im = Image.new("RGBA", (80, 80), (0, 0, 0, 0))
        for x in range(25, 55):
            for y in range(25, 55):
                im.putpixel((x, y), (255, 255, 255, 255))
        im.save(src)
        dst = self.tmp / "alpha_thumb.jpg"
        self.imglib.generate_thumb(src, dst)
        with Image.open(dst) as t:
            r, g, b = t.convert("RGB").getpixel((2, 2))
            self.assertLess(max(r, g, b), 40)  # 透明区域铺深色底，而不是纯黑/纯白
            core = t.convert("RGB").getpixel((t.width // 2, t.height // 2))
            self.assertGreater(min(core), 220)

    def test_full_render_keeps_original_dimensions(self):
        from PIL import Image
        src = self.tmp / "full_resolution.tiff"
        Image.new("RGB", (3400, 1200), (35, 110, 185)).save(src)
        dst = self.tmp / "full_resolution.jpg"
        w, h = self.imglib.generate_full_render(src, dst)
        self.assertEqual((w, h), (3400, 1200))
        with Image.open(dst) as out:
            self.assertEqual(out.format, "JPEG")
            self.assertEqual(out.size, (3400, 1200))
            self.assertEqual(out.mode, "RGB")
        # 内嵌预览是否达到全尺寸的判断（防止把小预览当原图）
        self.assertTrue(self.imglib._raw_thumb_is_full({
            "thumb_ok": True, "thumb_format": "jpeg", "thumb_width": 5568, "thumb_height": 3712,
            "width": 6048, "height": 4024,
        }))
        self.assertFalse(self.imglib._raw_thumb_is_full({
            "thumb_ok": True, "thumb_format": "jpeg", "thumb_width": 1616, "thumb_height": 1080,
            "width": 6048, "height": 4024,
        }))
        self.assertFalse(self.imglib._raw_thumb_is_full({
            "thumb_ok": True, "thumb_format": "bitmap", "thumb_width": 6048, "thumb_height": 4024,
            "width": 6048, "height": 4024,
        }))

    def test_raw_full_render_prefers_raw_decode(self):
        """全分辨率原图优先走 LibRaw full 高质量解码，而不是直接拿内嵌 JPEG。"""
        from PIL import Image
        fake_dir = self.tmp / "fake_raw"
        fake_dir.mkdir(exist_ok=True)
        tool = fake_dir / "rawtool"
        log = fake_dir / "calls.log"
        Image.new("RGB", (300, 200), (40, 90, 160)).save(fake_dir / "embedded.jpg")
        tool.write_text(f"""#!/usr/bin/env python3
import json, shutil, sys
from pathlib import Path
base = Path(__file__).resolve().parent
Path(base / "calls.log").open("a").write(" ".join(sys.argv[1:]) + "\\n")
cmd = sys.argv[1]
src = Path(sys.argv[2])
if cmd == "probe":
    full = "fullcase" in src.name or "failrender" in src.name
    tw, th = (300, 200) if full else (100, 60)
    print(json.dumps({{"ok": True, "flip": 0, "width": 300, "height": 200, "thumb_ok": True,
                      "thumb_format": "jpeg", "thumb_width": tw, "thumb_height": th}}))
elif cmd == "thumb":
    shutil.copyfile(str(base / "embedded.jpg"), sys.argv[3])
elif cmd == "render":
    if "failrender" in src.name:
        sys.stderr.write("raw unpack failed")
        sys.exit(4)
    w, h = (300, 200)
    Path(sys.argv[3]).write_bytes(b"P6\\n%d %d\\n255\\n" % (w, h) + bytes([30, 120, 210]) * (w * h))
""", encoding="utf-8")
        tool.chmod(0o755)
        src_full = fake_dir / "fullcase.nef"; src_full.write_bytes(b"fake raw")
        src_small = fake_dir / "smallcase.nef"; src_small.write_bytes(b"fake raw")

        dst1 = fake_dir / "full1.jpg"
        w1, h1 = self.imglib.generate_full_render(src_full, dst1, str(tool))
        self.assertEqual((w1, h1), (300, 200))
        calls1 = log.read_text(encoding="utf-8")
        self.assertIn("render", calls1)
        self.assertIn("full", calls1)
        self.assertNotIn("thumb", calls1)
        with Image.open(dst1) as im:
            self.assertEqual(im.size, (300, 200))

        log.write_text("", encoding="utf-8")
        dst2 = fake_dir / "full2.jpg"
        w2, h2 = self.imglib.generate_full_render(src_small, dst2, str(tool))
        self.assertEqual((w2, h2), (300, 200))
        calls2 = log.read_text(encoding="utf-8")
        self.assertIn("render", calls2)
        self.assertIn("full", calls2)
        with Image.open(dst2) as im:
            self.assertEqual(im.format, "JPEG")
            self.assertEqual(im.size, (300, 200))

        # RAW 解码失败时，才退回内嵌全尺寸 JPEG 兜底
        log.write_text("", encoding="utf-8")
        src_fail = fake_dir / "failrender.nef"; src_fail.write_bytes(b"fake raw")
        dst3 = fake_dir / "fallback.jpg"
        w3, h3 = self.imglib.generate_full_render(src_fail, dst3, str(tool))
        self.assertEqual((w3, h3), (300, 200))
        calls3 = log.read_text(encoding="utf-8")
        self.assertIn("render", calls3)
        self.assertIn("thumb", calls3)
        with Image.open(dst3) as im:
            self.assertEqual(im.size, (300, 200))

    def test_format_helpers(self):
        im = self.imglib
        self.assertEqual(im._format_shutter(1 / 250), "1/250 s")
        self.assertEqual(im._format_aperture(2.8), "f/2.8")
        self.assertEqual(im._format_focal(50), "50 mm")
        self.assertEqual(im._format_iso(100), "ISO 100")
        self.assertEqual(im._normalize_exif_date("2024:05:01 12:30:00"), "2024-05-01 12:30:00")
        self.assertEqual(im.mime_for_name("a.HEIC"), "image/heic")
        self.assertEqual(im.mime_for_name("a.CR3"), "application/octet-stream")
        caps = im.capabilities(self.rawtool)
        self.assertTrue(caps["pillow"]["available"])
        self.assertTrue(caps["raw"]["available"])
        self.assertIn("CR3", caps["raw"]["formats"])
        self.assertIn("JPG", caps["standard_formats"])

    def test_raw_samples(self):
        raw_dir = Path(os.environ.get("PICTURE_BROWSER_TEST_RAW_DIR") or "/tmp/rawsamples")
        if not raw_dir.is_dir() or not self.rawtool:
            self.skipTest("RAW 样本或 rawtool 不存在")
        samples = sorted(p for p in raw_dir.iterdir() if p.is_file() and self.imglib.is_raw_name(p))
        if not samples:
            self.skipTest("RAW 样本目录为空")
        do_preview = os.environ.get("PICTURE_BROWSER_TEST_RAW_PREVIEW", "1") != "0"
        out = self.tmp / "rawout"
        out.mkdir(exist_ok=True)
        from PIL import Image
        for src in samples:
            with self.subTest(src=src.name):
                info = self.imglib.raw_probe(self.rawtool, src)
                self.assertTrue(info.get("ok"))
                meta = self.imglib.read_metadata(src, self.rawtool)
                self.assertTrue(meta["raw"])
                self.assertIn("RAW", meta["format_label"])
                self.assertGreater(meta["width"], 0)
                self.assertGreater(meta["height"], 0)
                self.assertIn("LibRaw", meta["decoder"])
                self.assertTrue(meta["camera"], "应至少解析出相机厂商或型号")
                tw, th = self.imglib.generate_thumb(src, out / f"{src.stem}.thumb.jpg", self.rawtool, 480)
                self.assertLessEqual(max(tw, th), 480)
                self.assertGreater(min(tw, th), 80)
                with Image.open(out / f"{src.stem}.thumb.jpg") as t:
                    self.assertEqual(t.format, "JPEG")
                    self.assertEqual(t.mode, "RGB")
                if do_preview:
                    pw, ph = self.imglib.generate_preview(src, out / f"{src.stem}.preview.jpg", self.rawtool, 2400)
                    self.assertLessEqual(max(pw, ph), 2400)
                    self.assertGreater(min(pw, ph), 200)
                    with Image.open(out / f"{src.stem}.preview.jpg") as t:
                        self.assertEqual(t.format, "JPEG")
                        self.assertGreater(t.width, 100)
                    full_path = out / f"{src.stem}.full.jpg"
                    fw, fh = self.imglib.generate_full_render(src, full_path, self.rawtool)
                    self.assertGreaterEqual(max(fw, fh), max(pw, ph))
                    with Image.open(full_path) as t:
                        self.assertEqual(t.format, "JPEG")
                        self.assertEqual(t.size, (fw, fh))
                        self.assertGreater(min(fw, fh), 1000)

    def test_missing_rawtool_raises_clear_error(self):
        raw_dir = Path(os.environ.get("PICTURE_BROWSER_TEST_RAW_DIR") or "/tmp/rawsamples")
        raw = next((p for p in raw_dir.glob("*") if self.imglib.is_raw_name(p)), None) if raw_dir.is_dir() else None
        if raw is None:
            self.skipTest("没有 RAW 样本")
        with self.assertRaises(RuntimeError) as ctx:
            self.imglib.generate_thumb(raw, self.tmp / "nope.jpg", None)
        self.assertIn("RAW 解码组件缺失", str(ctx.exception))


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="pb-server-"))
        cls.photos = cls.tmp / "Photos"
        cls.outside = cls.tmp / "Secret"
        cls.extra = cls.photos / "ExtraLib"
        cls.data = cls.tmp / "data"
        for d in (cls.photos, cls.outside, cls.extra, cls.data):
            d.mkdir(parents=True)
        # 普通图片
        cls.jpg = _make_standard_image(cls.photos / "alpha.jpg", size=(320, 200), color=(20, 90, 200), quality=90)
        cls.png = _make_standard_image(cls.photos / "beta.png", size=(120, 160), color=(30, 180, 100))
        cls.gif = _make_standard_image(cls.photos / "gamma.gif", size=(90, 60), color=(200, 80, 40))
        cls.txt = cls.photos / "notes.txt"
        cls.txt.write_text("not an image", encoding="utf-8")
        # 子目录与嵌套图片
        cls.sub = cls.photos / "sub"
        cls.sub.mkdir()
        cls.nested = _make_standard_image(cls.sub / "nested.jpg", size=(240, 120), color=(200, 180, 40), quality=85)
        # 与 EXIF 方向相关的照片信息
        from PIL import Image
        exif = Image.Exif()
        exif[271] = "UnitMake"
        exif[272] = "UnitCam"
        exif[274] = 1
        exif[306] = "2023:12:31 23:59:58"
        cls.jpg_exif = cls.photos / "exif.jpg"
        Image.new("RGB", (200, 100), (77, 88, 99)).save(cls.jpg_exif, exif=exif)
        # 外部文件与越界符号链接
        cls.secret = _make_standard_image(cls.outside / "secret.jpg", size=(100, 100), color=(250, 0, 0))
        cls.escape_link = cls.photos / "escape.jpg"
        try:
            cls.escape_link.symlink_to(cls.secret)
        except OSError:
            pass
        cls.extra_img = _make_standard_image(cls.extra / "extra.jpg", size=(100, 100), color=(10, 10, 200))
        # 可选复制一个真实 RAW 样本，验证服务端 RAW 链路
        raw_dir = Path(os.environ.get("PICTURE_BROWSER_TEST_RAW_DIR") or "/tmp/rawsamples")
        cls.raw = None
        for name in ("Canon-EOS-D60.CRW", "Nikon-Z6.NEF", "Sony-a7III.ARW"):
            candidate = raw_dir / name
            if candidate.is_file():
                cls.raw = cls.photos / name
                shutil.copy2(candidate, cls.raw)
                break

        cls.port = _free_port()
        cls.env = os.environ.copy()
        cls.env.update({
            "PICTURE_BROWSER_DATA_DIR": str(cls.data),
            "PICTURE_BROWSER_CONFIG_FILE": str(cls.data / "config.json"),
            "PICTURE_BROWSER_CACHE_DIR": str(cls.data / "cache"),
            "PICTURE_BROWSER_ROOTS": str(cls.photos),
            "PICTURE_BROWSER_RAWTOOL": str(APP_DIR / "bin" / "rawtool"),
            "PICTURE_BROWSER_UI_TOKEN": TOKEN,
            "TRIM_DATA_ACCESSIBLE_PATHS": str(cls.photos),
            "TRIM_SYS_VERSION": "1.2.0-test",
            "PYTHONPATH": str(PYLIB) + os.pathsep + str(APP_DIR),
        })
        cls.server_proc = subprocess.Popen(
            [sys.executable, str(APP_DIR / "server.py"), "--host", "127.0.0.1", "--port", str(cls.port)],
            cwd=str(APP_DIR), env=cls.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 30
        while time.time() < deadline:
            if cls.server_proc.poll() is not None:
                out = cls.server_proc.stdout.read().decode("utf-8", "replace")
                raise RuntimeError(f"server 提前退出：{out}")
            try:
                status, _, data = _http_request("127.0.0.1", cls.port, "/healthz")
                if status == 200:
                    break
            except OSError:
                pass
            time.sleep(0.2)
        else:
            cls.server_proc.terminate()
            raise RuntimeError("server 启动超时")

        # 网关
        cls.sock_path = cls.tmp / "app.sock"
        cls.token_file = cls.tmp / "ui-token.txt"
        cls.token_file.write_text(TOKEN + "\n", encoding="utf-8")
        gw_env = cls.env.copy()
        gw_env.update({
            "SOCKET_PATH": str(cls.sock_path),
            "GATEWAY_PREFIX": "/app/PictureBrowser",
            "UPSTREAM_HOST": "127.0.0.1",
            "UPSTREAM_PORT": str(cls.port),
            "UI_TOKEN_FILE": str(cls.token_file),
        })
        cls.gateway_proc = subprocess.Popen(
            [sys.executable, str(APP_DIR / "gateway.py")],
            cwd=str(APP_DIR), env=gw_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline and not cls.sock_path.exists():
            time.sleep(0.1)
        if not cls.sock_path.exists():
            raise RuntimeError("gateway socket 未创建")

    @classmethod
    def tearDownClass(cls):
        for proc in (cls.gateway_proc, cls.server_proc):
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_01_health_static_and_auth(self):
        status, _, data = _http_request("127.0.0.1", self.port, "/healthz")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(data)["ok"])

        # 未带 token 的页面与接口都必须拒绝
        status, _, _ = _http_request("127.0.0.1", self.port, "/")
        self.assertEqual(status, 401)
        status, _, _ = _http_request("127.0.0.1", self.port, "/api/state")
        self.assertEqual(status, 401)
        status, _, _ = _api_get(self.port, "/api/state", token="wrong-token")
        self.assertEqual(status, 401)

        status, headers, data = _api_get(self.port, "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn("图片浏览器", data.decode("utf-8"))
        # 飞牛 App 内置 WebView：按 UA 注入 fn-app 类以避让右上角原生胶囊
        self.assertIn("FNApp", data.decode("utf-8"))
        status, _, css = _api_get(self.port, "/static/style.css")
        self.assertEqual(status, 200)
        css_text = css.decode("utf-8")
        self.assertIn(".fn-app .topbar", css_text)
        self.assertIn(".fn-app .lb-actions", css_text)
        status, headers, data = _api_get(self.port, "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers.get("Content-Type", ""))
        status, _, _ = _api_get(self.port, "/static/../server.py")
        self.assertIn(status, (400, 403, 404))

    def test_02_state_and_capabilities(self):
        status, _, state = _api_json(self.port, "/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(state["ok"])
        self.assertEqual(state["app"], "图片浏览器")
        self.assertTrue(state["system_authorized"])
        self.assertTrue(state["fnos_env"])
        root_paths = [r["path"] for r in state["roots"]]
        self.assertIn(str(self.photos), root_paths)
        self.assertEqual(state["default_path"], str(self.photos))
        caps = state["capabilities"]
        self.assertTrue(caps["pillow"]["available"])
        self.assertTrue(caps["raw"]["available"])
        if caps["heif"]["available"]:
            self.assertIn("HEIC", [x.upper() for x in caps["standard_formats"]])
        self.assertIn("cr3", [x.lower() for x in state["extensions"]["raw"]])
        self.assertIn("dng", state["extensions"]["raw"])
        for ext in ("jpg", "png", "webp", "gif", "bmp", "tiff", "heic", "avif", "psd"):
            self.assertIn(ext, state["extensions"]["standard"])

    def test_03_tree_and_list(self):
        status, _, tree = _api_json(self.port, "/api/tree?path=" + urllib.parse.quote(str(self.photos)))
        self.assertEqual(status, 200)
        dir_names = {d["name"] for d in tree["dirs"]}
        self.assertIn("sub", dir_names)
        self.assertEqual(tree["image_count"], 4 + (1 if self.raw else 0))
        # 根级列表
        status, _, data = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&sort=name&order=asc")
        self.assertEqual(status, 200)
        names = [it["name"] for it in data["items"]]
        self.assertNotIn("notes.txt", names)
        self.assertNotIn("escape.jpg", names)  # 越界符号链接必须被排除
        self.assertIn("alpha.jpg", names)
        self.assertEqual(names, sorted(names, key=str.casefold))
        total_non_recursive = data["total"]
        # 递归列表包含子目录
        status, _, data = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&recursive=1&limit=100")
        self.assertEqual(status, 200)
        all_names = {it["name"] for it in data["items"]}
        self.assertIn("nested.jpg", all_names)
        self.assertGreater(data["total"], total_non_recursive)
        # 分页
        status, _, page1 = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&sort=name&order=asc&limit=2&offset=0")
        self.assertEqual(len(page1["items"]), 2)
        self.assertTrue(page1["has_more"])
        status, _, page2 = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&sort=name&order=asc&limit=2&offset=2")
        self.assertNotEqual(page1["items"][0]["name"], page2["items"][0]["name"])
        # 排序：大小升序
        status, _, sized = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&sort=size&order=asc&limit=100")
        sizes = [it["size"] for it in sized["items"]]
        self.assertEqual(sizes, sorted(sizes))
        # 搜索
        status, _, searched = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&recursive=1&q=NESTED")
        self.assertEqual([it["name"] for it in searched["items"]], ["nested.jpg"])
        # 类型筛选
        status, _, only_raw = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&filter=raw&limit=100")
        self.assertTrue(all(it["kind"] == "raw" for it in only_raw["items"]))
        status, _, only_img = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&filter=image&limit=100")
        self.assertTrue(all(it["kind"] == "image" for it in only_img["items"]))
        # 未授权路径、路径穿越
        status, _, _ = _api_json(self.port, "/api/tree?path=" + urllib.parse.quote(str(self.outside)))
        self.assertEqual(status, 403)
        status, _, _ = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos) + "/../Secret"))
        self.assertEqual(status, 403)

    def test_04_info_standard_and_raw(self):
        status, _, meta = _api_json(self.port, "/api/info?path=" + urllib.parse.quote(str(self.jpg_exif)))
        self.assertEqual(status, 200)
        self.assertEqual((meta["width"], meta["height"]), (200, 100))
        self.assertEqual(meta["camera"], "UnitMake UnitCam")
        self.assertEqual(meta["taken_at"], "2023-12-31 23:59:58")
        self.assertFalse(meta["raw"])
        if self.raw:
            status, _, rmeta = _api_json(self.port, "/api/info?path=" + urllib.parse.quote(str(self.raw)))
            self.assertEqual(status, 200)
            self.assertTrue(rmeta["raw"])
            self.assertGreater(rmeta["width"], 0)
            self.assertIn("LibRaw", rmeta["decoder"])
            self.assertTrue(rmeta["camera"])
        # 非图片与越界文件
        status, _, _ = _api_json(self.port, "/api/info?path=" + urllib.parse.quote(str(self.txt)))
        self.assertEqual(status, 400)
        status, _, _ = _api_json(self.port, "/api/info?path=" + urllib.parse.quote(str(self.secret)))
        self.assertEqual(status, 403)
        status, _, _ = _api_json(self.port, "/api/info?path=" + urllib.parse.quote(str(self.escape_link)))
        self.assertEqual(status, 403)

    def test_05_thumb_preview_etag_original_range(self):
        # 找到 alpha.jpg 的条目
        status, _, data = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&q=alpha")
        self.assertEqual(status, 200)
        item = data["items"][0]
        # 缩略图
        status, headers, thumb = _api_get(self.port, "/" + item["thumb"])
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "image/jpeg")
        self.assertTrue(thumb.startswith(b"\xff\xd8\xff"))
        self.assertIn("ETag", headers)
        # ETag 304
        status, headers304, body304 = _api_get(self.port, "/" + item["thumb"], headers={"If-None-Match": headers["ETag"]})
        self.assertEqual(status, 304)
        self.assertEqual(body304, b"")
        self.assertEqual(headers304.get("ETag"), headers["ETag"])
        # 预览
        status, headers, preview = _api_get(self.port, "/" + item["preview"])
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "image/jpeg")
        self.assertTrue(preview.startswith(b"\xff\xd8\xff"))
        # 原图完整内容
        src_bytes = self.jpg.read_bytes()
        status, headers, original = _api_get(self.port, "/" + item["original"])
        self.assertEqual(status, 200)
        self.assertEqual(original, src_bytes)
        self.assertEqual(headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("sandbox", headers.get("Content-Security-Policy", ""))
        # 原图接口默认内联展示，并带原始文件名和后缀（不能保存成无后缀的 original）
        disp = headers.get("Content-Disposition", "")
        self.assertTrue(disp.startswith("inline;"), disp)
        self.assertIn('filename="alpha.jpg"', disp)
        self.assertIn("filename*=UTF-8''alpha.jpg", disp)
        # Range 206
        status, headers, part = _api_get(self.port, "/" + item["original"], headers={"Range": "bytes=10-59"})
        self.assertEqual(status, 206)
        self.assertEqual(part, src_bytes[10:60])
        self.assertEqual(headers.get("Content-Range"), f"bytes 10-59/{len(src_bytes)}")
        self.assertEqual(headers.get("Content-Length"), "50")
        # 下载
        status, headers, full = _api_get(self.port, "/" + item["original"] + "&download=1")
        self.assertEqual(status, 200)
        self.assertEqual(full, src_bytes)
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        self.assertIn('filename="alpha.jpg"', headers.get("Content-Disposition", ""))
        self.assertIn("filename*=UTF-8''alpha.jpg", headers.get("Content-Disposition", ""))
        # 中文文件名：ASCII 回退名保留后缀，UTF-8 文件名保留原名
        cn_file = self.photos / "中文 图片.jpg"
        _make_standard_image(cn_file, size=(90, 70), color=(80, 120, 160))
        self.addCleanup(lambda: cn_file.unlink(missing_ok=True))
        status, cn_headers, cn_body = _api_get(self.port, "/api/original?path=" + urllib.parse.quote(str(cn_file)))
        self.assertEqual(status, 200)
        self.assertEqual(cn_body, cn_file.read_bytes())
        cn_disp = cn_headers.get("Content-Disposition", "")
        self.assertTrue(cn_disp.startswith("inline;"), cn_disp)
        self.assertIn('filename="image.jpg"', cn_disp)
        self.assertIn("filename*=UTF-8''%E4%B8%AD%E6%96%87%20%E5%9B%BE%E7%89%87.jpg", cn_disp)
        # 越界路径 / 不存在的文件
        status, _, _ = _api_get(self.port, "/api/original?path=" + urllib.parse.quote(str(self.secret)))
        self.assertEqual(status, 403)
        status, _, _ = _api_get(self.port, "/api/thumb?path=" + urllib.parse.quote(str(self.photos / "missing.jpg")))
        self.assertEqual(status, 404)
        if self.raw:
            status, headers, rthumb = _api_get(self.port, "/api/thumb?path=" + urllib.parse.quote(str(self.raw)) + "&size=400")
            self.assertEqual(status, 200)
            self.assertTrue(rthumb.startswith(b"\xff\xd8\xff"))
            status, headers, rprev = _api_get(self.port, "/api/preview?path=" + urllib.parse.quote(str(self.raw)) + "&max=1600")
            self.assertEqual(status, 200)
            self.assertTrue(rprev.startswith(b"\xff\xd8\xff"))

    def test_05b_full_resolution_render_endpoint(self):
        from PIL import Image
        src = self.photos / "fullrender_sample.tif"
        Image.new("RGB", (3400, 1200), (45, 125, 195)).save(src)
        self.addCleanup(lambda: src.unlink(missing_ok=True))
        status, _, data = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&q=fullrender_sample")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["items"]), 1)
        item = data["items"][0]
        self.assertFalse(item["direct_view"])
        self.assertIn("render", item)
        # 元数据里也应提供 render/direct_view，且 TIFF 不走浏览器直读
        status, _, meta = _api_json(self.port, "/api/info?path=" + urllib.parse.quote(str(src)))
        self.assertEqual(status, 200)
        self.assertFalse(meta["direct_view"])
        self.assertIn("render", meta)
        # 全分辨率渲染：尺寸保持原图 3400x1200（不能像预览一样被限制到 3200）
        status, headers, body = _api_get(self.port, "/" + item["render"])
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "image/jpeg")
        self.assertTrue(body.startswith(b"\xff\xd8\xff"))
        self.assertIn("ETag", headers)
        with Image.open(io.BytesIO(body)) as im:
            self.assertEqual(im.format, "JPEG")
            self.assertEqual(im.size, (3400, 1200))
        # 缓存命中与 ETag 304
        self.assertTrue(any(p.is_file() for p in (self.data / "cache" / "renders").rglob("*.jpg")))
        status, headers304, body304 = _api_get(self.port, "/" + item["render"], headers={"If-None-Match": headers["ETag"]})
        self.assertEqual(status, 304)
        self.assertEqual(body304, b"")
        # JPG 等浏览器可直接解码的格式标记为 direct_view
        status, _, data = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&q=alpha")
        self.assertTrue(data["items"][0]["direct_view"])
        if self.raw:
            status, headers, rbody = _api_get(self.port, "/api/render?path=" + urllib.parse.quote(str(self.raw)))
            self.assertEqual(status, 200, headers.get("Content-Type"))
            self.assertTrue(rbody.startswith(b"\xff\xd8\xff"))
            with Image.open(io.BytesIO(rbody)) as rim:
                self.assertEqual(rim.format, "JPEG")
                self.assertGreater(min(rim.size), 1000)

    def test_06_settings_validation_and_cache_clear(self):
        # 先访问缩略图产生缓存
        status, _, data = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&q=beta")
        item = data["items"][0]
        status, _, _ = _api_get(self.port, "/" + item["thumb"])
        self.assertEqual(status, 200)
        self.assertTrue(any(p.is_file() for p in (self.data / "cache" / "thumbs").rglob("*.jpg")))
        # 保存合法图库
        body = json.dumps({"libraries": [str(self.photos), str(self.extra)], "default_sort": "name", "default_order": "asc"}).encode()
        status, _, saved = _api_json(self.port, "/api/settings", method="POST", body=body, headers={"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertTrue(saved["ok"])
        state = saved["state"]
        self.assertEqual(state["default_sort"], "name")
        self.assertEqual(state["default_order"], "asc")
        self.assertIn(str(self.extra), [r["path"] for r in state["roots"]])
        # 自定义图库允许添加应用进程可读的任意目录（飞牛 ACL 已由系统限制可读范围）。
        body = json.dumps({"libraries": [str(self.photos), str(self.outside)]}).encode()
        status, _, manual = _api_json(self.port, "/api/settings", method="POST", body=body, headers={"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertIn(str(self.outside), [r["path"] for r in manual["state"]["roots"]])
        status, _, _ = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.outside)))
        self.assertEqual(status, 200)
        # 系统敏感目录、应用内部目录、不存在的路径仍然拒绝
        for bad in ("/etc", "/proc", str(self.tmp / "does-not-exist"), str(self.tmp / "@appdata")):
            if bad.endswith("@appdata"):
                Path(bad).mkdir(exist_ok=True)
            body = json.dumps({"libraries": [bad]}).encode()
            status, _, _ = _api_json(self.port, "/api/settings", method="POST", body=body, headers={"Content-Type": "application/json"})
            self.assertEqual(status, 400, bad)
        # 非法 JSON / 非数组
        status, _, _ = _api_json(self.port, "/api/settings", method="POST", body=b"{not-json", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        status, _, _ = _api_json(self.port, "/api/settings", method="POST", body=json.dumps({"libraries": "x"}).encode(), headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        # 清空缓存
        status, _, cleared = _api_json(self.port, "/api/cache/clear", method="POST", body=b"")
        self.assertEqual(status, 200)
        self.assertTrue(cleared["ok"])
        self.assertGreater(cleared["removed"], 0)
        self.assertFalse(any(p.is_file() for p in (self.data / "cache" / "thumbs").rglob("*.jpg")))
        self.assertFalse(any(p.is_file() for p in (self.data / "cache" / "renders").rglob("*.jpg")))
        # 恢复默认设置，避免影响后续测试
        body = json.dumps({"libraries": [str(self.photos)], "default_sort": "mtime", "default_order": "desc"}).encode()
        status, _, _ = _api_json(self.port, "/api/settings", method="POST", body=body, headers={"Content-Type": "application/json"})
        self.assertEqual(status, 200)

    def test_08_subdir_symlinks_and_permission_check(self):
        # 1) 授权目录下的软链接子目录应可见、可进入，并能读取其中图片
        linked_target = self.tmp / "LinkedTarget"
        linked_target.mkdir()
        _make_standard_image(linked_target / "linked.jpg", size=(120, 90), color=(90, 30, 200))
        linkdir = self.photos / "LinkedDir"
        try:
            linkdir.symlink_to(linked_target)
        except OSError:
            linkdir = None
        if linkdir is not None:
            self.addCleanup(lambda: linkdir.unlink() if linkdir.is_symlink() else None)
            status, _, tree = _api_json(self.port, "/api/tree?path=" + urllib.parse.quote(str(self.photos)))
            self.assertEqual(status, 200)
            self.assertIn("LinkedDir", [d["name"] for d in tree["dirs"]])
            linked_dir_path = str(linkdir.absolute())
            status, _, linked_tree = _api_json(self.port, "/api/tree?path=" + urllib.parse.quote(linked_dir_path))
            self.assertEqual(status, 200)
            self.assertEqual(linked_tree["path"], linked_dir_path)
            self.assertEqual(linked_tree["parent"], str(self.photos))
            status, _, linked_list = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(linked_dir_path))
            self.assertEqual(status, 200)
            self.assertIn("linked.jpg", [it["name"] for it in linked_list["items"]])
            item = linked_list["items"][0]
            status, headers, thumb = _api_get(self.port, "/" + item["thumb"])
            self.assertEqual(status, 200)
            self.assertTrue(thumb.startswith(b"\xff\xd8"))
            # 递归搜索也应进入软链接子目录
            status, _, rec = _api_json(self.port, "/api/list?path=" + urllib.parse.quote(str(self.photos)) + "&recursive=1&q=linked")
            self.assertEqual([it["name"] for it in rec["items"]], ["linked.jpg"])
            # 指向系统敏感目录的软链接不允许进入
            evil = self.photos / "EvilLink"
            try:
                evil.symlink_to("/etc")
            except OSError:
                evil = None
            if evil is not None:
                self.addCleanup(lambda: evil.unlink() if evil.is_symlink() else None)
                status, _, tree2 = _api_json(self.port, "/api/tree?path=" + urllib.parse.quote(str(self.photos)))
                self.assertNotIn("EvilLink", [d["name"] for d in tree2["dirs"]])
                status, _, _ = _api_json(self.port, "/api/tree?path=" + urllib.parse.quote(str(evil)))
                self.assertEqual(status, 403)

        # 2) @ 开头（非系统保留名）的子文件夹应正常显示；点开头隐藏目录仍不显示
        at_dir = self.photos / "@UserPhotos"
        dot_dir = self.photos / ".hiddenDir"
        at_dir.mkdir()
        dot_dir.mkdir()
        self.addCleanup(shutil.rmtree, at_dir, True)
        self.addCleanup(shutil.rmtree, dot_dir, True)
        status, _, tree3 = _api_json(self.port, "/api/tree?path=" + urllib.parse.quote(str(self.photos)))
        dir_names = [d["name"] for d in tree3["dirs"]]
        self.assertIn("@UserPhotos", dir_names)
        self.assertNotIn(".hiddenDir", dir_names)

        # 3) 子文件夹缺少读取权限时给出明确诊断与修复命令；权限检查接口能定位该目录
        locked = self.photos / "LockedFolder"
        locked.mkdir()
        _make_standard_image(locked / "inside.jpg", size=(80, 60), color=(20, 20, 20))
        os.chmod(locked, 0)
        self.addCleanup(shutil.rmtree, locked, True)
        self.addCleanup(lambda: os.chmod(locked, 0o755))
        status, _, err = _api_json(self.port, "/api/tree?path=" + urllib.parse.quote(str(locked)))
        self.assertEqual(status, 403)
        self.assertIn("读取权限", err["error"])
        self.assertEqual(err.get("code"), "FOLDER_PERMISSION")
        self.assertEqual(err.get("app_user"), "picturebrowser")
        self.assertIn("setfacl -R -m u:picturebrowser:rX", err.get("fix_command", ""))
        self.assertIn(str(locked), err.get("paths", []))
        self.assertTrue(err.get("steps"))
        status, _, check = _api_json(self.port, "/api/access/check", method="POST", body=b"")
        self.assertEqual(status, 200)
        self.assertTrue(check["ok"])
        issue_paths = [it["path"] for it in check["issues"]]
        self.assertIn(str(locked), issue_paths)
        self.assertIn("setfacl -R -m u:picturebrowser:rX", check["fix_command"])
        # 恢复权限后检查结果应清空
        os.chmod(locked, 0o755)
        status, _, check2 = _api_json(self.port, "/api/access/check", method="POST", body=b"")
        self.assertEqual(status, 200)
        self.assertNotIn(str(locked), [it["path"] for it in check2["issues"]])
        self.assertEqual(check2["fix_command"], "")

    def test_07_gateway_proxy_and_prefix_isolation(self):
        # 网关自动注入 token：无需客户端携带 Authorization
        req = (
            "GET /app/PictureBrowser/api/state HTTP/1.1\r\n"
            "Host: localhost\r\n"
            "Connection: close\r\n\r\n"
        ).encode()
        status, headers, body = _gateway_request(self.sock_path, req)
        self.assertEqual(status, 200)
        state = json.loads(body.decode("utf-8"))
        self.assertEqual(state["app"], "图片浏览器")
        # 首页
        req = b"GET /app/PictureBrowser/ HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        status, headers, body = _gateway_request(self.sock_path, req)
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        # 静态资源
        req = b"GET /app/PictureBrowser/static/style.css HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        status, headers, body = _gateway_request(self.sock_path, req)
        self.assertEqual(status, 200)
        self.assertIn("css", headers.get("content-type", ""))
        # 缩略图
        query = urllib.parse.urlencode({"path": str(self.jpg)})
        req = f"GET /app/PictureBrowser/api/thumb?{query} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode()
        status, headers, body = _gateway_request(self.sock_path, req)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-type"), "image/jpeg")
        self.assertTrue(body.startswith(b"\xff\xd8\xff"))
        # Range 原图
        query = urllib.parse.urlencode({"path": str(self.jpg)})
        req = (
            f"GET /app/PictureBrowser/api/original?{query} HTTP/1.1\r\n"
            "Host: localhost\r\nRange: bytes=0-31\r\nConnection: close\r\n\r\n"
        ).encode()
        status, headers, body = _gateway_request(self.sock_path, req)
        self.assertEqual(status, 206)
        self.assertEqual(body, self.jpg.read_bytes()[:32])
        self.assertEqual(headers.get("content-range"), f"bytes 0-31/{self.jpg.stat().st_size}")
        # 非前缀路径必须被拒绝（不能借网关绕过前缀或访问其他路径）
        for bad in ("/api/state", "/app/Other/api/state", "/app/PictureBrowserX/api/state"):
            req = f"GET {bad} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode()
            status, headers, body = _gateway_request(self.sock_path, req)
            self.assertEqual(status, 404, bad)
        # 前缀无斜杠时 302 到带斜杠入口
        req = b"GET /app/PictureBrowser HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        status, headers, body = _gateway_request(self.sock_path, req)
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("location"), "/app/PictureBrowser/")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class _FakeTrimOpenAPI:
    """模拟飞牛开放 API：/var/run/trim_open_gateway_apiscope.socket + /api/v1/trimapp。"""

    def __init__(self, sock_path: Path, token: str):
        self.sock_path = sock_path
        self.token = token
        self.paths: list[str] = []
        self.fail = False
        self.requests: list[dict] = []
        self._stop = threading.Event()
        if sock_path.exists():
            sock_path.unlink()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(str(sock_path))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                with conn:
                    conn.settimeout(3)
                    data = b""
                    while b"\r\n\r\n" not in data:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        data += chunk
                    head, _, rest = data.partition(b"\r\n\r\n")
                    lines = head.decode("latin1").split("\r\n")
                    headers = {}
                    for line in lines[1:]:
                        if ":" in line:
                            key, val = line.split(":", 1)
                            headers[key.strip().lower()] = val.strip()
                    length = int(headers.get("content-length") or 0)
                    while len(rest) < length:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        rest += chunk
                    try:
                        payload = json.loads(rest[:length].decode("utf-8")) if length else {}
                    except Exception:
                        payload = {}
                    self.requests.append({"headers": headers, "payload": payload})
                    req_id = payload.get("reqId")
                    if headers.get("authorization") != "Bearer " + self.token:
                        resp = {"reqId": req_id, "code": 401, "msg": "unauthorized", "data": None}
                    elif self.fail:
                        resp = {"reqId": req_id, "code": 500, "msg": "mock failure", "data": None}
                    elif payload.get("req") == "trim.file.getSharedAccessibleFolders":
                        resp = {"reqId": req_id, "code": 0, "msg": "", "data": {"paths": list(self.paths)}}
                    else:
                        resp = {"reqId": req_id, "code": 404, "msg": "unknown req", "data": None}
                    out = json.dumps(resp).encode("utf-8")
                    conn.sendall(
                        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                        + str(len(out)).encode() + b"\r\nConnection: close\r\n\r\n" + out
                    )
            except OSError:
                pass

    def close(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2)
        try:
            self.sock_path.unlink()
        except OSError:
            pass


def _start_pb_server(env: dict, data_dir: Path) -> tuple[subprocess.Popen, int]:
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(APP_DIR / "server.py"), "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(APP_DIR), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 30
    while time.time() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read().decode("utf-8", "replace")
            raise RuntimeError(f"server 提前退出：{out}")
        try:
            status, _, _ = _http_request("127.0.0.1", port, "/healthz")
            if status == 200:
                return proc, port
        except OSError:
            pass
        time.sleep(0.2)
    proc.terminate()
    raise RuntimeError("server 启动超时")


def _stop_pb_server(proc: subprocess.Popen):
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        if proc.stdout:
            proc.stdout.close()
    except Exception:
        pass


class FnOSAuthTests(unittest.TestCase):
    """验证飞牛系统授权目录的三种读取路径：开放 API 动态读取、settings.conf、手动添加。"""

    def _base_env(self, tmp: Path) -> dict:
        env = os.environ.copy()
        for key in ("PICTURE_BROWSER_ROOTS", "PICTURE_BROWSER_SETTINGS_CONF", "TRIM_DATA_ACCESSIBLE_PATHS",
                    "TRIM_DATA_SHARE_PATHS", "TRIM_PKGETC", "TRIM_APPDEST", "TRIM_PKGVAR"):
            env.pop(key, None)
        env.update({
            "PICTURE_BROWSER_DATA_DIR": str(tmp / "data"),
            "PICTURE_BROWSER_CONFIG_FILE": str(tmp / "data" / "config.json"),
            "PICTURE_BROWSER_CACHE_DIR": str(tmp / "data" / "cache"),
            "PICTURE_BROWSER_RAWTOOL": str(APP_DIR / "bin" / "rawtool"),
            "PICTURE_BROWSER_UI_TOKEN": TOKEN,
            "PYTHONPATH": str(PYLIB) + os.pathsep + str(APP_DIR),
        })
        (tmp / "data").mkdir(parents=True, exist_ok=True)
        return env

    def test_dynamic_authorization_from_trim_open_api(self):
        tmp = Path(tempfile.mkdtemp(prefix="pb-auth-api-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        lib_a = tmp / "LibA"
        lib_b = tmp / "LibB"
        lib_a.mkdir()
        lib_b.mkdir()
        _make_standard_image(lib_a / "a.jpg")
        _make_standard_image(lib_b / "b.jpg")

        fake = _FakeTrimOpenAPI(tmp / "trim.socket", "trim-test-token")
        self.addCleanup(fake.close)
        fake.paths = [str(lib_a)]

        env = self._base_env(tmp)
        env.update({
            "TRIM_API_TOKEN": "trim-test-token",
            "PICTURE_BROWSER_TRIM_API_SOCKET": str(fake.sock_path),
            "TRIM_APPNAME": "PictureBrowser",
        })
        proc, port = _start_pb_server(env, tmp / "data")
        self.addCleanup(_stop_pb_server, proc)

        # 1) 环境变量 TRIM_DATA_ACCESSIBLE_PATHS 为空，开放 API 返回的授权目录应自动生效
        status, _, state = _api_json(port, "/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(state["system_authorized"])
        self.assertEqual(state["auth_source"], "api")
        self.assertTrue(state["open_api_ready"])
        root_map = {r["path"]: r["type"] for r in state["roots"]}
        self.assertEqual(root_map.get(str(lib_a)), "system")
        self.assertNotIn(str(lib_b), root_map)
        status, _, listing = _api_json(port, "/api/list?path=" + urllib.parse.quote(str(lib_a)))
        self.assertEqual(status, 200)
        self.assertEqual([it["name"] for it in listing["items"]], ["a.jpg"])
        # 校验请求体符合飞牛开放 API 规范
        req = fake.requests[-1]["payload"]
        self.assertEqual(req["req"], "trim.file.getSharedAccessibleFolders")
        self.assertEqual(req["appName"], "PictureBrowser")

        # 2) 用户在飞牛设置里修改授权文件夹后，无需重启应用，下一次读取状态即生效
        fake.paths = [str(lib_b)]
        status, _, state2 = _api_json(port, "/api/state")
        self.assertEqual(status, 200)
        root_paths = [r["path"] for r in state2["roots"]]
        self.assertIn(str(lib_b), root_paths)
        self.assertNotIn(str(lib_a), root_paths)
        status, _, _ = _api_json(port, "/api/list?path=" + urllib.parse.quote(str(lib_a)))
        self.assertEqual(status, 403)
        status, _, listing_b = _api_json(port, "/api/list?path=" + urllib.parse.quote(str(lib_b)))
        self.assertEqual(status, 200)
        self.assertEqual([it["name"] for it in listing_b["items"]], ["b.jpg"])

    def test_settings_conf_fallback_when_open_api_unavailable(self):
        tmp = Path(tempfile.mkdtemp(prefix="pb-auth-conf-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        conf_photos = tmp / "ConfPhotos"
        conf_photos.mkdir()
        _make_standard_image(conf_photos / "c.jpg")
        conf_file = tmp / "settings.conf"
        conf_file.write_text(
            "[global]\n"
            "# 注释\n"
            f"authorized_paths={conf_photos}:/vol1/1000/NotExists\n"
            "other_value=/etc\n",
            encoding="utf-8",
        )
        env = self._base_env(tmp)
        env.update({
            "PICTURE_BROWSER_SETTINGS_CONF": str(conf_file),
            "TRIM_APPNAME": "PictureBrowser",
        })
        env.pop("TRIM_API_TOKEN", None)
        proc, port = _start_pb_server(env, tmp / "data")
        self.addCleanup(_stop_pb_server, proc)

        status, _, state = _api_json(port, "/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(state["system_authorized"])
        self.assertEqual(state["auth_source"], "settings.conf")
        root_map = {r["path"]: r["type"] for r in state["roots"]}
        self.assertEqual(root_map.get(str(conf_photos)), "system")
        self.assertNotIn("/etc", root_map)
        status, _, listing = _api_json(port, "/api/list?path=" + urllib.parse.quote(str(conf_photos)))
        self.assertEqual(status, 200)
        self.assertEqual([it["name"] for it in listing["items"]], ["c.jpg"])

        # 开放 API 失败时，只要环境变量有授权目录，仍应正常回退到 env
        fake = _FakeTrimOpenAPI(tmp / "trim-fail.socket", "trim-test-token")
        self.addCleanup(fake.close)
        fake.fail = True
        env2 = self._base_env(tmp / "envcase")
        env2.update({
            "TRIM_API_TOKEN": "trim-test-token",
            "PICTURE_BROWSER_TRIM_API_SOCKET": str(fake.sock_path),
            "TRIM_DATA_ACCESSIBLE_PATHS": str(conf_photos),
            "TRIM_APPNAME": "PictureBrowser",
        })
        proc2, port2 = _start_pb_server(env2, tmp / "envcase" / "data")
        self.addCleanup(_stop_pb_server, proc2)
        status, _, state2 = _api_json(port2, "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state2["auth_source"], "env")
        root_map2 = {r["path"]: r["type"] for r in state2["roots"]}
        self.assertEqual(root_map2.get(str(conf_photos)), "system")
