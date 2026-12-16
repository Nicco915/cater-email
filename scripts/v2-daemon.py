"""V2 trial daemon entry.

Runs ``cater.agent_v2.daemon`` against the V2 trial root. It does not start,
stop, or signal the Lite scheduled task.
"""
from cater.agent_v2.daemon import main


if __name__ == "__main__":
    raise SystemExit(main())
