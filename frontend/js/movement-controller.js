import { agents } from "./agents.js";

const stationById = new Map(agents.map(agent => [agent.id, agent]));
const HANDOFF = { x: 480, y: 432 };
const INBOX = { x: 480, y: 610 };

function centerFor(agentId) {
  const station = stationById.get(agentId);
  return station ? { x: station.x + 12, y: station.y + 16 } : null;
}

function pathToHandoff(point) {
  if (!point) return [HANDOFF];
  const path = [{ ...point }];
  // Route around the shared rug/table instead of crossing its furniture footprint.
  if (point.x >= 300 && point.x <= 680) {
    const sideX = point.x < HANDOFF.x ? 280 : 680;
    path.push({ x: sideX, y: point.y });
    path.push({ x: sideX, y: HANDOFF.y });
  } else {
    path.push({ x: point.x, y: HANDOFF.y });
  }
  path.push({ ...HANDOFF });
  return compact(path);
}

function compact(path) {
  return path.filter((point, index) => index === 0 || point.x !== path[index - 1].x || point.y !== path[index - 1].y);
}

function routeBetween(source, target) {
  const from = source ? pathToHandoff(source) : [{ ...INBOX }, { ...HANDOFF }];
  const to = pathToHandoff(target).reverse();
  return compact([...from, ...to.slice(1)]);
}

function pointOnPath(path, fraction) {
  const segments = [];
  let total = 0;
  for (let index = 1; index < path.length; index += 1) {
    const start = path[index - 1];
    const end = path[index];
    const length = Math.hypot(end.x - start.x, end.y - start.y);
    segments.push({ start, end, length, offset: total });
    total += length;
  }
  if (!total) return path[0] || { x: 0, y: 0 };
  const distance = Math.max(0, Math.min(1, fraction)) * total;
  const segment = segments.find(item => distance <= item.offset + item.length) || segments.at(-1);
  const ratio = segment.length ? (distance - segment.offset) / segment.length : 1;
  return {
    x: segment.start.x + (segment.end.x - segment.start.x) * ratio,
    y: segment.start.y + (segment.end.y - segment.start.y) * ratio,
  };
}

export class MovementController {
  constructor({ durationMs = 1450 } = {}) {
    this.durationMs = durationMs;
    this.queue = [];
    this.active = null;
    this.seenTransfers = new Set();
  }

  enqueue({ key, sourceId = null, targetId, sourceTaskId = null, targetTaskId = null, origin = null }) {
    if (!targetId || sourceId === targetId) return false;
    const transferKey = key || `${sourceTaskId || "inbox"}:${targetTaskId || targetId}`;
    if (this.seenTransfers.has(transferKey)) return false;
    this.seenTransfers.add(transferKey);
    if (this.seenTransfers.size > 2000) this.seenTransfers.delete(this.seenTransfers.values().next().value);
    const source = origin || centerFor(sourceId);
    const target = centerFor(targetId);
    if (!target) return false;
    this.queue.push({
      key: transferKey, sourceId, targetId, sourceTaskId, targetTaskId,
      origin: source || { ...HANDOFF }, target, path: routeBetween(source, target),
      sourcePath: source ? pathToHandoff(source) : [],
      startedAt: null,
    });
    return true;
  }

  enqueueInbox({ key, targetId = "ceo", targetTaskId }) {
    return this.enqueue({ key, targetId, targetTaskId, origin: INBOX });
  }

  cancelAll() {
    this.queue = [];
    this.active = null;
    this.seenTransfers.clear();
  }

  frame(now, agentStates = []) {
    if (!this.active && this.queue.length) {
      this.active = this.queue.shift();
      this.active.startedAt = now;
    }
    const visualByAgent = new Map();
    if (!this.active) return { visualByAgent, document: null };
    const transfer = this.active;
    const elapsed = Math.max(0, now - transfer.startedAt);
    const progress = Math.min(1, elapsed / this.durationMs);
    const stateByAgent = new Map(agentStates.map(state => [state.agent, state]));
    const sourceState = transfer.sourceId ? stateByAgent.get(transfer.sourceId) : null;
    const sourceCanWalk = sourceState && !["working", "running", "failed", "retrying"].includes(sourceState.status);

    if (transfer.sourceId && sourceCanWalk && transfer.sourcePath.length > 1) {
      const walkProgress = progress < 0.44 ? progress / 0.44 : (progress - 0.44) / 0.56;
      const position = progress < 0.44
        ? pointOnPath(transfer.sourcePath, walkProgress)
        : pointOnPath([...transfer.sourcePath].reverse(), Math.max(0, walkProgress));
      visualByAgent.set(transfer.sourceId, {
        mode: progress < 0.44 ? "WALKING" : "DELIVERING",
        position: { x: position.x - 12, y: position.y - 16 },
      });
    }

    if (progress >= 0.68 && progress < 0.98) {
      const targetState = stateByAgent.get(transfer.targetId);
      if (targetState && !["failed", "idle"].includes(targetState.status)) {
        visualByAgent.set(transfer.targetId, {
          ...(visualByAgent.get(transfer.targetId) || {}),
          receive: true,
        });
      }
    }

    const documentProgress = Math.max(0, Math.min(1, (progress - 0.08) / 0.8));
    const document = {
      ...pointOnPath(transfer.path, documentProgress),
      visible: progress >= 0.08 && progress < 0.9,
      targetId: transfer.targetId,
      transferKey: transfer.key,
    };
    if (progress >= 1) this.active = null;
    return { visualByAgent, document };
  }
}

export const movementGeometry = { centerFor, pathToHandoff, routeBetween, pointOnPath };
