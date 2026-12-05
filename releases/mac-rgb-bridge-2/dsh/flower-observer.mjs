// Local metadata observer for DeepSeek Harness 0.2.1-rc.5.
// No network, credentials, message bodies, prompts or approval decisions.
import { mkdirSync, writeFileSync, renameSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, win32, posix } from 'node:path';
import { randomUUID } from 'node:crypto';

// The bridge treats a heartbeat older than 3s as "DSH is not running".
const TICK_MS = 500;
const HEARTBEAT_MS = 1000;
// One failed read is a blip; a persistent one means the runtime changed.
const FAILURE_LIMIT = 3;

// Same platform convention as integrated/platform_support.py.
export function observerDirectory({platform = process.platform, home = homedir(), env = process.env} = {}) {
  if (platform === 'win32') {
    return win32.join(env.LOCALAPPDATA || win32.join(home, 'AppData', 'Local'), 'RotatingFlower', 'dsh');
  }
  return posix.join(home, 'Library', 'Application Support', 'RotatingFlower', 'dsh');
}

function questionColor(items) {
  if (!Array.isArray(items) || !items.length) return null;
  return items.every(item => Array.isArray(item?.options) && item.options.length) ? 'BLUE' : 'YELLOW';
}

export function foldEvent(state, event) {
  if (event?.type === 'turn/start' || event?.type === 'turn/end') {
    state.colors?.clear(); state.questions.clear(); state.approvals.clear();
    return;
  }
  const d = event?.data;
  if (!d) return;
  if (event.type === 'tool/call' && d.name === 'ask_user_question') {
    state.questions.add(d.callId);
    let color = null;
    try {
      color = questionColor(JSON.parse(d.arguments).questions);
    } catch { /* Projection may still identify the question. */ }
    state.colors?.set(d.callId, color);
  } else if (event.type === 'tool/ptc-dispatch' && d.name === 'ask_user_question' && !d.isError) {
    state.colors?.set(d.subCallId, null);
  } else if (event.type === 'tool/result') {
    // Keep the color map's call IDs until the turn boundary. A timed result
    // releases the foreground wait while its original card remains answerable.
    state.questions.delete(d.message?.toolCallId);
  } else if (event.type === 'approval/asked') {
    state.approvals.add(d.id);
  } else if (event.type === 'approval/decided') {
    state.approvals.delete(d.id);
  }
}

export function agentMetadata(agent, projections, cursors) {
  const session = agent.session;
  const values = projections.snapshot(session, ['modelSelection', 'userQuestions']).values;
  const projected = values.userQuestions?.active ?? [];
  let state = cursors.get(session);
  if (!state || state.seq > session.seq) {
    // Only the current turn can own foreground waits. Bound startup work.
    let start = session.seq;
    const floor = projected.some(q => q.state === 'continued')
      ? session.firstLiveSeq ?? 0
      : Math.max(session.firstLiveSeq ?? 0, session.seq - 10000);
    while (start > floor) {
      const event = session.eventAt(--start);
      if (event?.type === 'turn/start' || event?.type === 'turn/end') break;
    }
    state = {seq: start, colors: new Map(), questions: new Set(), approvals: new Set()};
    cursors.set(session, state);
  }
  // Process incrementally; only event type and opaque call IDs are retained.
  while (state.seq < session.seq) {
    foldEvent(state, session.eventAt(state.seq));
    // A failed read must be retried; advancing first can lose an approval.
    state.seq += 1;
  }
  const selection = values.modelSelection?.lastUsed ?? agent.options ?? {};
  const running = agent.status === 'running';
  const active = projected.filter(q => q.state !== 'continued' || (running && state.colors.has(q.callId)));
  // Timed questions remain active as `continued` after the tool returns and
  // work resumes. They still light the flower, but only `open` questions can
  // restore a foreground wait missing from the bounded event replay.
  const blockingQuestions = running
    ? Math.max(state.questions.size, active.filter(question => question.state === 'open').length)
    : 0;
  const approvals = running ? state.approvals.size : 0;
  const questions = Math.max(blockingQuestions, active.length);
  const open = active.filter(q => q.state === 'open');
  const questionColors = open.map(q => questionColor(q.questions));
  for (const id of state.questions) {
    if (!open.some(q => q.callId === id)) questionColors.push(state.colors?.get(id));
  }
  const color = approvals ? 'RED' : blockingQuestions
    ? (questionColors.includes('BLUE') && questionColors.every(c => c === 'BLUE') ? 'BLUE' : 'YELLOW')
    : active.some(q => q.state === 'continued') ? 'GREEN' : null;
  return {
    color, id: String(agent.id), running,
    effort: typeof selection.reasoningEffort === 'string' ? selection.reasoningEffort : null,
    model: typeof selection.model === 'string' ? selection.model : null,
    blocking: blockingQuestions + approvals > 0, questions, approvals,
  };
}

// Each desktop window reports only the sessions visible in its focused main view.
export class CompletionAttention {
  pages = new Map();
  pending = new Set();

