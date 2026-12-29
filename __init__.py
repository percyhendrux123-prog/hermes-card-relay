"""card-relay: kanban workers near the context limit hand off on the card and park it.

Public surfaces only: hooks via ``ctx.register_hook``, settings via ``ctx.get_config``, and the card is
read with the ``kanban_show`` tool through ``ctx.dispatch_tool``. The plugin starts no process and never
changes the board.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

from .core import Relay, Settings, parse_show

logger = logging.getLogger(__name__)


def _data_dir() -> Path:
    home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    return home / "plugin-data" / "card-relay"


def _log(event: str, **kw) -> None:
    try:
        d = _data_dir()
        d.mkdir(parents=True, exist_ok=True)
        with (d / "events.log").open("a") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event,
                                "pid": os.getpid(), **kw}, default=str) + "\n")
    except Exception:
        pass


def register(ctx):
    task_id = os.environ.get("HERMES_KANBAN_TASK", "")

    def card(tid: str):
        return parse_show(ctx.dispatch_tool("kanban_show", {"task_id": tid}))

    def settings() -> Settings:
        return Settings.from_getter(lambda k, d: ctx.get_config(k, d))

    relay = Relay(settings, task_id, card, _log)

    def wrap(fn):
        def h(**kw):
            if not task_id:
                return None  # only kanban worker processes relay
            try:
                return fn(**kw)
            except Exception:
                logger.debug("card-relay hook failed", exc_info=True)
                return None
        return h

    ctx.register_hook("pre_api_request", wrap(relay.on_pre_api_request))
    ctx.register_hook("post_api_request", wrap(relay.on_post_api_request))
    ctx.register_hook("transform_tool_result", wrap(relay.on_transform_tool_result))
