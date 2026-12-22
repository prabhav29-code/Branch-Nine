import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

import { agents, statusLabel } from '../frontend/js/agents.js';
import { api } from '../frontend/js/api.js';
import { restoreConversation } from '../frontend/js/conversation.js';
import { connectAgencyEvents } from '../frontend/js/events.js';
import { drawAgent } from '../frontend/js/agent-sprite.js';
import { AgentAnimationController, backendPose } from '../frontend/js/animation-controller.js';
import { MovementController, movementGeometry } from '../frontend/js/movement-controller.js';
import { formatFromMime, VoiceController } from '../frontend/js/voice.js';
import {
  renderAgentPanel, renderApprovalPanel, renderCreedThread, renderGmailPanel, renderNotifications,
} from '../frontend/js/panels.js';
import { initialStore, mergeEvents, mergeSnapshot, currentPhase, selectWorkflowId, tasksForWorkflow, workflowProgress } from '../frontend/js/store.js';

test('all eight office identities map to their existing backend roles', () => {
  assert.deepEqual(agents.map(agent => agent.id), [
    'ceo', 'planner', 'research', 'builder', 'data', 'content', 'qa', 'monitor',
  ]);
  assert.deepEqual(agents.map(agent => agent.name), [
    'Michael', 'Jim', 'Dwight', 'Ryan', 'Oscar', 'Pam', 'Angela', 'Creed',
  ]);
  assert.match(agents.find(agent => agent.id === 'research').role, /customer discovery/i);
});

test('agent detail shows configured and latest actual model routes', () => {
  const container = { innerHTML: '' };
  renderAgentPanel(container, 'research', [], [{
    task_id: 'research-task', assigned_agent: 'research',
    execution_records: [{
      agent: 'research', provider: 'openrouter', actual_provider: 'openrouter',
      model: 'google/gemma-4-26b-a4b-it:free', occurred_at: '2026-12-05T00:00:00Z',
      provider_attempts: [{ provider: 'openrouter', success: true }],
    }],
  }], [], { research: { provider: 'openrouter', model: 'google/gemma-4-26b-a4b-it:free' } });
  assert.match(container.innerHTML, /google\/gemma-4-26b-a4b-it:free/);
  assert.match(container.innerHTML, /openrouter/);
  assert.match(container.innerHTML, /Provider attempts/);
});

test('backend lifecycle states have readable labels', () => {
  for (const status of ['idle', 'queued', 'working', 'waiting', 'completed', 'failed', 'retrying']) {
    assert.notEqual(statusLabel(status), 'Unknown');
  }
  assert.equal(statusLabel('failed'), 'Failed');
});

test('backend agent event updates the visible state and duplicate events are ignored', () => {
  let store = initialStore();
  store = mergeSnapshot(store, { agents: [{ agent: 'research', status: 'queued', progress: 0 }] });
  const event = {
    event_id: 'evt-1', sequence: 17, event_type: 'agent_started', status: 'working',
    agent_id: 'research', task_id: 'task-1', workflow_id: 'workflow-1', message: 'Working on sources',
  };
  store = mergeEvents(store, [event]);
  assert.equal(store.agents[0].status, 'working');
  assert.equal(store.agents[0].current_task_id, 'task-1');
  assert.equal(store.agents[0].workflow_id, 'workflow-1');
  store = mergeEvents(store, [event]);
  assert.equal(store.events.length, 1);
});

test('a specialist failure event changes only that specialist state', () => {
  let store = initialStore();
  store = mergeSnapshot(store, { agents: [
    { agent: 'ceo', status: 'working' }, { agent: 'research', status: 'completed' },
    { agent: 'content', status: 'working' }, { agent: 'builder', status: 'idle' },
  ] });
  store = mergeEvents(store, [
    { event_id: 'failed-content', sequence: 31, event_type: 'agent_failed',
      agent_id: 'content', task_id: 'content-task', workflow_id: 'w1', status: 'failed' },
    { event_id: 'failed-workflow', sequence: 32, event_type: 'workflow_failed',
      task_id: 'root-task', workflow_id: 'w1', status: 'failed' },
    { event_id: 'ceo-idle', sequence: 33, event_type: 'agent_idle', agent_id: 'ceo',
      task_id: 'root-task', workflow_id: 'w1', status: 'idle' },
  ]);
  const states = new Map(store.agents.map(agent => [agent.agent, agent.status]));
  assert.equal(states.get('content'), 'failed');
  assert.equal(states.get('ceo'), 'idle');
  assert.equal(states.get('research'), 'completed');
  assert.equal(states.get('builder'), 'idle');
});

