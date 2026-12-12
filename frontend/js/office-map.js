import { agents } from "./agents.js";

export const WORLD = { width: 960, height: 640, tile: 40 };

function tileRect(ctx, x, y, color, inset = 1) {
  ctx.fillStyle = color;
  ctx.fillRect(x + inset, y + inset, WORLD.tile - inset * 2, WORLD.tile - inset * 2);
}

function drawPlant(ctx, x, y) {
  ctx.fillStyle = "#9a6b46"; ctx.fillRect(x + 8, y + 22, 24, 13);
  ctx.fillStyle = "#74513a"; ctx.fillRect(x + 6, y + 20, 28, 4);
  ctx.fillStyle = "#537c5c";
  ctx.fillRect(x + 18, y + 5, 5, 19); ctx.fillRect(x + 9, y + 10, 12, 5);
  ctx.fillRect(x + 21, y + 7, 11, 5); ctx.fillRect(x + 10, y + 16, 11, 5);
  ctx.fillStyle = "#79a06d"; ctx.fillRect(x + 15, y + 5, 5, 5); ctx.fillRect(x + 26, y + 8, 5, 4);
}

function drawCabinet(ctx, x, y, w = 74, h = 36) {
  ctx.fillStyle = "#9d714d"; ctx.fillRect(x, y, w, h);
  ctx.fillStyle = "#bc8b5c"; ctx.fillRect(x + 2, y + 2, w - 4, 4);
  ctx.fillStyle = "#80593e"; ctx.fillRect(x + 3, y + 9, w - 6, h - 12);
  ctx.strokeStyle = "#c89b6e"; ctx.lineWidth = 2;
  ctx.strokeRect(x + 5, y + 11, w / 2 - 6, h - 16);
  ctx.strokeRect(x + w / 2 + 1, y + 11, w / 2 - 7, h - 16);
  ctx.fillStyle = "#dfba86"; ctx.fillRect(x + w / 2 - 2, y + h / 2, 3, 3);
  ctx.fillRect(x + w / 2 + 2, y + h / 2, 3, 3);
}

function drawDesk(ctx, centerX, topY, color = "#98704e", width = 82, height = 34, executive = false, working = false) {
  const x = centerX - width / 2;
  ctx.fillStyle = "rgba(56,42,31,.22)"; ctx.fillRect(x + 4, topY + height, width, 8);
  ctx.fillStyle = "#684b37"; ctx.fillRect(x + 5, topY + height - 2, 7, 17);
  ctx.fillRect(x + width - 12, topY + height - 2, 7, 17);
  ctx.fillStyle = color; ctx.fillRect(x, topY, width, height);
  ctx.fillStyle = executive ? "#d6b18a" : "#bd956d";
  ctx.fillRect(x + 3, topY + 3, width - 6, 4);
  ctx.fillStyle = "#443e47"; ctx.fillRect(centerX - 13, topY + 6, 26, 17);
  ctx.fillStyle = working ? "#9cdda9" : "#7eb6bd"; ctx.fillRect(centerX - 10, topY + 8, 20, 11);
  if (working) {
    ctx.fillStyle = "#e8ffc0"; ctx.fillRect(centerX - 7, topY + 10, 5, 2);
    ctx.fillStyle = "#4d9273"; ctx.fillRect(centerX + 1, topY + 10, 6, 2);
  }
  ctx.fillStyle = "#d5c4a4"; ctx.fillRect(centerX - 4, topY + 23, 8, 2);
  ctx.fillStyle = "#dfc07e"; ctx.fillRect(x + width - 12, topY + 8, 5, 5);
  if (executive) {
    ctx.fillStyle = "#d9c29d"; ctx.fillRect(x + 10, topY + 12, 12, 8);
    ctx.fillStyle = "#b59670"; ctx.fillRect(x + 12, topY + 14, 8, 2);
  }
}

function drawChair(ctx, centerX, y) {
  ctx.fillStyle = "#52515a"; ctx.fillRect(centerX - 13, y, 26, 15);
  ctx.fillStyle = "#77717a"; ctx.fillRect(centerX - 10, y + 3, 20, 8);
  ctx.fillStyle = "#3e3d46"; ctx.fillRect(centerX - 4, y + 15, 8, 12);
  ctx.fillRect(centerX - 12, y + 25, 24, 4);
}