  expire(now) {
    for (const [key, view] of this.pages) {
      if (now - view.time > 90000) this.pages.delete(key);
    }
  }

  view(data, now = Date.now()) {
    this.expire(now);
    if (typeof data?.page !== 'string' || data.page.length > 80 || !Number.isSafeInteger(data.seq)
        || !Array.isArray(data.visible) || data.visible.length > 16
        || !data.visible.every(id => typeof id === 'string' && id.length <= 128)) return false;
    if (data.seq <= (this.pages.get(data.page)?.seq ?? 0)) return true;
    if (!this.pages.has(data.page) && this.pages.size >= 64) return false;
    this.pages.set(data.page, {seq: data.seq, time: now, visible: data.visible});
    for (const id of data.visible) this.pending.delete(id);
    return true;
  }

  turn(id, event, othersRunning, now = Date.now()) {
    if (event.type === 'turn/start') {
      this.pending.delete(id);
      return;
    }
    if (!othersRunning) this.pending.clear();
    this.expire(now);
    if (othersRunning && event.data?.reason?.kind === 'completed' && this.pages.size
        && ![...this.pages.values()].some(view => view.visible.includes(id))) this.pending.add(id);
  }

  snapshot(tasks) {
    this.expire(Date.now());
    if (!tasks.some(task => task.running)) this.pending.clear();
    for (const id of this.pending) {
      if (!tasks.some(task => task.id === id)) this.pending.delete(id);
    }
    return [...this.pending];
  }
}

export function createObserver(scope, options = {}) {
  const root = options.root ?? observerDirectory();
  const tick = options.tick ?? TICK_MS;
  const heartbeat = options.heartbeat ?? HEARTBEAT_MS;
  const limit = options.limit ?? FAILURE_LIMIT;
  const file = join(root, 'status.json');
  const instance = randomUUID();
  const temporary = join(root, `status.${instance}.tmp`);
  const cursors = new WeakMap();
  let disposed = false;
  let failures = 0;
  let lastGood = null;
  let lastBody = null;
  let lastWrite = 0;
  let timer = null;
  const write = (final = false) => {
    if (disposed && !final) return;
    try {
      let tasks = [], error = null;
      if (!final) {
        try {
          tasks = scope.agents.list().map(a => agentMetadata(a, scope.sessionProjections, cursors));
          failures = 0; lastGood = tasks;
        } catch {
          // Hold the last good snapshot through a blip instead of blinking the
          // flower; report only after the runtime stays unreadable.
          failures += 1;
          error = failures >= limit ? 'unsupported_task_metadata' : null;
          tasks = error ? [] : (lastGood ?? []);
        }
      }
      const connected = !final && error === null;
      const unread = final || error ? [] : options.completions?.snapshot(tasks) ?? [];
      const view_connected = !final && Boolean(options.completions?.pages.size);
      const body = JSON.stringify({schema: 1, instance, pid: process.pid, connected, error, tasks, unread, view_connected});
      const now = Date.now();
      // Only a changed snapshot is written immediately; an unchanged one still
      // refreshes updated_at once per heartbeat so the bridge can tell a quiet
      // DSH from a dead one.
      if (!final && body === lastBody && now - lastWrite < heartbeat) return;
      mkdirSync(root, {recursive: true, mode: 0o700});
      writeFileSync(temporary, JSON.stringify({schema: 1, instance, pid: process.pid,
        updated_at: now / 1000, connected, error, tasks, unread, view_connected}), {mode: 0o600});
      renameSync(temporary, file);
      lastBody = body; lastWrite = now;
    } catch { /* Observability must never disrupt DSH or change its decisions. */ }
  };
  const stop = () => {
    if (timer) clearInterval(timer);
    timer = null; disposed = true; write(true);
  };
  const start = () => {
    write();
    timer = setInterval(() => write(), tick);
    timer.unref?.();
    return stop;
  };
  return {file, write, start, stop};
}

// Compatibility entry point for integrations using the original workspace API.
export function startObserver(scope, root = observerDirectory()) {
  scope.effect(() => createObserver(scope, {root, limit: 1}).start(), 'rotating-flower metadata heartbeat');
}

export default function flowerObserver(ctx) {
  ctx.inject(['agents', 'sessionProjections'], (scope) => {
    const completions = new CompletionAttention();
    scope.inject(['connection'], (client) => {
      client.connection.fetch.register({
        path: '/api/rotating-flower-view',
        methods: ['POST'],
        requestBody: 'buffered',
        async fetch(request) {
          const data = await request.json().catch(() => null);
          return new Response(null, {status: completions.view(data) ? 204 : 400});
        },
      });
    });
    scope.on('session/event', (session, event) => {
      if (event.type !== 'turn/start' && event.type !== 'turn/end') return;
      const othersRunning = scope.agents.list().some(agent => agent.id !== session.id && agent.status === 'running');
      completions.turn(session.id, event, othersRunning);
    });
    scope.effect(() => createObserver(scope, {completions}).start(), 'rotating-flower metadata heartbeat');
  });
}
