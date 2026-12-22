const base = "";

async function request(path, options = {}) {
  const response = await fetch(`${base}${path}`, {
    ...options,
    headers: { Accept: "application/json", ...(options.body ? { "Content-Type": "application/json" } : {}), ...options.headers },
  });
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const payload = await response.json();
      detail = payload.detail || detail;
    } catch { /* use generic status */ }
    throw new Error(detail);
  }
  return response.json();
}

export const api = {
  async snapshot() {
    const [
      overview, agents, models, tasks, workflows, events,
      notifications, approvals, gmailStatus, gmailReplies,
    ] = await Promise.all([
      request("/agency"), request("/agents"), request("/agent-models"), request("/tasks"),
      request("/workflows"), request("/events?limit=80"),
      request("/notifications?limit=50"), request("/approvals"),
      request("/gmail/status"), request("/gmail/replies?limit=20"),
    ]);
    return {
      overview, agents, models, tasks, workflows, events,
      notifications, approvals, gmailStatus, gmailReplies,
    };
  },
  workflow: id => request(`/workflows/${encodeURIComponent(id)}`),
  task: id => request(`/tasks/${encodeURIComponent(id)}`),
  result: id => request(`/tasks/${encodeURIComponent(id)}/result`),
  submit: (message, source = "office") => request("/tasks", {
    method: "POST",
    body: JSON.stringify({ message, source, task_type: "general", priority: 3 }),
  }),
  approve: (workflowId, reviewer = "operator", note = "") => request(
    `/workflows/${encodeURIComponent(workflowId)}/approve`, {
      method: "POST", body: JSON.stringify({ reviewer, note }),
    }),
  reject: (workflowId, reviewer = "operator", note = "") => request(
    `/workflows/${encodeURIComponent(workflowId)}/reject`, {
      method: "POST", body: JSON.stringify({ reviewer, note }),
    }),
  deliver: (workflowId, customer = "", note = "") => request(
    `/workflows/${encodeURIComponent(workflowId)}/deliver`, {
      method: "POST", body: JSON.stringify({ customer, note }),
    }),
  markNotificationRead: id => request(
    `/notifications/${encodeURIComponent(id)}/read`, { method: "POST" },
  ),
  markAllNotificationsRead: () => request("/notifications/read-all", { method: "POST" }),
  askCreed: question => request("/creed/ask", {
    method: "POST", body: JSON.stringify({ question }),
  }),
  pollGmail: () => request("/gmail/poll", { method: "POST" }),
  transcribe: (audioBase64, audioFormat, signal) => request("/voice/transcriptions", {
    method: "POST", signal,
    body: JSON.stringify({ audio_base64: audioBase64, audio_format: audioFormat }),
  }),
  async speech(text, signal) {
    const response = await fetch(`${base}/voice/speech`, {
      method: "POST", signal,
      headers: { Accept: "audio/mpeg", "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!response.ok) {
      let detail = `Speech request failed (${response.status})`;
      try { detail = (await response.json()).detail || detail; } catch { /* safe status fallback */ }
      throw new Error(detail);
    }
    return response.blob();
  },
};
