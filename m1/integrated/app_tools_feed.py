"""Read existing Windows Codex status through its current app-tools pipe.

Adapted from starring123's Windows compatibility patch in rotating-flower #12.
Only list_threads and read_thread(includeTurns=False) are called. No chats are
opened, resumed, created or acknowledged. Titles/previews are discarded before
publishing metadata. This is a local compatibility patch, not an OpenAI API.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import struct
import threading
import time
import uuid

from windows_ipc import WindowsPipe

PIPE_PREFIX = '\\\\.\\pipe\\'
PIPE_NAME = re.compile(r'codex-app-tools-[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', re.I)
MAX_FRAME = 8 * 1024 * 1024


class AppToolsProtocolError(RuntimeError):
    pass


def decode_result(response):
    if 'error' in response:
        raise AppToolsProtocolError('Desktop rejected the status request')
    result = response.get('result')
    if not isinstance(result, dict) or result.get('success') is not True:
        raise AppToolsProtocolError('Desktop status tool failed')
    items = result.get('contentItems')
    if not isinstance(items, list):
        raise AppToolsProtocolError('Missing desktop status result')
    for item in items:
        if isinstance(item, dict) and item.get('type') == 'inputText':
            value = json.loads(item['text'])
            if isinstance(value, dict):
                return value
    raise AppToolsProtocolError('Missing desktop status object')


def thread_metadata(thread, thread_id, observed_at):
    """Accept a full status object; never invent absent activeFlags."""
    from runtime_feed import normalize_metadata
    if (not isinstance(thread, dict) or thread.get('id') != thread_id
            or thread.get('kind') != 'codex' or thread.get('hostId') != 'local'):
        raise AppToolsProtocolError('Mismatched desktop thread identity')
    status = thread.get('status')
    if not isinstance(status, dict):
        raise AppToolsProtocolError('Expected full desktop runtime status')
    return normalize_metadata(thread_id, {
        'id': thread_id,
        'hostId': 'local',
        'parentThreadId': None,  # Caller targets are validated root rollouts.
        'threadRuntimeStatus': status,
        'hasUnreadTurn': thread.get('isUnread'),
        'requests': [],
    }, observed_at)


class AppToolsRuntimeFeed:
    def __init__(self, sessions_root=None, refresh_seconds=2.0):
        self.root = Path(sessions_root or Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'sessions')
        self.refresh_seconds = max(1.0, float(refresh_seconds))
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._targets = set()
        self._threads = {}
        self._connected = False
        self._error = 'not_started'
        self._last_message_at = None
        self._pipe = None
        self._last_candidate = None
        self._next_id = 0
        self._buffer = bytearray()
        self._worker = threading.Thread(target=self._run, name='flower-windows-app-tools', daemon=True)
        self._worker.start()

    def set_targets(self, thread_ids):
        valid = set()
        for value in thread_ids:
            try:
                valid.add(str(uuid.UUID(str(value))))
            except (ValueError, TypeError, AttributeError):
                continue
        with self._lock:
            self._targets = valid
            self._threads = {key: value for key, value in self._threads.items() if key in valid}

    def snapshot(self):
        with self._lock:
            return copy.deepcopy({
                'source': 'codex_app_tools_pipe', 'connected': self._connected,
                'error': self._error, 'last_message_at': self._last_message_at,
                'threads': self._threads,
            })

    def close(self):
        self._stop.set()
        pipe = self._pipe
        if pipe is not None:
            pipe.shutdown()
        self._worker.join(timeout=2)

    def _disconnect(self):
        pipe, self._pipe = self._pipe, None
        if pipe is not None:
            pipe.close()
        self._buffer.clear()
        with self._lock:
            self._connected = False
            self._last_message_at = None
            self._threads = {}

    def _connect(self):
        candidates = sorted(name for name in os.listdir(PIPE_PREFIX) if PIPE_NAME.fullmatch(name))
        if not candidates:
            raise FileNotFoundError('Windows Codex app-tools pipe is not available')
        # Multiple Codex windows/instances may leave an incompatible endpoint.
        # Try the next server after a protocol failure on the previous one.
        if self._last_candidate in candidates:
            start = candidates.index(self._last_candidate) + 1
            candidates = candidates[start:] + candidates[:start]
        last_error = None
        for name in candidates:
            try:
                # Retain the original same-user server-owner check and anonymous SQOS.
                pipe = WindowsPipe(PIPE_PREFIX + name)
            except OSError as exc:
                last_error = exc
                continue
            self._pipe = pipe
            self._last_candidate = name
            self._buffer.clear()
            return
        raise last_error or FileNotFoundError('No usable Windows Codex status pipe')

    def _request(self, method, params):
        if method not in {'tools/list', 'tools/call'}:
            raise ValueError('Unsupported observer request')
        self._next_id += 1
        request_id = self._next_id
        data = json.dumps({'jsonrpc': '2.0', 'id': request_id, 'method': method, 'params': params}, separators=(',', ':')).encode('utf-8')
        self._pipe.sendall(struct.pack('<I', len(data)) + data)
        deadline = time.monotonic() + 4
        while not self._stop.is_set() and time.monotonic() < deadline:
            if len(self._buffer) >= 4:
                length = struct.unpack_from('<I', self._buffer)[0]
                if not 0 < length <= MAX_FRAME:
                    raise AppToolsProtocolError('Invalid desktop frame length')
                if len(self._buffer) >= length + 4:
                    response = json.loads(bytes(self._buffer[4:4 + length]))
                    del self._buffer[:4 + length]
                    if not isinstance(response, dict) or response.get('id') != request_id or response.get('jsonrpc') != '2.0':
                        raise AppToolsProtocolError('Unexpected desktop response')
                    return response
            try:
                chunk = self._pipe.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                raise EOFError('Windows desktop disconnected')
            self._buffer.extend(chunk)
        raise TimeoutError('Windows desktop status request timed out')

    def _caller(self, targets):
        # Only identities/timestamps are queried. No messages, titles or secrets.
        try:
            path = self.root.parent / 'state_5.sqlite'
            db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.05)
            try:
                for (tid,) in db.execute('SELECT id FROM threads ORDER BY updated_at DESC LIMIT 256'):
                    if tid in targets:
                        return tid
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            pass
        return sorted(targets)[0]

    def _call(self, name, arguments, caller):
        if name not in {'list_threads', 'read_thread'}:
            raise ValueError('Observer only permits metadata reads')
        if name == 'read_thread' and arguments.get('includeTurns') is not False:
            raise ValueError('Observer must not read conversation bodies')
        return decode_result(self._request('tools/call', {
            'callerSource': 'codex', 'namespace': 'codex_app', 'hostId': 'local',
            'threadId': caller, 'turnId': 'flower-status-observer',
            'callId': 'flower-status-' + uuid.uuid4().hex,
            'tool': name, 'arguments': arguments,
        }))

    def _collect(self, targets):
        if not targets:
            response = self._request('tools/list', {'threadStartKind': 'all'})
            result = response.get('result', {})
            names = {t.get('name') for t in result.get('tools', []) if isinstance(t, dict)}
            if not {'list_threads', 'read_thread'} <= names:
                raise AppToolsProtocolError('Desktop metadata tools are unavailable')
            return {}
        caller = self._caller(targets)
        summaries = {}
        cursor, cursors = None, set()
        for _ in range(20):
            arguments = {'mode': 'history', 'source': 'codex', 'hostId': 'local', 'archived': False, 'limit': 50}
            if cursor:
                arguments['cursor'] = cursor
            page = self._call('list_threads', arguments, caller)
            if not isinstance(page.get('threads'), list):
                raise AppToolsProtocolError('Invalid desktop thread list')
            for entry in page['threads']:
                if (isinstance(entry, dict) and entry.get('id') in targets
                        and entry.get('kind') == 'codex' and entry.get('hostId') == 'local'):
                    # Do not retain title, preview, summary, cwd or project data.
                    summaries[entry['id']] = {'status': entry.get('status')}
            cursor = page.get('nextCursor')
            if not cursor or targets <= summaries.keys():
                break
            if not isinstance(cursor, str) or cursor in cursors:
                raise AppToolsProtocolError('Repeated desktop page cursor')
            cursors.add(cursor)
        # Entries outside a bounded page scan have unknown ownership.
        # Current desktop releases keep UI read state separately from the
        # historical state_5.sqlite receipt table. Recent summaries expose the
        # actual UI flag; read_thread metadata does not currently include it.
        recent = self._call('list_threads', {'mode': 'recent', 'limit': 50}, caller)
        if not isinstance(recent.get('threads'), list) or not isinstance(recent.get('pinnedThreads', []), list):
            raise AppToolsProtocolError('Invalid desktop unread-state list')
        unread = {}
        for entry in recent.get('threads', []) + recent.get('pinnedThreads', []):
            if (isinstance(entry, dict) and entry.get('id') in targets
                    and entry.get('kind') == 'codex' and entry.get('hostId') == 'local'
                    and type(entry.get('isUnread')) is bool):
                unread[entry['id']] = entry['isUnread']
        threads = {}
        for tid in targets:
            summary = summaries.get(tid)
            if summary is None and cursor:
                continue
            if summary is None:
                threads[tid] = {'thread_id': tid, 'host_id': 'local', 'parent_thread_id': None,
                                'owner_found': False, 'owner_checked_at': time.time(), 'archived': False}
                continue
            kind = summary['status']
            if kind == 'active':
                page = self._call('read_thread', {
                    'threadId': tid, 'hostId': 'local', 'includeTurns': False,
                    'includeOutputs': False, 'maxOutputCharsPerItem': 0,
                }, caller)
                threads[tid] = thread_metadata(page.get('thread'), tid, time.time())
            elif kind in {'idle', 'notLoaded', 'systemError'}:
                threads[tid] = thread_metadata({'id': tid, 'kind': 'codex', 'hostId': 'local',
                                               'status': {'type': kind}}, tid, time.time())
            else:
                raise AppToolsProtocolError('Unrecognised desktop summary status')
            if tid in unread:
                threads[tid]['unread'] = unread[tid]
        return threads

    def _run(self):
        while not self._stop.is_set():
            try:
                if self._pipe is None:
                    self._connect()
                with self._lock:
                    targets = set(self._targets)
                threads = self._collect(targets)
                with self._lock:
                    self._threads = {key: value for key, value in threads.items() if key in self._targets}
                    self._connected, self._error = True, None
                    self._last_message_at = time.time()
            except (OSError, ValueError, EOFError, KeyError, TypeError, AttributeError, AppToolsProtocolError) as exc:
                self._disconnect()
                with self._lock:
                    self._error = type(exc).__name__
            self._stop.wait(self.refresh_seconds)
        self._disconnect()
