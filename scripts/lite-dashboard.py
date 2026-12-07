"""Loopback-only dashboard server for the Lite intake root.

Run on the Windows machine next to the daemon:

    python scripts/lite-dashboard.py --root <intake-root> [--port 8780]

The dashboard only reads the daemon's on-disk state and writes the small
operator-action files the executor honours; the Lite daemon stays the single
worker process. Loopback binding, signed session cookie and CSRF come from
the reused local-web security helpers.
"""
import argparse
import os
from pathlib import Path

os.environ.setdefault("no_proxy", "*")

import uvicorn  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path,
                        help="intake task root the daemon writes (daemon-state.json 所在目录)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="仅监听本机回环地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--overdue-days", type=int, default=3,
                        help="未答问题满多少天标记逾期（默认 3 天）")
    args = parser.parse_args()
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        parser.error("首版仅允许本机回环地址")

    from cater.lite.dashboard.app import create_app

    app = create_app(args.root, overdue_days=args.overdue_days)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
