import { agents, statusColors, statusLabel } from "./agents.js";
import { currentPhase, tasksForWorkflow, workflowProgress } from "./store.js";

const byId = new Map(agents.map(agent => [agent.id, agent]));
const esc = value => String(value ?? "").replace(/[&<>"']/g, char => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[char]));

export function shortId(value) {
  return value ? String(value).slice(0, 8) : "—";
}

export function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? "—" : date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

function statusPill(status) {
  const raw = String(status || "idle").toLowerCase();
  return `<span class="status-pill status-${esc(raw)}"><i></i>${esc(statusLabel(raw))}</span>`;
}

export function renderRoster(container, states, selected, onSelect) {
  const lookup = new Map((states || []).map(state => [state.agent, state]));
  container.innerHTML = agents.map(person => {
    const state = lookup.get(person.id) || {};
    return `<button class="agent-chip ${selected === person.id ? "is-selected" : ""}" data-agent="${person.id}" type="button">
      <span class="chip-dot" style="--agent-color:${person.color}"></span>
      <span class="chip-copy"><strong>${esc(person.name)}</strong><small>${esc(person.role)}</small></span>
      ${statusPill(state.status)}
    </button>`;
  }).join("");
  container.querySelectorAll("[data-agent]").forEach(button => {
    button.addEventListener("click", () => onSelect(button.dataset.agent));
  });
}

export function renderAgentPanel(container, agentId, states, tasks, events, models = {}) {
  const person = byId.get(agentId) || agents[0];
  const state = (states || []).find(item => item.agent === person.id) || { agent: person.id, status: "idle" };
  const task = (tasks || []).find(item => item.task_id === state.current_task_id)
    || (tasks || []).filter(item => item.assigned_agent === person.id).slice(-1)[0];
  const event = [...(events || [])].reverse().find(item => item.agent_id === person.id);
  const result = state.latest_result || task?.result;
  const latestError = state.latest_error || task?.error;
  const execution = (tasks || []).flatMap(item => item.execution_records || [])
    .filter(item => item.agent === person.id)
    .sort((a, b) => new Date(a.occurred_at || 0) - new Date(b.occurred_at || 0)).at(-1);
  const configuredModel = models?.[person.id]?.model;
  const executionRoute = execution
    ? `${execution.actual_provider || execution.provider || "unknown"} Â· ${execution.model}`
    : "No recorded request";
  const attemptSummary = (execution?.provider_attempts || []).map(attempt =>
    `${attempt.provider}: ${attempt.success ? "succeeded" : `failed${attempt.provider_status_code ? ` (HTTP ${attempt.provider_status_code})` : ""}`}`
  ).join(" â†’ ");
  container.innerHTML = `
    <div class="panel-title-row">
      <div class="identity-lockup"><span class="portrait-swatch" style="--agent-color:${person.color}">${esc(person.name.slice(0, 1))}</span>
        <div><p class="eyebrow">${esc(person.station)}</p><h2>${esc(person.name)}</h2><p class="muted">${esc(person.role)}</p></div>
      </div>${statusPill(state.status)}
    </div>
    <dl class="detail-grid">
      <div><dt>Current work</dt><dd>${esc(state.current_work || task?.description || "No current assignment")}</dd></div>
      <div><dt>Task ID</dt><dd class="mono">${esc(shortId(state.current_task_id || task?.task_id))}</dd></div>
      <div><dt>Workflow ID</dt><dd class="mono">${esc(shortId(state.workflow_id || task?.workflow_id))}</dd></div>
      <div><dt>Progress</dt><dd>${Number(state.progress || task?.progress || 0)}%</dd></div>
      <div><dt>Started</dt><dd>${esc(formatTime(task?.started_at))}</dd></div>
      <div><dt>Latest event</dt><dd>${esc(event?.event_type?.replaceAll("_", " ") || state.latest_event_type?.replaceAll("_", " ") || "No event yet")}</dd></div>
      <div><dt>Configured model</dt><dd class="mono">${esc(configuredModel || "Unavailable")}</dd></div>
      <div><dt>Latest route</dt><dd class="mono">${esc(executionRoute)}</dd></div>
    </dl>
    ${attemptSummary ? `<div class="result-note"><span class="eyebrow">Provider attempts</span><p>${esc(attemptSummary)}</p></div>` : ""}
    ${result ? `<div class="result-note"><span class="eyebrow">Latest result</span><p>${esc(result.summary)}</p></div>` : ""}
    ${latestError ? `<div class="error-note"><span class="eyebrow">Latest error</span><p>${esc(latestError)}</p></div>` : ""}
    <p class="last-seen">Last activity · ${esc(formatTime(state.last_activity))}</p>`;
}

export function renderWorkflowPanel(container, workflows, tasks, events, selectedWorkflow) {
  const sorted = [...(workflows || [])].sort((a, b) => new Date(b.updated_at) - new Date(a.updated_at));
  const workflow = sorted.find(item => item.workflow_id === selectedWorkflow)
    || sorted.find(item => item.status === "active") || sorted[0];
  if (!workflow) {
    container.innerHTML = `<div class="empty-state"><span class="empty-icon">⌂</span><strong>No workflow yet</strong><p>Send Michael a request to start the first run.</p></div>`;
    return null;
  }
  const workflowTasks = tasksForWorkflow(tasks, workflow.workflow_id);
  const progress = workflowProgress(workflow, workflowTasks);
  const phase = currentPhase(events, workflow.workflow_id);
  const rows = workflowTasks.map(task => {
    const assigned = byId.get(task.assigned_agent);
    const dependencies = (task.depends_on || []).map(shortId).join(", ");
    return `<article class="task-row">
      <div class="task-row-top"><strong>${esc(task.workflow_position || task.task_type || "Task")}</strong>${statusPill(task.status)}</div>
      <p>${esc(task.description)}</p>
      <div class="task-meta"><span>${esc(assigned?.name || "Unassigned")}</span><span>${esc(shortId(task.task_id))}</span></div>
      ${dependencies ? `<small class="dependency-line">Depends on ${esc(dependencies)}</small>` : ""}
      ${task.result?.summary ? `<p class="task-result">${esc(task.result.summary)}</p>` : ""}
      ${task.error ? `<p class="task-error">${esc(task.error)}</p>` : ""}
    </article>`;
  }).join("");
  container.innerHTML = `
    <div class="workflow-heading"><div><p class="eyebrow">Current workflow · ${esc(shortId(workflow.workflow_id))}</p>
      <h2>${esc(workflow.status)}</h2></div>${statusPill(workflow.status)}</div>
    <p class="request-quote">“${esc(workflow.description)}”</p>
    <div class="progress-caption"><span>Agency progress</span><strong>${progress}%</strong></div>
    <div class="progress-track"><span style="width:${Math.max(0, Math.min(100, progress))}%"></span></div>
    <div class="phase-line"><span class="phase-mark"></span><span>Current phase</span><strong>${esc(phase)}</strong></div>
    <div class="task-list">${rows || `<p class="muted">Tasks will appear as the Planner builds the work plan.</p>`}</div>
    ${workflow.error ? `<div class="error-note"><span class="eyebrow">Workflow error</span><p>${esc(workflow.error)}</p></div>` : ""}`;
  return workflow.workflow_id;
}

export function renderEventFeed(container, events) {
  const items = [...(events || [])].slice(-18).reverse();
  container.innerHTML = items.length ? items.map(event => {
    const person = byId.get(event.agent_id);
    const color = person?.color || statusColors[event.status] || "#8b9b89";
    return `<li><span class="event-dot" style="--event-color:${color}"></span>
      <div><strong>${esc((event.event_type || "event").replaceAll("_", " "))}</strong>
      <p>${esc(event.message || person?.name || "Agency update")}</p>
      <time>${esc(formatTime(event.timestamp))}</time></div></li>`;
  }).join("") : `<li class="event-empty">Waiting for the first agency event…</li>`;
}

export function renderChat(container, chat) {
  container.innerHTML = chat.map(item => `<article class="chat-message ${item.role === "user" ? "from-user" : "from-michael"}">
    <span>${item.role === "user" ? "You" : "Michael"}</span><p>${esc(item.text)}</p>
    ${item.pending ? `<small><i class="pulse-dot"></i> Workflow running · ${esc(shortId(item.workflowId))}</small>` : ""}
    ${item.meta ? `<small>${esc(item.meta)}</small>` : ""}
    ${item.speakable ? `<button class="speak-response" type="button" data-speak-workflow="${esc(item.workflowId)}">Hear this response</button>` : ""}
  </article>`).join("") || `<p class="chat-empty">Your conversation with Michael will appear here.</p>`;
  container.scrollTop = container.scrollHeight;
}
