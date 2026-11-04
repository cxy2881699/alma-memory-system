// Layered 3D memory map: agents → raw turns → memories (with entities as hubs) → consolidated insights.
// Each layer is a horizontal plane; light flows along links in the direction knowledge was extracted.
import * as THREE from "/static/vendor/three.module.min.js";
import { OrbitControls } from "/static/vendor/OrbitControls.js";
import { EffectComposer } from "/static/vendor/jsm/postprocessing/EffectComposer.js";
import { RenderPass } from "/static/vendor/jsm/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "/static/vendor/jsm/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "/static/vendor/jsm/postprocessing/OutputPass.js";

const LAYERS = {
  agent: { y: -66, name: "Agent", note: "谁在和你一起工作" },
  event: { y: -30, name: "原始对话", note: "每一轮对话原文" },
  memory: { y: 6, name: "记忆 · 实体", note: "从对话中提取的事实、决定、经验，围绕实体聚集" },
  core: { y: 46, name: "整合认识", note: "睡眠整理从多条记忆中提炼的规律" },
};
const layerOf = (node) => LAYERS[node.kind === "entity" ? "memory" : node.kind];

const ENTITY_COLORS = {
  person: 0xffa45c, project: 0x6cc8ff, component: 0xa48bff, tool: 0x4fe0b5,
  organization: 0xff6fa3, concept: 0xf3dc5c, place: 0xb9d4c0, other: 0xd5dde0,
};
const MEMORY_COLORS = {
  decision: 0x52e38f, convention: 0x3cc8dc, preference: 0xffb84d, fact: 0x8eb4ff,
  experience: 0xff7f5c, event: 0xd18cff, todo: 0xffe066, insight: 0xfff3c4,
};
const AGENT_COLORS = [0x7ee8ff, 0xff9de2, 0xb6ff8a, 0xffd36e, 0xa9a6ff, 0xff8f6b];
const LINKS = {
  captured: { color: 0x3f6f8f, name: "采集", flow: true, speed: 0.35 },
  extracted: { color: 0x58d6ff, name: "提取", flow: true, speed: 0.45 },
  about: { color: 0x3fa17f, name: "涉及", flow: false },
  derived_from: { color: 0xffcf5a, name: "整合", flow: true, speed: 0.3 },
  supersedes: { color: 0xff5d5d, name: "取代", flow: true, speed: 0.6 },
  contradicts: { color: 0xff3df0, name: "矛盾", flow: false },
  refines: { color: 0x7aa7ff, name: "细化", flow: false },
};
const NAMES = {
  person: "人物", project: "项目", component: "模块", tool: "工具", organization: "组织", concept: "概念", place: "地点",
  other: "其他", decision: "决定", convention: "约定", preference: "偏好", fact: "事实", experience: "经验", event: "经历",
  todo: "待办", insight: "整合认识", active: "有效", review: "待复核", disputed: "有争议", superseded: "已被取代",
  deprecated: "已弃用", claude: "Claude Code", codex: "Codex", cursor: "Cursor", openclaw: "OpenClaw", dsh: "DeepSeek Harness",
};
const hex = (color) => `#${color.toString(16).padStart(6, "0")}`;
const short = (text, n) => (text.length > n ? `${text.slice(0, n)}…` : text);
const when = (iso) => (iso ? new Date(iso).toLocaleString("zh-CN", { hour12: false, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "");

function glowTexture() {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 128;
  const context = canvas.getContext("2d");
  const gradient = context.createRadialGradient(64, 64, 0, 64, 64, 64);
  gradient.addColorStop(0, "rgba(255,255,255,1)");
  gradient.addColorStop(0.25, "rgba(255,255,255,0.55)");
  gradient.addColorStop(1, "rgba(255,255,255,0)");
  context.fillStyle = gradient;
  context.fillRect(0, 0, 128, 128);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

function textSprite(text, color, size = 44, opacity = 1) {
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  const font = `600 ${size}px -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif`;
  context.font = font;
  canvas.width = Math.ceil(context.measureText(text).width) + 24;
  canvas.height = Math.ceil(size * 1.5);
  context.font = font;
  context.fillStyle = hex(color);
  context.textBaseline = "middle";
  context.shadowColor = "rgba(0,0,0,0.9)";
  context.shadowBlur = 8;
  context.fillText(text, 12, canvas.height / 2);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, transparent: true, depthWrite: false, opacity }));
  sprite.scale.set((canvas.width / canvas.height) * (size / 11), size / 11, 1);
  return sprite;
}

