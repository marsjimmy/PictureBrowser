# 图片浏览器（PictureBrowser）

飞牛 fnOS 上的本地图片浏览器：把 NAS 上授权的照片文件夹直接做成网格式图库，在浏览器里看缩略图、放大看原图、查拍摄参数。所有解码都在 NAS 本地完成，不上传到任何第三方。

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

## 开发语言

- **后端服务**：Python 3（标准库 `ThreadingHTTPServer`，图像解码用 Pillow / pillow-heif，RAW 解析调用 LibRaw）
- **前端界面**：原生 HTML5 + CSS3 + JavaScript（无框架、无构建步骤）
- **RAW 解析工具**：C++（`app/tools/rawtool.cpp`，基于 LibRaw 0.21.4）
- **飞牛生命周期脚本**：Bash（`fnos/package/cmd/*`、`fnos/build.sh`）
- **配置与元数据**：JSON / INI 风格键值（`manifest`、`config/*`、`config.example.json`）

## 开源协议

本项目采用 [MIT License](LICENSE) 开源，全部源码公开。

## 支持格式

- **普通图片**：JPG / JPEG / JFIF、PNG、WebP、GIF、BMP、TIFF、HEIC / HEIF、AVIF、ICO、PSD、TGA、JPEG 2000、PPM / PGM / PBM、PCX、DDS 等。
- **相机 RAW**：佳能 CR2 / CR3 / CRW、尼康 NEF / NRW、索尼 ARW / SRF / SR2、富士 RAF、松下 RW2、奥林巴斯与 OM System ORF、宾得 PEF、徕卡 / 大疆 / 哈苏 DNG、三星 SRW，以及 3FR、IIQ、X3F、GPR 等 LibRaw 0.21.4 支持的格式。
- **RAW 元数据**：相机型号、镜头、焦距、光圈、快门、ISO、拍摄时间由 `rawtool`（LibRaw 0.21.4）解析；普通图片的相机与 EXIF 由 Pillow 解析。
- **缩略图 / 预览**：RAW 优先使用内嵌 JPEG 预览，小图则回退 `rawtool render` 解码；普通图片自动处理 EXIF 方向和透明底，统一输出 JPEG 缓存。
- **全分辨率原图**：RAW 始终用 LibRaw 全尺寸解码 + DHT 高质量去马赛克（仅在解码失败时退回内嵌全尺寸 JPEG 兜底）；HEIC / TIFF / PSD 等全尺寸解码后输出高质量 JPEG（质量 95、4:4:4、最长边 12000px 上限）并按需缓存，供浏览器无法直接解码的格式查看原图；查看器放大时按全分辨率重新栅格化，避免合成层放大发糊。
- **原图**：只读访问，支持浏览、下载与 HTTP Range 断点播放；不修改原文件。

## 安装

1. 在飞牛应用中心手动安装 `PictureBrowser-1.0.7.fpk`（第三方未签名包会提示「未经验证应用安全提示」，确认安装即可）。
2. 打开「系统设置 → 应用 → 图片浏览器 → 文件夹授权」，授权要浏览的照片文件夹（例如 `/vol1/1000/Photos`）。
3. 打开「图片浏览器」，设置中会实时显示飞牛系统授权目录；也可以直接填写应用有读取权限的任意 NAS 文件夹绝对路径作为自定义图库。授权调整后点设置里的「重新检测授权」即可生效，无需重启应用。

> 应用只监听本机 `127.0.0.1:18766`，对外仅通过飞牛统一网关 `/app/PictureBrowser/` 访问。图库接口需要网关注入的访问令牌，不能绕过飞牛入口直接调用。

## 使用说明

- 左侧栏选择系统授权目录或自定义图库；顶部面包屑可在子文件夹间返回。
- 支持按文件名、修改时间、大小排序，筛选普通图片 / RAW，按文件名搜索（可勾选「含子文件夹」）。
- 点击图片进入全屏查看器：滚轮缩放、拖拽平移、双击放大、`←` / `→` 切换、`Esc` 关闭，`I` 切换信息栏。
- 浏览器可直接解码的格式（JPG / PNG / WebP / GIF / AVIF 等）在全屏查看器中直接加载原始文件，不做压缩；RAW / HEIC / TIFF / PSD 等格式先快速显示预览，随后自动升级为 NAS 本地生成的全分辨率原图，也可以点右上角「查看原图」手动加载。
- 右上角「查看原图」在当前查看器内加载/显示全分辨率渲染图，不会触发文件下载；「下载原图」以附件下载原始文件并保留原文件名与后缀。JPG/PNG 等可直接显示的格式本身已经是原图，会自动隐藏「查看原图」按钮。
- **手机/平板**：自动切换移动端布局（双列图库、双行顶栏、触屏大按钮）；查看器支持双指缩放、放大后单指拖动、轻点两下放大/还原、左右滑动切换；信息面板为底部抽屉；设置弹窗为底部抽屉；适配刘海屏/底部安全区与横屏；移动端默认不预加载相邻原图以节省流量。
- **飞牛 App 内置打开**：自动识别飞牛 App 的 WebView 并避让右上角原生悬浮胶囊（… / 关闭），首页刷新/设置按钮、查看器操作按钮、侧边栏关闭按钮和设置弹窗均不会被遮挡。
- 缩略图、预览和全分辨率原图缓存默认在应用数据目录 `cache/` 下，按文件修改时间与大小自动失效；设置页可一键清除。

