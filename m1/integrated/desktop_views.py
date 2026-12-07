"""Read Codex desktop view activations for local completion reminders."""
from collections import OrderedDict
from datetime import datetime
import os
from pathlib import Path
import re

from platform_support import open_read_shared


EVENT = re.compile(
    rb'^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z) info '
    rb'\[host-app-server-manager\] thread_stream_view_activity_changed (.+)$'
)
CHAT_ID = re.compile(rb'conversationId=([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})', re.I)
TAIL_BYTES = 512 * 1024


def windows_log_roots():
    local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData/Local')
    return (local / 'Codex/Logs',
            local / 'Packages/OpenAI.Codex_2p2nqsd0c76g0/LocalCache/Local/Codex/Logs')


class DesktopViews:
    def __init__(self, roots):
        self.roots = roots
        self.next_scan = 0
        self.paths = []
        self.offsets = {}
        self.opened = OrderedDict()

    def poll(self, now):
        if now >= self.next_scan:
            self.next_scan = now + 3
            candidates = []
            for root in self.roots:
                try:
                    for path in root.glob('????/??/??/codex-desktop-*-t0-*.log'):
                        try:
                            candidates.append((path.stat().st_mtime_ns, path))
                        except OSError:
                            continue
                except OSError:
                    continue
            self.paths = [path for _, path in sorted(candidates, reverse=True)[:8]]
            self.offsets = {p: v for p, v in self.offsets.items() if p in self.paths}
        for path in self.paths:
            try:
                self._read(path)
            except OSError:
                continue
        return self.opened

    def _read(self, path):
        with open_read_shared(path) as stream:
            stat = os.fstat(stream.fileno())
            inode, offset = self.offsets.get(path, (None, 0))
            if inode != stat.st_ino or offset > stat.st_size:
                offset = 0
            start = max(offset, stat.st_size - TAIL_BYTES)
            stream.seek(start)
            data = stream.read(TAIL_BYTES)
            end = data.rfind(b'\n') + 1
            # Consume only complete lines; a simultaneous append may split a record.
            if end:
                self.offsets[path] = (stat.st_ino, start + end)
                first = data.find(b'\n') + 1 if start > offset else 0
                for line in data[first:end].splitlines():
                    if b'thread_stream_view_activity_changed' in line:
                        self._record(line)

    def _record(self, line):
        match = EVENT.fullmatch(line)
        if not match:
            return
        fields = match[2].split()
        if b'active=true' not in fields:
            return
        for field in fields:
            chat = CHAT_ID.fullmatch(field)
            if chat:
                try:
                    stamp = datetime.fromisoformat(match[1].decode()[:-1] + '+00:00').timestamp()
                except ValueError:
                    return
                tid = chat[1].decode().lower()
                self.opened[tid] = max(stamp, self.opened.get(tid, 0))
                self.opened.move_to_end(tid)
                if len(self.opened) > 2048:
                    self.opened.popitem(last=False)
                return
