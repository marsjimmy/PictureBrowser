#!/bin/bash
# 构建「图片浏览器」飞牛 fnOS 安装包（.fpk）
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PKG="${ROOT}/fnos/package"
STAGE="${ROOT}/fnos/build/PictureBrowser"
DIST="${ROOT}/dist"

FNPACK="${FNPACK:-}"
if [ -z "$FNPACK" ]; then
    for candidate in \
        "${ROOT}/../kuaiying/.fnos/fnpack-1.3.3" \
        "${ROOT}/.fnos/fnpack-1.3.3" \
        "$(command -v fnpack 2>/dev/null || true)"; do
        if [ -n "$candidate" ] && [ -x "$candidate" ]; then
            FNPACK="$candidate"
            break
        fi
    done
fi
if [ -z "$FNPACK" ]; then
    echo "找不到 fnpack，可用 FNPACK=/path/to/fnpack 指定。" >&2
    exit 1
fi

rm -rf "$STAGE"
mkdir -p "$STAGE/config" "$STAGE/cmd" "$STAGE/app/ui" "$STAGE/app/pb/bin" "$STAGE/app/pb/pylib" "$DIST"

# 1. 元数据、权限、生命周期脚本、UI 配置与图标
cp "$PKG/manifest" "$STAGE/manifest"
cp "$PKG/config/privilege" "$PKG/config/resource" "$STAGE/config/"
cp "$PKG/cmd/"* "$STAGE/cmd/"
chmod +x "$STAGE/cmd/"*
cp "$PKG/ICON.PNG" "$PKG/ICON_256.PNG" "$STAGE/"
cp -r "$PKG/app/ui/." "$STAGE/app/ui/"

# 2. 应用源码与静态资源
for f in server.py imglib.py gateway.py; do
    cp "${ROOT}/app/${f}" "$STAGE/app/pb/${f}"
done
cp -r "${ROOT}/app/static" "$STAGE/app/pb/static"
cp -r "${ROOT}/app/bin/." "$STAGE/app/pb/bin/"
chmod +x "$STAGE/app/pb/bin/rawtool"

# 3. 按 Python ABI 分目录的图像解码依赖（排除本地测试产生的 __pycache__）
for abi in cp310 cp311 cp312 cp313; do
    if [ ! -d "${ROOT}/app/pylib/${abi}" ]; then
        echo "缺少依赖目录：app/pylib/${abi}" >&2
        exit 1
    fi
    mkdir -p "$STAGE/app/pb/pylib/${abi}"
    (cd "${ROOT}/app/pylib/${abi}" && tar \
        --exclude='__pycache__' --exclude='*.pyc' --exclude='*.pyo' \
        -cf - .) | (cd "$STAGE/app/pb/pylib/${abi}" && tar -xf -)
done

# 4. 打包
cd "${ROOT}/fnos/build"
rm -f "${ROOT}/fnos/build/"*.fpk
"$FNPACK" build --directory "$STAGE" --nosign

OUT="$(ls -t "${ROOT}/fnos/build/"*.fpk 2>/dev/null | head -n 1 || true)"
if [ -z "$OUT" ]; then
    echo "fnpack 未生成 .fpk" >&2
    exit 1
fi
cp -f "$OUT" "$DIST/"
echo "已生成：${DIST}/$(basename "$OUT")"