"""One serial owner for independent work mapping and persistent attention."""
import argparse
import json
import os
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import sys
import time

from motor_bridge_base import CodexRolloutAdapter, serial_candidates
from attention_state import AttentionAdapter
from root_catalog import RootCatalog
from runtime_feed import DesktopRuntimeFeed
from codex_cards import read_colors
from card_details import describe_cards, lookup_threads
from state_reducer import RolloutSnapshot, RuntimeSnapshot, reduce_state, SPEED_RANK
from workbuddy_adapter import WorkBuddyAdapter
from dsh_adapter import DshAdapter
from qodercn_adapter import QoderCnSource
from claude_code_adapter import ClaudeCodeSource
from source_config import CHOICES, enabled_sources
from platform_support import acquire_lock, bridge_lock_path, is_windows
from serial_transport import PosixSerialTransport, open_transport, write_frame


def select_outputs(known_rollouts, snapshot, pending, now):
    """Fresh desktop runtime determines work; async cards independently light.

    A missing/stale desktop feed fails quiet and cannot revive a blocked task
    from an old task_started record. The pending cache itself is not cleared.
    """
    runtimes=[]
    for tid, entry in snapshot.get('threads', {}).items():
        if entry.get('parent_thread_id') is not None or entry.get('host_id') != 'local':
            continue
        observed=entry.get('observed_at', 0)
        status=entry.get('runtime_status')
        if entry.get('archived'):
            status={'type':'idle'}
        elif not entry.get('owner_found'):
            observed=entry.get('owner_checked_at', 0)
            status={'type':'idle'}
        elif isinstance(status,dict) and status.get('type') in ('notLoaded','systemError'):
            # Neither state indicates ongoing execution. This does not resolve
            # a question card; explicit answer/cancellation/closure does that.
            status={'type':'idle'}
        runtimes.append(RuntimeSnapshot.from_status(tid,status,observed,is_root=tid in known_rollouts))
    heartbeat=snapshot.get('last_message_at')
    healthy=(snapshot.get('connected') and isinstance(heartbeat,(int,float))
             and -2 <= now-heartbeat < 6)
    if not healthy:
        # No IPC health: do not misrepresent the computer as still working.
        return reduce_state([],[],[],now=now,fallback_policy='stop'), False
    state=reduce_state(known_rollouts.values(),runtimes,pending,now=now,
                       runtime_ttl=6,fallback_policy='stop')
    return state, True


def log(message):
    print(time.strftime('%Y-%m-%d %H:%M:%S'), message, flush=True)


