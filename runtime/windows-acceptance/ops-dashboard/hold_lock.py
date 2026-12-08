"""Hold one task lock for N seconds, then exit (V4 mutex drill)."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from cater.lite.ops import task_lock  # noqa: E402

root = Path(__file__).resolve().parent / "synth-root"
task = sys.argv[1]
seconds = int(sys.argv[2])
with task_lock(root, task):
    print(f"LOCK_HELD {task}", flush=True)
    time.sleep(seconds)
print("LOCK_RELEASED", flush=True)
