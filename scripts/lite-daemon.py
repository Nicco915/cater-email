"""Loop the Lite Feishu intake scan for unattended Windows operation.

The scan window start is captured once and persisted in daemon-state.json so a
restart resumes the same window. Business answers saved in answers.txt feed the
CLI's operator prompt via stdin, so no interactive console is required.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# 目标机直连国内服务：绕过可能失效的系统代理（如代理客户端未自启）
os.environ.setdefault("no_proxy", "*")

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, type=Path,
                        help="intake task root; holds daemon-state.json, answers.txt, daemon.log")
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--once", action="store_true", help="single scan cycle then exit")
    args = parser.parse_args()

    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    state_path = root / "daemon-state.json"
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
    else:
        state = {"since": int(time.time())}
        state_path.write_text(json.dumps(state), encoding="utf-8")

    answers_path = root / "answers.txt"
    answers = answers_path.read_bytes() if answers_path.exists() else b""
    log_path = root / "daemon.log"

    def note(text):
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {text}\n")

    command = [sys.executable, "-X", "utf8", "-m", "cater.lite.cli",
               "--feishu", "--feishu-intake",
               "--scan-feishu-since", str(state["since"]),
               "--output", str(root)]
    if args.reference:
        command += ["--reference", str(args.reference.resolve())]
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")

    note(f"daemon start since={state['since']} interval={args.interval} pid={os.getpid()}")
    while True:
        try:
            completed = subprocess.run(command, input=answers, capture_output=True,
                                       env=env, cwd=ROOT, timeout=1800)
            out = completed.stdout.decode("utf-8", errors="replace").strip()
            err = completed.stderr.decode("utf-8", errors="replace").strip()
            if completed.returncode != 0 or out:
                note(f"rc={completed.returncode} stdout={out[-2000:]!r} stderr={err[-500:]!r}")
        except Exception as exc:
            note(f"cycle error: {type(exc).__name__}: {exc}")
        if args.once:
            break
        time.sleep(args.interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