function element(container, tag, css, html = "") {
  const node = document.createElement(tag);
  node.style.cssText = css;
  node.innerHTML = html;
  container.append(node);
  return node;
}

const escapeHTML = (text) => String(text ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

export function mountGraph(container, data, { onSelect }) {
  container.replaceChildren();
  const agentIds = data.nodes.filter((n) => n.kind === "agent").map((n) => n.id).sort();
  const agentColor = (id) => AGENT_COLORS[Math.max(0, agentIds.indexOf(id)) % AGENT_COLORS.length];
  const colorOf = (node) => {
    if (node.kind === "agent") return agentColor(node.id);
    if (node.kind === "event") return agentColor(node.agent);
    if (node.kind === "entity") return ENTITY_COLORS[node.type] ?? ENTITY_COLORS.other;
    if (node.kind === "core") return MEMORY_COLORS.insight;
    return MEMORY_COLORS[node.type] ?? MEMORY_COLORS.fact;
  };

  // ------------------------------------------------------------------ graph model
  const nodes = data.nodes.map((node, i) => ({
    ...node, i, time: node.t ? Date.parse(node.t) : 0,
    pos: new THREE.Vector3((Math.random() - 0.5) * 60, layerOf(node).y, (Math.random() - 0.5) * 60),
    vel: new THREE.Vector3(), degree: 0, out: [], in: [],
  }));
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const links = data.links.map((link) => ({ ...link, a: byId.get(link.source), b: byId.get(link.target) })).filter((l) => l.a && l.b);
  for (const link of links) {
    link.a.degree += 1;
    link.b.degree += 1;
    link.a.out.push(link);
    link.b.in.push(link);
  }
  // Agents stand evenly on a ring; turns, memories and insights settle above whoever produced them.
  agentIds.forEach((id, k) => {
    const angle = (k / Math.max(agentIds.length, 1)) * Math.PI * 2;
    const radius = agentIds.length > 1 ? 34 : 0;
    byId.get(id).pos.set(Math.cos(angle) * radius, LAYERS.agent.y, Math.sin(angle) * radius);
  });
  // Agents have no timestamp: they appear with their first turn.
  for (const node of nodes) {
    if (node.kind === "agent") node.time = Math.min(...node.out.map((l) => l.b.time).filter(Boolean), Date.now());
    if (!node.time) node.time = Math.min(...[...node.in, ...node.out].map((l) => (l.a === node ? l.b : l.a).time).filter(Boolean), Date.now());
  }

  // ------------------------------------------------------------------ scene
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.setClearColor(0x010407);
  container.append(renderer.domElement);
  const scene = new THREE.Scene();
  scene.fog = new THREE.FogExp2(0x010407, 0.0022);
  const camera = new THREE.PerspectiveCamera(50, 1, 0.1, 6000);
  camera.position.set(150, 40, 190);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.autoRotate = true;
  controls.autoRotateSpeed = 0.35;
  controls.target.set(0, -6, 0);
  controls.addEventListener("start", () => { controls.autoRotate = false; });

  const composer = new EffectComposer(renderer);
  composer.addPass(new RenderPass(scene, camera));
  const bloom = new UnrealBloomPass(new THREE.Vector2(800, 600), 0.85, 0.5, 0.2);
  composer.addPass(bloom);
  composer.addPass(new OutputPass());

  const glow = glowTexture();
  const disposables = [glow];

  // Star dust
  const starPositions = new Float32Array(2400 * 3);
  for (let i = 0; i < starPositions.length; i += 3) {
    const direction = new THREE.Vector3().randomDirection().multiplyScalar(600 + Math.random() * 900);
    starPositions.set([direction.x, direction.y, direction.z], i);
  }
  const starGeometry = new THREE.BufferGeometry();
  starGeometry.setAttribute("position", new THREE.BufferAttribute(starPositions, 3));
  const stars = new THREE.Points(starGeometry, new THREE.PointsMaterial({ color: 0x5a7d8c, size: 1.4, map: glow, transparent: true, depthWrite: false }));
  scene.add(stars);
  disposables.push(starGeometry, stars.material);

  // Layer planes
  const planes = [];
  for (const [kind, layer] of Object.entries(LAYERS)) {
    if (!nodes.some((n) => layerOf(n) === layer)) continue;
    const disc = new THREE.Mesh(new THREE.CircleGeometry(1, 96), new THREE.MeshBasicMaterial({
      color: kind === "core" ? 0x6b5a1e : 0x0f3b4a, transparent: true, opacity: 0.06, side: THREE.DoubleSide, depthWrite: false,
    }));
    disc.rotation.x = -Math.PI / 2;
    disc.position.y = layer.y - 0.5;
    const ring = new THREE.Mesh(new THREE.RingGeometry(0.985, 1, 128), new THREE.MeshBasicMaterial({
      color: kind === "core" ? 0xffcf5a : 0x3fb8d8, transparent: true, opacity: 0.35, side: THREE.DoubleSide, depthWrite: false,
    }));
    ring.rotation.x = -Math.PI / 2;
    ring.position.y = layer.y - 0.5;
    const label = textSprite(layer.name, kind === "core" ? 0xffd77a : 0x7fd3ea, 72, 0.9);
    scene.add(disc, ring, label);
    planes.push({ layer, disc, ring, label });
    disposables.push(disc.geometry, disc.material, ring.geometry, ring.material, label.material.map, label.material);
  }

  // Nodes: a solid core plus an additive halo; bloom does the rest.
  const sphere = new THREE.SphereGeometry(1, 24, 16);
  const torus = new THREE.TorusGeometry(1.7, 0.12, 8, 64);
  disposables.push(sphere, torus);
  const meshes = [];
  for (const node of nodes) {
    const color = colorOf(node);
    const inactive = node.status === "deprecated" || node.status === "superseded";
    node.radius = { agent: 3.6, event: 0.55, memory: 1.25, core: 2.4, entity: 1.8 + Math.sqrt(node.degree) * 0.45 }[node.kind];
    node.baseOpacity = inactive ? 0.28 : 1;
    const mesh = new THREE.Mesh(sphere, new THREE.MeshBasicMaterial({ color, transparent: true, opacity: node.baseOpacity }));
    mesh.scale.setScalar(node.radius);
    mesh.userData.node = node;
    const halo = new THREE.Sprite(new THREE.SpriteMaterial({ map: glow, color, transparent: true, opacity: 0.55 * node.baseOpacity,
      blending: THREE.AdditiveBlending, depthWrite: false }));
    halo.scale.setScalar(node.radius * (node.kind === "event" ? 5 : 4.2));
    node.mesh = mesh;
    node.halo = halo;
    disposables.push(mesh.material, halo.material);
    scene.add(mesh, halo);
    meshes.push(mesh);
    if (node.kind === "agent") {
      node.orbit = new THREE.Mesh(torus, new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.8 }));
      node.orbit.scale.setScalar(node.radius * 0.9);
      scene.add(node.orbit);
      disposables.push(node.orbit.material);
    }
    const labelText = node.kind === "agent" ? `${NAMES[node.type] || node.type} · ${node.label.split("@")[1] || ""}`
      : node.kind === "entity" ? node.label : node.kind === "core" ? `✦ ${short(node.label, 16)}` : "";
    if (labelText) {
      node.sprite = textSprite(labelText, color, node.kind === "agent" ? 56 : node.kind === "core" ? 46 : 42);
      scene.add(node.sprite);
      disposables.push(node.sprite.material.map, node.sprite.material);
    }
  }

  // Links: one LineSegments per type (own colour), plus light pulses flowing source → target.
  const linkGroups = {};
  for (const [type, style] of Object.entries(LINKS)) {
    const group = links.filter((l) => l.type === type);
    if (!group.length) continue;
    const positions = new Float32Array(group.length * 6);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    const material = new THREE.LineBasicMaterial({ color: style.color, transparent: true, opacity: type === "captured" ? 0.22 : 0.5,
      blending: THREE.AdditiveBlending, depthWrite: false });
    const lines = new THREE.LineSegments(geometry, material);
    scene.add(lines);
    disposables.push(geometry, material);
    linkGroups[type] = { group, positions, geometry, material, baseOpacity: material.opacity };
  }
  const flowing = links.filter((l) => LINKS[l.type] && LINKS[l.type].flow);
  const pulseCount = flowing.length * 2;
  const pulsePositions = new Float32Array(pulseCount * 3);
  const pulseColors = new Float32Array(pulseCount * 3);
  const pulses = [];
  flowing.forEach((link, i) => {
    const color = new THREE.Color(LINKS[link.type].color);
    for (let k = 0; k < 2; k += 1) {
      pulses.push({ link, offset: Math.random() + k * 0.5, speed: LINKS[link.type].speed * (0.8 + Math.random() * 0.4) });
      pulseColors.set([color.r, color.g, color.b], (i * 2 + k) * 3);
    }
  });
  const pulseGeometry = new THREE.BufferGeometry();
  pulseGeometry.setAttribute("position", new THREE.BufferAttribute(pulsePositions, 3));
  pulseGeometry.setAttribute("color", new THREE.BufferAttribute(pulseColors, 3));
  const pulseMaterial = new THREE.PointsMaterial({ size: 2.6, map: glow, vertexColors: true, transparent: true,
    blending: THREE.AdditiveBlending, depthWrite: false });
  scene.add(new THREE.Points(pulseGeometry, pulseMaterial));
  disposables.push(pulseGeometry, pulseMaterial);

  // ------------------------------------------------------------------ layout
  // Force simulation in the horizontal plane only; each node keeps its layer height.
  const rest = { captured: 9, extracted: 8, about: 7, derived_from: 6, supersedes: 6, contradicts: 8, refines: 6 };
  const byLayer = Object.values(LAYERS).map((layer) => nodes.filter((n) => layerOf(n) === layer));
  let alpha = 1;
  const force = nodes.map(() => new THREE.Vector2());
  const d = new THREE.Vector2();
  function step() {
    for (const f of force) f.set(0, 0);
    for (const layer of byLayer) {
      for (let i = 0; i < layer.length; i += 1) {
        for (let j = i + 1; j < layer.length; j += 1) {
          const p = layer[i].pos;
          const q = layer[j].pos;
          d.set(p.x - q.x, p.z - q.z);
          const d2 = Math.max(d.lengthSq(), 1);
          d.multiplyScalar(140 / (d2 * Math.sqrt(d2)));
          force[layer[i].i].add(d);
          force[layer[j].i].sub(d);
        }
      }
    }
    for (const link of links) {
      d.set(link.b.pos.x - link.a.pos.x, link.b.pos.z - link.a.pos.z);
      const distance = Math.max(d.length(), 0.01);
      d.multiplyScalar(((distance - (rest[link.type] ?? 8) * 0.35) * 0.06) / distance);
      force[link.a.i].add(d);
      force[link.b.i].sub(d);
    }
    for (const node of nodes) {
      if (node.kind === "agent") continue;
      const f = force[node.i];
      f.x -= node.pos.x * 0.02;
      f.y -= node.pos.z * 0.02;
      node.vel.x = (node.vel.x + f.x * alpha) * 0.8;
      node.vel.z = (node.vel.z + f.y * alpha) * 0.8;
      const speed = Math.hypot(node.vel.x, node.vel.z);
      if (speed > 2) node.vel.multiplyScalar(2 / speed);
      node.pos.x += node.vel.x;
      node.pos.z += node.vel.z;
    }
    alpha *= 0.988;
  }
  for (let k = 0; k < 160; k += 1) step();

  let visibleUntil = Infinity;
  const shown = (node) => node.time <= visibleUntil;
  function place() {
    let reach = 20;
    for (const node of nodes) {
      reach = Math.max(reach, Math.hypot(node.pos.x, node.pos.z));
      const s = shown(node) ? node.radius : 0.0001;
      node.mesh.position.copy(node.pos);
      node.mesh.scale.setScalar(s);
      node.halo.position.copy(node.pos);
      node.halo.visible = shown(node);
      if (node.orbit) node.orbit.position.copy(node.pos);
      if (node.sprite) {
        node.sprite.position.set(node.pos.x, node.pos.y + node.radius + 2.4, node.pos.z);
        node.sprite.visible = shown(node);
      }
    }
    for (const plane of planes) {
      const r = reach + 14;
      plane.disc.scale.setScalar(r);
      plane.ring.scale.setScalar(r);
      plane.label.position.set(r + 6, plane.layer.y + 3, 0);
    }
    for (const { group, positions, geometry } of Object.values(linkGroups)) {
      group.forEach((link, i) => {
        const visible = shown(link.a) && shown(link.b);
        const a = link.a.pos;
        const b = visible ? link.b.pos : link.a.pos;
        positions.set([a.x, a.y, a.z, b.x, b.y, b.z], i * 6);
      });
      geometry.attributes.position.needsUpdate = true;
      geometry.computeBoundingSphere();
    }
    return reach;
  }

  // ------------------------------------------------------------------ overlays
  const base = "position:absolute;color:#d9ecf2;font-size:12px;line-height:1.55;";
  const glass = "background:rgba(6,16,22,.72);border:1px solid rgba(110,200,230,.22);border-radius:10px;backdrop-filter:blur(6px);";
  const tooltip = element(container, "div", `${base}${glass}display:none;max-width:320px;padding:8px 10px;pointer-events:none;z-index:3;`);
  const panel = element(container, "div", `${base}${glass}top:12px;right:12px;width:300px;max-height:calc(100% - 24px);overflow:auto;padding:12px 14px;display:none;z-index:2;`);
  const toolbar = element(container, "div", `${base}top:12px;left:12px;display:flex;gap:6px;z-index:2;`);
  const legend = element(container, "div", `${base}${glass}left:12px;bottom:12px;padding:8px 12px;max-width:calc(100% - 360px);z-index:2;`);
  const clock = element(container, "div", `${base}bottom:14px;right:16px;font-size:13px;color:#ffd77a;display:none;z-index:2;`);
  const swatch = (color, text) => `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${hex(color)};box-shadow:0 0 6px ${hex(color)};margin:0 4px 0 10px"></span>${text}`;
  const present = (kind) => [...new Set(nodes.filter((n) => n.kind === kind).map((n) => n.type))];
  legend.innerHTML = [
    agentIds.length ? `<div><b>Agent</b>${agentIds.map((id) => swatch(agentColor(id), escapeHTML(id))).join("")}</div>` : "",
    `<div><b>记忆</b>${present("memory").map((t) => swatch(MEMORY_COLORS[t] ?? MEMORY_COLORS.fact, NAMES[t] || t)).join("")}${nodes.some((n) => n.kind === "core") ? swatch(MEMORY_COLORS.insight, "整合认识") : ""}</div>`,
    present("entity").length ? `<div><b>实体</b>${present("entity").map((t) => swatch(ENTITY_COLORS[t] ?? ENTITY_COLORS.other, NAMES[t] || t)).join("")}</div>` : "",
    `<div><b>关系</b>${Object.keys(linkGroups).map((t) => swatch(LINKS[t].color, LINKS[t].name)).join("")}<span style="color:#7d98a3;margin-left:10px">光点沿提取方向流动</span></div>`,
  ].join("");
  const button = (text, onClick) => {
    const b = element(toolbar, "button", `${glass}color:#d9ecf2;font-size:12px;padding:6px 10px;cursor:pointer;`, text);
    b.addEventListener("click", onClick);
    return b;
  };

  // ------------------------------------------------------------------ provenance
  function chain(node) {
    // Everything this node came from and everything built on it.
    const keep = new Set([node.id]);
    const walk = (start, direction) => {
      const queue = [start];
      while (queue.length) {
        const current = queue.shift();
        for (const link of direction === "up" ? current.in : current.out) {
          const next = direction === "up" ? link.a : link.b;
          if (link.type === "about" || keep.has(next.id)) continue;
          keep.add(next.id);
          queue.push(next);
        }
      }
    };
    walk(node, "up");
    walk(node, "down");
    for (const link of [...node.in, ...node.out]) keep.add((link.a === node ? link.b : link.a).id);
    return keep;
  }

  let selected = null;
  function highlight(keep) {
    for (const node of nodes) {
      const on = !keep || keep.has(node.id);
      node.mesh.material.opacity = on ? node.baseOpacity : 0.05;
      node.halo.material.opacity = on ? 0.55 * node.baseOpacity : 0.02;
      if (node.sprite) node.sprite.material.opacity = on ? 1 : 0.1;
    }
    for (const groupInfo of Object.values(linkGroups)) groupInfo.material.opacity = keep ? groupInfo.baseOpacity * 0.25 : groupInfo.baseOpacity;
    pulseMaterial.opacity = keep ? 0.25 : 1;
    activeLinks.clear();
    if (keep) for (const link of links) if (keep.has(link.a.id) && keep.has(link.b.id)) activeLinks.add(link);
    rebuildActive();
  }

  // Highlighted links of the selected chain are drawn again, brighter, on top.
  const activeLinks = new Set();
  const activeGeometry = new THREE.BufferGeometry();
  const activeMaterial = new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.95, blending: THREE.AdditiveBlending, depthWrite: false });
  scene.add(new THREE.LineSegments(activeGeometry, activeMaterial));
  disposables.push(activeGeometry, activeMaterial);
  function rebuildActive() {
    const list = [...activeLinks];
    const positions = new Float32Array(list.length * 6);
    const colors = new Float32Array(list.length * 6);
    list.forEach((link, i) => {
      const c = new THREE.Color(LINKS[link.type]?.color ?? 0xffffff).multiplyScalar(1.6);
      positions.set([link.a.pos.x, link.a.pos.y, link.a.pos.z, link.b.pos.x, link.b.pos.y, link.b.pos.z], i * 6);
      colors.set([c.r, c.g, c.b, c.r, c.g, c.b], i * 6);
    });
    activeGeometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    activeGeometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
  }

  const names = (list) => list.map((n) => `<span style="color:${hex(colorOf(n))}">${escapeHTML(short(n.label, 28))}</span>`).join("、");
  const neighbours = (node, type, direction) => (direction === "in" ? node.in : node.out).filter((l) => l.type === type).map((l) => (direction === "in" ? l.a : l.b));
  function describe(node) {
    const title = (kind, text) => `<div style="color:#7d98a3;font-size:11px;letter-spacing:.08em">${kind}</div><div style="font-size:14px;font-weight:600;margin:4px 0 8px;color:${hex(colorOf(node))}">${escapeHTML(text)}</div>`;
    const row = (label, html) => (html ? `<div style="margin-top:6px"><span style="color:#7d98a3">${label}</span> ${html}</div>` : "");
    if (node.kind === "agent") {
      const turns = neighbours(node, "captured", "out");
      const memories = new Set(turns.flatMap((t) => neighbours(t, "extracted", "out")));
      const topics = new Map();
      for (const m of memories) for (const e of neighbours(m, "about", "out")) topics.set(e, (topics.get(e) || 0) + 1);
      const top = [...topics.entries()].sort((a, b) => b[1] - a[1]).slice(0, 6).map(([e]) => e);
      return title(`AGENT · ${NAMES[node.type] || node.type}`, node.label)
        + row("上传对话", `${turns.length} 轮`) + row("从中提取", `${memories.size} 条记忆`) + row("最常涉及", names(top));
    }
    if (node.kind === "event") {
      return title(`原始对话 · ${when(node.t)}`, short(node.label, 120))
        + row("来自", names(neighbours(node, "captured", "in"))) + row("提取出", names(neighbours(node, "extracted", "out")) || "（这一轮没有值得长期记住的内容）");
    }
    if (node.kind === "entity") {
      const memories = neighbours(node, "about", "in");
      const agents = new Set(memories.flatMap((m) => neighbours(m, "extracted", "in")).flatMap((e) => neighbours(e, "captured", "in")));
      return title(`实体 · ${NAMES[node.type] || node.type}`, node.label)
        + row("也叫", escapeHTML((node.aliases || []).join("、")))
        + row(`${memories.length} 条记忆涉及它`, names(memories.slice(0, 8))) + row("相关 Agent", names([...agents]));
    }
    const sources = neighbours(node, "extracted", "in");
    const agents = new Set(sources.flatMap((e) => neighbours(e, "captured", "in")));
    return title(`${node.kind === "core" ? "整合认识" : `记忆 · ${NAMES[node.type] || node.type}`} · ${NAMES[node.status] || node.status}`, node.label)
      + row("来源", sources.length ? `${names([...agents])} 在 ${sources.map((s) => when(s.t)).join("、")} 的对话中提取` : "")
      + row("整合自", names(neighbours(node, "derived_from", "in")))
      + row("涉及", names(neighbours(node, "about", "out")))
      + row("整合进", names(neighbours(node, "derived_from", "out")))
      + row("取代了", names(neighbours(node, "supersedes", "out")))
      + row("被取代", names(neighbours(node, "supersedes", "in")))
      + `<button data-open style="${glass}margin-top:12px;color:#d9ecf2;padding:6px 10px;cursor:pointer;width:100%">查看完整详情、证据与版本</button>`;
  }
  function select(node) {
    selected = node;
    if (!node) {
      panel.style.display = "none";
      highlight(null);
      return;
    }
    highlight(chain(node));
    panel.innerHTML = describe(node);
    panel.style.display = "block";
    const open = panel.querySelector("[data-open]");
    if (open) open.addEventListener("click", () => onSelect(node));
  }

  // ------------------------------------------------------------------ interaction
  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  let downAt = null;
  function pick(event) {
    const rect = renderer.domElement.getBoundingClientRect();
    pointer.set(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    const hit = raycaster.intersectObjects(meshes.filter((m) => shown(m.userData.node)), false)[0];
    return hit ? hit.object.userData.node : null;
  }
  renderer.domElement.addEventListener("pointermove", (event) => {
    const node = pick(event);
    renderer.domElement.style.cursor = node ? "pointer" : "grab";
    if (!node) {
      tooltip.style.display = "none";
      return;
    }
    const kind = { agent: "Agent", event: "原始对话", memory: NAMES[node.type] || "记忆", core: "整合认识", entity: NAMES[node.type] || "实体" }[node.kind];
    tooltip.innerHTML = `<div style="color:${hex(colorOf(node))};font-weight:600">${escapeHTML(short(node.label, 90))}</div><div style="color:#7d98a3">${kind}${node.t ? ` · ${when(node.t)}` : ""} · 点击查看来龙去脉</div>`;
    const rect = container.getBoundingClientRect();
    tooltip.style.display = "block";
    tooltip.style.left = `${Math.min(event.clientX - rect.left + 14, rect.width - 330)}px`;
    tooltip.style.top = `${event.clientY - rect.top + 14}px`;
  });
  renderer.domElement.addEventListener("pointerdown", (event) => { downAt = [event.clientX, event.clientY]; });
  renderer.domElement.addEventListener("pointerup", (event) => {
    if (!downAt || Math.hypot(event.clientX - downAt[0], event.clientY - downAt[1]) > 4) return;
    select(pick(event));
  });

  // Replay: nodes appear in the order they were created, so you watch memory being built.
  const times = nodes.map((n) => n.time).filter(Boolean).sort((a, b) => a - b);
  let replay = null;
  button("▶ 按时间回放", () => {
    if (!times.length) return;
    select(null);
    replay = { start: performance.now(), from: times[0], to: times[times.length - 1] };
    clock.style.display = "block";
  });
  button("⟲ 重置视角", () => {
    select(null);
    controls.autoRotate = true;
    fit();
  });

  function fit() {
    const reach = place();
    const span = Math.max(reach + 20, LAYERS.core.y - LAYERS.agent.y);
    const distance = span / Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) * 1.05;
    camera.position.set(distance * 0.62, distance * 0.32, distance * 0.72);
    controls.target.set(0, (LAYERS.core.y + LAYERS.agent.y) / 2, 0);
    scene.fog.density = 0.45 / distance;
  }

  const resize = () => {
    const width = container.clientWidth || 800;
    const height = container.clientHeight || 600;
    renderer.setSize(width, height, false);
    composer.setSize(width, height);
    renderer.domElement.style.width = "100%";
    renderer.domElement.style.height = "100%";
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  };
  const observer = new ResizeObserver(resize);
  observer.observe(container);
  resize();
  fit();

  const clockStart = performance.now();
  let frame = 0;
  const animate = () => {
    frame = requestAnimationFrame(animate);
    if (container.offsetParent === null) return;
    const now = performance.now();
    if (alpha > 0.02) step();
    if (replay) {
      const progress = Math.min(1, (now - replay.start) / 12000);
      visibleUntil = replay.from + (replay.to - replay.from) * progress;
      clock.textContent = `回放中 · ${new Date(visibleUntil).toLocaleString("zh-CN", { hour12: false })}`;
      if (progress >= 1) {
        replay = null;
        visibleUntil = Infinity;
        clock.style.display = "none";
      }
    }
    place();
    if (selected) rebuildActive();
    const seconds = (now - clockStart) / 1000;
    pulses.forEach((pulse, i) => {
      const { a, b } = pulse.link;
      if (!shown(a) || !shown(b)) {
        pulsePositions.set([0, -1e5, 0], i * 3);
        return;
      }
      const t = (seconds * pulse.speed + pulse.offset) % 1;
      pulsePositions.set([a.pos.x + (b.pos.x - a.pos.x) * t, a.pos.y + (b.pos.y - a.pos.y) * t, a.pos.z + (b.pos.z - a.pos.z) * t], i * 3);
    });
    pulseGeometry.attributes.position.needsUpdate = true;
    for (const node of nodes) {
      if (node.orbit) {
        node.orbit.rotation.x = Math.PI / 2 + Math.sin(seconds * 0.8 + node.i) * 0.3;
        node.orbit.rotation.z = seconds * 0.6;
      }
      if (node.kind === "core") node.halo.scale.setScalar(node.radius * (4.2 + Math.sin(seconds * 2 + node.i) * 0.6));
    }
    stars.rotation.y += 0.00015;
    controls.update();
    composer.render();
  };
  animate();

  return {
    dispose() {
      cancelAnimationFrame(frame);
      observer.disconnect();
      controls.dispose();
      for (const item of disposables) item.dispose();
      composer.dispose();
      renderer.dispose();
      container.replaceChildren();
    },
  };
}
