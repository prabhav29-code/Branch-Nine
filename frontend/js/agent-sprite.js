import { statusColors, statusLabel } from "./agents.js";

const skinTones = ["#e9bd96", "#d59e7a", "#f0c7a2", "#b97e62", "#e3ad89", "#d8a17d", "#edc39a", "#c68f73"];

export function drawAgent(ctx, agent, state, selected, time = 0, visual = null) {
  const status = String(state?.status || "idle").toLowerCase();
  const color = statusColors[status] || "#8b9b89";
  const active = status === "working" || status === "retrying" || status === "running";
  const mode = visual?.mode || (active ? "WORKING" : status.toUpperCase());
  const walking = mode === "WALKING" || mode === "DELIVERING";
  const shift = (active || walking) && Math.floor(time / 230) % 2 ? 1 : 0;
  const idleBreath = status === "idle" && Math.floor(time / 1500) % 2 ? -1 : 0;
  const x = Math.round(visual?.position?.x ?? agent.x);
  const y = Math.round((visual?.position?.y ?? agent.y)
    + ((active || walking) && Math.floor(time / 360) % 2 ? -1 : idleBreath));

  ctx.fillStyle = "rgba(45,37,31,.22)"; ctx.fillRect(x + 2, y + 28, 21, 5);
  ctx.fillStyle = "#403a39"; ctx.fillRect(x + 5, y + 23, 6, 8); ctx.fillRect(x + 14, y + 23, 6, 8);
  ctx.fillStyle = "#e6d7bd"; ctx.fillRect(x + 4, y + 29, 7, 3); ctx.fillRect(x + 14, y + 29, 7, 3);
  ctx.fillStyle = agent.shirt; ctx.fillRect(x + 3, y + 12, 18, 13);
  ctx.fillStyle = "rgba(255,255,255,.28)"; ctx.fillRect(x + 5, y + 13, 3, 9);
  ctx.fillStyle = "#f2d4b1";
  ctx.fillRect(x + (shift ? 0 : 1), y + 14, 4, 7);
  ctx.fillRect(x + (shift ? 20 : 19), y + 13 + shift, 4, 7);
  ctx.fillStyle = skinTones[["ceo", "planner", "research", "builder", "data", "content", "qa", "monitor"].indexOf(agent.id)];
  ctx.fillRect(x + 6, y + 3, 12, 11); ctx.fillRect(x + 4, y + 7, 3, 5); ctx.fillRect(x + 17, y + 7, 3, 5);
  ctx.fillStyle = agent.hair; ctx.fillRect(x + 5, y + 1, 14, 5);
  ctx.fillRect(x + 4, y + 4, 3, 4); ctx.fillRect(x + 17, y + 4, 3, 3);
  ctx.fillStyle = "#443b36"; ctx.fillRect(x + 9, y + 8, 2, 2); ctx.fillRect(x + 14, y + 8, 2, 2);
  ctx.fillStyle = "#b87963"; ctx.fillRect(x + 11, y + 11, 3, 1);
  ctx.fillStyle = agent.color; ctx.fillRect(x + 11, y + 15, 3, 6);

  if (["THINKING", "PLANNING", "RESEARCHING", "REVIEWING"].includes(mode)) {
    ctx.fillStyle = "#fff7dd"; ctx.fillRect(x + 22, y - 20, 16, 13);
    ctx.fillStyle = mode === "REVIEWING" ? "#68a363" : "#8b6950";
    if (mode === "REVIEWING") { ctx.fillRect(x + 27, y - 15, 3, 2); ctx.fillRect(x + 30, y - 13, 6, 2); }
    else if (mode === "RESEARCHING") { ctx.fillRect(x + 27, y - 16, 7, 2); ctx.fillRect(x + 28, y - 12, 5, 2); }
    else { ctx.fillRect(x + 27, y - 15, 7, 2); ctx.fillRect(x + 27, y - 11, 4, 2); }
  } else if (mode === "TYPING" || mode === "WORKING") {
    ctx.fillStyle = "#d9f0c1"; ctx.fillRect(x + 21, y + 13, 9, 7);
    ctx.fillStyle = "#64845e"; ctx.fillRect(x + 23, y + 15 + (shift ? 1 : 0), 5, 2);
  }
  if (visual?.receive) {
    ctx.fillStyle = "#fff0b8"; ctx.fillRect(x + 21, y - 24, 18, 12);
    ctx.fillStyle = "#b66a3c"; ctx.fillRect(x + 28, y - 21, 3, 7);
    ctx.fillRect(x + 25, y - 16, 9, 2);
  }
  if (visual?.completion) {
    ctx.fillStyle = "#f5c85f"; ctx.fillRect(x + 23, y - 24, 3, 3); ctx.fillRect(x + 29, y - 24, 3, 3);
    ctx.fillRect(x + 25, y - 21, 5, 3); ctx.fillRect(x + 23, y - 18, 3, 3); ctx.fillRect(x + 29, y - 18, 3, 3);
  }

  // Backend status badge and selected outline.
  ctx.fillStyle = "#fff8e9"; ctx.fillRect(x + 2, y - 12, 21, 9);
  ctx.fillStyle = color; ctx.fillRect(x + 4, y - 10, 5, 5);
  ctx.fillStyle = "#5c4c3d"; ctx.fillRect(x + 11, y - 9, 9, 2);
  if (active) {
    const pulse = Math.floor(time / 170) % 2;
    ctx.fillStyle = pulse ? "#f7f1c6" : "#80c98d";
    ctx.fillRect(x + 4, y - 10, 5, 5);
    ctx.fillStyle = pulse ? "#5f9e6f" : "#b4e6a2";
    ctx.fillRect(x + 21, y - 10, 3, 2); ctx.fillRect(x + 25, y - 10 - pulse, 3, 2);
  }
  if (status === "queued") {
    ctx.fillStyle = "#fff6df"; ctx.fillRect(x + 19, y - 22, 19, 12);
    ctx.fillStyle = "#ad7a37"; ctx.font = "bold 10px monospace";
    ctx.fillText("...", x + 22, y - 13);
  } else if (status === "waiting") {
    ctx.fillStyle = "#eaf5f5"; ctx.fillRect(x + 19, y - 22, 19, 12);
    ctx.fillStyle = "#4b7f88"; ctx.font = "bold 10px monospace"; ctx.fillText("...", x + 22, y - 13);
  } else if (status === "failed") {
    ctx.fillStyle = "#fff2ed"; ctx.fillRect(x + 19, y - 23, 14, 14);
    ctx.fillStyle = "#c84d40"; ctx.font = "bold 12px monospace"; ctx.fillText("!", x + 24, y - 12);
  } else if (status === "completed" || status === "succeeded") {
    ctx.fillStyle = "#edf5e9"; ctx.fillRect(x + 19, y - 22, 17, 13);
    ctx.fillStyle = "#4e8a54"; ctx.font = "bold 11px monospace"; ctx.fillText("OK", x + 21, y - 12);
  } else if (status === "retrying") {
    ctx.fillStyle = "#fff1e5"; ctx.fillRect(x + 19, y - 22, 19, 13);
    ctx.fillStyle = "#b76131"; ctx.font = "bold 9px monospace"; ctx.fillText("RE", x + 21, y - 12);
  }

  ctx.font = "bold 10px monospace";
  const labelWidth = Math.max(35, ctx.measureText(agent.name).width + 10);
  ctx.fillStyle = selected ? "#493d32" : "rgba(73,61,50,.86)";
  ctx.fillRect(x + 12 - labelWidth / 2, y + 34, labelWidth, 14);
  ctx.fillStyle = "#fff4df";
  ctx.fillText(agent.name, x + 12 - ctx.measureText(agent.name).width / 2, y + 44);
  const progress = Number(state?.progress);
  if (active && Number.isFinite(progress)) {
    ctx.fillStyle = "rgba(58,49,38,.3)"; ctx.fillRect(x + 1, y + 50, 23, 3);
    ctx.fillStyle = status === "retrying" ? "#d68245" : "#68a276";
    ctx.fillRect(x + 1, y + 50, Math.round(23 * Math.max(0, Math.min(100, progress)) / 100), 3);
  }
  if (selected) {
    ctx.strokeStyle = "#f0bd66"; ctx.lineWidth = 2;
    ctx.strokeRect(x - 4, y - 25, 31, 74);
  }
  return { x, y, status, statusText: statusLabel(status) };
}
