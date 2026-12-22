export function initialStore() {
  return {
    overview: null, agents: [], tasks: [], workflows: [], events: [],
    notifications: [], approvals: [], gmailStatus: null, gmailReplies: [],
    creed: [],
    selectedAgent: "ceo", selectedWorkflow: null, chat: [],
    connection: "connecting", error: null, seenEventIds: new Set(), lastSequence: 0,
  };
}

export function mergeSnapshot(store, snapshot) {
  const snapshotEvents = snapshot.events || [];
  const byEventId = new Map();
  for (const event of [...store.events, ...snapshotEvents]) {
    const key = event.event_id || `seq-${event.sequence}`;
    byEventId.set(key, event);
  }
  const events = [...byEventId.values()].sort((a, b) => (a.sequence || 0) - (b.sequence || 0)).slice(-100);
  return {
    ...store,
    ...snapshot,
    events,
    seenEventIds: new Set(events.map(event => event.event_id).filter(Boolean)),
    lastSequence: Math.max(store.lastSequence, ...events.map(event => Number(event.sequence) || 0)),
    error: null,
  };
}

export function mergeEvents(store, events) {
  const seen = new Set(store.seenEventIds);
  const combined = [...store.events];
  const agentById = new Map(store.agents.map(agent => [agent.agent, agent]));
  let lastSequence = store.lastSequence;
  for (const event of events || []) {
    if (event.event_id && seen.has(event.event_id)) continue;
    if (event.sequence && event.sequence <= lastSequence) continue;
    if (event.event_id) seen.add(event.event_id);
    combined.push(event);
    lastSequence = Math.max(lastSequence, Number(event.sequence) || 0);
    const statusByEvent = {
      agent_queued: "queued", agent_started: "working", agent_waiting: "waiting",
      agent_completed: "completed", agent_failed: "failed", agent_retrying: "retrying",
      agent_idle: "idle", task_blocked: "idle", task_progress: "working",
    };
    const status = statusByEvent[event.event_type];
    if (status && event.agent_id) {
      const prior = agentById.get(event.agent_id) || { agent: event.agent_id, progress: 0 };
      const active = ["queued", "working", "waiting", "retrying"].includes(status);
      const locations = { idle: "lobby", queued: "queue", working: "workstation",
        waiting: "waiting_area", completed: "results_area", failed: "support_area", retrying: "workstation" };
      agentById.set(event.agent_id, {
        ...prior,
        status,
        location: locations[status],
        current_task_id: active ? event.task_id : null,
        current_work: active ? event.message : null,
        workflow_id: event.workflow_id,
        progress: event.event_type === "task_progress"
          ? Number(event.metadata?.progress) || 0 : prior.progress,
        latest_event_id: event.event_id,
        latest_event_type: event.event_type,
        retry_count: status === "retrying" ? (Number(event.metadata?.attempt) || prior.retry_count || 1) - 1 : prior.retry_count,
      });
    }
  }
  return {
    ...store,
    agents: [...agentById.values()],
    events: combined.sort((a, b) => (a.sequence || 0) - (b.sequence || 0)).slice(-100),
    seenEventIds: seen,
    lastSequence,
  };
}

export function tasksForWorkflow(tasks, workflowId) {
  return (tasks || []).filter(task => task.workflow_id === workflowId);
}

export function workflowProgress(workflow, tasks = []) {
  if (Number.isFinite(workflow?.progress)) return workflow.progress;
  if (!tasks.length) return 0;
  const done = tasks.filter(task => ["completed", "failed", "blocked", "cancelled"].includes(task.status)).length;
  return Math.round(100 * done / tasks.length);
}

export function selectWorkflowId(workflows = [], preferredId = null) {
  const active = workflows.find(workflow => workflow.status === "active");
  if (active) return active.workflow_id;
  if (preferredId && workflows.some(workflow => workflow.workflow_id === preferredId)) {
    return preferredId;
  }
  return workflows.at(-1)?.workflow_id || null;
}

export function currentPhase(events = [], workflowId) {
  const event = [...events].reverse().find(item => !workflowId || item.workflow_id === workflowId);
  return event?.event_type?.replaceAll("_", " ") || "Waiting for work";
}

export function workflowOutcome(workflow) {
  if (workflow?.status === "completed") return "completed";
  if (workflow?.status === "failed") return "failed";
  return "active";
}
