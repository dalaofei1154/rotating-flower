"""ZCode log observer tests: synthetic log files only, no real ZCode access."""
from datetime import datetime, timezone
import json
from pathlib import Path
import os
from unittest.mock import patch
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).parent))
from zcode_adapter import ZCodeSource, speed_for_effort


SESSION = 'sess_11111111-1111-4111-8111-111111111111'
OTHER = 'sess_22222222-2222-4222-8222-222222222222'
SUBAGENT = 'sess_subagent_agent_33333333-3333-4333-8333-333333333333'
TURN = 'turn_aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
TURN2 = 'turn_bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'


def stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def event(epoch, name, session=SESSION, turn=None, **extra):
    record = {'timestamp': stamp(epoch), 'event': name, 'sessionId': session}
    if turn is not None:
        record['turnId'] = turn
    record.update(extra)
    return record


class ZCodeAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='zcode adapter ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.logs = self.root / 'cli' / 'log'
        self.logs.mkdir(parents=True)
        self.db_dir = self.root / 'cli' / 'db'
        self.db_dir.mkdir(parents=True)
        self.now = time.time()
        self.log = self.logs / 'zcode-2026-12-14.jsonl'

    def append(self, *records, path=None):
        target = path or self.log
        with target.open('a', encoding='utf-8') as stream:
            for record in records:
                stream.write(json.dumps(record) + '\n')

    def write_model_selection(self, session, level, updated=None):
        database = sqlite3.connect(self.db_dir / 'db.sqlite')
        try:
            database.execute(
                'CREATE TABLE IF NOT EXISTS session_entry ('
                'id TEXT PRIMARY KEY, session_id TEXT, type TEXT, '
                'time_created INTEGER, time_updated INTEGER, data TEXT)')
            data = json.dumps({'modelSelection': {
                'providerId': 'p', 'modelId': 'm',
                'options': {'reasoningLevel': level}}})
            database.execute(
                'INSERT OR REPLACE INTO session_entry VALUES (?,?,?,?,?,?)',
                (session + ':model', session, 'runtime/model_selection',
                 updated or 0, updated or 0, data))
            database.commit()
        finally:
            database.close()

    def make_source(self, **kwargs):
        source = ZCodeSource(self.root, **kwargs)
        self.addCleanup(source.close)
        return source

    def test_turn_started_reports_working_with_effort_speed(self):
        self.write_model_selection(SESSION, 'max')
        self.append(event(self.now - 5, 'turn.started', turn=TURN),
                     event(self.now - 4, 'tool.call.started', turn=TURN))
        state = self.make_source().poll(self.now)
        self.assertTrue(state['healthy'])
        self.assertEqual(state['readiness'], 'ready')
        self.assertEqual(state['motor'], 'RUN ULTRA')
        self.assertEqual(state['working_threads'], [SESSION])

    def test_turn_completed_stops_motor(self):
        self.write_model_selection(SESSION, 'high')
        self.append(event(self.now - 5, 'turn.started', turn=TURN))
        source = self.make_source()
        self.assertEqual(source.poll(self.now - 4)['motor'], 'RUN HIGH')
        self.append(event(self.now - 1, 'turn.completed', turn=TURN))
        self.assertEqual(source.poll(self.now)['motor'], 'STOP')

    def test_turn_failed_stops_motor(self):
        self.append(event(self.now - 5, 'turn.started', turn=TURN))
        source = self.make_source()
        self.assertEqual(source.poll(self.now - 4)['motor'], 'RUN MEDIUM')
        self.append(event(self.now - 1, 'turn.failed', turn=TURN))
        self.assertEqual(source.poll(self.now)['motor'], 'STOP')

    def test_long_quiet_turn_stays_active_until_stale_window(self):
        # ZCode can stay silent during a long tool call; 10 minutes is within
        # the stale window, after it the turn expires.
        self.append(event(self.now - 700, 'turn.started', turn=TURN))
        source = self.make_source()
        self.assertEqual(source.poll(self.now)['motor'], 'RUN MEDIUM')
        source.close()
        expired = self.make_source(stale_seconds=600)
        self.assertEqual(expired.poll(self.now)['motor'], 'STOP')

    def test_subagent_turns_are_ignored(self):
        self.append(event(self.now - 5, 'turn.started', session=SUBAGENT, turn=TURN))
        state = self.make_source().poll(self.now)
        self.assertEqual(state['motor'], 'STOP')
        self.assertEqual(state['working_threads'], [])

    def test_unknown_effort_defaults_to_medium(self):
        self.append(event(self.now - 5, 'turn.started', turn=TURN))
        self.assertEqual(self.make_source().poll(self.now)['motor'], 'RUN MEDIUM')

    def test_effort_from_log_event_and_db_fallback(self):
        self.write_model_selection(SESSION, 'xhigh')
        self.append(event(self.now - 5, 'turn.started', turn=TURN),
                     event(self.now - 4, 'session.reasoning_effort.updated',
                           turn=None, context={'thoughtLevel': 'low'}))
        self.assertEqual(self.make_source().poll(self.now)['motor'], 'RUN LOW')

    def test_multiple_sessions_pick_highest_speed(self):
        self.write_model_selection(SESSION, 'low')
        self.write_model_selection(OTHER, 'high')
        self.append(event(self.now - 6, 'turn.started', turn=TURN),
                     event(self.now - 5, 'turn.started', session=OTHER, turn=TURN2))
        state = self.make_source().poll(self.now)
        self.assertEqual(state['motor'], 'RUN HIGH')
        self.assertEqual(sorted(state['working_threads']), sorted([SESSION, OTHER]))

    def test_missing_logs_is_not_initialized(self):
        state = self.make_source().poll(self.now)
        self.assertFalse(state['healthy'])
        self.assertEqual(state['readiness'], 'not_initialized')

    def test_incremental_read_only_processes_new_lines(self):
        self.append(event(self.now - 5, 'turn.started', turn=TURN))
        source = self.make_source()
        self.assertEqual(source.poll(self.now)['motor'], 'RUN MEDIUM')
        size = self.log.stat().st_size
        self.append(event(self.now - 1, 'turn.completed', turn=TURN))
        self.assertEqual(source.poll(self.now)['motor'], 'STOP')
        self.assertGreater(self.log.stat().st_size, size)

    def test_non_turn_events_are_not_mistaken_for_turns(self):
        self.append(event(self.now - 5, 'ttft.model.first_content', turn=TURN),
                     event(self.now - 4, 'tool.call.started', turn=TURN))
        self.assertEqual(self.make_source().poll(self.now)['motor'], 'STOP')

    def test_malformed_lines_are_ignored(self):
        with self.log.open('a', encoding='utf-8') as stream:
            stream.write('not json at all\n')
            stream.write('{"broken": \n')
        self.append(event(self.now - 5, 'turn.started', turn=TURN))
        self.assertEqual(self.make_source().poll(self.now)['motor'], 'RUN MEDIUM')

    def test_restart_after_midnight_does_not_revive_closed_turns(self):
        tomorrow = self.logs / 'zcode-2026-12-15.jsonl'
        self.append(event(self.now - 5, 'turn.started', turn=TURN),
                    event(self.now - 4, 'turn.started', session=OTHER, turn=TURN2))
        self.append(event(self.now - 2, 'turn.completed', turn=TURN),
                    event(self.now - 1, 'turn.failed', session=OTHER, turn=TURN2),
                    path=tomorrow)
        os.utime(self.log, (self.now - 4, self.now - 4))
        state = self.make_source().poll(self.now)
        self.assertEqual(state['motor'], 'STOP')
        self.assertEqual(state['working_threads'], [])

    def test_new_session_uses_its_speed_before_next_periodic_refresh(self):
        self.append(event(self.now, 'startup'))
        source = self.make_source()
        source.poll(self.now)
        self.write_model_selection(SESSION, 'max')
        self.append(event(self.now + 2, 'turn.started', turn=TURN))
        self.assertEqual(source.poll(self.now + 2)['motor'], 'RUN ULTRA')

    def test_unreadable_active_log_stops_and_recovers(self):
        self.append(event(self.now, 'turn.started', turn=TURN))
        source = self.make_source()
        self.assertEqual(source.poll(self.now)['motor'], 'RUN MEDIUM')
        self.append(event(self.now + 1, 'turn.completed', turn=TURN))
        with patch('zcode_adapter.open_read_shared', side_effect=PermissionError):
            state = source.poll(self.now + 1)
        self.assertEqual(state['readiness'], 'error')
        self.assertEqual(state['motor'], 'STOP')
        self.assertEqual(source.poll(self.now + 2)['motor'], 'STOP')

    def test_invalid_time_cannot_start_motor(self):
        self.append(dict(event(self.now, 'turn.started', turn=TURN), timestamp='?'),
                    event(self.now + 3600, 'turn.started', turn=TURN2))
        self.assertEqual(self.make_source().poll(self.now)['motor'], 'STOP')

    def test_speed_mapping(self):
        self.assertEqual(speed_for_effort('low'), 'LOW')
        self.assertEqual(speed_for_effort('max'), 'ULTRA')
        self.assertIsNone(speed_for_effort('unknown'))
        self.assertIsNone(speed_for_effort(None))


if __name__ == '__main__':
    unittest.main()
