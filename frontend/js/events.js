const supportedEvents = [
  "task_created", "task_assigned", "task_progress", "task_blocked", "task_cancelled", "agent_queued",
  "agent_started", "agent_waiting", "agent_completed", "agent_failed", "agent_retrying",
  "agent_idle", "qa_started", "qa_passed", "qa_rejected", "workflow_completed", "workflow_failed",
  "workflow_cancelled", "approval_requested", "approval_approved", "approval_rejected",
  "deliverable_delivered", "notification_created", "gmail_reply_received",
];

export function connectAgencyEvents({ onEvent, onConnection, onRecover }) {
  const source = new EventSource("/events/stream");
  let recovery = null;
  source.onopen = () => {
    onConnection("connected");
    if (!recovery) recovery = Promise.resolve(onRecover()).catch(() => {}).finally(() => { recovery = null; });
  };
  source.onerror = () => {
    onConnection("reconnecting");
    if (!recovery) recovery = Promise.resolve(onRecover()).catch(() => {}).finally(() => { recovery = null; });
  };
  for (const eventName of supportedEvents) {
    source.addEventListener(eventName, event => {
      try { onEvent(JSON.parse(event.data)); }
      catch { /* malformed event is ignored; the next snapshot restores canonical state */ }
    });
  }
  return () => source.close();
}