class Flower:
    def __init__(self, port='auto'):
        self.port=port; self.transport=None; self.path=None
        self.last_probe=-100; self.last_send=-100; self.last_state=None
        self.automatic = port == "auto"
        self.rejected_nodes = {}
        self.buffer=b''
        self.last_device_line=None
        self.capabilities=[]

    @property
    def fd(self):
        # Retain the connection marker used by FlowerGroup and older callers.
        return self.transport.handle if self.transport is not None else None

    @fd.setter
    def fd(self, value):
        self.transport=PosixSerialTransport(value) if value is not None else None

    def close(self):
        if self.transport is not None:
            try: self.transport.close()
            except OSError: pass
        self.transport=None; self.path=None; self.last_state=None; self.buffer=b''
        self.capabilities=[]

    def connect(self):
        if self.fd is not None:
            return True
        now=time.monotonic()
        if now-self.last_probe<2:
            return False
        self.last_probe=now
        for path in serial_candidates() if self.port=='auto' else [self.port]:
            transport=None
            try:
                node = None
                if self.automatic and sys.platform == 'darwin':
                    stat = os.stat(path)
                    node = (stat.st_dev, stat.st_ino)
                    if self.rejected_nodes.get(path) == node:
                        continue
                transport=open_transport(path)
                write_frame(transport,b'DEVICE INFO\nPING\n')
                data=b''; deadline=time.monotonic()+1.2
                while time.monotonic()<deadline:
                    chunk=transport.read(4096,.1)
                    if chunk:
                        data=(data+chunk)[-4096:]
                        if b'FLOWER_COMBINED_V1 PWM=OK ' in data:
                            self.transport=transport; self.path=path; self.last_send=-100
                            self.last_state=None
                            self.capabilities=['motor','attention']
                            if b'FLOWER_COLOR_V1' in data.splitlines():
                                self.capabilities.append('color')
                            if b'FLOWER_STEADY_GREEN_V1' in data.splitlines():
                                self.capabilities.append('steady_green')
                            log('Connected integrated flower: '+path)
                            return True
                if node is not None:
                    # A fresh macOS device node or a detected unplug permits a new probe.
                    self.rejected_nodes[path] = node
                    log('Skipping unrecognized USB device until reconnect: '+path)
                elif b'PONG' in data:
                    self.transport=transport; self.path=path; self.capabilities=['motor']
                    self.last_state=None; self.last_send=-100
                    log('Connected legacy motor-only flower: '+path)
                    return True
            except (OSError,subprocess.SubprocessError):
                pass
            if transport is not None:
                try: transport.close()
                except OSError: pass
        return False

    def drain(self):
        # Nonblocking and bounded: no serial response should stall heartbeats.
        for _ in range(4):
            chunk=self.transport.read(4096,0)
            if not chunk: break
            self.buffer+=chunk
            lines=self.buffer.split(b'\n');self.buffer=lines.pop()[-4096:]
            for line in lines:
                value=line.decode(errors='replace').strip()
                if value and value != self.last_device_line:
                    log(f'DEVICE [{self.path}]: '+value)
                    self.last_device_line=value

    def send(self, motor, light):
        if motor not in ('STOP','RUN LOW','RUN MEDIUM','RUN HIGH','RUN XHIGH','RUN ULTRA'):
            raise ValueError('Invalid motor state')
        if not self.connect(): return False
        try:
            if self.capabilities == ['motor']:
                # Report an incompatible board to setup without attempting light
                # commands or starting motion on an unverified protocol.
                if time.monotonic()-self.last_send>=1.5:
                    write_frame(self.transport,b'STOP\n');self.last_send=time.monotonic()
                self.drain()
                return False
            if isinstance(light, str) and light not in ('RED', 'YELLOW', 'BLUE', 'GREEN', 'DONE A', 'DONE B'):
                raise ValueError('Invalid attention color')
            if light == 'GREEN' and 'steady_green' in self.capabilities:
                lamp = 'STEADY GREEN'
            elif isinstance(light, str) and 'color' in self.capabilities:
                lamp = 'ON' if light == 'GREEN' else light
            elif isinstance(light, str) and (light == 'GREEN' or light.startswith('DONE')):
                lamp = 'OFF'
            else:
                lamp = 'ON' if light else 'OFF'
            now=time.monotonic(); state=(motor,lamp)
            if state!=self.last_state or now-self.last_send>=1.5:
                data=(motor+'\nATTENTION '+lamp+'\n').encode()
                write_frame(self.transport,data)
                if state!=self.last_state:
                    log(f'SENT [{self.path}] {motor}; LIGHT={lamp}')
                self.last_send=now; self.last_state=state
            self.drain()
            return True
        except OSError as exc:
            log(f'Disconnected {self.path}: {exc}')
            self.close()
            return False

    def stop(self):
        if self.fd is not None:
            try: write_frame(self.transport,b'STOP\nATTENTION OFF\n')
            except OSError: pass
        self.close()


