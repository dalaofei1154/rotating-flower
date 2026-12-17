# ZCode source

The flower can follow local **ZCode** task activity. The bridge reads ZCode's
local event log; it does not install plugins, modify ZCode settings, or send
any input to ZCode.

## How it works

ZCode appends a daily JSONL event log under:

```
~/.zcode/cli/log/zcode-YYYY-MM-DD.jsonl
```

A task turn starts with `turn.started` and ends with `turn.completed` (or
`turn.failed` for aborts and errors). Every event inside a turn carries the
same `turnId`, so the adapter only needs an incremental read of the newest
log files to know which turns are still running.

| Event | Meaning |
| --- | --- |
| `turn.started` | That turn is working; the motor runs at its selected effort |
| Any event with that `turnId` | Refreshes the turn's activity timestamp |
| `turn.completed`, `turn.failed` | That turn ends; the motor stops when no turn remains |

The selected reasoning level is read from ZCode's session metadata row
`runtime/model_selection` in `~/.zcode/cli/db/db.sqlite`
(`modelSelection.options.reasoningLevel`), and also from the
`session.reasoning_effort.updated` log event (`context.thoughtLevel`) when it
is present. Unknown or missing effort falls back to `MEDIUM`.

| Effort | Motor |
| --- | --- |
| low / minimal / none | `RUN LOW` |
| medium | `RUN MEDIUM` |
| high | `RUN HIGH` |
| xhigh | `RUN XHIGH` |
| max / ultra | `RUN ULTRA` |

Multiple sessions contribute independently: the highest active speed wins.
Subagent sessions (`sess_subagent*`) are ignored.

## Try without hardware

From the repository root:

```sh
python m1/integrated/integrated_bridge.py --source zcode --once
python m1/integrated/integrated_bridge.py --source zcode --zcode-root /absolute/path/to/zcode --once
```

`--once` observes for about five seconds and prints state without controlling
USB. Root precedence is `--zcode-root`, then `ZCODE_HOME`, then `~/.zcode`.
Start a ZCode task while it observes; `working_threads` should list the
session.

Use `--source codex,zcode` to combine sources. `both` and `all` retain their
historical meanings and do not enable ZCode.

For the macOS source installer, explicitly choose the sources to keep.
For example, `python3 m1/integrated_setup.py install --source codex,zcode`
replaces the active bridge configuration and enables hardware. Use the
read-only check above first. Reinstalling without `--source` preserves
the ZCode opt-in and saved root.

For the Windows source installer (software-only validation):

```powershell
py -3 -X utf8 .\app\windows_setup.py install --source zcode --dry-run
```

The installer saves an absolute `--zcode-root` and preserves it on
reinstallation unless overridden.

## Bounds and limits

- The observer reads only the newest two daily log files, starting from at
  most the last 16 MB of each.
- Non-turn events are filtered at the byte level before JSON decoding, so
  most log lines are never parsed. No prompt text, tool arguments, or tool
  output is stored or logged.
- An unfinished turn that has seen no log activity for 900 seconds expires.
  Measured ZCode turns can stay quiet for about ten minutes during a long
  tool call, so the window is deliberately larger than that.
- Wait/approval states are not mapped to the attention light for this source;
  only rotation is driven.
- ZCode's event log and session database are internal formats and may change
  between versions. Missing logs report `not_initialized`. A read error on a selected log
  reports `error`. Unrecognized events are ignored. A ready observer does
  not prove that this ZCode version emits compatible events.