test('office state follows WORKING through RETRYING to recovered WORKING or FAILED', () => {
  let store = initialStore();
  store = mergeSnapshot(store, { agents: [
    { agent: 'ceo', status: 'idle' }, { agent: 'content', status: 'working' },
  ] });
  const event = (sequence, event_type, agent_id = 'content') => ({
    event_id: `retry-${sequence}`, sequence, event_type, agent_id,
    status: event_type === 'agent_retrying' ? 'retrying'
      : event_type === 'agent_failed' ? 'failed' : 'working',
    task_id: 'content-task', workflow_id: 'workflow-1',
  });
  store = mergeEvents(store, [event(1, 'agent_retrying'), event(2, 'agent_started')]);
  assert.equal(store.agents.find(agent => agent.agent === 'content').status, 'working');
  store = mergeEvents(store, [event(3, 'agent_retrying'), event(4, 'agent_failed')]);
  assert.equal(store.agents.find(agent => agent.agent === 'content').status, 'failed');
  assert.equal(store.agents.find(agent => agent.agent === 'ceo').status, 'idle');
});

test('workflow helpers use backend tasks and progress', () => {
  const tasks = [
    { workflow_id: 'w1', status: 'completed' },
    { workflow_id: 'w1', status: 'running' },
    { workflow_id: 'w2', status: 'failed' },
  ];
  assert.equal(tasksForWorkflow(tasks, 'w1').length, 2);
  assert.equal(workflowProgress({ progress: 68 }, tasks), 68);
  assert.equal(workflowProgress({}, tasks.slice(0, 2)), 50);
  assert.equal(currentPhase([{ event_type: 'agent_started', workflow_id: 'w1' }], 'w1'), 'agent started');
});

test('an active workflow from shared backend state outranks an older local selection', () => {
  const workflows = [
    { workflow_id: 'old-workflow', status: 'failed' },
    { workflow_id: 'phone-workflow', status: 'active' },
  ];
  assert.equal(selectWorkflowId(workflows, 'old-workflow'), 'phone-workflow');
  assert.equal(selectWorkflowId([workflows[0]], 'old-workflow'), 'old-workflow');
  assert.equal(selectWorkflowId(workflows), 'phone-workflow');
});

test('SSE reconnect updates connection and requests canonical state recovery', () => {
  const original = globalThis.EventSource;
  class FakeEventSource {
    static instance;
    constructor(url) { this.url = url; this.listeners = new Map(); FakeEventSource.instance = this; }
    addEventListener(name, callback) { this.listeners.set(name, callback); }
    close() { this.closed = true; }
  }
  globalThis.EventSource = FakeEventSource;
  const connections = [];
  let recoveries = 0;
  const close = connectAgencyEvents({
    onEvent() {}, onConnection: value => connections.push(value),
    onRecover: async () => { recoveries += 1; },
  });
  FakeEventSource.instance.onopen();
  FakeEventSource.instance.onerror();
  assert.equal(FakeEventSource.instance.url, '/events/stream');
  assert.ok(FakeEventSource.instance.listeners.has('task_progress'));
  assert.ok(FakeEventSource.instance.listeners.has('agent_idle'));
  assert.deepEqual(connections, ['connected', 'reconnecting']);
  assert.equal(recoveries, 1);
  close();
  assert.equal(FakeEventSource.instance.closed, true);
  globalThis.EventSource = original;
});

test('agent sprite draws a backend state without an external image asset', () => {
  let rectangles = 0;
  const context = {
    fillRect() { rectangles += 1; }, strokeRect() {}, fillText() {},
    measureText(text) { return { width: text.length * 6 }; },
  };
  const rendered = drawAgent(context, agents[2], { status: 'working', progress: 35 }, false, 700);
  assert.equal(rendered.status, 'working');
  assert.ok(rectangles > 10);
});

