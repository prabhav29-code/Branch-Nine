import { agents, statusLabel } from "./agents.js";
import { api } from "./api.js";
import { connectAgencyEvents } from "./events.js";
import { createOfficeWorld } from "./office-world.js";
import { AgentAnimationController } from "./animation-controller.js";
import { VoiceController } from "./voice.js";
import { restoreConversation } from "./conversation.js";
import {
  renderAgentPanel, renderApprovalPanel, renderChat, renderCreedThread,
  renderEventFeed, renderGmailPanel, renderNotifications, renderRoster,
  renderWorkflowPanel,
} from "./panels.js";
import { initialStore, mergeEvents, mergeSnapshot, selectWorkflowId } from "./store.js";

let store = initialStore();
let refreshInFlight = null;
let refreshScheduled = false;
const resultChecks = new Set();
const $ = selector => document.querySelector(selector);
const world = createOfficeWorld($("#office-canvas"), selectAgent);
const animationController = new AgentAnimationController();
const voiceController = new VoiceController({
  api,
  onStatus: updateVoiceStatus,
  onError: showVoiceError,
  onTranscript: transcript => submitMessage(transcript, "voice"),
});

function setConnection(status) {
  store.connection = status;
  animationController.setConnection(status === "connected");
  const header = $(".topbar-center");
  header.classList.toggle("is-reconnecting", status === "reconnecting" || status === "connecting");
  header.classList.toggle("is-offline", status === "offline");
  $("#connection-label").textContent = {
    connected: "Live · agency connected",
    reconnecting: "Reconnecting · restoring live state",
    connecting: "Connecting to agency…",
    offline: "Agency unavailable · retrying",
  }[status] || "Agency connection";
}

function selectedWorkflowId() {
  return selectWorkflowId(store.workflows, store.selectedWorkflow);
}

function render() {
  renderRoster($("#agent-roster"), store.agents, store.selectedAgent, selectAgent);
  renderAgentPanel($("#agent-detail"), store.selectedAgent, store.agents, store.tasks, store.events, store.models);
  const workflowId = renderWorkflowPanel(
    $("#workflow-detail"), store.workflows, store.tasks, store.events, selectedWorkflowId(),
  );
  if (workflowId) store.selectedWorkflow = workflowId;
  renderEventFeed($("#event-feed"), store.events);
  renderChat($("#chat-history"), store.chat);
  // Use the full workflow list so approved items awaiting customer release stay visible.
  renderApprovalPanel($("#approval-list"), store.workflows);
  renderNotifications($("#notification-list"), store.notifications);
  const unread = store.notifications.filter(item => !item.read).length;
  $("#notification-count").textContent = `${unread} unread`;
  $("#notification-read-all").disabled = unread === 0;
  renderCreedThread($("#creed-answer"), store.creed);
  renderGmailPanel($("#gmail-panel"), store.gmailStatus, store.gmailReplies);
  animationController.reconcile(store.agents, store.tasks, store.connection === "connected");
  world.update({ catalog: agents, states: store.agents, selectedAgent: store.selectedAgent, controller: animationController });

  const activeAgents = store.agents.filter(agent => ["working", "running", "retrying"].includes(agent.status)).length;
  $("#active-count").textContent = `${activeAgents} ACTIVE`;
  const ceo = store.agents.find(agent => agent.agent === "ceo");
  const health = $("#agency-health");
  const activeWorkflowCount = store.overview?.active_workflows || 0;
  health.classList.toggle("is-active", activeWorkflowCount > 0 || ["working", "running", "retrying"].includes(ceo?.status));
  if (activeWorkflowCount) health.lastChild.textContent = `${activeWorkflowCount} workflow${activeWorkflowCount === 1 ? "" : "s"} in progress`;
  else if (ceo && ceo.status !== "idle") health.lastChild.textContent = `${statusLabel(ceo.status)} · ${ceo.current_work || "agency ready"}`;
  else health.lastChild.textContent = "Waiting for your next brief";
}

