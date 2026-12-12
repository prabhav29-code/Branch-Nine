export function restoreConversation(store, transientMessages = []) {
  const workflows = [...(store.workflows || [])]
    .sort((left, right) => new Date(left.created_at) - new Date(right.created_at));
  const messages = [];
  for (const workflow of workflows) {
    const root = (store.tasks || []).find(task => task.task_id === workflow.root_task_id);
    if (!root) continue;
    const workflowId = workflow.workflow_id;
    const messageId = `workflow:${workflowId}`;
    const agent = root.result?.agent === "ceo" ? "Michael · CEO" : "Agency";
    let answer = "Michael has your brief. The agency is coordinating the work.";
    let pending = workflow.status === "active";
    if (workflow.status === "completed") answer = root.result?.summary || "The work is complete.";
    else if (["failed", "cancelled"].includes(workflow.status)) {
      answer = `The workflow ${workflow.status}: ${root.error || workflow.error || "No additional error details were returned."}`;
      pending = false;
    }
    messages.push({ messageId, workflowId, role: "user", text: root.description });
    messages.push({
      role: "assistant", replyTo: messageId, workflowId, text: answer, pending,
      voice: root.source === "voice",
      meta: `${agent} · workflow ${String(workflowId).slice(0, 8)} · ${workflow.status}`,
      speakable: workflow.status === "completed",
    });
  }
  messages.push(...transientMessages.filter(item => !item.workflowId));
  return messages;
}
