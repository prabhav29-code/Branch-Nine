export const agents = [
  { id: "ceo", name: "Michael", role: "CEO / Orchestrator", station: "Executive desk", color: "#d49a43", x: 322, y: 186, hair: "#49362d", shirt: "#567b9b" },
  { id: "planner", name: "Jim", role: "Planner", station: "Planning nook", color: "#85b5d4", x: 544, y: 150, hair: "#614b38", shirt: "#5c9d90" },
  { id: "research", name: "Dwight", role: "Research & customer discovery", station: "Reference desk", color: "#c99050", x: 118, y: 332, hair: "#463229", shirt: "#98674b" },
  { id: "builder", name: "Ryan", role: "Coding / Builder", station: "Build bench", color: "#83bd91", x: 744, y: 332, hair: "#392e28", shirt: "#626eae" },
  { id: "data", name: "Oscar", role: "Data / Analysis", station: "Analysis desk", color: "#c795c4", x: 158, y: 522, hair: "#352b28", shirt: "#7e6fa0" },
  { id: "content", name: "Pam", role: "Content", station: "Editorial desk", color: "#ec9d78", x: 414, y: 522, hair: "#8a4f3f", shirt: "#cf7668" },
  { id: "qa", name: "Angela", role: "QA / Critic", station: "Review desk", color: "#d59aab", x: 650, y: 522, hair: "#60472e", shirt: "#7f8c69" },
  { id: "monitor", name: "Creed", role: "Monitor / Operations", station: "Ops station", color: "#aab47c", x: 842, y: 250, hair: "#8a8174", shirt: "#65745e" },
];

export const statusLabels = {
  idle: "Idle", queued: "Queued", working: "Working", waiting: "Waiting",
  completed: "Completed", failed: "Failed", retrying: "Retrying",
  running: "Working", succeeded: "Completed",
};

export const statusColors = {
  idle: "#8b9b89", queued: "#d6a347", working: "#56a77b", waiting: "#65a9bc",
  completed: "#77ae70", failed: "#d56556", retrying: "#d68245",
  running: "#56a77b", succeeded: "#77ae70",
};

export function statusLabel(status = "idle") {
  return statusLabels[String(status).toLowerCase()] || "Unknown";
}
