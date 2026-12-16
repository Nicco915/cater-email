"""Loopback-only dashboard for the V2 trial root.

Reuses the Lite dashboard unchanged and binds 127.0.0.1. The default port is
8781 so it does not collide with the Lite dashboard on 8780.

    python scripts/v2-dashboard.py --root runtime/v2-trial
"""
import argparse
import os
from pathlib import Path

os.environ.setdefault("no_proxy", "*")

import uvicorn  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path,
                        help="V2 trial task root (runtime/v2-trial)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="loopback only (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8781,
                        help="default 8781; 8780 is reserved for Lite")
    parser.add_argument("--overdue-days", type=int, default=3,
                        help="未答问题满多少天标记逾期（默认 3 天）")
    args = parser.parse_args(argv)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        parser.error("V2 trial dashboard listens on loopback only")
    if args.port == 8780:
        parser.error("port 8780 is reserved for the Lite dashboard")

    from cater.agent_v2.daemon import create_v2_dashboard_app

    app = create_v2_dashboard_app(args.root, overdue_days=args.overdue_days)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
