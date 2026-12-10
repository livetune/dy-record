#!/usr/bin/env bash
# dy-record 一键启动脚本
# 安装依赖并启动录制服务（http://localhost:8001）
set -e

cd "$(dirname "$0")"

# 选择可用的 Python 解释器
if command -v python3 >/dev/null 2>&1; then
    PY=python3
elif command -v python >/dev/null 2>&1; then
    PY=python
else
    echo "[错误] 未找到 Python，请先安装 Python 3.9+ 并加入 PATH" >&2
    exit 1
fi

# 安装依赖（有 requirements.txt 变化或首次才安装）
if [ ! -f ".deps_ok" ] || [ "requirements.txt" -nt ".deps_ok" ]; then
    echo "[初始化] 正在安装依赖 ..."
    "$PY" -m pip install -r requirements.txt
    touch .deps_ok
fi

# 提示 cookie 是否就绪
if [ ! -s "cookie.txt" ]; then
    echo "[提示] 未检测到 cookie.txt，录制前请先在项目目录粘贴抖音 Cookie" >&2
fi

echo "[启动] dy-record 录制服务已启动，请访问 http://localhost:8001"
exec "$PY" server.py