class FlowerGroup:
    """Broadcast work and attention to all flowers through one serial owner."""
    def __init__(self, port='auto'):
        self.port=port
        self.flowers={}

    def send(self, motor, light):
        paths=serial_candidates() if self.port=='auto' else [self.port]
        for path in list(self.flowers):
            if path not in paths:
                log('Disconnected flower: '+path)
                self.flowers.pop(path).close()
        for path in paths:
            if path not in self.flowers:
                self.flowers[path]=Flower(path)
                self.flowers[path].automatic = self.port == "auto"

        # Keep connected boards' motor/light heartbeats ahead of discovery.
        # Probe only one port per cycle, fairly, so absent or unrelated USB
        # devices cannot hold up every connected flower.
        sent=False
        for flower in self.flowers.values():
            if flower.fd is not None:
                sent=flower.send(motor,light) or sent
        now=time.monotonic()
        pending=[flower for flower in self.flowers.values()
                 if flower.fd is None and now-flower.last_probe>=2]
        if pending:
            flower=min(pending,key=lambda item:item.last_probe)
            sent=flower.send(motor,light) or sent
        return sent

    def status(self):
        devices=[{'port':flower.path,'capabilities':flower.capabilities,
                  'last_device_line':flower.last_device_line}
                 for flower in self.flowers.values() if flower.fd is not None]
        # Retain the first connected board's fields for existing installers.
        # Never combine capabilities from different boards into a fictional one.
        first=devices[0] if devices else {}
        return {'device_connected':bool(devices),'device_count':len(devices),
                'device_port':first.get('port'),
                'device_capabilities':first.get('capabilities',[]),
                'last_device_line':first.get('last_device_line'),
                'devices':devices}

    def stop(self):
        for flower in self.flowers.values():
            flower.stop()
        self.flowers.clear()


def reduce_desktop_cards(confirmed, colors, pending, now):
    waits = [RuntimeSnapshot(tid, 'active', now,
                             ('waitingOnApproval' if color == 'RED' else 'waitingOnUserInput',),
                             is_root=True)
             for tid, color in colors.items()]
    return reduce_state(confirmed, waits, pending, now=now, fallback_policy='rollout')


def mac_desktop_activity(root, files, pending, now, colors, writers=None):
    """Confirm a live turn using the desktop list or its actual writer process."""
    from contextlib import closing
    import fcntl
    import struct

    profile = Path.home() / 'Library/Application Support/Codex'
    home = root.parent
    def reader(path):
        return closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.04))

    try:
        pid = int(os.readlink(profile / 'SingletonLock').rsplit('-', 1)[1])
        if pid <= 1:
            return None
        os.kill(pid, 0)
        try:
            with reader(home / 'sqlite/codex.db') as db:
                active = dict(db.execute(
                    'SELECT thread_id, MAX(observed_at_ms) FROM active_chat_turns '
                    'WHERE profile=? GROUP BY thread_id', (str(profile),)))
        except sqlite3.Error:
            active = {}
        confirmed = []
        with reader(home / 'thread_history_1.sqlite') as history:
            for entry in files.values():
                task = entry.state
                tid = task.session_id
                if not task.active or not task.turn_id:
                    continue
                row = history.execute(
                    'SELECT turn_id, status FROM thread_turns WHERE thread_id=? '
                    'ORDER BY rollout_ordinal DESC LIMIT 1', (tid,)).fetchone()
                if row != (task.turn_id, 'inProgress'):
                    continue
                # Darwin F_GETLK observes a conflicting lock without taking one.
                query = struct.pack('qqihh', 0, 0, 0, fcntl.F_WRLCK, 0)
                try:
                    with (home / 'thread-writer-locks' / (tid + '.lock')).open('rb') as f:
                        reply = fcntl.fcntl(f, fcntl.F_GETLK, query)
                except FileNotFoundError:
                    continue
                _, _, writer_pid, lock_type, _ = struct.unpack('qqihh', reply)
                if lock_type != fcntl.F_WRLCK:
                    continue
                listed = tid in active and active[tid] // 1000 >= int(task.started_at)
                if not listed and not (writers and writers.matches(pid, writer_pid)):
                    continue
                confirmed.append(RolloutSnapshot(tid, True, task.effort, entry.mtime, task.started_at))
        return reduce_desktop_cards(confirmed, colors, pending, now)
    except (OSError, ValueError, IndexError, sqlite3.Error):
        return None


