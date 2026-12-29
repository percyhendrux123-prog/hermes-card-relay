# Changelog

## 0.2.0

- **The plugin no longer re-queues the card itself.** After the handoff comment the worker blocks its
  own card, and `hermes kanban unblock <id>` starts the fresh session. Hermes checks the run id when a
  worker blocks its card, and has no such check when a card is reclaimed. `requeue.py` is gone.
- A RELAY marker counts only at the start of a comment's first line, with a hop number of at most four
  digits. A mention in prose no longer raises the hop count.
- A handoff past `max_hops` or with a wrong hop number is sent back to the worker. `RELAY-CAP` is never treated as `RELAY`.
- A refused `kanban_complete` or `kanban_block` no longer switches the relay off.
  `kanban_request_changes` now does, like the other closing calls.
- The test-budget line is matched without backtracking over blank lines.
- A card title with unexpected characters is not repeated in the instruction, and a failed card read
  no longer copies card text into the log.
- README: Known limits, SECURITY.md, CI on Linux and macOS.

## 0.1.0

- First version.