test('backend lifecycle and task role determine the work animation', () => {
  assert.equal(backendPose({ agent: 'planner', status: 'working' }, {}), 'PLANNING');
  assert.equal(backendPose({ agent: 'research', status: 'working' }, {}), 'RESEARCHING');
  assert.equal(backendPose({ agent: 'qa', status: 'working' }, {}), 'REVIEWING');
  assert.equal(backendPose({ agent: 'builder', status: 'working' }, {}), 'TYPING');
  assert.equal(backendPose({ agent: 'builder', status: 'failed' }, {}), 'FAILED');
  assert.equal(backendPose({ agent: 'ceo', status: 'idle' }, {}), 'IDLE');
});

test('movement follows waypoint path continuously and serializes handoffs', () => {
  const controller = new MovementController({ durationMs: 1000 });
  assert.equal(controller.enqueue({ key: 'one', sourceId: 'research', targetId: 'builder' }), true);
  assert.equal(controller.enqueue({ key: 'two', sourceId: 'builder', targetId: 'qa' }), true);
  assert.equal(controller.enqueue({ key: 'one', sourceId: 'research', targetId: 'builder' }), false);
  controller.frame(100, [{ agent: 'research', status: 'completed' }]);
  const start = controller.frame(300, [{ agent: 'research', status: 'completed' }]);
  const middle = controller.frame(750, [{ agent: 'research', status: 'completed' }]);
  assert.ok(start.document.visible);
  assert.ok(middle.document.visible);
  assert.notDeepEqual(middle.document, start.document);
  assert.notDeepEqual(middle.visualByAgent.get('research').position,
    start.visualByAgent.get('research').position);
  assert.equal(controller.active.key, 'one');
  controller.frame(1200, [{ agent: 'research', status: 'completed' }]);
  controller.frame(1300, [{ agent: 'research', status: 'completed' }]);
  assert.equal(controller.active.key, 'two');
  const point = movementGeometry.pointOnPath(movementGeometry.routeBetween(
    movementGeometry.centerFor('research'), movementGeometry.centerFor('builder'),
  ), 0.5);
  assert.ok(point.x > 0 && point.x < 960 && point.y > 0 && point.y < 640);
});

test('only planned tasks and actual dependencies trigger agent handoffs', () => {
  const controller = new AgentAnimationController();
  const root = {
    task_id: 'root', workflow_id: 'root', task_type: 'general',
    agent_results: [{ agent: 'planner', output: { plan: { steps: [
      { step_id: 'research-step' }, { step_id: 'independent-step' },
    ] } } }],
  };
  const research = {
    task_id: 'research-task', workflow_id: 'root', workflow_position: 'research-step',
    assigned_agent: 'research', task_type: 'research', depends_on: [], status: 'assigned',
  };
  const independent = {
    task_id: 'independent-task', workflow_id: 'root', workflow_position: 'independent-step',
    assigned_agent: 'content', task_type: 'content', depends_on: [], status: 'assigned',
  };
  const coding = {
    task_id: 'coding-task', workflow_id: 'root', workflow_position: 'coding-step',
    assigned_agent: 'builder', task_type: 'coding', depends_on: ['research-task'], status: 'assigned',
  };
  controller.reconcile([
    { agent: 'ceo', status: 'working' }, { agent: 'planner', status: 'completed' },
    { agent: 'research', status: 'queued' }, { agent: 'content', status: 'queued' },
  ], [root, research, independent, coding], true);
  controller.handleEvent({ event_id: 'q1', event_type: 'agent_queued', task_id: 'research-task',
    workflow_id: 'root', agent_id: 'research' });
  controller.handleEvent({ event_id: 'q2', event_type: 'agent_queued', task_id: 'independent-task',
    workflow_id: 'root', agent_id: 'content' });
  assert.deepEqual(controller.movement.queue.map(item => item.key), ['plan:research-task', 'plan:independent-task']);
  assert.equal(controller.frame(performance.now()).visualByAgent.get('research').mode, 'RECEIVING');
  controller.handleEvent({ event_id: 'done1', event_type: 'agent_completed', task_id: 'research-task',
    workflow_id: 'root', agent_id: 'research' });
  assert.ok(controller.movement.queue.some(item => item.key === 'dependency:research-task:coding-task'));
  assert.ok(!controller.movement.queue.some(item => item.key.includes('independent-task') && item.key.startsWith('dependency:')));
});