class CodexSource:
    def __init__(self, root, cache, endpoint=None):
        self.root=Path(root)
        self.motor=CodexRolloutAdapter(root)
        self.attention=AttentionAdapter(root,state_path=cache)
        self.catalog=RootCatalog(root)
        self.feed=DesktopRuntimeFeed(socket_path=endpoint,refresh_seconds=2)
        self.known={}
        self.working_since = {}
        self.last_poll_at = 0
        self.card_labels = {}
        self.next_label_read = 0
        if sys.platform == 'darwin':
            from mac_desktop_signals import DesktopApprovals, DesktopWriters
            self.desktop_writers = DesktopWriters()
            self.desktop_approvals = DesktopApprovals(Path.home() / 'Library/Logs/com.openai.codex')
        self.completion_light = CompletionLight(self.root.parent / 'state_5.sqlite')

    def poll(self, now):
        self.motor.poll(); self.attention.poll(); self.catalog.poll()
        for tid in self.catalog.ids:
            self.known.setdefault(tid,RolloutSnapshot(tid,False,None,0))
        for entry in self.motor.files.values():
            s=entry.state
            self.known[s.session_id]=RolloutSnapshot(s.session_id,s.active,s.effort,entry.mtime,s.started_at)
        self.feed.set_targets(self.known)
        snapshot=self.feed.snapshot()
        for tid,entry in snapshot.get('threads',{}).items():
            if entry.get('archived') and any(k[0]==tid for k in self.attention.pending):
                self.attention.close_chat(tid,now)
        if sys.platform == 'darwin':
            ids = {key[0] for key in self.attention.pending}
            if ids != self.card_labels.keys() or time.monotonic() >= self.next_label_read:
                self.card_labels = lookup_threads(self.root.parent, ids)
                self.next_label_read = time.monotonic() + 3
                for tid, fields in self.card_labels.items():
                    if fields.get('archived') == 1:
                        self.attention.close_chat(tid, now)
        cards_live, card_colors = False, {}
        if sys.platform == 'darwin':
            default_dir = Path.home() / 'Library/Application Support/RotatingFlower/codex-card-state'
            card_dir = Path(os.environ.get('FLOWER_CARD_DIR', default_dir))
            cards_live, card_colors = read_colors(card_dir, self.catalog.ids, now)
            active_turns = {entry.state.session_id: entry.state.turn_id for entry in self.motor.files.values()
                            if entry.state.active}
            observed = self.desktop_approvals.poll(active_turns, now)
            cards_live = cards_live or bool(self.desktop_approvals.debug_owners) or bool(observed)
            card_colors.update(observed)
        # On older desktops, request metadata can disambiguate a generic
        # waitingOnApproval status even when native IPC is also connected.
        if card_colors and snapshot.get('connected'):
            for tid, color in list(card_colors.items()):
                entry = snapshot['threads'].get(tid, {})
                if entry.get('archived'):
                    del card_colors[tid]
                    continue
                flag = 'waitingOnApproval' if color == 'RED' else 'waitingOnUserInput'
                snapshot['threads'][tid] = {**entry, 'host_id':'local', 'owner_found':True,
                                            'observed_at':now, 'runtime_status':{
                                                'type':'active', 'activeFlags':[flag]}}
        selected,healthy=select_outputs(self.known,snapshot,self.attention.pending,now)
        readiness,detail,error=codex_readiness(self.root,snapshot,healthy,bool(self.known))
        runtime_source = 'desktop_ipc'
        if sys.platform == 'darwin' and readiness == 'not_running':
            activity = mac_desktop_activity(self.root, self.motor.files, self.attention.pending, now, card_colors, self.desktop_writers)
            if activity is not None:
                selected, healthy, readiness = activity, True, 'ready'
                runtime_source = 'mac_active_chat_turns'
                detail = '桌面活动任务兼容模式；同步审批和阻塞等待状态不可见。'
                if cards_live:
                    runtime_source = 'mac_active_chat_turns+server_requests'
                    detail = '桌面活动任务与实时请求联动。'
        local_cards = []
        if sys.platform == 'darwin':
            local_cards = describe_cards(self.attention.pending_metadata(), self.card_labels)
            if local_cards and not healthy:
                # Rollout-backed cards stay actionable while desktop work and live waits are unknown.
                selected = reduce_state([], [], self.attention.pending, now=now)
        # A fresh runtime and a live rollout identify the same running chat.
        # When an existing turn resumes from a wait, begin a new overlap window.
        running = {}
        for tid in selected.working_threads:
            turn = self.known.get(tid)
            if turn is not None and turn.active and turn.started_at > 0:
                since = self.working_since.get(tid)
                if since is None:
                    since = turn.started_at if turn.started_at >= self.last_poll_at else now
                running[tid] = max(since, turn.started_at)
        self.working_since = running
        self.last_poll_at = now
        green = self.completion_light.update(running, self.attention.finished_turns,
                                             snapshot.get('threads', {}) if healthy else {}, now,
                                             healthy=bool(healthy and readiness=='ready'))
        color = codex_wait_color(selected, snapshot, self.attention.pending, card_colors)
        diagnostics = {}
        if sys.platform == 'darwin':
            owners = [card for card in local_cards if card['color'] == color]
            reasons = [f"{card['project'] or '未知项目'} / {card['title'] or card['session_id']} · 第{card['index'] + 1}题"
                       for card in owners]
            for tid in selected.waiting_threads:
                if color in live_wait_colors(tid, snapshot, card_colors):
                    reasons.append(f"实时等待 · {tid}")
            diagnostics = {'pending_cards': local_cards, 'light_reason': '；'.join(reasons) or
                           ('并发完成未读' if green else None),
                           'local_card_light': bool(local_cards),
                           'approval_visible': bool(healthy and (runtime_source == 'desktop_ipc' or cards_live))}
        return {**diagnostics, 'healthy':bool(healthy and readiness=='ready'),'error':error,
                'readiness':readiness,'detail':detail,'runtime_source':runtime_source,
                'motor':selected.motor_command,'light':selected.light,
                'wait_color':color,
                'completions':self.attention.completions,
                'finished_turns':self.attention.finished_turns,
                'unread_completion':green,
                'working_since':running,
                'working_threads':list(selected.working_threads),
                'waiting_threads':list(selected.waiting_threads),
                'pending_questions':selected.pending_question_count}

    def close(self):
        self.motor.close(); self.attention.close(); self.feed.close()


