"""Classify a live WorkBuddy wait from tool metadata, never from card prose.

WorkBuddy 5.12 reports questions and approvals as PERMISSION_REQUESTED.
Only inspect structured tool calls from the current turn while it is waiting.
No prompt, answer, command or question text is retained or emitted.
"""
import json
from pathlib import Path
import re


class WorkBuddyInteractions:
    MAX_SCAN = 4 * 1024 * 1024

    def __init__(self, root):
        self.root = Path(root)
        self.paths = {}
        self.cache = {}

    def classify(self, sid, started, pending_at):
        if not re.fullmatch(r'[\w-]+', sid):
            return 'unknown'
        paths = self.paths.get(sid)
        if not paths or not all(p.exists() for p in paths):
            paths = list((self.root/'projects').glob('*/'+sid+'.jsonl'))
            self.paths[sid] = paths
        calls = []
        resolved = set()
        for path in paths:
            try:
                stat = path.stat()
                key = (stat.st_ino, stat.st_size, stat.st_mtime_ns, started, pending_at)
                cached = self.cache.get(path)
                if cached and cached[0] == key:
                    entries, done = cached[1:]
                else:
                    entries, done = [], set()
                    with path.open('rb') as f:
                        offset = max(0, stat.st_size-self.MAX_SCAN)
                        f.seek(offset)
                        if offset:
                            f.readline()
                        for line in f.read(self.MAX_SCAN).splitlines():
                            if not re.search(rb'"type"\s*:\s*"function_call(?:_output)?"', line):
                                continue
                            try:
                                d = json.loads(line)
                                if d.get('sessionId') != sid:
                                    continue
                                at = d.get('timestamp')
                                if type(at) not in (int, float) or not started-0.01 <= at/1000 <= pending_at+2:
                                    continue
                                call = d.get('callId')
                                if not isinstance(call, str):
                                    continue
                                if d.get('type') == 'function_call_output':
                                    done.add(call)
                                    continue
                                if d.get('type') != 'function_call':
                                    continue
                                name = d.get('name')
                                kind = 'unknown'
                                if name == 'AskUserQuestion':
                                    args = d.get('arguments')
                                    if isinstance(args, str):
                                        args = json.loads(args)
                                    questions = args.get('questions') if isinstance(args, dict) else None
                                    if isinstance(questions, list) and questions:
                                        kind = 'choice' if all(isinstance(q, dict) and isinstance(q.get('options'), list) and q['options'] for q in questions) else 'user_input'
                                elif name in {'Bash', 'PowerShell', 'Write', 'Edit', 'MultiEdit', 'Read', 'WebFetch', 'WebSearch', 'NotebookEdit', 'ExitPlanMode', 'exit_plan_mode'}:
                                    kind = 'permission'
                                entries.append((at, call, kind))
                            except (ValueError, TypeError, AttributeError):
                                continue
                    self.cache[path] = (key, entries, done)
                calls.extend(entries)
                resolved.update(done)
            except OSError:
                continue
        pending = [entry for entry in calls if entry[1] not in resolved]
        return max(pending, default=(0, '', 'unknown'))[2]

    def prune(self, sessions):
        self.paths = {k:v for k,v in self.paths.items() if k in sessions}
        keep = {p for paths in self.paths.values() for p in paths}
        self.cache = {k:v for k,v in self.cache.items() if k in keep}