test('parallel backend work animates multiple agents without moving unrelated agents', () => {
  const controller = new AgentAnimationController();
  controller.reconcile([
    { agent: 'research', status: 'working' }, { agent: 'builder', status: 'working' },
    { agent: 'content', status: 'idle' },
  ], [], true);
  const frame = controller.frame(performance.now()).visualByAgent;
  assert.equal(frame.get('research').mode, 'RESEARCHING');
  assert.equal(frame.get('builder').mode, 'TYPING');
  assert.equal(frame.get('content').mode, 'IDLE');
  assert.equal(frame.get('content').position, null);
});

test('QA, final result, retries and disconnect use real workflow events', () => {
  const controller = new AgentAnimationController();
  const tasks = [
    { task_id: 'root', workflow_id: 'root', task_type: 'general', agent_results: [] },
    { task_id: 'specialist', workflow_id: 'root', assigned_agent: 'research', task_type: 'research', status: 'completed', result: { summary: 'evidence' } },
    { task_id: 'qa-task', workflow_id: 'root', assigned_agent: 'qa', task_type: 'qa', status: 'running' },
  ];
  controller.reconcile([{ agent: 'qa', status: 'working' }, { agent: 'research', status: 'completed' }], tasks, true);
  controller.handleEvent({ event_id: 'qa-start', event_type: 'qa_started', task_id: 'qa-task', workflow_id: 'root' });
  assert.ok(controller.movement.queue.some(item => item.key === 'qa-review:specialist:qa-task'));
  controller.handleEvent({ event_id: 'retry', event_type: 'agent_retrying', task_id: 'qa-task', agent_id: 'qa' });
  controller.reconcile([{ agent: 'qa', status: 'retrying' }, { agent: 'research', status: 'completed' }], tasks, true);
  assert.equal(controller.frame(performance.now()).visualByAgent.get('qa').mode, 'RETRYING');
  tasks[2].status = 'completed';
  controller.reconcile([{ agent: 'qa', status: 'completed' }, { agent: 'research', status: 'completed' }], tasks, true);
  controller.handleEvent({ event_id: 'done', event_type: 'workflow_completed', task_id: 'root', workflow_id: 'root' });
  assert.ok(controller.movement.queue.some(item => item.key === 'final:root:qa-task'));
  controller.setConnection(false);
  assert.equal(controller.movement.active, null);
  assert.equal(controller.movement.queue.length, 0);
  controller.reconcile([{ agent: 'research', status: 'working' }], [], true);
  assert.equal(controller.frame(performance.now()).visualByAgent.get('research').mode, 'RESEARCHING');
});

test('API client returns a safe readable error on backend failure', async () => {
  const original = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: false, status: 503, json: async () => ({ detail: 'backend offline' }) });
  await assert.rejects(api.snapshot(), /backend offline/);
  globalThis.fetch = original;
});

test('office chat submits only the user task and leaves model selection to the backend', async () => {
  const original = globalThis.fetch;
  let submitted;
  globalThis.fetch = async (url, options) => {
    submitted = { url, body: JSON.parse(options.body) };
    return { ok: true, json: async () => ({ task_id: 'task-1' }) };
  };
  await api.submit('hi');
  globalThis.fetch = original;
  assert.equal(submitted.url, '/tasks');
  assert.deepEqual(submitted.body, {
    message: 'hi', source: 'office', task_type: 'general', priority: 3,
  });
  assert.equal(Object.hasOwn(submitted.body, 'agent'), false);
  assert.equal(Object.hasOwn(submitted.body, 'model'), false);
});