def codex_readiness(root, snapshot, healthy, has_chats):
    """Separate normal first-use/offline states from broken source access."""
    error=snapshot.get('error')
    offline={'not_started','FileNotFoundError','ConnectionRefusedError','EOFError',
             'ConnectionResetError','ConnectionAbortedError','BrokenPipeError'}
    if error and error not in offline:
        return 'error',None,error
    try:
        root.stat()
    except FileNotFoundError:
        return 'not_initialized','打开并登录 Codex，开始一次任务后会自动联动。',None
    if not root.is_dir():
        return 'error',None,'Codex task path is not a directory'
    if healthy:
        return 'ready',None,None
    if error in offline:
        return 'not_running','打开 Codex 后会自动联动，无需重新安装。',None
    if snapshot.get('connected') and not has_chats:
        return 'not_initialized','在 Codex 开始一次任务后会自动联动。',None
    return 'error',None,error or 'Codex live task connection is not responding'


class RecoveringSource:
    """Isolate source startup failures as well as later disconnections."""
    def __init__(self, factory):
        self.factory=factory; self.instance=None; self.retry_at=0; self.error=None

    def poll(self, now):
        if self.instance is None and now>=self.retry_at:
            try:
                self.instance=self.factory();self.error=None
            except (OSError,ValueError,KeyError,TypeError) as exc:
                self.error='Source initialization failed: '+type(exc).__name__
                self.retry_at=now+5
        if self.instance is None:
            return {'healthy':False,'error':self.error,'readiness':'error','motor':'STOP','light':False,
                    'working_threads':[],'waiting_threads':[],'pending_questions':0}
        return self.instance.poll(now)

    def close(self):
        if self.instance is not None:self.instance.close()


