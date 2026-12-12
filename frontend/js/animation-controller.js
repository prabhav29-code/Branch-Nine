import { agents } from "./agents.js";
import { MovementController } from "./movement-controller.js";

const knownAgents = new Set(agents.map(agent => agent.id));
const specialistIds = new Set(["research", "builder", "data", "content"]);

export function backendPose(agentState, currentTask) {
  const status = String(agentState?.status || "idle").toLowerCase();
  if (status === "queued") return "QUEUED";
  if (status === "waiting") return "WAITING";
  if (status === "failed") return "FAILED";
  if (status === "retrying") return "RETRYING";
  if (status === "completed" || status === "succeeded") return "COMPLETED";
  if (status !== "working" && status !== "running") return "IDLE";
  const taskType = String(currentTask?.task_type || "").toLowerCase();
  if (agentState.agent === "planner" || taskType === "planning") return "PLANNING";
  if (agentState.agent === "research" || taskType === "research") return "RESEARCHING";
  if (agentState.agent === "qa" || taskType === "qa") return "REVIEWING";
  if (["builder", "content"].includes(agentState.agent)) return "TYPING";
  if (["ceo", "data"].includes(agentState.agent)) return "THINKING";
  return "WORKING";
}

function taskForState(agentState, tasks) {
  if (!agentState) return null;
  return tasks.find(task => task.task_id === agentState.current_task_id)
    || tasks.filter(task => task.assigned_agent === agentState.agent).at(-1)
    || null;
}

function planStepExists(rootTask, position) {
  if (!rootTask || !position) return false;
  return (rootTask.agent_results || []).some(result => {
    if (result.agent !== "planner") return false;
    const steps = result.output?.plan?.steps || [];
    return steps.some(step => step.step_id === position);
  });
}

export class AgentAnimationController {
  constructor() {
    this.movement = new MovementController();
    this.agentStates = [];
    this.tasks = [];
    this.connected = false;
    this.receivingUntil = new Map();
    this.completionUntil = new Map();
    this.seenEvents = new Set();
    this.pendingEvents = [];
  }

  reconcile(agentStates, tasks, connected = this.connected) {
    this.agentStates = agentStates || [];
    this.tasks = tasks || [];
    this.connected = connected;
    if (!connected) {
      this.movement.cancelAll();
      this.receivingUntil.clear();
      this.completionUntil.clear();
      this.pendingEvents = [];
      return;
    }
    const pending = this.pendingEvents;
    this.pendingEvents = [];
    for (const event of pending) this.#interpret(event, performance.now());
  }

  setConnection(connected) {
    this.connected = connected;
    if (!connected) this.reconcile(this.agentStates, this.tasks, false);
  }

  handleEvent(event) {
    if (!this.connected || !event) return;
    const id = event.event_id || `sequence:${event.sequence}`;
    if (this.seenEvents.has(id)) return;
    this.seenEvents.add(id);
    if (this.seenEvents.size > 2000) this.seenEvents.delete(this.seenEvents.values().next().value);
    const lifecycleStatus = {
      task_assigned: "assigned", agent_queued: "assigned", agent_started: "running",
      qa_started: "running", agent_completed: "completed", agent_failed: "failed",
      task_cancelled: "cancelled",
    }[event.event_type];
    if (lifecycleStatus) {
      this.tasks = this.tasks.map(task => task.task_id === event.task_id
        ? { ...task, status: lifecycleStatus, assigned_agent: task.assigned_agent || event.agent_id }
        : task);
    }
    const needsTask = ["agent_queued", "agent_started", "agent_completed", "qa_started", "agent_retrying"]
      .includes(event.event_type);
    if (needsTask && !this.tasks.some(task => task.task_id === event.task_id)) {
      this.pendingEvents.push(event);
      return;
    }
    this.#interpret(event, performance.now());
  }

