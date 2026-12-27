#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

"""Stock Pilot 启动入口（仅监听本机回环 127.0.0.1）。"""

import argparse
import threading
import webbrowser

from backend.server import create_server


def main() -> None:
    parser = argparse.ArgumentParser(description="Stock Pilot · 极简 A 股辅助炒股与学习原型")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    parser.add_argument("--no-open", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args()

    host = "127.0.0.1"
    url = f"http://{host}:{args.port}"
    server = create_server(host=host, port=args.port)
    print(f"Stock Pilot 已启动：{url}")
    print("免责声明：本项目仅供个人学习与量化研究，不构成任何投资建议；股市有风险，实盘请自行独立判断并承担全部风险。")
    print("按 Ctrl+C 停止服务（仅本机回环可访问）")

    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭服务...")
        server.shutdown()


if __name__ == "__main__":
    main()
