import argparse

import uvicorn

from util import logger_util


def main() -> None:
    parser = argparse.ArgumentParser(description="Scheduler CLI.")
    parser.add_argument("--port", type=int, default=8000, help="API server port.")
    # 認証なし(API_KEY未設定)でも安全なローカル限定をデフォルトにする。
    # 外部公開が必要な場合は API_KEY を設定した上で --host 0.0.0.0 を明示する。
    parser.add_argument("--host", default="127.0.0.1", help="API server host. (default: 127.0.0.1)")
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload (development only).")
    args = parser.parse_args()
    if args.reload:
        # 自動再起動の子プロセスがログファイルに出力しないよう、起動前に伝える
        logger_util.mark_dev_reload()
    uvicorn.run("main:app", host=args.host, port=args.port, reload=args.reload)
