#!/usr/bin/env python3
"""card-relay helper: re-queue a kanban card after its worker posted a RELAY comment.

Started detached by the worker's card-relay plugin. Waits a moment so the worker's tool result
lands, reads the card with ``hermes kanban show <id> --json``, checks the card is still running on
the same run and its newest comment is the RELAY comment, then runs
``hermes kanban reclaim <id> --reason "card-relay <CODE>hdN: ..."``. The run closes as
``reclaimed``; the dispatcher starts a fresh session on its next tick.

Standard library only; no Hermes imports.
Usage: requeue.py <task_id> <run_id> <hop> <reason>
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def log_path() -> Path:
    home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    return home / "plugin-data" / "card-relay" / "events.log"


def log(event: str, **kw) -> None:
    p = log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    row = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event, **kw}
    with p.open("a") as f:
        f.write(json.dumps(row, default=str) + "\n")


def decide(show: dict, run_id: str, hop: int) -> str:
    """'reclaim', or the skip reason, from ``hermes kanban show --json`` output."""
    task = show.get("task") or {}
    if task.get("status") != "running":
        return "skip_not_same_claim"
    running = [r for r in (show.get("runs") or []) if isinstance(r, dict) and r.get("status") == "running"]
    if not running or str(running[-1].get("id")) != str(run_id):
        return "skip_not_same_claim"
    comments = show.get("comments") or []
    last = (comments[-1].get("body") or "") if comments and isinstance(comments[-1], dict) else ""
    line = last.strip().split("\n", 1)[0][:200].lstrip("`*#> \t")
    if not re.match(rf"\S{{0,64}}?hd{hop} · RELAY(?![\w-])", line):
        return "skip_no_relay_comment"
    return "reclaim"


def main(argv: list[str], run=subprocess.run, sleep=time.sleep) -> int:
    task_id, run_id, hop, reason = argv[0], argv[1], int(argv[2]), argv[3]
    hermes = os.environ.get("CARD_RELAY_HERMES") or "hermes"
    sleep(float(os.environ.get("CARD_RELAY_DELAY", "4")))
    p = run([hermes, "kanban", "show", task_id, "--json"], capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        log("show_failed", task=task_id, hop=hop, rc=p.returncode, err=(p.stderr or "")[-300:])
        return 1
    verdict = decide(json.loads(p.stdout), run_id, hop)
    if verdict != "reclaim":
        log(verdict, task=task_id, hop=hop, run=run_id)
        return 0
    r = run([hermes, "kanban", "reclaim", task_id, "--reason", reason],
            capture_output=True, text=True, timeout=120)
    log("reclaimed" if r.returncode == 0 else "reclaim_refused", task=task_id, hop=hop, run=run_id,
        rc=r.returncode)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as e:  # never raise into nowhere: leave a trace
        log("helper_error", argv=sys.argv[1:], error=repr(e))
        sys.exit(1)