async function refreshSnapshot() {
  if (refreshInFlight) return refreshInFlight;
  refreshInFlight = api.snapshot().then(snapshot => {
    const previousStatuses = new Map(store.workflows.map(workflow => [workflow.workflow_id, workflow.status]));
    store = mergeSnapshot(store, snapshot);
    store.chat = restoreConversation(store, store.chat);
    if (!store.selectedWorkflow || !store.workflows.some(w => w.workflow_id === store.selectedWorkflow)) {
      store.selectedWorkflow = store.workflows.find(w => w.status === "active")?.workflow_id
        || store.workflows.at(-1)?.workflow_id || null;
    }
    render();
    for (const workflow of store.workflows) {
      if (workflow.status !== "completed" || previousStatuses.get(workflow.workflow_id) !== "active") continue;
      const root = store.tasks.find(task => task.task_id === workflow.root_task_id);
      if (root?.source === "voice" && root.result?.summary) void voiceController.speak(root.result.summary);
    }
  }).catch(error => {
    store.error = error.message;
    if (store.connection !== "reconnecting") setConnection("offline");
    render();
    throw error;
  }).finally(() => { refreshInFlight = null; });
  return refreshInFlight;
}

function scheduleRefresh() {
  if (refreshScheduled) return;
  refreshScheduled = true;
  setTimeout(() => {
    refreshScheduled = false;
    void refreshSnapshot().catch(() => {});
  }, 120);
}

