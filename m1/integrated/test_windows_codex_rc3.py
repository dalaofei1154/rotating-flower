"""Regression cases for Windows Codex compatibility and per-result view receipts."""
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from app_tools_feed import AppToolsRuntimeFeed, PIPE_PREFIX
from attention_state import _root_id
from desktop_views import DesktopViews
from integrated_bridge import CompletionLight, select_lamp
from motor_bridge_base import is_root_meta
from runtime_feed import DesktopRuntimeFeed

A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
B = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
PEER = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'
START = datetime(2026, 11, 28, tzinfo=timezone.utc).timestamp()


def activation(tid, seconds, active=True):
    stamp = datetime.fromtimestamp(START + seconds, timezone.utc).isoformat().replace('+00:00', 'Z')
    return (f'{stamp} info [host-app-server-manager] thread_stream_view_activity_changed '
            f'active={str(active).lower()} conversationId={tid} historyAttached=true resumeState=resumed\n').encode()


class WindowsViewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / '2026/11/28/codex-desktop-instance-200-t0-i1-123456-0.log'
        self.log.parent.mkdir(parents=True)
        self.log.touch()
        self.light = CompletionLight(views=DesktopViews([self.root]))

    def append(self, data):
        with self.log.open('ab') as stream:
            stream.write(data)

    def poll(self, seconds, finishes=()):
        now = START + seconds
        threads = {tid: {'unread': True, 'owner_found': True, 'host_id': 'local',
                         'observed_at': now} for tid in (A, B)}
        return self.light.update({PEER: START}, [(tid,turn,START+t) for tid,turn,t in finishes],
                                 threads, now)

    def test_view_clears_even_under_blue_and_stale_unread_never_relatches(self):
        self.assertTrue(self.poll(3, [(A, 'one', 2)]))
        self.append(activation(A, 4))
        green = self.poll(5)
        state = {'codex': {'healthy': True, 'wait_color': 'BLUE', 'unread_completion': green}}
        self.assertEqual(select_lamp(state, True), 'BLUE')
        self.assertFalse(green)
        self.assertFalse(self.poll(20))
        self.assertEqual(self.light.last_view_clear['turn_id'], 'one')
        self.assertTrue(self.poll(21, [(A, 'two', 21)]))

    def test_only_positive_complete_post_finish_record_for_matching_chat_clears(self):
        self.append(activation(A, 1) + activation(B, 4, False) + b'other message ' + activation(A, 4))
        self.assertTrue(self.poll(5, [(A, 'first', 3), (B, 'second', 3)]))
        self.append(activation(B, 6)[:-1])
        self.assertTrue(self.poll(7))
        self.assertEqual(set(self.light.pending), {A, B})
        self.append(b'\n')
        self.assertTrue(self.poll(8))
        self.assertEqual(set(self.light.pending), {A})
        self.log.rename(self.log.with_suffix('.old'))
        self.log.write_bytes(activation(A, 9))
        self.assertFalse(self.poll(10))

    def test_missing_logs_and_other_chat_do_not_acknowledge(self):
        self.log.unlink()
        self.assertTrue(self.poll(3, [(A, 'one', 3)]))
        self.log.write_bytes(activation(B, 4))
        self.assertTrue(self.poll(20))

    def test_independent_roots_and_nested_agents(self):
        for extra, root in [({}, True), ({'parent_thread_id': B}, False),
                            ({'source': {'subagent': 'child'}}, False),
                            ({'source': {'guardian': {}}}, False)]:
            meta = {'type': 'session_meta', 'payload': {'id': A, 'thread_source': 'agent_created_thread', **extra}}
            self.assertEqual(is_root_meta(meta), root)
            self.assertEqual(_root_id(meta), A if root else None)


class DesktopPipe:
    """Frame the contributor's read-only operations like a desktop endpoint."""
    def __init__(self):
        self.requests = []
        self.responses = b''
        self.closed = False

    def sendall(self, data):
        length, = struct.unpack('<I', data[:4])
        assert length == len(data) - 4
        req = json.loads(data[4:])
        self.requests.append(req)
        args = req['params'].get('arguments', {})
        base = {'id': A, 'kind': 'codex', 'hostId': 'local', 'title': 'omitted title'}
        if req['method'] == 'tools/list':
            result = {'tools': [{'name': name} for name in ('read_thread','list_threads')]}
        else:
            if req['params']['tool'] == 'read_thread':
                assert args['includeTurns'] is False and args['includeOutputs'] is False
                value = {'thread': {**base, 'status': {'type': 'active', 'activeFlags': []}}}
            elif args.get('mode') == 'history':
                value = {'threads': [{**base, 'status': 'active'}]}
            else:
                value = {'threads': [], 'pinnedThreads': [{**base, 'isUnread': True}]}
            result = {'success': True, 'contentItems': [{'type': 'inputText', 'text': json.dumps(value)}]}
        raw = json.dumps({'jsonrpc':'2.0', 'id':req['id'], 'result':result}).encode()
        self.responses = struct.pack('<I', len(raw)) + raw

    def recv(self, _limit):
        data, self.responses = self.responses[:97], self.responses[97:]
        return data

    def shutdown(self):
        pass

    def close(self):
        self.closed = True


class WindowsFeedTests(unittest.TestCase):
    def test_default_missing_uses_read_only_fallback_and_closes(self):
        desktop = DesktopPipe()
        name = 'codex-app-tools-' + A
        with tempfile.TemporaryDirectory() as tmp, patch('runtime_feed.sys.platform', 'win32'), \
                patch('runtime_feed.open_transport', side_effect=FileNotFoundError), \
                patch('app_tools_feed.os.listdir', return_value=['unrelated', name]), \
                patch('app_tools_feed.WindowsPipe', return_value=desktop) as connect:
            feed = DesktopRuntimeFeed(sessions_root=Path(tmp)/'sessions', reconnect_seconds=.2)
            try:
                feed.set_targets([A])
                until = time.monotonic() + 5
                while A not in feed.snapshot()['threads'] and time.monotonic() < until:
                    time.sleep(.02)
                snapshot = feed.snapshot()
                self.assertEqual(snapshot['source'], 'codex_app_tools_pipe')
                self.assertTrue(snapshot['connected'])
                self.assertTrue(snapshot['threads'][A]['unread'])
                self.assertEqual(snapshot['threads'][A]['runtime_status'], {'type':'active','activeFlags':[]})
                self.assertNotIn('omitted title', repr(snapshot))
                self.assertEqual({r['params']['tool'] for r in desktop.requests if r['method']=='tools/call'},
                                 {'list_threads','read_thread'})
                connect.assert_called_once_with(PIPE_PREFIX + name)
            finally:
                feed.close()
            self.assertTrue(desktop.closed)

    def test_permission_denial_and_custom_endpoint_never_trigger_discovery(self):
        for path, error in [(None, PermissionError), (PIPE_PREFIX+'custom', FileNotFoundError)]:
            attempted = threading.Event()
            def fail(_path):
                attempted.set()
                raise error
            with patch('runtime_feed.sys.platform', 'win32'), patch('runtime_feed.open_transport', fail), \
                    patch('app_tools_feed.AppToolsRuntimeFeed') as discover:
                feed = DesktopRuntimeFeed(socket_path=path)
                try:
                    self.assertTrue(attempted.wait(2))
                finally:
                    feed.close()
                discover.assert_not_called()