test('persisted workflows rebuild Michael chat and final result after refresh', () => {
  const chat = restoreConversation({
    workflows: [
      { workflow_id: 'w-voice', root_task_id: 't-voice', status: 'completed', created_at: '2026-01-02' },
      { workflow_id: 'w-failed', root_task_id: 't-failed', status: 'failed', created_at: '2026-01-03', error: 'provider unavailable' },
    ],
    tasks: [
      { task_id: 't-voice', source: 'voice', description: 'Say hello', result: { agent: 'ceo', summary: 'Hello from Michael.' } },
      { task_id: 't-failed', source: 'office', description: 'Another request', error: 'Provider failed safely.' },
    ],
  }, [{ role: 'assistant', text: 'Unsubmitted local note' }]);
  assert.equal(chat[0].text, 'Say hello');
  assert.equal(chat[1].text, 'Hello from Michael.');
  assert.equal(chat[1].voice, true);
  assert.equal(chat[1].speakable, true);
  assert.match(chat[1].meta, /Michael · CEO/);
  assert.match(chat[3].text, /Provider failed safely/);
  assert.equal(chat[4].text, 'Unsubmitted local note');
});

test('voice capture transcribes into the same chat callback and preserves typed fallback', async () => {
  const statuses = [];
  const errors = [];
  const transcripts = [];
  let stoppedTracks = 0;
  class FakeRecorder {
    static isTypeSupported(type) { return type.startsWith('audio/webm'); }
    constructor(stream, options) { this.stream = stream; this.mimeType = options.mimeType; this.listeners = new Map(); this.state = 'inactive'; }
    addEventListener(name, callback) { this.listeners.set(name, callback); }
    start() {
      this.state = 'recording';
      this.listeners.get('dataavailable')({ data: new Blob([new Uint8Array([1, 2, 3])], { type: this.mimeType }) });
    }
    stop() { this.state = 'inactive'; this.listeners.get('stop')(); }
  }
  const controller = new VoiceController({
    api: { transcribe: async (encoded, format) => {
      assert.ok(encoded.length > 0);
      assert.equal(format, 'webm');
      return { text: 'Build a small site' };
    } },
    mediaDevices: { getUserMedia: async () => ({ getTracks: () => [{ stop() { stoppedTracks += 1; } }] }) },
    MediaRecorderImpl: FakeRecorder,
    onStatus: state => statuses.push(state),
    onTranscript: async text => transcripts.push(text),
    onError: message => errors.push(message),
  });
  assert.equal(await controller.startRecording(), true);
  controller.finishRecording();
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.deepEqual(transcripts, ['Build a small site']);
  assert.deepEqual(statuses, ['recording', 'recording', 'transcribing', 'sending', 'idle']);
  assert.equal(stoppedTracks, 1);
  assert.deepEqual(errors, []);
  assert.equal(formatFromMime('audio/mpeg'), 'mp3');

  const denied = new VoiceController({
    api: {}, mediaDevices: { getUserMedia: async () => { throw { name: 'NotAllowedError' }; } },
    MediaRecorderImpl: FakeRecorder, onError: message => errors.push(message),
  });
  assert.equal(await denied.startRecording(), false);
  assert.match(errors.at(-1), /denied/i);
});

test('voice output failures do not take the typed chat API offline', async () => {
  const original = globalThis.fetch;
  let requestCount = 0;
  globalThis.fetch = async (url, options) => {
    requestCount += 1;
    if (url === '/voice/speech') return { ok: false, status: 503, json: async () => ({ detail: 'speech unavailable' }) };
    return { ok: true, json: async () => ({ task_id: 'persisted-task' }) };
  };
  await assert.rejects(api.speech('Hello'), /speech unavailable/);
  const task = await api.submit('Typed message after voice failure');
  globalThis.fetch = original;
  assert.equal(task.task_id, 'persisted-task');
  assert.equal(requestCount, 2);
});

test('restarting spoken output cancels stale requests and plays only the latest response', async () => {
  const requests = [];
  const played = [];
  const revoked = [];
  class FakeAudio {
    constructor(url) { this.url = url; this.listeners = new Map(); played.push(url); }
    addEventListener(name, callback) { this.listeners.set(name, callback); }
    async play() {}
    pause() {}
  }
  let nextUrl = 0;
  const controller = new VoiceController({
    api: { speech: (_text, signal) => new Promise(resolve => requests.push({ resolve, signal })) },
    AudioImpl: FakeAudio,
    urlApi: { createObjectURL: () => `blob:${++nextUrl}`, revokeObjectURL: url => revoked.push(url) },
  });
  const older = controller.speak('Older response');
  const newer = controller.speak('Newer response');
  assert.equal(requests[0].signal.aborted, true);
  requests[1].resolve(new Blob(['new audio'], { type: 'audio/mpeg' }));
  assert.equal(await newer, true);
  requests[0].resolve(new Blob(['old audio'], { type: 'audio/mpeg' }));
  assert.equal(await older, false);
  assert.deepEqual(played, ['blob:1']);
  controller.stop();
  assert.deepEqual(revoked, ['blob:1']);
});

