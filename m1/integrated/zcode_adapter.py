"""Read-only observer of ZCode local task activity.

ZCode writes a daily JSONL event log under ``~/.zcode/cli/log/``. A task turn
starts with ``turn.started`` and ends with ``turn.completed`` (or
``turn.failed`` for aborts and errors). Every event inside a turn carries the
same ``turnId``, so an incremental tail of the newest logs tells us which turns
are still running.

The selected reasoning level lives in the session metadata row
``runtime/model_selection`` inside ``~/.zcode/cli/db/db.sqlite``:
``modelSelection.options.reasoningLevel`` (for example ``max``). It is mapped
to a motor speed exactly like the other sources. A log event
``session.reasoning_effort.updated`` (``context.thoughtLevel``) provides the
same value when it is present.

No prompt text, tool arguments or tool output is stored or logged. This is an
internal ZCode format and may change; unknown data fails quiet.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import time

try:
    from platform_support import open_read_shared
except ImportError:  # macOS package has no platform_support module.
    def open_read_shared(path):
        return Path(path).open('rb')

RANK = {'LOW': 1, 'MEDIUM': 2, 'HIGH': 3, 'XHIGH': 4, 'ULTRA': 5}
EFFORT_SPEED = {
    'off': 'LOW', 'none': 'LOW', 'minimal': 'LOW', 'low': 'LOW',
    'medium': 'MEDIUM', 'high': 'HIGH', 'xhigh': 'XHIGH',
    'max': 'ULTRA', 'ultra': 'ULTRA',
}
# A turn must keep producing log lines to stay active: stale unfinished turns
# (for example after a crash or a kill) must not hold the motor on forever.
# Measured ZCode turns can stay quiet during a long tool call or prompt for
# about ten minutes, so the window has to be comfortably larger than that.
STALE_SECONDS = 900.0
MAX_TAIL_BYTES = 16 * 1024 * 1024
MAX_LOGS = 2
MAX_OPEN_TURNS = 256

# Cheap byte filters so most log lines are never JSON-decoded. Every event
# inside a turn carries the turn id, which is what refreshes its activity.
_MARKERS = (b'turn.started', b'turn.completed', b'turn.failed',
            b'reasoning_effort', b'"turnId":"turn_')


def default_root():
    """Return the ZCode data directory for the current user."""
    return Path(os.environ.get('ZCODE_HOME') or (Path.home() / '.zcode'))


def resolve_root(root=None):
    return Path(root if root is not None else default_root()).expanduser().resolve()


def speed_for_effort(effort):
    if not isinstance(effort, str) or not effort.strip():
        return None
    return EFFORT_SPEED.get(effort.strip().lower())


def _timestamp(value):
    """Parse an ISO-8601 UTC log timestamp into Unix seconds."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        parsed = dt.datetime.fromisoformat(text)
    except (ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        return None
    try:
        return parsed.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


class _LogReader:
    """Incremental tail of one daily ZCode event log."""

    def __init__(self, path):
        self.path = path
        self.offset = 0
        self.inode = None
        self.partial = b''

    def read_new(self):
        """Return new candidate JSON records since the last read."""
        stat = self.path.stat()
        identity = (stat.st_dev, stat.st_ino)
        size = stat.st_size
        if self.inode != identity or size < self.offset:
            # Rotated or truncated: start from a bounded tail window instead
            # of rereading the entire file.
            self.inode = identity
            self.offset = max(0, size - MAX_TAIL_BYTES)
            self.partial = b''
            if self.offset > 0:
                # Skip the partial line where the tail window begins.
                with open_read_shared(self.path) as stream:
                    stream.seek(self.offset)
                    stream.readline()
                    self.offset = stream.tell()
        if size <= self.offset:
            return []
        with open_read_shared(self.path) as stream:
            stream.seek(self.offset)
            raw = stream.read(size - self.offset)
        self.offset = size
        data = self.partial + raw
        lines = data.split(b'\n')
        self.partial = lines.pop()
        records = []
        for line in lines:
            if not any(marker in line for marker in _MARKERS):
                continue
            try:
                value = json.loads(line.decode('utf-8', 'replace'))
            except (ValueError, UnicodeError):
                continue
            if isinstance(value, dict):
                records.append(value)
        return records


class ZCodeSource:
    """One snapshot per poll in the same shape as the other bridge sources."""

    def __init__(self, root=None, stale_seconds=STALE_SECONDS):
        self.root = resolve_root(root)
        self.logs_dir = self.root / 'cli' / 'log'
        self.db_path = self.root / 'cli' / 'db' / 'db.sqlite'
        self.stale_seconds = stale_seconds
        self.readers = {}
        self.open_turns = {}       # turnId -> [session_id, started_at, last_seen_at]
        self.session_turn = {}     # session_id -> turnId
        self.effort = {}           # session_id -> effort string
        self.last_effort_refresh = 0.0

    # -- helpers --------------------------------------------------------

    def quiet(self, readiness, detail=None, error=None):
        return {'healthy': False, 'error': error, 'readiness': readiness,
                'detail': detail, 'motor': 'STOP', 'light': False,
                'working_threads': [], 'waiting_threads': [], 'pending_questions': 0}

    def _log_paths(self):
        """Return the newest ZCode daily log files, newest first."""
        if not self.logs_dir.is_dir():
            return []
        candidates = []
        try:
            for entry in self.logs_dir.iterdir():
                name = entry.name
                if not name.startswith('zcode-') or not name.endswith('.jsonl'):
                    continue
                try:
                    mtime = entry.stat().st_mtime
                except OSError:
                    continue
                candidates.append((mtime, entry))
        except OSError:
            return []
        candidates.sort(key=lambda item: item[0], reverse=True)
        return [path for _, path in candidates[:MAX_LOGS]]

    def _consume(self, path, now):
        reader = self.readers.get(path)
        if reader is None:
            reader = self.readers[path] = _LogReader(path)
        for record in reader.read_new():
            self._apply(record, now)

    def _apply(self, record, now):
        event = record.get('event')
        session_id = record.get('sessionId')
        turn_id = record.get('turnId')
        if not isinstance(session_id, str) or not session_id:
            return
        if session_id.startswith('sess_subagent'):
            return
        stamp = _timestamp(record.get('timestamp'))
        observed = stamp if stamp is not None else now
        if isinstance(turn_id, str) and turn_id in self.open_turns:
            entry = self.open_turns[turn_id]
            if observed > entry[2]:
                entry[2] = observed
        if event == 'turn.started':
            # Do not replay undated or future starts as current motor activity.
            if stamp is None or stamp > now + 5:
                return
            if not isinstance(turn_id, str) or not turn_id:
                return
            if len(self.open_turns) >= MAX_OPEN_TURNS:
                oldest = min(self.open_turns, key=lambda key: self.open_turns[key][2])
                self.open_turns.pop(oldest, None)
            self.open_turns[turn_id] = [session_id, observed, observed]
            self.session_turn[session_id] = turn_id
        elif event in ('turn.completed', 'turn.failed'):
            if isinstance(turn_id, str) and turn_id in self.open_turns:
                self.open_turns.pop(turn_id, None)
            if self.session_turn.get(session_id) == turn_id:
                self.session_turn.pop(session_id, None)
        elif event == 'session.reasoning_effort.updated':
            context = record.get('context')
            if isinstance(context, dict):
                level = context.get('thoughtLevel')
                if isinstance(level, str) and level.strip():
                    self.effort[session_id] = level.strip().lower()

    def _refresh_db_effort(self, now):
        """Read the selected reasoning level from ZCode's session metadata."""
        if self.last_effort_refresh and now - self.last_effort_refresh < 30:
            return
        self.last_effort_refresh = now
        if not self.db_path.is_file():
            return
        connection = None
        try:
            uri = self.db_path.resolve().as_uri() + '?mode=ro'
            connection = sqlite3.connect(uri, uri=True, timeout=0.2)
            connection.execute('PRAGMA query_only = ON')
            rows = connection.execute(
                "SELECT session_id, data FROM session_entry "
                "WHERE type = 'runtime/model_selection' "
                "ORDER BY time_updated DESC LIMIT 500").fetchall()
            for session_id, data in rows:
                if not isinstance(session_id, str):
                    continue
                try:
                    payload = json.loads(data) if isinstance(data, str) else None
                except (ValueError, TypeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                selection = payload.get('modelSelection')
                options = selection.get('options') if isinstance(selection, dict) else None
                level = options.get('reasoningLevel') if isinstance(options, dict) else None
                if isinstance(level, str) and level.strip():
                    self.effort.setdefault(session_id, level.strip().lower())
        except (OSError, sqlite3.Error, ValueError, TypeError):
            pass  # A broken metadata database only costs the speed default.
        finally:
            if connection is not None:
                connection.close()

    def _active(self, now):
        """Return (working, speeds) for unfinished turns still seeing traffic."""
        working, speeds = [], []
        for turn_id, (session_id, started_at, last_seen_at) in list(self.open_turns.items()):
            if now - last_seen_at > self.stale_seconds:
                self.open_turns.pop(turn_id, None)
                if self.session_turn.get(session_id) == turn_id:
                    self.session_turn.pop(session_id, None)
                continue
            if session_id in working:
                continue
            working.append(session_id)
            speeds.append(speed_for_effort(self.effort.get(session_id)) or 'MEDIUM')
        return working, speeds

    # -- adapter interface ----------------------------------------------

    def poll(self, now=None):
        now = time.time() if now is None else now
        try:
            self.root.stat()
        except FileNotFoundError:
            return self.quiet('not_initialized', '打开 ZCode 后会自动联动，无需重新安装。')
        except OSError:
            return self.quiet('error', error='ZCode 数据目录不可读取')
        if not self.logs_dir.is_dir():
            return self.quiet('not_initialized', '在 ZCode 开始一次任务后会自动联动。')

        paths = self._log_paths()
        if not paths:
            return self.quiet('not_initialized', '在 ZCode 开始一次任务后会自动联动。')
        watched = set(paths)
        self.readers = {path: reader for path, reader in self.readers.items() if path in watched}
        previous = set(self.open_turns)
        # Replay yesterday before today, even if yesterday's file was touched
        # later. A terminal record must win over a pre-midnight start.
        for path in sorted(paths):
            try:
                self._consume(path, now)
            except OSError:
                return self.quiet('error', error='ZCode 日志不可读取')
        if any(self.open_turns[key][0] not in self.effort
               for key in self.open_turns.keys() - previous):
            self.last_effort_refresh = 0.0
        self._refresh_db_effort(now)
        working, speeds = self._active(now)
        motor = 'STOP'
        if speeds:
            motor = 'RUN ' + max(speeds, key=RANK.get)
        return {'healthy': True, 'error': None, 'readiness': 'ready', 'detail': None,
                'motor': motor, 'light': False,
                'working_threads': sorted(working), 'waiting_threads': [],
                'pending_questions': 0}

    def close(self):
        self.readers.clear()
        self.open_turns.clear()
        self.session_turn.clear()
        self.effort.clear()
