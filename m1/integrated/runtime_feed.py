"""Read-only observer of the existing local Codex desktop status.

This private desktop protocol was verified against installed 26.1027.51404.
It never starts/resumes a chat or sends approval/input decisions. No message
text or tool arguments are exposed in snapshot() or written to disk.

Local Windows compatibility patch: when the legacy pipe is absent, read live
metadata from the existing app-tools pipe. Do not create a replacement server
or infer activity from an unrelated app-server process.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import socket
import stat
import struct
import sys
import threading
import time
import uuid


WATCH_FIELDS = {"id", "hostId", "parentThreadId", "threadSource", "source",
                "threadRuntimeStatus", "requests", "latestReasoningEffort", "hasUnreadTurn"}
VALID_STATUS = {"active", "idle", "notLoaded", "systemError"}
VALID_FLAGS = {"waitingOnApproval", "waitingOnUserInput"}


def default_endpoint():
    # Windows path and LE32 framing found in installed desktop 26.1103.60933,
    # .vite/build/early-bootstrap-824-8c6252e0131a7fe3.js, module 92272.
    # This is a private protocol; Windows app interoperability needs live QA.
    if sys.platform == "win32":
        from windows_ipc import DEFAULT_PIPE
        return DEFAULT_PIPE
    return str(Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "ipc/ipc.sock")


def open_transport(endpoint):
    if sys.platform == "win32":
        from windows_ipc import WindowsPipe
        return WindowsPipe(endpoint)
    st = os.lstat(endpoint)
    if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
        raise PermissionError("Codex IPC must be a socket owned by the current user")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(0.25)
        sock.connect(endpoint)
        return sock
    except BaseException:
        sock.close()
        raise


def apply_metadata_patches(state, patches):
    """Apply only watched Immer paths; caller requests a fresh snapshot on error."""
    out = copy.deepcopy(state)
    for patch in patches:
        path = patch.get("path", [])
        op = patch.get("op")
        if not path:
            if op == "replace" and isinstance(patch.get("value"), dict):
                out = {k: copy.deepcopy(v) for k, v in patch["value"].items() if k in WATCH_FIELDS}
            continue
        if path[0] not in WATCH_FIELDS:
            continue
        cursor = out
        for key in path[:-1]:
            if isinstance(cursor, list) and (type(key) is not int or key < 0 or key >= len(cursor)):
                raise ValueError("invalid metadata index")
            cursor = cursor[key]
        key = path[-1]
        if isinstance(cursor, list):
            limit = len(cursor) if op == "add" else len(cursor) - 1
            if not (op == "add" and key == "-") and (type(key) is not int or key < 0 or key > limit):
                raise ValueError("invalid metadata index")
        if op == "remove":
            if isinstance(cursor, list):
                cursor.pop(int(key))
            else:
                cursor.pop(key, None)
        elif op in ("add", "replace"):
            value = copy.deepcopy(patch.get("value"))
            if isinstance(cursor, list):
                if op == "add":
                    cursor.insert(len(cursor) if key == "-" else int(key), value)
                else:
                    cursor[int(key)] = value
            else:
                cursor[key] = value
        else:
            raise ValueError("unsupported metadata patch")
    return out


def normalize_metadata(thread_id, state, observed_at):
    status = state.get("threadRuntimeStatus")
    normalized_status = None
    if isinstance(status, dict) and status.get("type") in VALID_STATUS:
        normalized_status = {"type": status["type"]}
        if status["type"] == "active":
            flags = status.get("activeFlags")
            if not isinstance(flags, list) or any(not isinstance(f, str) or f not in VALID_FLAGS for f in flags):
                normalized_status = None
            else:
                normalized_status["activeFlags"] = list(flags)
    requests = []
    if not isinstance(state.get("requests", []), list):
        raise ValueError("invalid requests metadata")
    for request in state.get("requests", []):
        if not isinstance(request, dict):
            continue
        # Explicit allowlist: no command, input, prompt, question, or output text.
        record = {k: request[k] for k in ("id", "requestId", "type", "method", "turnId", "itemId")
                  if k in request and isinstance(request[k], (str, int))}
        params = request.get("params")
        if isinstance(params, dict):
            if request.get("method") == "item/tool/requestUserInput":
                questions = params.get("questions")
                if isinstance(questions, list):
                    record["has_options"] = any(
                        isinstance(q, dict) and isinstance(q.get("options"), list)
                        and any(isinstance(opt, dict) and opt.get("label")
                                for opt in q["options"])
                        for q in questions)
            for k in ("threadId", "turnId", "itemId"):
                if isinstance(params.get(k), (str, int)):
                    record[k] = params[k]
        requests.append(record)
    parent = state.get("parentThreadId")
    return {"thread_id": thread_id, "host_id": state.get("hostId", "local"),
            "parent_thread_id": parent, "runtime_status": normalized_status,
            "unread": state.get("hasUnreadTurn") if type(state.get("hasUnreadTurn")) is bool else None,
            "requests": requests, "observed_at": observed_at,
            "owner_found": True, "archived": False,
            "latest_reasoning_effort": state.get("latestReasoningEffort")}


class DesktopRuntimeFeed:
    """Background socket reader; set_targets()/snapshot() never perform I/O."""

    def __init__(self, socket_path=None, refresh_seconds=2.0, reconnect_seconds=2.0, sessions_root=None):
        self.socket_path = str(socket_path or default_endpoint())
        self.sessions_root = sessions_root
        self._compat = None
        self._allow_app_tools = sys.platform == 'win32' and self.socket_path == default_endpoint()
        self.refresh_seconds = max(2.0, float(refresh_seconds))
        self.reconnect_seconds = max(0.2, float(reconnect_seconds))
        self._lock = threading.Lock()
        self._targets = set()
        self._threads = {}
        self._stop = threading.Event()
        self._connected = False
        self._error = "not_started"
        self._last_message_at = None
        self._sock = None
        self._worker = threading.Thread(target=self._run, name="flower-desktop-observer", daemon=True)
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
            self._threads = {k: v for k, v in self._threads.items() if k in valid}
            if self._compat is not None:
                self._compat.set_targets(valid)

    def snapshot(self):
        with self._lock:
            if self._compat is not None:
                return self._compat.snapshot()
            return copy.deepcopy({"source": "codex_desktop_ipc", "connected": self._connected,
                                  "error": self._error, "last_message_at": self._last_message_at,
                                  "threads": self._threads})

    def _close_compat(self):
        with self._lock:
            compat, self._compat = self._compat, None
        if compat is not None:
            compat.close()

    def close(self):
        self._stop.set()
        sock = self._sock
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._worker.join(timeout=2)

    def _send(self, message):
        data = json.dumps(message, separators=(",", ":")).encode("utf-8")
        self._sock.sendall(struct.pack("<I", len(data)) + data)

    def _request(self, method, params, version=0, thread_id=None):
        request_id = str(uuid.uuid4())
        self._pending[request_id] = (method, thread_id)
        self._pending_deadlines[request_id] = time.monotonic() + 3
        self._send({"type": "request", "requestId": request_id, "sourceClientId": self._client,
                    "version": version, "method": method, "params": params, "timeoutMs": 2000})

    def _follow(self, thread_id, owner, following):
        self._send({"type": "broadcast", "method": "thread-stream-following-changed",
                    "sourceClientId": self._client, "targetClientIds": [owner], "version": 1,
                    "params": {"hostId": "local", "conversationId": thread_id, "following": following}})

    def _resnapshot(self, thread_id):
        # Retain last published metadata only as stale evidence. No heartbeat may
        # make it current again until a new authoritative full snapshot arrives.
        self._states.pop(thread_id, None)
        self._revisions.pop(thread_id, None)
        owner = self._owners.get(thread_id)
        if owner:
            self._follow(thread_id, owner, False)
            self._follow(thread_id, owner, True)

    def _run(self):
        while not self._stop.is_set():
            try:
                self._sock = open_transport(self.socket_path)
                self._close_compat()
                self._client = "initializing-client"
                self._pending, self._owners, self._states, self._revisions = {}, {}, {}, {}
                self._pending_deadlines = {}
                with self._lock:
                    self._threads = {}
                    self._last_message_at = None
                self._request("initialize", {"clientType": "rotating-flower-observer"})
                initialize_deadline = time.monotonic() + 3
                buf, refreshed = bytearray(), float("-inf")
                while not self._stop.is_set():
                    now = time.monotonic()
                    if self._client == "initializing-client" and now >= initialize_deadline:
                        raise TimeoutError("Codex IPC initialization timed out")
                    for request_id, deadline in list(self._pending_deadlines.items()):
                        if now >= deadline:
                            self._pending.pop(request_id, None)
                            self._pending_deadlines.pop(request_id, None)
                    with self._lock:
                        targets = set(self._targets)
                    if self._client != "initializing-client" and now - refreshed >= self.refresh_seconds:
                        for tid, owner in list(self._owners.items()):
                            if tid not in targets:
                                self._follow(tid, owner, False)
                                self._owners.pop(tid, None)
                                self._states.pop(tid, None)
                                self._revisions.pop(tid, None)
                        for tid in targets:
                            self._request("thread-owner-discovery", {"hostId": "local", "conversationId": tid}, 1, tid)
                        refreshed = now
                    try:
                        data = self._sock.recv(65536)
                    except socket.timeout:
                        continue
                    if not data:
                        raise EOFError("desktop disconnected")
                    buf.extend(data)
                    while len(buf) >= 4:
                        length = struct.unpack_from("<I", buf)[0]
                        if not 0 < length <= 64 * 1024 * 1024:
                            raise ValueError("invalid IPC frame length")
                        if len(buf) < 4 + length:
                            break
                        frame = json.loads(bytes(buf[4:4 + length]))
                        del buf[:4 + length]
                        self._handle(frame, targets)
            except (OSError, ValueError, EOFError, KeyError, TypeError, IndexError, AttributeError) as exc:
                with self._lock:
                    self._connected = False
                    self._error = type(exc).__name__
                missing_default = (self._allow_app_tools and self._sock is None
                                   and isinstance(exc, FileNotFoundError))
                if missing_default and not self._stop.is_set():
                    if self._compat is None:
                        from app_tools_feed import AppToolsRuntimeFeed
                        compat = AppToolsRuntimeFeed(self.sessions_root, self.refresh_seconds)
                        with self._lock:
                            compat.set_targets(self._targets)
                            self._compat = compat
                else:
                    self._close_compat()
            finally:
                with self._lock:
                    self._connected = False
                    self._last_message_at = None
                    self._threads = {}
                if self._sock:
                    self._sock.close()
                    self._sock = None
            self._stop.wait(self.reconnect_seconds)
        self._close_compat()

    def _handle(self, message, targets):
        if not isinstance(message, dict):
            raise ValueError("invalid IPC message")
        with self._lock:
            self._last_message_at = time.time()
        if message.get("type") == "client-discovery-request":
            self._send({"type": "client-discovery-response", "requestId": message["requestId"],
                        "response": {"canHandle": False}})
            return
        if message.get("type") == "response":
            if hasattr(self, "_pending_deadlines"):
                self._pending_deadlines.pop(message.get("requestId"), None)
            method, tid = self._pending.pop(message.get("requestId"), (None, None))
            if method == "initialize":
                if message.get("resultType") != "success":
                    raise PermissionError("observer initialization rejected")
                self._client = message["result"]["clientId"]
                with self._lock:
                    self._connected, self._error = True, None
            elif method == "thread-owner-discovery" and tid in targets:
                if message.get("resultType") == "success":
                    owner = message["handledByClientId"]
                    if self._owners.get(tid) == owner and tid in self._states:
                        # Same owner replied over the live ordered IPC connection.
                        # Keep its subscription; avoid repeated full history snapshots.
                        with self._lock:
                            if tid in self._threads:
                                self._threads[tid]["observed_at"] = time.time()
                                self._threads[tid]["owner_found"] = True
                        return
                    if tid in self._owners:
                        self._follow(tid, self._owners[tid], False)
                    self._states.pop(tid, None)
                    self._revisions.pop(tid, None)
                    self._owners[tid] = owner
                    self._follow(tid, owner, True)
                else:
                    self._owners.pop(tid, None)
                    self._states.pop(tid, None)
                    self._revisions.pop(tid, None)
                    with self._lock:
                        previous = self._threads.get(tid, {"thread_id": tid, "host_id": "local"})
                        self._threads[tid] = {**previous, "owner_found": False, "owner_checked_at": time.time()}
            return
        if message.get("type") != "broadcast":
            return
        params = message.get("params", {})
        tid = params.get("conversationId")
        if tid not in targets or params.get("hostId", "local") != "local":
            return
        if message.get("method") == "thread-read-state-changed":
            unread = params.get("hasUnreadTurn")
            if (tid in self._states and type(unread) is bool
                    and message.get("sourceClientId") == self._owners.get(tid)):
                self._states[tid]["hasUnreadTurn"] = unread
                with self._lock:
                    if tid in self._threads:
                        self._threads[tid]["unread"] = unread
            return
        if message.get("method") == "thread-archived":
            if message.get("sourceClientId") != self._owners.get(tid):
                return
            with self._lock:
                self._threads[tid] = {**self._threads.get(tid, {}), "thread_id": tid,
                                      "host_id": "local", "archived": True, "observed_at": time.time()}
            return
        if message.get("method") == "thread-unarchived":
            if message.get("sourceClientId") == self._owners.get(tid):
                with self._lock:
                    if tid in self._threads:
                        self._threads[tid]["archived"] = False
            return
        if message.get("method") != "thread-stream-state-changed":
            return
        if message.get("sourceClientId") != self._owners.get(tid):
            return
        change = params.get("change", {})
        revision = change.get("revision")
        if type(revision) is not int or revision < 0:
            self._resnapshot(tid)
            return
        if change.get("type") == "snapshot":
            source = change.get("conversationState", {})
            if source.get("id") != tid or source.get("hostId", "local") != "local":
                self._resnapshot(tid)
                return
            candidate = {k: copy.deepcopy(v) for k, v in source.items() if k in WATCH_FIELDS}
        elif change.get("type") == "patches":
            base = change.get("baseRevision")
            if type(base) is not int or base < 0 or revision <= base or tid not in self._states or base != self._revisions.get(tid):
                self._resnapshot(tid)
                return
            try:
                candidate = apply_metadata_patches(self._states[tid], change.get("patches", []))
            except (ValueError, KeyError, TypeError, IndexError):
                self._resnapshot(tid)
                return
        else:
            return
        if candidate.get("id") != tid or candidate.get("hostId", "local") != "local":
            self._resnapshot(tid)
            return
        try:
            normalized = normalize_metadata(tid, candidate, time.time())
        except (ValueError, TypeError):
            self._resnapshot(tid)
            return
        if normalized["parent_thread_id"] is not None:
            self._states.pop(tid, None)
            self._revisions.pop(tid, None)
            return  # Only root chats belong to the physical desk indicator.
        self._states[tid] = candidate
        self._revisions[tid] = revision
        with self._lock:
            if self._threads.get(tid, {}).get("archived"):
                normalized["archived"] = True
            self._threads[tid] = normalized


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--thread-id", action="append", required=True)
    parser.add_argument("--seconds", type=float, default=3)
    args = parser.parse_args()
    feed = DesktopRuntimeFeed()
    feed.set_targets(args.thread_id)
    try:
        time.sleep(max(0.1, min(args.seconds, 30)))
        print(json.dumps(feed.snapshot(), ensure_ascii=False, indent=2))
    finally:
        feed.close()