def live_wait_colors(tid, snapshot, card_colors):
    if card_colors and tid in card_colors:
        return {card_colors[tid]}
    entry = snapshot['threads'][tid]
    if 'waitingOnApproval' in entry['runtime_status']['activeFlags']:
        return {'RED'}
    colors = {'BLUE' if req['has_options'] else 'YELLOW'
              for req in entry.get('requests', []) if 'has_options' in req}
    return colors or {'YELLOW'}


def codex_wait_color(selected, snapshot, pending, card_colors=None):
    if not selected.light:
        return None
    colors = {'BLUE' if card.has_options else 'YELLOW' for card in pending.values()}
    for tid in selected.waiting_threads:
        colors.update(live_wait_colors(tid, snapshot, card_colors))
    return next((color for color in ('RED', 'YELLOW', 'BLUE') if color in colors), 'YELLOW')


class CompletionLight:
    """Track completed Codex turns during continuous, overlapping work."""
    def __init__(self, receipt_file=None):
        self.receipt_file = receipt_file
        self.pending = {}  # chat -> (turn id, finish time)
        self.confirmed = set()  # candidate chats the desktop reported as unread
        self.ui_unread = set()
        self.previous_workers = set()

    def receipts(self):
        if not self.pending or self.receipt_file is None:
            return {}
        # Read only the receipt for each candidate. A prior turn's receipt
        # cannot acknowledge a result that has just completed.
        try:
            db = sqlite3.connect(self.receipt_file.resolve().as_uri() + '?mode=ro',
                                 uri=True, timeout=0.03)
            try:
                rows = {}
                for tid, (turn, _) in self.pending.items():
                    row = db.execute('SELECT first_unread_turn FROM thread_read_receipts '
                                     'WHERE thread_id=? AND last_published_turn=?', (tid, turn)).fetchone()
                    if row is not None:
                        rows[tid] = row[0] is not None
                return rows
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            return {}

    def update(self, running, finishes, threads, now, *, healthy=True):
        if not healthy:
            # Suspend output on feed loss. On recovery, verify the same work
            # is still running before allowing any outstanding reminder.
            return False
        workers = set(running.items())
        if not workers.intersection(self.previous_workers):
            self.pending.clear()
            self.confirmed.clear()
            self.ui_unread.clear()
        self.previous_workers = workers
        for tid, turn, stamp in finishes:
            if any(peer != tid and since <= stamp for peer, since in workers):
                self.pending[tid] = (turn, stamp)
                self.confirmed.discard(tid)
                self.ui_unread.discard(tid)

        receipts = self.receipts()
        for tid, (_, stamp) in list(self.pending.items()):
            entry = threads.get(tid, {})
            current = (entry.get('owner_found') and entry.get('host_id') == 'local'
                       and entry.get('parent_thread_id') is None
                       and -2 <= now - entry.get('observed_at', 0) < 6)
            unread = entry.get('unread') if current else None
            if unread is True:
                self.ui_unread.add(tid)
            if (entry.get('archived') or (tid in running and running[tid] > stamp)
                    or (unread is False and tid in self.ui_unread)):
                dismiss = True
            elif tid in receipts:
                # The acknowledged turn ID fences startup/propagation races.
                dismiss = not receipts[tid]
                if not dismiss:
                    self.confirmed.add(tid)
            elif unread is True:
                self.confirmed.add(tid)
                dismiss = False
            else:
                # A false snapshot just before completion can arrive before
                # the new unread flag. Keep it dark while the UI catches up.
                dismiss = unread is False and (tid in self.confirmed or now - stamp >= 6)
            if dismiss:
                del self.pending[tid]
                self.confirmed.discard(tid)
                self.ui_unread.discard(tid)
        return bool(self.confirmed)