function selectAgent(id) {
  if (!agents.some(agent => agent.id === id)) return;
  store.selectedAgent = id;
  render();
  if (window.matchMedia("(max-width: 850px)").matches) {
    $("#agent-detail-title").scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

function appendOfficeEvent(event) {
  animationController.handleEvent(event);
  store = mergeEvents(store, [event]);
  render();
  scheduleRefresh();
}

async function submitMessage(rawMessage, source = "office") {
  const input = $("#chat-input");
  const sendButton = $("#send-button");
  const message = String(rawMessage || "").trim();
  if (!message || sendButton.disabled) return false;
  $("#chat-error").hidden = true;
  $("#voice-error").hidden = true;
  const messageId = crypto.randomUUID();
  store.chat.push({ messageId, role: "user", text: message });
  store.chat.push({ role: "assistant", replyTo: messageId,
    text: "Sending your brief to Michael...", pending: true, voice: source === "voice" });
  input.value = "";
  sendButton.disabled = true;
  renderChat($("#chat-history"), store.chat);
  try {
    const task = await api.submit(message, source);
    const reply = store.chat.find(item => item.replyTo === messageId);
    if (reply) {
      reply.workflowId = task.workflow_id || task.task_id;
      reply.text = "Michael has your brief. The agency is coordinating the work.";
      reply.meta = `Michael · workflow ${String(reply.workflowId).slice(0, 8)} · active`;
    }
    store.selectedWorkflow = task.workflow_id || task.task_id;
    scheduleRefresh();
    return true;
  } catch (error) {
    const reply = store.chat.find(item => item.replyTo === messageId);
    if (reply) { reply.text = `Your request could not be sent: ${error.message}`; reply.pending = false; }
    $("#chat-error").textContent = error.message;
    $("#chat-error").hidden = false;
    if (source === "voice") showVoiceError(`Your transcript could not be sent. ${error.message}`);
    return false;
  } finally {
    sendButton.disabled = false;
    renderChat($("#chat-history"), store.chat);
  }
}

$("#chat-form").addEventListener("submit", event => {
  event.preventDefault();
  void submitMessage($("#chat-input").value, "office");
});

$("#voice-button").addEventListener("click", () => {
  if (voiceController.state === "recording") voiceController.finishRecording();
  else if (voiceController.state === "idle") {
    $("#voice-error").hidden = true;
    void voiceController.startRecording();
  }
});
$("#voice-stop").addEventListener("click", () => voiceController.stop());
$("#chat-history").addEventListener("click", event => {
  const button = event.target.closest("[data-speak-workflow]");
  if (!button) return;
  const response = store.chat.find(item => item.workflowId === button.dataset.speakWorkflow
    && item.role === "assistant" && item.speakable);
  if (response) void voiceController.speak(response.text);
});

function showPanelError(selector, message) {
  const element = $(selector);
  element.textContent = message || "";
  element.hidden = !message;
}

async function runApprovalAction(button) {
  const action = button.dataset.approvalAction;
  const workflowId = button.dataset.workflowId;
  if (!workflowId) return;
  const reviewer = ($("#approval-reviewer").value || "operator").trim() || "operator";
  const customer = ($("#delivery-customer").value || "").trim();
  showPanelError("#approval-error", "");
  const card = button.closest("[data-approval-card]");
  card?.querySelectorAll("button").forEach(item => { item.disabled = true; });
  try {
    if (action === "approve") await api.approve(workflowId, reviewer);
    else if (action === "reject") await api.reject(workflowId, reviewer);
    else if (action === "deliver") {
      if (!customer) {
        showPanelError("#approval-error", "Enter the customer name before releasing an approved deliverable.");
        card?.querySelectorAll("button").forEach(item => { item.disabled = false; });
        return;
      }
      await api.deliver(workflowId, customer);
    }
    await refreshSnapshot();
  } catch (error) {
    showPanelError("#approval-error", error.message);
    card?.querySelectorAll("button").forEach(item => { item.disabled = false; });
  }
}

$("#approval-list").addEventListener("click", event => {
  const button = event.target.closest("[data-approval-action]");
  if (button) void runApprovalAction(button);
});

$("#notification-list").addEventListener("click", async event => {
  const button = event.target.closest("[data-read-notification]");
  if (!button) return;
  button.disabled = true;
  try {
    await api.markNotificationRead(button.dataset.readNotification);
    await refreshSnapshot();
  } catch (error) {
    button.disabled = false;
    store.error = error.message;
  }
});

$("#notification-read-all").addEventListener("click", async () => {
  $("#notification-read-all").disabled = true;
  try {
    await api.markAllNotificationsRead();
    await refreshSnapshot();
  } catch (error) {
    store.error = error.message;
    render();
  }
});

$("#creed-form").addEventListener("submit", async event => {
  event.preventDefault();
  const input = $("#creed-question");
  const button = $("#creed-ask-button");
  const question = input.value.trim();
  if (!question || button.disabled) return;
  showPanelError("#creed-error", "");
  store.creed.push({ role: "user", text: question });
  const pending = { role: "assistant", pending: true };
  store.creed.push(pending);
  input.value = "";
  button.disabled = true;
  renderCreedThread($("#creed-answer"), store.creed);
  try {
    const answer = await api.askCreed(question);
    store.creed.splice(store.creed.indexOf(pending), 1, {
      role: "assistant", answer: answer.answer, evidence: answer.evidence,
      record_counts: answer.record_counts,
    });
  } catch (error) {
    store.creed.splice(store.creed.indexOf(pending), 1);
    showPanelError("#creed-error", error.message);
  } finally {
    button.disabled = false;
    renderCreedThread($("#creed-answer"), store.creed);
  }
});

$("#gmail-poll").addEventListener("click", async () => {
  const button = $("#gmail-poll");
  showPanelError("#gmail-error", "");
  button.disabled = true;
  try {
    const result = await api.pollGmail();
    store.gmailStatus = result.status;
    if (!result.polled && result.reason) showPanelError("#gmail-error", result.reason);
    await refreshSnapshot();
  } catch (error) {
    showPanelError("#gmail-error", error.message);
  } finally {
    button.disabled = false;
  }
});

function updateVoiceStatus(status, message = "") {
  const state = $("#voice-status");
  const button = $("#voice-button");
  const stop = $("#voice-stop");
  state.textContent = message || (status === "idle" ? "Voice is ready. You can also type to Michael." : "");
  state.classList.toggle("is-recording", status === "recording");
  state.classList.toggle("is-busy", ["transcribing", "sending", "speaking"].includes(status));
  button.disabled = ["transcribing", "sending", "speaking"].includes(status);
  button.textContent = status === "recording" ? "Finish" : "Mic";
  button.setAttribute("aria-label", status === "recording" ? "Finish voice message" : "Start voice message");
  stop.hidden = !["recording", "transcribing", "speaking"].includes(status);
  stop.textContent = status === "speaking" ? "Stop audio" : "Cancel";
}

function showVoiceError(message) {
  $("#voice-error").textContent = message;
  $("#voice-error").hidden = false;
}

$("#zoom-in").addEventListener("click", () => updateZoom(world.setZoom(Number($("#zoom-label").dataset.zoom || 1) + 0.12)));
$("#zoom-out").addEventListener("click", () => updateZoom(world.setZoom(Number($("#zoom-label").dataset.zoom || 1) - 0.12)));
$("#zoom-reset").addEventListener("click", () => updateZoom(world.reset()));

function updateZoom(value) {
  $("#zoom-label").dataset.zoom = String(value);
  $("#zoom-label").textContent = `${Math.round(value * 100)}%`;
}

void refreshSnapshot().catch(() => {});
const disconnectEvents = connectAgencyEvents({
  onEvent: appendOfficeEvent,
  onConnection: setConnection,
  onRecover: () => refreshSnapshot(),
});
window.addEventListener("pagehide", () => {
  disconnectEvents();
  world.destroy();
}, { once: true });