## 目录结构

```
app/
  server.py           # 标准库 ThreadingHTTPServer：API、鉴权、静态资源、缓存
  imglib.py           # Pillow / pillow-heif / LibRaw 解码与元数据
  gateway.py          # 飞牛统一网关 Unix Socket 流式代理
  static/             # 前端页面（暗色图库、查看器、设置）
  tools/rawtool.cpp   # LibRaw CLI 源码（probe / thumb / render）
  bin/rawtool         # 已编译的便携版（x86_64，JPEG/zlib 静态链接，lcms2 随包）
  bin/lib/liblcms2.so.2
  pylib/cp310..cp313  # Pillow 12.2.0 + pillow-heif（x86_64，按 Python ABI 分目录）
  tests/              # unittest 自动化测试
fnos/
  package/            # fnOS 包模板：manifest、privilege、resource、cmd 生命周期脚本、ui 配置、图标
  build.sh            # 构造 stage 并调用 fnpack 打包
```

## 测试

```bash
# 普通格式、EXIF、HTTP API、统一网关测试
python3 -m unittest discover -s app/tests -v

# 附加真实 RAW 样本测试（样本目录缺省 /tmp/rawsamples，不存在则自动跳过）
PICTURE_BROWSER_TEST_RAW_DIR=/path/to/rawsamples python3 -m unittest discover -s app/tests -v
```

## 打包

```bash
bash fnos/build.sh
```

脚本会组装 `fnos/build/PictureBrowser` 并调用 `fnpack build --directory ... --nosign`，在 `dist/` 下生成 `.fpk`。

## 仓库内容说明

- 本仓库包含完整项目源码：Python 后端、原生前端、C++ RAW 工具源码、单元测试、飞牛 `.fpk` 打包模板与生命周期脚本。
- 为保证仓库轻量，预编译的第三方二进制依赖（`app/pylib/` 下的 Pillow / pillow-heif、`app/bin/rawtool`、图标 PNG）以及构建产物（`fnos/build/`、`dist/`、`*.fpk`）未纳入 Git 版本管理，已在 `.gitignore` 中忽略。
- 如需自行打包，请按 `app/pylib/cp310..cp313`、`app/bin/rawtool`、`fnos/package/ICON*.PNG` 的路径准备好对应 x86_64 依赖后执行 `bash fnos/build.sh`；安装包可在 Releases 或项目发布页获取。

## 说明

- 注册 x86_64 平台（`platform = x86`），`fnOS` 最低版本 1.2.0。
- 建议在飞牛应用中心安装官方 Python 3.10–3.13 运行时；应用自带 Pillow / pillow-heif 依赖，不依赖联网安装 pip 包。
- 若新授权文件夹后左侧没有出现，请打开设置点「重新检测授权」或回应用页点「刷新」；应用会实时向飞牛开放 API 查询授权目录，并兼容 `TRIM_DATA_ACCESSIBLE_PATHS` 与 `settings.conf` 回退。
- 若系统授权目录始终为空，通常是飞牛尚未把该文件夹的读取 ACL 授予应用：请确认「系统设置 → 应用 → 图片浏览器」中已添加该文件夹；仍不行时可在自定义图库直接填写文件夹绝对路径（应用无读取权限会给出明确提示）。
- 若授权目录下部分子文件夹打不开：设置页点「检查目录权限」可扫描并列出应用账号 `picturebrowser` 读不到的子文件夹，按提示在飞牛「文件管理 → 属性 → 权限」给应用补授权（勾选“全部子文件夹和文件”），或在 SSH 执行界面给出的一键 `setfacl` 命令后点「重试」。授权目录内的软链接子文件夹（例如链接到另一块硬盘的照片目录）和名称以 `@` 开头的普通文件夹在 1.0.2 起可正常显示和访问。