def select_lamp(sources, waiting):
    codex = sources.get('codex', {})
    if waiting:
        colors = {s.get('wait_color') for s in sources.values() if s.get('healthy')}
        if codex.get('local_card_light'):
            colors.add(codex['wait_color'])
        for color in ('RED', 'YELLOW', 'BLUE'):
            if color in colors:
                return color
        if any(s.get('healthy') and s.get('light') and not s.get('wait_color') for s in sources.values()):
            return True
        return 'GREEN' if 'GREEN' in colors else True
    if codex.get('healthy') and codex.get('unread_completion'):
        return 'GREEN'
    if (any(s.get('healthy') and s.get('motor', 'STOP') != 'STOP' for s in sources.values())
            and any(s.get('healthy') and s.get('unread_completion') for name,s in sources.items() if name != 'codex')):
        return 'GREEN'
    return False


def combine_sources(sources):
    # One source failing must never suppress another healthy source.
    healthy=[s for s in sources.values() if s.get('healthy')]
    commands=[s['motor'] for s in healthy if s['motor'].startswith('RUN ')]
    motor=max(commands,key=lambda c:SPEED_RANK[c.split()[1]]) if commands else 'STOP'
    waiting = any(s['light'] for s in healthy) or bool(sources.get('codex', {}).get('local_card_light'))
    return motor,waiting


def publish_status(path, status):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Dry-run and hardware processes may share the same destination.
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(status, indent=2) + '\n', encoding='utf-8')
    for delay in (0.02, 0.04):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            time.sleep(delay)
    tmp.replace(path)


