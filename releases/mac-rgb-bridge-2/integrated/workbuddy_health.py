"""Read-only compatibility report. Does not start a motor or change app data."""
import argparse
import json
from pathlib import Path
import plistlib
import sqlite3
from workbuddy_adapter import WorkBuddyAdapter, local_sessions_query


def report(root):
    root = Path(root)
    version = None
    try:
        with Path('/Applications/WorkBuddy.app/Contents/Info.plist').open('rb') as f:
            version = plistlib.load(f).get('CFBundleShortVersionString')
    except (OSError, ValueError):
        pass
    result = {'app_version':version, 'bridge_profile':'workbuddy-worker-and-daemon-sdk-v2',
              'tested_mac_version':'5.12.3', 'version_changed':version not in (None,'5.12.3')}
    try:
        with sqlite3.connect((root/'workbuddy.db').resolve().as_uri()+'?mode=ro',uri=True) as c:
            result['schema_supported'] = bool(local_sessions_query(c))
            cols = {r[1] for r in c.execute('PRAGMA table_info(sessions)')}
            result['read_receipts_supported'] = 'unread' in cols
    except (OSError, sqlite3.Error, ValueError):
        result['schema_supported'] = False
    state = WorkBuddyAdapter(root).poll()
    result['source'] = {k:state.get(k) for k in ('healthy','readiness','runtime_source','motor','wait_color','error','detail')}
    result['unverified_task_count'] = len(state.get('degraded_threads',[]))
    result['unknown_wait_count'] = sum(k=='unknown' for k in state.get('waiting_kinds',{}).values())
    result['next_step'] = ('升级后请实际测一次开始、结束和原生提问；版本变化本身不表示不兼容。'
                           if result['version_changed'] else '若不转，请在 WorkBuddy 任务运行时再执行本检查。')
    return result


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,default=Path.home()/'.workbuddy')
    print(json.dumps(report(parser.parse_args().root),ensure_ascii=False,indent=2))
