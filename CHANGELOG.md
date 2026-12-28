# Changelog

## 0.1.1

- The helper is started with the worker's own run id, so a worker whose card was taken over does not
  re-queue the replacement.
- A RELAY marker counts only at the start of a comment's first line, with a hop number of at most four
  digits. A mention in prose no longer raises the hop count.
- No re-queue past `max_hops` or for a wrong hop number. `RELAY-CAP` is never treated as `RELAY`.
- A refused `kanban_complete` or `kanban_block` no longer switches the relay off.
  `kanban_request_changes` now does, like the other closing calls.
- The test-budget line is matched without backtracking over blank lines.
- A card title with unexpected characters is not repeated in the instruction, and a failed card read
  no longer copies card text into the log.
- README: Known limits, SECURITY.md, CI on Linux and macOS.

## 0.1.0

- First version.