def main(argv=None):
    if is_windows():
        for stream in (sys.stdout,sys.stderr):
            if hasattr(stream,'reconfigure'):
                stream.reconfigure(encoding='utf-8',errors='backslashreplace')
    parser=argparse.ArgumentParser()
    parser.add_argument('--sessions-root',type=Path,
                        default=Path(os.environ.get('CODEX_HOME',str(Path.home()/'.codex')))/'sessions')
    parser.add_argument('--workbuddy-root',type=Path,default=Path.home()/'.workbuddy')
    parser.add_argument('--qoder-root',type=Path,default=Path.home()/'.qoder-cn')
    parser.add_argument('--qoder-app-data',type=Path,default=None)
    parser.add_argument('--claude-root',type=Path,default=None)
    parser.add_argument('--source',choices=CHOICES,default='workbuddy')
    parser.add_argument('--port',default='auto',
                        help='Serial device, or auto for all connected flowers')
    parser.add_argument('--once',action='store_true')
    parser.add_argument('--dry-run',action='store_true',
                        help='Continuously read task state and write status without opening USB')
    parser.add_argument('--codex-endpoint',default=None,
                        help='Override the discovered desktop IPC endpoint')
    parser.add_argument('--stop-file',type=Path,
                        help='Exit cooperatively when this file exists')
    parser.add_argument('--manage-codex-log', action='store_true')
    parser.add_argument('--launch-id',default='')
    parser.add_argument('--attention-cache',type=Path,default=Path(__file__).with_name('attention-cache.json'))
    parser.add_argument('--status-file',type=Path,default=Path(__file__).with_name('status.json'))
    args=parser.parse_args(argv)
    lock=None
    if not args.once and not args.dry_run:
        lock=acquire_lock(bridge_lock_path())
    running=True
    def stop(*_):
        nonlocal running
        running=False
    previous_handlers={sig:signal.getsignal(sig) for sig in (signal.SIGTERM,signal.SIGINT)}
    signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
    sources={}
    login_log = None
    if (sys.platform == 'darwin' and args.manage_codex_log and not args.once and not args.dry_run
            and 'codex' in enabled_sources(args.source)):
        from mac_login_environment import configure
        try:
            login_log = configure(True)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            login_log = 'error'
            log(f'Codex 登录环境设置失败：{exc}')
    if 'codex' in enabled_sources(args.source):
        sources['codex']=RecoveringSource(lambda:CodexSource(
            args.sessions_root,None if args.once or args.dry_run else args.attention_cache,args.codex_endpoint))
    if 'workbuddy' in enabled_sources(args.source):
        sources['workbuddy']=RecoveringSource(lambda:WorkBuddyAdapter(args.workbuddy_root))
    if 'dsh' in enabled_sources(args.source):
        sources['dsh']=RecoveringSource(DshAdapter)
    if 'qodercn' in enabled_sources(args.source):
        sources['qodercn']=RecoveringSource(lambda:QoderCnSource(args.qoder_root,args.qoder_app_data))
    if 'claude' in enabled_sources(args.source):
        sources['claude']=RecoveringSource(lambda:ClaudeCodeSource(args.claude_root))
    flowers=FlowerGroup(args.port);previous=None;last_status=0
    status_error = None
    once_deadline=time.monotonic()+5
    try:
        while running:
            if args.stop_file and args.stop_file.exists():
                break
            now=time.time()
            snapshots={}
            for name,source in sources.items():
                try:
                    snapshots[name]=source.poll(now)
                except (OSError,ValueError,KeyError,TypeError) as exc:
                    snapshots[name]={'healthy':False,'error':type(exc).__name__,'readiness':'error',
                                     'motor':'STOP','light':False,'working_threads':[],
                                     'waiting_threads':[],'pending_questions':0}
            if login_log and 'codex' in snapshots:
                snapshots['codex']['login_log_setting'] = login_log
            command,waiting=combine_sources(snapshots)
            lamp=waiting if is_windows() else select_lamp(snapshots,waiting)
            light=bool(lamp)
            light_mode=lamp if isinstance(lamp,str) else ('ON' if lamp else 'OFF')
            # Chat labels belong in local diagnostics, outside the long-lived service log.
            logged = {name: {k: v for k, v in source.items() if k not in ('pending_cards', 'light_reason')}
                      for name, source in snapshots.items()}
            state=json.dumps(logged,sort_keys=True)
            if state!=previous:
                log(f'SOURCES {state}; motor={command}; light={light}')
                previous=state
            if args.once:
                if time.monotonic()>=once_deadline:
                    print(json.dumps({'motor':command,'light':light,'sources':snapshots}));return
            else:
                if not args.dry_run:
                    flowers.send(command,lamp)
                if now-last_status>=1:
                    status={'updated_at':now,'launch_id':args.launch_id,'source':args.source,
                            'sources':snapshots,'motor':command,'light':light,'light_mode':light_mode,'dry_run':args.dry_run,
                            **flowers.status()}
                    try:
                        publish_status(args.status_file, status)
                    except OSError as exc:
                        if str(exc) != status_error:
                            log(f'Status update delayed ({args.status_file}): {exc}')
                        status_error = str(exc)
                    else:
                        if status_error is not None:
                            log(f'Status updates resumed ({args.status_file})')
                        status_error = None
                    last_status=now
            time.sleep(.3)
    finally:
        if not args.once and not args.dry_run:
            flowers.stop()
        for source in sources.values():source.close()
        if lock:lock.close()
        for sig,handler in previous_handlers.items():signal.signal(sig,handler)
        log('Read-only status check ended' if args.once or args.dry_run else
            'Integrated bridge stopped; STOP and light OFF requested')

if __name__=='__main__':main()
