#!/usr/bin/env bash
# 启动局域网 Web 控制台（不影响 Mac 端 App）
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
export PYTHONUNBUFFERED=1
exec python3 server.py "$@"