test('responsive office includes phone layout and reduced-motion support', async () => {
  const css = await readFile(new URL('../frontend/styles.css', import.meta.url), 'utf8');
  assert.match(css, /@media\(max-width:580px\)/);
  assert.match(css, /prefers-reduced-motion/);
  assert.match(css, /touch-action:none/);
  assert.match(css, /min-height:44px/);
});

test('human approval panel renders pending, approved and delivered workflows safely', () => {
  const container = { innerHTML: '' };
  const relevant = renderApprovalPanel(container, [
    { workflow_id: 'wf-pending', description: 'Brief <script>alert(1)</script>', approval_status: 'pending', updated_at: '2026-12-22T10:00:00Z' },
    { workflow_id: 'wf-approved', description: 'Approved brief', approval_status: 'approved', approved_by: 'Alex', approved_at: '2026-12-22T10:01:00Z', updated_at: '2026-12-22T10:01:00Z' },
    { workflow_id: 'wf-delivered', description: 'Delivered brief', approval_status: 'approved', delivered_at: '2026-12-22T10:02:00Z', delivered_to: 'Acme', updated_at: '2026-12-22T10:02:00Z' },
    { workflow_id: 'wf-plain', description: 'Legacy', approval_status: 'not_required', updated_at: '2026-12-22T10:03:00Z' },
  ]);
  assert.equal(relevant.length, 3);
  assert.match(container.innerHTML, /data-approval-action="approve" data-workflow-id="wf-pending"/);
  assert.match(container.innerHTML, /data-approval-action="reject" data-workflow-id="wf-pending"/);
  assert.match(container.innerHTML, /data-approval-action="deliver" data-workflow-id="wf-approved"/);
  assert.match(container.innerHTML, /Released .* to Acme/);
  assert.match(container.innerHTML, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.doesNotMatch(container.innerHTML, /<script>/);
  assert.doesNotMatch(container.innerHTML, /wf-plain/);
  renderApprovalPanel(container, []);
  assert.match(container.innerHTML, /No completed drafts/);
});

test('notification center and Creed thread render persisted evidence and escape markup', () => {
  const notifications = { innerHTML: '' };
  renderNotifications(notifications, [
    { notification_id: 'n-1', title: 'Approval <b>needed</b>', message: 'Check & approve', category: 'approval', severity: 'warning', read: false, created_at: '2026-12-22T10:00:00Z' },
    { notification_id: 'n-2', title: 'Released', message: 'Done', category: 'delivery', severity: 'info', read: true, created_at: '2026-12-22T09:00:00Z' },
  ]);
  assert.match(notifications.innerHTML, /data-read-notification="n-1"/);
  assert.doesNotMatch(notifications.innerHTML, /data-read-notification="n-2"/);
  assert.match(notifications.innerHTML, /&lt;b&gt;needed&lt;\/b&gt;/);

  const thread = { innerHTML: '', scrollTop: 0, scrollHeight: 120 };
  renderCreedThread(thread, [
    { role: 'user', text: 'What failed?' },
    { role: 'assistant', answer: 'One task failed: <sync>', evidence: [{ kind: 'task', label: 'Sync <vendor>', status: 'failed' }], record_counts: { tasks: 3 } },
    { role: 'assistant', pending: true },
    { role: 'assistant', error: 'backend offline' },
  ]);
  assert.match(thread.innerHTML, /Reading persisted records/);
  assert.match(thread.innerHTML, /1 persisted record\(s\)/);
  assert.match(thread.innerHTML, /One task failed: &lt;sync&gt;/);
  assert.match(thread.innerHTML, /backend offline/);
  assert.equal(thread.scrollTop, thread.scrollHeight);
});

test('Gmail monitor panel always states read-only behavior and surfaces errors', () => {
  const container = { innerHTML: '' };
  renderGmailPanel(container, null, []);
  assert.match(container.innerHTML, /Loading read-only Gmail/);
  renderGmailPanel(container, {
    enabled: false, configured: false, running: false, read_only: true,
    stored_messages: 0, note: 'Read-only Gmail monitoring. No emails are sent or modified.',
  }, []);
  assert.match(container.innerHTML, /Off \(no credentials required\)/);
  assert.match(container.innerHTML, /Read-only Gmail monitoring/);
  assert.match(container.innerHTML, /No Gmail replies recorded/);
  renderGmailPanel(container, {
    enabled: true, configured: false, running: false, read_only: true,
    stored_messages: 1, last_error: 'Credentials missing', note: 'Read-only',
  }, [{ message_id: 'm1', sender: 'Dana <dana@acme.example>', subject: 'Re: <Brief>', snippet: 'Approved <ok>' }]);
  assert.match(container.innerHTML, /Enabled, credentials missing/);
  assert.match(container.innerHTML, /Credentials missing/);
  assert.match(container.innerHTML, /Re: &lt;Brief&gt;/);
  assert.match(container.innerHTML, /Dana &lt;dana@acme.example&gt;/);
  assert.match(container.innerHTML, /Approved &lt;ok&gt;/);
});

test('API client wires approval, notification, Creed and Gmail operations', async () => {
  const original = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : null });
    return { ok: true, json: async () => ({ ok: true }) };
  };
  await api.approve('wf-1', 'Alex', 'Looks good');
  await api.reject('wf-2', 'Alex', 'Needs work');
  await api.deliver('wf-1', 'Acme', 'Portal');
  await api.markNotificationRead('n-1');
  await api.markAllNotificationsRead();
  await api.askCreed('What failed?');
  await api.pollGmail();
  globalThis.fetch = original;
  assert.deepEqual(calls.map(call => `${call.method} ${call.url}`), [
    'POST /workflows/wf-1/approve',
    'POST /workflows/wf-2/reject',
    'POST /workflows/wf-1/deliver',
    'POST /notifications/n-1/read',
    'POST /notifications/read-all',
    'POST /creed/ask',
    'POST /gmail/poll',
  ]);
  assert.deepEqual(calls[0].body, { reviewer: 'Alex', note: 'Looks good' });
  assert.deepEqual(calls[2].body, { customer: 'Acme', note: 'Portal' });
  assert.deepEqual(calls[5].body, { question: 'What failed?' });
});