export function drawOfficeMap(ctx, stateByAgent = new Map()) {
  const { width, height, tile } = WORLD;
  for (let row = 0; row < height / tile; row += 1) {
    for (let col = 0; col < width / tile; col += 1) {
      const shade = (row + col) % 2 === 0 ? "#d7c8a8" : "#d2c2a1";
      tileRect(ctx, col * tile, row * tile, shade, 1);
      ctx.fillStyle = "rgba(116,90,62,.11)";
      ctx.fillRect(col * tile + 4, row * tile + 4, 1, 1);
    }
  }

  // A rug anchors the shared planning table and makes the room read as one space.
  ctx.fillStyle = "#b7795d"; ctx.fillRect(326, 260, 314, 150);
  ctx.fillStyle = "#d19671"; ctx.fillRect(334, 268, 298, 134);
  ctx.strokeStyle = "#f0c08c"; ctx.lineWidth = 3; ctx.strokeRect(346, 280, 274, 110);
  for (let i = 0; i < 7; i += 1) {
    ctx.fillStyle = i % 2 ? "#ad715d" : "#e0a77d";
    ctx.fillRect(360 + i * 36, 323, 18, 4);
  }

  // Perimeter walls, lower entry, framed windows.
  ctx.fillStyle = "#805c47"; ctx.fillRect(0, 0, width, 24); ctx.fillRect(0, 0, 24, height);
  ctx.fillRect(width - 24, 0, 24, height); ctx.fillRect(0, height - 24, 426, 24);
  ctx.fillRect(534, height - 24, width - 534, 24);
  ctx.fillStyle = "#a87957"; ctx.fillRect(0, 20, width, 5);
  ctx.fillRect(20, 24, 5, height - 48); ctx.fillRect(width - 25, 24, 5, height - 48);
  ctx.fillStyle = "#deba89"; ctx.fillRect(426, height - 28, 108, 4);
  ctx.fillStyle = "#526b62"; ctx.fillRect(435, height - 20, 90, 7);
  ctx.fillStyle = "#8ab8b0"; ctx.fillRect(80, 5, 128, 15); ctx.fillRect(642, 5, 128, 15);
  ctx.fillStyle = "#c3e0d2"; ctx.fillRect(85, 8, 118, 9); ctx.fillRect(647, 8, 118, 9);
  ctx.fillStyle = "#8d6248"; ctx.fillRect(140, 4, 4, 18); ctx.fillRect(702, 4, 4, 18);

  // Reception shelf, storage, plants, meeting table.
  drawCabinet(ctx, 48, 62, 110, 42);
  drawCabinet(ctx, 796, 62, 112, 42);
  drawCabinet(ctx, 818, 468, 88, 38);
  drawPlant(ctx, 184, 58); drawPlant(ctx, 750, 58); drawPlant(ctx, 36, 556); drawPlant(ctx, 892, 548);
  ctx.fillStyle = "#806044"; ctx.fillRect(386, 309, 196, 67);
  ctx.fillStyle = "#a77e59"; ctx.fillRect(392, 306, 184, 58);
  ctx.fillStyle = "#d3b189"; ctx.fillRect(404, 312, 160, 5);
  ctx.fillStyle = "#72533d"; ctx.fillRect(414, 329, 138, 17);
  ctx.fillStyle = "#e3d2b4"; ctx.fillRect(424, 332, 25, 10); ctx.fillRect(468, 332, 25, 10);
  ctx.fillRect(512, 332, 25, 10);
  // A notice board and a small water station add office detail without crowding the floor.
  ctx.fillStyle = "#855b43"; ctx.fillRect(250, 35, 118, 15);
  ctx.fillStyle = "#d8b685"; ctx.fillRect(257, 38, 20, 8); ctx.fillRect(285, 38, 20, 8);
  ctx.fillStyle = "#8a684b"; ctx.fillRect(580, 48, 27, 35);
  ctx.fillStyle = "#80b5ad"; ctx.fillRect(586, 54, 15, 15); ctx.fillStyle = "#e2d0ad"; ctx.fillRect(584, 71, 19, 8);

  for (const person of agents) {
    const centerX = person.x + 12;
    const deskY = person.y - 39;
    drawChair(ctx, centerX, person.y + 20);
    const status = String(stateByAgent.get(person.id)?.status || "idle").toLowerCase();
    const working = ["working", "running", "retrying"].includes(status);
    drawDesk(ctx, centerX, deskY, person.id === "ceo" ? "#79563c" : "#98704e",
      person.id === "ceo" ? 106 : 82, person.id === "ceo" ? 38 : 34, person.id === "ceo", working);
    // Small desk objects give each work zone a lived-in cue.
    ctx.fillStyle = person.color; ctx.fillRect(centerX - 33, deskY + 11, 7, 7);
    ctx.fillStyle = "#e5d6bb"; ctx.fillRect(centerX + 25, deskY + 10, 8, 9);
  }

  ctx.fillStyle = "rgba(69,52,38,.72)";
  ctx.font = "bold 10px monospace";
  ctx.fillText("MEETING TABLE", 432, 299);
  ctx.fillText("MICHAEL'S OFFICE", 278, 128);
  ctx.fillText("ENTRY", 468, 626);
}