  #interpret(event, now) {
    const task = this.tasks.find(item => item.task_id === event.task_id);
    const taskId = task?.task_id || event.task_id;
    if (event.event_type === "task_created" && event.workflow_id === event.task_id) {
      this.movement.enqueueInbox({ key: `request:${taskId}`, targetId: "ceo", targetTaskId: taskId });
      this.receivingUntil.set("ceo", now + 760);
      return;
    }
    if (event.event_type === "agent_queued" && task && knownAgents.has(event.agent_id)) {
      if (task.task_type === "planning") {
        this.movement.enqueue({ key: `planner:${task.task_id}`, sourceId: "ceo",
          targetId: "planner", targetTaskId: task.task_id });
        this.receivingUntil.set("planner", now + 760);
      } else if (!(task.depends_on || []).length && task.workflow_position) {
        const root = this.tasks.find(candidate => candidate.task_id === task.workflow_id);
        if (planStepExists(root, task.workflow_position)) {
          this.movement.enqueue({ key: `plan:${task.task_id}`, sourceId: "planner",
            targetId: event.agent_id, targetTaskId: task.task_id });
          this.receivingUntil.set(event.agent_id, now + 760);
        }
      }
      return;
    }
    if (event.event_type === "agent_started" && event.agent_id) {
      this.receivingUntil.delete(event.agent_id);
      return;
    }
    if (event.event_type === "agent_completed" && event.agent_id) {
      this.completionUntil.set(event.agent_id, now + 850);
      const dependents = this.tasks.filter(candidate => (candidate.depends_on || []).includes(taskId));
      for (const dependent of dependents) {
        const targetId = dependent.assigned_agent || dependent.task_type;
        if (!knownAgents.has(targetId)) continue;
        this.movement.enqueue({
          key: `dependency:${taskId}:${dependent.task_id}`,
          sourceId: event.agent_id, targetId, sourceTaskId: taskId,
          targetTaskId: dependent.task_id,
        });
        this.receivingUntil.set(targetId, now + 1250);
      }
      return;
    }
    if (event.event_type === "qa_started") {
      const outputs = this.tasks.filter(candidate => candidate.workflow_id === event.workflow_id
        && specialistIds.has(candidate.assigned_agent)
        && candidate.status === "completed" && candidate.result);
      for (const output of outputs) {
        this.movement.enqueue({
          key: `qa-review:${output.task_id}:${event.task_id}`,
          sourceId: output.assigned_agent, targetId: "qa", sourceTaskId: output.task_id,
          targetTaskId: event.task_id,
        });
      }
      this.receivingUntil.set("qa", now + 1250);
      return;
    }
    if (event.event_type === "agent_retrying" && event.agent_id) {
      this.receivingUntil.set(event.agent_id, now + 850);
      return;
    }
    if (event.event_type === "workflow_completed") {
      const qaTask = this.tasks.filter(candidate => candidate.workflow_id === event.workflow_id
        && candidate.task_type === "qa" && candidate.status === "completed").at(-1);
      if (qaTask) {
        this.movement.enqueue({
          key: `final:${event.workflow_id}:${qaTask.task_id}`,
          sourceId: "qa", targetId: "ceo", sourceTaskId: qaTask.task_id,
          targetTaskId: event.task_id,
        });
      }
      this.completionUntil.set("ceo", now + 1100);
    }
  }

  frame(now = performance.now()) {
    const movement = this.movement.frame(now, this.agentStates);
    const stateByAgent = new Map(this.agentStates.map(state => [state.agent, state]));
    const visualByAgent = new Map();
    for (const agent of agents) {
      const state = stateByAgent.get(agent.id) || { agent: agent.id, status: "idle" };
      const task = taskForState(state, this.tasks);
      const status = String(state.status || "idle").toLowerCase();
      const visual = {
        mode: backendPose(state, task),
        status,
        position: null,
        receive: false,
        completion: (this.completionUntil.get(agent.id) || 0) > now,
      };
      const transient = movement.visualByAgent.get(agent.id);
      if (transient && !["working", "running", "failed", "retrying"].includes(status)) {
        Object.assign(visual, transient);
      }
      if ((this.receivingUntil.get(agent.id) || 0) > now && ["queued", "waiting"].includes(status)) {
        visual.receive = true;
        visual.mode = "RECEIVING";
      }
      if (["failed", "retrying"].includes(status)) visual.mode = status.toUpperCase();
      visualByAgent.set(agent.id, visual);
    }
    for (const [id, until] of this.receivingUntil) if (until <= now) this.receivingUntil.delete(id);
    for (const [id, until] of this.completionUntil) if (until <= now) this.completionUntil.delete(id);
    return { visualByAgent, document: movement.document };
  }
}