test('office page and event stream include approval, notifications, Creed and Gmail wiring', async () => {
  const html = await readFile(new URL('../frontend/index.html', import.meta.url), 'utf8');
  const main = await readFile(new URL('../frontend/js/main.js', import.meta.url), 'utf8');
  const eventsSource = await readFile(new URL('../frontend/js/events.js', import.meta.url), 'utf8');
  for (const id of ['approval-list', 'notification-list', 'creed-form', 'creed-answer', 'gmail-panel', 'gmail-poll']) {
    assert.match(html, new RegExp(`id="${id}"`));
  }
  for (const call of ['renderApprovalPanel', 'renderNotifications', 'renderCreedThread', 'renderGmailPanel']) {
    assert.match(main, new RegExp(call));
  }
  for (const eventName of ['approval_requested', 'approval_approved', 'deliverable_delivered', 'notification_created', 'gmail_reply_received']) {
    assert.match(eventsSource, new RegExp(`"${eventName}"`));
  }
});

test('snapshot loads operations data alongside the original office state', async () => {
  const original = globalThis.fetch;
  const urls = [];
  globalThis.fetch = async url => {
    urls.push(url);
    const isList = url === '/approvals' || url.startsWith('/notifications')
      || url.startsWith('/gmail/replies');
    return { ok: true, json: async () => (isList ? [] : { ok: true, url }) };
  };
  const snapshot = await api.snapshot();
  globalThis.fetch = original;
  assert.ok(urls.includes('/approvals'));
  assert.ok(urls.includes('/gmail/status'));
  assert.ok(urls.includes('/gmail/replies?limit=20'));
  assert.ok(urls.some(url => url.startsWith('/notifications')));
  assert.ok(snapshot.approvals);
  assert.ok(snapshot.notifications);
  assert.ok(snapshot.gmailStatus);
  assert.ok(Array.isArray(snapshot.gmailReplies));
});
