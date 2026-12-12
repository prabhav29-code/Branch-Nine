import { drawAgent } from "./agent-sprite.js";
import { drawOfficeMap, WORLD } from "./office-map.js";

export function createOfficeWorld(canvas, onSelect) {
  const ctx = canvas.getContext("2d", { alpha: false });
  let agentCatalog = [];
  let agentStates = [];
  let animationController = null;
  let selected = "ceo";
  let zoom = 1;
  let panX = 0;
  let panY = 0;
  let dimensions = { width: 1, height: 1, dpr: 1 };
  let dragging = null;
  const pointers = new Map();
  let pinchStart = null;
  let lastFrame = 0;
  let stopped = false;
  let animationFrame = null;

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    dimensions = { width: Math.max(1, rect.width), height: Math.max(1, rect.height), dpr };
    canvas.width = Math.round(dimensions.width * dpr);
    canvas.height = Math.round(dimensions.height * dpr);
    renderWorld(performance.now());
  }

  function fitTransform() {
    const scale = Math.min(dimensions.width / WORLD.width, dimensions.height / WORLD.height) * zoom;
    return {
      scale,
      x: (dimensions.width - WORLD.width * scale) / 2 + panX,
      y: (dimensions.height - WORLD.height * scale) / 2 + panY,
    };
  }

  function renderWorld(now) {
    if (stopped) return;
    lastFrame = now;
    const { dpr, width, height } = dimensions;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = "#cfc09f"; ctx.fillRect(0, 0, width, height);
    const transform = fitTransform();
    ctx.translate(transform.x, transform.y);
    ctx.scale(transform.scale, transform.scale);
    const frame = animationController?.frame(now) || { visualByAgent: new Map(), document: null };
    const stateById = new Map(agentStates.map(item => [item.agent, item]));
    drawOfficeMap(ctx, stateById);
    for (const person of agentCatalog) {
      drawAgent(ctx, person, stateById.get(person.id), person.id === selected, now,
        frame.visualByAgent.get(person.id));
    }
    if (frame.document?.visible) {
      const { x, y } = frame.document;
      ctx.fillStyle = "#78563e"; ctx.fillRect(Math.round(x - 6), Math.round(y - 7), 13, 16);
      ctx.fillStyle = "#fff2cd"; ctx.fillRect(Math.round(x - 5), Math.round(y - 6), 11, 13);
      ctx.fillStyle = "#cf8b52"; ctx.fillRect(Math.round(x - 3), Math.round(y - 3), 7, 2);
      ctx.fillRect(Math.round(x - 3), Math.round(y + 1), 5, 2);
    }
  }

  function tick(now) {
    if (stopped) return;
    if (now - lastFrame >= 33) renderWorld(now);
    animationFrame = requestAnimationFrame(tick);
  }

  function hitTest(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    const transform = fitTransform();
    const px = (clientX - rect.left - transform.x) / transform.scale;
    const py = (clientY - rect.top - transform.y) / transform.scale;
    return agentCatalog.find(person => px >= person.x - 10 && px <= person.x + 38
      && py >= person.y - 25 && py <= person.y + 52);
  }

  canvas.addEventListener("pointerdown", event => {
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    dragging = { x: event.clientX, y: event.clientY, panX, panY, moved: false };
    canvas.setPointerCapture(event.pointerId);
    if (pointers.size === 2) {
      const [first, second] = [...pointers.values()];
      pinchStart = { distance: Math.hypot(second.x - first.x, second.y - first.y), zoom };
      dragging.moved = true;
    }
  });
  canvas.addEventListener("pointermove", event => {
    if (pointers.has(event.pointerId)) pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.size >= 2 && pinchStart) {
      const [first, second] = [...pointers.values()];
      const distance = Math.hypot(second.x - first.x, second.y - first.y);
      if (pinchStart.distance > 0) setZoom(pinchStart.zoom * distance / pinchStart.distance);
      return;
    }
    if (!dragging) return;
    const dx = event.clientX - dragging.x;
    const dy = event.clientY - dragging.y;
    if (Math.abs(dx) + Math.abs(dy) > 5) dragging.moved = true;
    if (dragging.moved) {
      panX = dragging.panX + dx;
      panY = dragging.panY + dy;
    }
  });
  canvas.addEventListener("pointerup", event => {
    pointers.delete(event.pointerId);
    if (pinchStart) {
      pinchStart = null;
      dragging = null;
      return;
    }
    if (!dragging) return;
    if (!dragging.moved) {
      const person = hitTest(event.clientX, event.clientY);
      if (person) select(person.id);
    }
    dragging = null;
  });
  canvas.addEventListener("pointercancel", event => {
    pointers.delete(event.pointerId);
    pinchStart = null;
    dragging = null;
  });
  canvas.addEventListener("wheel", event => {
    event.preventDefault();
    setZoom(zoom + (event.deltaY < 0 ? 0.08 : -0.08));
  }, { passive: false });

  const observer = new ResizeObserver(resize);
  observer.observe(canvas);
  resize();

  function select(id) {
    selected = id;
    onSelect(id);
    renderWorld(performance.now());
  }
  function setZoom(value) {
    zoom = Math.max(0.82, Math.min(1.55, value));
    renderWorld(performance.now());
    return zoom;
  }
  function reset() {
    zoom = 1; panX = 0; panY = 0;
    renderWorld(performance.now());
    return zoom;
  }
  function update({ catalog, states, selectedAgent, controller }) {
    if (catalog) agentCatalog = catalog;
    if (states) agentStates = states;
    if (selectedAgent) selected = selectedAgent;
    if (controller) animationController = controller;
    renderWorld(performance.now());
  }
  function destroy() {
    stopped = true;
    observer.disconnect();
    if (animationFrame !== null) cancelAnimationFrame(animationFrame);
  }
  animationFrame = requestAnimationFrame(tick);
  return { update, select, setZoom, reset, destroy };
}
