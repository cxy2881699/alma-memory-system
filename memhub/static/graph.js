// Alma memory map. One scene, three views that morph into each other:
//   layered  — agent → raw turns → episodes → memories & entities → insights (one plane per level)
//   timeline — time runs left to right, one lane per agent; episodes are bands over their steps
//   entities — the entity network with labelled relations; memories and episodes orbit what they are about
import * as THREE from "/static/vendor/three.module.min.js";
import { OrbitControls } from "/static/vendor/OrbitControls.js";
import { EffectComposer } from "/static/vendor/jsm/postprocessing/EffectComposer.js";
import { RenderPass } from "/static/vendor/jsm/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "/static/vendor/jsm/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "/static/vendor/jsm/postprocessing/OutputPass.js";

const ENTITY_COLORS = {
  person: 0xffa45c, project: 0x6cc8ff, component: 0xa48bff, tool: 0x4fe0b5,
  organization: 0xff6fa3, concept: 0xf3dc5c, place: 0xb9d4c0, other: 0xd5dde0,
};
const MEMORY_COLORS = {
  decision: 0x52e38f, convention: 0x3cc8dc, preference: 0xffb84d, fact: 0x8eb4ff,
  experience: 0xff7f5c, event: 0xd18cff, todo: 0xffe066, insight: 0xfff3c4,
};
const EPISODE_COLORS = { ongoing: 0x38bdf8, succeeded: 0x4ade80, failed: 0xf87171, abandoned: 0x94a3b8, deprecated: 0x64748b };
const AGENT_COLORS = [0x7ee8ff, 0xff9de2, 0xb6ff8a, 0xffd36e, 0xa9a6ff, 0xff8f6b];
const CORE_COLORS = [0xfff3c4, 0xffd36e, 0xffa94d, 0xff7a59];
const LINKS = {
  captured: { color: 0x3f6f8f, name: "采集", flow: 0.35 },
  next: { color: 0x6f8aa5, name: "下一轮", flow: 0.25 },
  extracted: { color: 0x58d6ff, name: "提取", flow: 0.45 },
  includes: { color: 0x9b7bff, name: "步骤", flow: 0.4, reverse: true },
  learned: { color: 0x4fe0b5, name: "得出", flow: 0.4 },
  precedes: { color: 0xff9f43, name: "之后", flow: 0.3 },
  about: { color: 0x3fa17f, name: "涉及" },
  relates: { color: 0xff6fa3, name: "关系" },
  derived_from: { color: 0xffcf5a, name: "整合", flow: 0.3 },
  supersedes: { color: 0xff5d5d, name: "取代", flow: 0.6 },
  contradicts: { color: 0xff3df0, name: "矛盾" },
  refines: { color: 0x7aa7ff, name: "细化" },
};
const VIEW_LINKS = {
  layered: new Set(Object.keys(LINKS)),
  timeline: new Set(["next", "extracted", "includes", "learned", "precedes", "derived_from", "supersedes"]),
  entities: new Set(["about", "relates", "learned", "derived_from", "supersedes", "contradicts", "refines"]),
};
const NAMES = {
  person: "人物", project: "项目", component: "模块", tool: "工具", organization: "组织", concept: "概念", place: "地点",
  other: "其他", decision: "决定", convention: "约定", preference: "偏好", fact: "事实", experience: "经验", event: "经历",
  todo: "待办", insight: "整合认识", active: "有效", review: "待复核", disputed: "有争议", superseded: "已被取代",
  deprecated: "已弃用", ongoing: "进行中", succeeded: "已解决", failed: "失败", abandoned: "已放弃", ended: "已结束",
  goal: "目标", attempt: "尝试", obstacle: "问题", result: "结果", note: "记录",
  claude: "Claude Code", codex: "Codex", cursor: "Cursor", openclaw: "OpenClaw", dsh: "DeepSeek Harness",
};
const hex = (color) => `#${color.toString(16).padStart(6, "0")}`;
const short = (text, n) => (String(text || "").length > n ? `${String(text).slice(0, n)}…` : String(text || ""));
const when = (iso) => (iso ? new Date(iso).toLocaleString("zh-CN", { hour12: false, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "");
const day = (ms) => new Date(ms).toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" });
const escapeHTML = (text) => String(text ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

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
  sprite.userData.baseOpacity = opacity;
  return sprite;
}

function element(container, tag, css, html = "") {
  const node = document.createElement(tag);
  node.style.cssText = css;
  node.innerHTML = html;
  container.append(node);
  return node;
}

export function mountGraph(container, data, { onSelect }) {
  container.replaceChildren();
  const agentIds = data.nodes.filter((n) => n.kind === "agent").map((n) => n.id).sort();
  const agentIndex = (id) => Math.max(0, agentIds.indexOf(id));
  const agentColor = (id) => AGENT_COLORS[agentIndex(id) % AGENT_COLORS.length];
  const colorOf = (node) => {
    if (node.kind === "agent") return agentColor(node.id);
    if (node.kind === "event") return agentColor(node.agent);
    if (node.kind === "entity") return ENTITY_COLORS[node.type] ?? ENTITY_COLORS.other;
    if (node.kind === "episode") return EPISODE_COLORS[node.status] ?? EPISODE_COLORS.ongoing;
    if (node.kind === "core") return CORE_COLORS[Math.min(node.level || 1, CORE_COLORS.length) - 1];
    return MEMORY_COLORS[node.type] ?? MEMORY_COLORS.fact;
  };

  // ------------------------------------------------------------------ graph model
  const nodes = data.nodes.map((node, i) => ({
    ...node, i, time: node.t ? Date.parse(node.t) : 0, timeEnd: node.t_end ? Date.parse(node.t_end) : 0,
    pos: new THREE.Vector3(), target: new THREE.Vector3(), degree: 0, out: [], in: [], layout: {}, scale: 0,
  }));
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const links = data.links.map((link) => ({ ...link, a: byId.get(link.source), b: byId.get(link.target) })).filter((l) => l.a && l.b && LINKS[l.type]);
  for (const link of links) {
    link.a.degree += 1;
    link.b.degree += 1;
    link.a.out.push(link);
    link.b.in.push(link);
  }
  const other = (link, node) => (link.a === node ? link.b : link.a);
  for (const node of nodes) {
    const near = [...node.in, ...node.out].map((l) => other(l, node).time).filter(Boolean);
    if (!node.time) node.time = near.length ? Math.min(...near) : Date.now();
    if (!node.timeEnd) node.timeEnd = node.time;
  }
  const maxLevel = Math.max(1, ...nodes.filter((n) => n.kind === "core").map((n) => n.level || 1));

  // Layers of the layered view, bottom to top. Insights get one plane per level.
  const LAYERS = [
    { key: "agent", name: "Agent", y: -84, color: 0x3fb8d8 },
    { key: "event", name: "原始对话", y: -54, color: 0x3fb8d8 },
    { key: "episode", name: "经历 · 过程", y: -24, color: 0x9b7bff },
    { key: "memory", name: "记忆 · 实体", y: 6, color: 0x3fb8d8 },
    ...Array.from({ length: maxLevel }, (_, k) => ({ key: `core${k + 1}`, name: maxLevel > 1 ? `整合认识 · 第 ${k + 1} 层` : "整合认识", y: 36 + k * 26, color: 0xffcf5a })),
  ].filter((layer) => nodes.some((n) => layerKey(n) === layer.key));
  function layerKey(node) {
    if (node.kind === "entity") return "memory";
    if (node.kind === "core") return `core${node.level || 1}`;
    return node.kind;
  }
  const layerOf = new Map(LAYERS.map((layer) => [layer.key, layer]));

  // ------------------------------------------------------------------ layouts
  function layered() {
    // Horizontal force layout per plane; agents stand on a ring, everything else settles above its sources.
    const xz = nodes.map(() => new THREE.Vector2((Math.random() - 0.5) * 60, (Math.random() - 0.5) * 60));
    agentIds.forEach((id, k) => {
      const angle = (k / agentIds.length) * Math.PI * 2;
      xz[byId.get(id).i].set(Math.cos(angle) * (agentIds.length > 1 ? 34 : 0), Math.sin(angle) * (agentIds.length > 1 ? 34 : 0));
    });
    const groups = LAYERS.map((layer) => nodes.filter((n) => layerKey(n) === layer.key));
    const force = nodes.map(() => new THREE.Vector2());
    const d = new THREE.Vector2();
    let alpha = 1;
    for (let iteration = 0; iteration < 220; iteration += 1) {
      for (const f of force) f.set(0, 0);
      for (const group of groups) {
        for (let i = 0; i < group.length; i += 1) {
          for (let j = i + 1; j < group.length; j += 1) {
            d.subVectors(xz[group[i].i], xz[group[j].i]);
            const d2 = Math.max(d.lengthSq(), 1);
            d.multiplyScalar(140 / (d2 * Math.sqrt(d2)));
            force[group[i].i].add(d);
            force[group[j].i].sub(d);
          }
        }
      }
      for (const link of links) {
        d.subVectors(xz[link.b.i], xz[link.a.i]);
        const distance = Math.max(d.length(), 0.01);
        d.multiplyScalar(((distance - 3) * 0.06) / distance);
        force[link.a.i].add(d);
        force[link.b.i].sub(d);
      }
      for (const node of nodes) {
        if (node.kind === "agent") continue;
        const f = force[node.i].addScaledVector(xz[node.i], -0.02).multiplyScalar(alpha);
        if (f.length() > 2) f.setLength(2);
        xz[node.i].add(f);
      }
      alpha *= 0.985;
    }
    for (const node of nodes) {
      node.layout.layered = { pos: new THREE.Vector3(xz[node.i].x, layerOf.get(layerKey(node))?.y ?? 0, xz[node.i].y), show: true };
    }
  }

  const times = nodes.map((n) => n.time).sort((a, b) => a - b);
  const tMin = times[0] || Date.now();
  const tMax = times[times.length - 1] || tMin + 1;
  const width = Math.min(520, Math.max(180, nodes.length * 3.5));
  function timeX(ms) {
    // Half linear time, half rank, so busy hours do not collapse into a dot and quiet days do not dominate.
    let lo = 0;
    let hi = times.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (times[mid] < ms) lo = mid + 1;
      else hi = mid;
    }
    const linear = (ms - tMin) / Math.max(tMax - tMin, 1);
    const rank = times.length > 1 ? lo / (times.length - 1) : 0.5;
    return (0.5 * linear + 0.5 * Math.min(rank, 1) - 0.5) * width;
  }
  const lane = (agent) => (agentIds.includes(agent) ? (agentIndex(agent) - (agentIds.length - 1) / 2) * 26 : 0);
  const TIMELINE_Y = { agent: -46, event: -46, episode: -20, memory: 6, entity: 6 };
  function timeline() {
    for (const node of nodes) {
      let x = timeX(node.time);
      let y = TIMELINE_Y[node.kind] ?? 6;
      let z = lane(node.agent);
      if (node.kind === "agent") {
        x = -width / 2 - 26;
        z = lane(node.id);
      } else if (node.kind === "episode") {
        x = (timeX(node.time) + timeX(node.timeEnd)) / 2;
        z = lane(node.steps?.[0]?.agent || node.agent);
      } else if (node.kind === "core") {
        y = 30 + ((node.level || 1) - 1) * 20;
        z = 0;
      } else if (node.kind === "memory") {
        z += ((node.i % 5) - 2) * 2.2;
      }
      node.layout.timeline = { pos: new THREE.Vector3(x, y, z), show: node.kind !== "entity" };
    }
  }

  function entityView() {
    // Force layout over entities only (relations and shared memories pull them together); the rest orbit them.
    const entities = nodes.filter((n) => n.kind === "entity");
    const p = new Map(entities.map((n) => [n, new THREE.Vector3().randomDirection().multiplyScalar(20 + Math.random() * 20)]));
    const pairs = [];
    for (const link of links) if (link.type === "relates") pairs.push([link.a, link.b, 1.0]);
    for (const node of nodes) {
      const about = node.out.filter((l) => l.type === "about").map((l) => l.b);
      for (let i = 0; i < about.length; i += 1) for (let j = i + 1; j < about.length; j += 1) pairs.push([about[i], about[j], 0.35]);
    }
    const d = new THREE.Vector3();
    let alpha = 1;
    for (let iteration = 0; iteration < 260; iteration += 1) {
      const f = new Map(entities.map((n) => [n, new THREE.Vector3()]));
      for (let i = 0; i < entities.length; i += 1) {
        for (let j = i + 1; j < entities.length; j += 1) {
          d.subVectors(p.get(entities[i]), p.get(entities[j]));
          const d2 = Math.max(d.lengthSq(), 1);
          d.multiplyScalar(900 / (d2 * Math.sqrt(d2)));
          f.get(entities[i]).add(d);
          f.get(entities[j]).sub(d);
        }
      }
      for (const [a, b, k] of pairs) {
        d.subVectors(p.get(b), p.get(a));
        const distance = Math.max(d.length(), 0.01);
        d.multiplyScalar(((distance - 16) * 0.05 * k) / distance);
        f.get(a).add(d);
        f.get(b).sub(d);
      }
      for (const n of entities) {
        const step = f.get(n).addScaledVector(p.get(n), -0.01).multiplyScalar(alpha);
        if (step.length() > 3) step.setLength(3);
        p.get(n).add(step);
      }
      alpha *= 0.985;
    }
    const centre = (list) => list.reduce((acc, n) => acc.add(n.layout.entities?.pos ?? p.get(n) ?? new THREE.Vector3()), new THREE.Vector3()).divideScalar(Math.max(list.length, 1));
    for (const n of entities) n.layout.entities = { pos: p.get(n), show: true };
    const orbit = (node, around, radius) => {
      const base = around.length ? centre(around) : new THREE.Vector3((Math.random() - 0.5) * 80, (Math.random() - 0.5) * 30, (Math.random() - 0.5) * 80);
      node.layout.entities = { pos: base.add(new THREE.Vector3().randomDirection().multiplyScalar(radius)), show: true };
    };
    for (const node of nodes) {
      if (node.kind === "memory") orbit(node, node.out.filter((l) => l.type === "about").map((l) => l.b), 5 + Math.random() * 3);
      if (node.kind === "episode") orbit(node, node.out.filter((l) => l.type === "about").map((l) => l.b), 8);
    }
    for (const node of nodes) {
      if (node.kind === "core") {
        const sources = node.in.filter((l) => l.type === "derived_from").map((l) => l.a).filter((n) => n.layout.entities);
        node.layout.entities = { pos: centre(sources).add(new THREE.Vector3(0, 12 * (node.level || 1), 0)), show: true };
      }
      if (!node.layout.entities) node.layout.entities = { pos: new THREE.Vector3(), show: false };
    }
  }
  layered();
  timeline();
  entityView();

  // ------------------------------------------------------------------ scene
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.setClearColor(0x010407);
  container.append(renderer.domElement);
  const scene = new THREE.Scene();
  scene.fog = new THREE.FogExp2(0x010407, 0.002);
  const camera = new THREE.PerspectiveCamera(50, 1, 0.1, 8000);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.autoRotate = true;
  controls.autoRotateSpeed = 0.3;
  controls.addEventListener("start", () => { controls.autoRotate = false; });
  const composer = new EffectComposer(renderer);
  composer.addPass(new RenderPass(scene, camera));
  const bloomPass = new UnrealBloomPass(new THREE.Vector2(800, 600), 0.85, 0.5, 0.2);
  composer.addPass(bloomPass);
  composer.addPass(new OutputPass());

  const glow = glowTexture();
  const disposables = [glow];
  const track = (...items) => { disposables.push(...items); return items[0]; };

  const starPositions = new Float32Array(2400 * 3);
  for (let i = 0; i < starPositions.length; i += 3) {
    const direction = new THREE.Vector3().randomDirection().multiplyScalar(700 + Math.random() * 900);
    starPositions.set([direction.x, direction.y, direction.z], i);
  }
  const starGeometry = track(new THREE.BufferGeometry());
  starGeometry.setAttribute("position", new THREE.BufferAttribute(starPositions, 3));
  const stars = new THREE.Points(starGeometry, track(new THREE.PointsMaterial({ color: 0x5a7d8c, size: 1.4, map: glow, transparent: true, depthWrite: false })));
  scene.add(stars);

  // View decorations: layer planes (layered), time axis and lanes (timeline).
  const decor = { layered: [], timeline: [], entities: [] };
  for (const layer of LAYERS) {
    const disc = new THREE.Mesh(track(new THREE.CircleGeometry(1, 96)), track(new THREE.MeshBasicMaterial({
      color: layer.color, transparent: true, opacity: 0.05, side: THREE.DoubleSide, depthWrite: false })));
    const ring = new THREE.Mesh(track(new THREE.RingGeometry(0.985, 1, 128)), track(new THREE.MeshBasicMaterial({
      color: layer.color, transparent: true, opacity: 0.35, side: THREE.DoubleSide, depthWrite: false })));
    disc.rotation.x = ring.rotation.x = -Math.PI / 2;
    disc.position.y = ring.position.y = layer.y - 0.5;
    const label = textSprite(layer.name, layer.color, 64, 0.9);
    track(label.material.map, label.material);
    scene.add(disc, ring, label);
    decor.layered.push(disc, ring, label);
    layer.disc = disc;
    layer.ring = ring;
    layer.label = label;
  }
  const axisGeometry = track(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(-width / 2 - 10, -58, 0), new THREE.Vector3(width / 2 + 10, -58, 0)]));
  const axis = new THREE.Line(axisGeometry, track(new THREE.LineBasicMaterial({ color: 0x3fb8d8, transparent: true, opacity: 0.6 })));
  scene.add(axis);
  decor.timeline.push(axis);
  const ticks = Math.min(7, Math.max(2, Math.round((tMax - tMin) / 3600000) + 1));
  for (let k = 0; k < ticks; k += 1) {
    const ms = tMin + ((tMax - tMin) * k) / Math.max(ticks - 1, 1);
    const sameDay = day(tMin) === day(tMax);
    const tick = textSprite(sameDay ? new Date(ms).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" }) : day(ms), 0x7fd3ea, 40, 0.85);
    tick.position.set(timeX(ms), -64, 0);
    track(tick.material.map, tick.material);
    scene.add(tick);
    decor.timeline.push(tick);
  }
  for (const [label, y] of [["原始对话", -46], ["经历", -20], ["记忆", 6], ["整合认识", 30]]) {
    const sprite = textSprite(label, 0x7fd3ea, 44, 0.7);
    sprite.position.set(-width / 2 - 26, y + 8, -((agentIds.length - 1) / 2) * 26 - 16);
    track(sprite.material.map, sprite.material);
    scene.add(sprite);
    decor.timeline.push(sprite);
  }

  // Nodes: solid core + additive halo; bloom does the rest.
  const sphere = track(new THREE.SphereGeometry(1, 24, 16));
  const octahedron = track(new THREE.OctahedronGeometry(1.25));
  const torus = track(new THREE.TorusGeometry(1.7, 0.12, 8, 64));
  const ribbonGeometry = track(new THREE.CylinderGeometry(1, 1, 1, 12, 1, true));
  const meshes = [];
  for (const node of nodes) {
    const color = colorOf(node);
    const inactive = ["deprecated", "superseded"].includes(node.status);
    node.radius = { agent: 3.6, event: 0.55, episode: 1.9, memory: 1.25, core: 2.2 + 0.4 * (node.level || 1), entity: 1.8 + Math.sqrt(node.degree) * 0.45 }[node.kind];
    node.baseOpacity = inactive ? 0.28 : 1;
    const mesh = new THREE.Mesh(node.kind === "episode" ? octahedron : sphere, track(new THREE.MeshBasicMaterial({ color, transparent: true, opacity: node.baseOpacity })));
    mesh.userData.node = node;
    const halo = new THREE.Sprite(track(new THREE.SpriteMaterial({ map: glow, color, transparent: true, opacity: 0.55 * node.baseOpacity,
      blending: THREE.AdditiveBlending, depthWrite: false })));
    node.mesh = mesh;
    node.halo = halo;
    scene.add(mesh, halo);
    meshes.push(mesh);
    if (node.kind === "agent") {
      node.orbit = new THREE.Mesh(torus, track(new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.8 })));
      scene.add(node.orbit);
    }
    if (node.kind === "episode") {
      node.ribbon = new THREE.Mesh(ribbonGeometry, track(new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.35,
        blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide })));
      node.ribbon.rotation.z = Math.PI / 2;
      scene.add(node.ribbon);
    }
    const labelText = { agent: `${NAMES[node.type] || node.type} · ${String(node.label).split("@")[1] || ""}`, entity: node.label,
      core: `✦ ${short(node.label, 16)}`, episode: `◆ ${short(node.label, 14)}` }[node.kind];
    if (labelText) {
      node.sprite = textSprite(labelText, color, { agent: 56, core: 46, episode: 42, entity: 42 }[node.kind]);
      track(node.sprite.material.map, node.sprite.material);
      scene.add(node.sprite);
    }
  }

  // Links: one LineSegments per type, light pulses flowing in the direction knowledge moved, and relation labels.
  const linkGroups = {};
  for (const [type, style] of Object.entries(LINKS)) {
    const group = links.filter((l) => l.type === type);
    if (!group.length) continue;
    const positions = new Float32Array(group.length * 6);
    const geometry = track(new THREE.BufferGeometry());
    geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    const material = track(new THREE.LineBasicMaterial({ color: style.color, transparent: true,
      opacity: type === "captured" ? 0.2 : type === "relates" ? 0.8 : 0.5, blending: THREE.AdditiveBlending, depthWrite: false }));
    scene.add(new THREE.LineSegments(geometry, material));
    linkGroups[type] = { group, positions, geometry, material, baseOpacity: material.opacity };
  }
  for (const link of links) {
    if (link.type === "relates" && link.label) {
      link.sprite = textSprite(`${link.label}${link.status === "ended" ? "（已结束）" : ""}`, LINKS.relates.color, 36, 0.95);
      track(link.sprite.material.map, link.sprite.material);
      scene.add(link.sprite);
    }
  }
  // Each flow link carries three comets (head + fading tail) moving in the direction knowledge moved.
  // The points keep a constant pixel size: the camera fits hundreds of world units, so a world-sized
  // point would shrink below a pixel on typical graphs.
  const TAIL = [0, 0.018, 0.036];
  const TAIL_GAIN = [1.7, 0.8, 0.35];
  const flowing = links.filter((l) => LINKS[l.type].flow);
  const pulses = flowing.flatMap((link) => [0, 1 / 3, 2 / 3].map((k) => ({
    link, offset: (k + Math.random() * 0.08) % 1, speed: LINKS[link.type].flow * (0.8 + Math.random() * 0.4),
  })));
  const pulsePositions = new Float32Array(pulses.length * TAIL.length * 3);
  const pulseColors = new Float32Array(pulses.length * TAIL.length * 3);
  pulses.forEach((pulse, i) => {
    const base = new THREE.Color(LINKS[pulse.link.type].color);
    TAIL.forEach((_, j) => {
      const c = base.clone().multiplyScalar(TAIL_GAIN[j]);
      pulseColors.set([c.r, c.g, c.b], (i * TAIL.length + j) * 3);
    });
  });
  const pulseGeometry = track(new THREE.BufferGeometry());
  pulseGeometry.setAttribute("position", new THREE.BufferAttribute(pulsePositions, 3));
  pulseGeometry.setAttribute("color", new THREE.BufferAttribute(pulseColors, 3));
  const pulseMaterial = track(new THREE.PointsMaterial({
    size: 7.5, sizeAttenuation: false, map: glow, vertexColors: true, transparent: true, opacity: 0.95,
    blending: THREE.AdditiveBlending, depthWrite: false,
  }));
  scene.add(new THREE.Points(pulseGeometry, pulseMaterial));

  const activeLinks = new Set();
  const activeGeometry = track(new THREE.BufferGeometry());
  const activeMaterial = track(new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.95, blending: THREE.AdditiveBlending, depthWrite: false }));
  scene.add(new THREE.LineSegments(activeGeometry, activeMaterial));

  // ------------------------------------------------------------------ view state
  let view = "layered";
  let visibleUntil = Infinity;
  const inView = (node) => node.layout[view].show && node.time <= visibleUntil;
  const linkInView = (link) => VIEW_LINKS[view].has(link.type) && inView(link.a) && inView(link.b);
  for (const node of nodes) node.pos.copy(node.layout.layered.pos);

  function update(lerp) {
    for (const node of nodes) {
      node.pos.lerp(node.layout[view].pos, lerp);
      node.scale += ((inView(node) ? node.radius : 0) - node.scale) * lerp;
      const s = Math.max(node.scale, 0.0001);
      node.mesh.position.copy(node.pos);
      node.mesh.scale.setScalar(s);
      node.halo.position.copy(node.pos);
      node.halo.scale.setScalar(s * (node.kind === "event" ? 5 : 4.2));
      node.halo.visible = s > 0.05;
      if (node.orbit) {
        node.orbit.position.copy(node.pos);
        node.orbit.scale.setScalar(s * 0.9);
      }
      if (node.sprite) {
        node.sprite.position.set(node.pos.x, node.pos.y + s + 2.4, node.pos.z);
        node.sprite.visible = s > 0.3;
      }
      if (node.ribbon) {
        const length = Math.abs(timeX(node.timeEnd) - timeX(node.time)) + 2;
        const on = view === "timeline" && inView(node);
        node.ribbon.visible = on;
        node.ribbon.position.copy(node.pos);
        node.ribbon.scale.set(0.8, on ? length : 0.001, 0.8);
      }
    }
    let reach = 20;
    for (const node of nodes) if (inView(node)) reach = Math.max(reach, Math.hypot(node.layout.layered.pos.x, node.layout.layered.pos.z));
    for (const layer of LAYERS) {
      layer.disc.scale.setScalar(reach + 14);
      layer.ring.scale.setScalar(reach + 14);
      layer.label.position.set(reach + 22, layer.y + 3, 0);
    }
    for (const [name, items] of Object.entries(decor)) for (const item of items) item.visible = name === view;
    for (const { group, positions, geometry } of Object.values(linkGroups)) {
      group.forEach((link, i) => {
        const a = link.a.pos;
        const b = linkInView(link) ? link.b.pos : a;
        positions.set([a.x, a.y, a.z, b.x, b.y, b.z], i * 6);
      });
      geometry.attributes.position.needsUpdate = true;
      geometry.computeBoundingSphere();
    }
    for (const link of links) {
      if (!link.sprite) continue;
      link.sprite.visible = linkInView(link) && (view === "entities" || activeLinks.has(link));
      link.sprite.position.copy(link.a.pos).add(link.b.pos).multiplyScalar(0.5).add(new THREE.Vector3(0, 1.6, 0));
    }
  }

  // ------------------------------------------------------------------ overlays
  const base = "position:absolute;color:#d9ecf2;font-size:12px;line-height:1.55;";
  const glass = "background:rgba(6,16,22,.74);border:1px solid rgba(110,200,230,.22);border-radius:10px;backdrop-filter:blur(6px);";
  const tooltip = element(container, "div", `${base}${glass}display:none;max-width:320px;padding:8px 10px;pointer-events:none;z-index:3;`);
  const panel = element(container, "div", `${base}${glass}top:12px;right:12px;width:310px;max-height:calc(100% - 24px);overflow:auto;padding:12px 14px;display:none;z-index:2;`);
  const toolbar = element(container, "div", `${base}top:12px;left:12px;display:flex;gap:6px;flex-wrap:wrap;z-index:2;`);
  const legend = element(container, "div", `${base}${glass}left:12px;bottom:12px;padding:8px 12px;max-width:calc(100% - 360px);z-index:2;`);
  const caption = element(container, "div", `${base}bottom:14px;right:16px;font-size:13px;color:#ffd77a;z-index:2;text-align:right;`);
  const swatch = (color, text) => `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${hex(color)};box-shadow:0 0 6px ${hex(color)};margin:0 4px 0 10px"></span>${text}`;
  const present = (kind) => [...new Set(nodes.filter((n) => n.kind === kind).map((n) => n.type))];
  legend.innerHTML = [
    agentIds.length ? `<div><b>Agent</b>${agentIds.map((id) => swatch(agentColor(id), escapeHTML(id))).join("")}</div>` : "",
    present("episode").length ? `<div><b>经历</b>${present("episode").map((t) => swatch(EPISODE_COLORS[t] ?? EPISODE_COLORS.ongoing, NAMES[t] || t)).join("")}</div>` : "",
    `<div><b>记忆</b>${present("memory").map((t) => swatch(MEMORY_COLORS[t] ?? MEMORY_COLORS.fact, NAMES[t] || t)).join("")}${Array.from({ length: nodes.some((n) => n.kind === "core") ? maxLevel : 0 }, (_, k) => swatch(CORE_COLORS[Math.min(k, CORE_COLORS.length - 1)], `整合 L${k + 1}`)).join("")}</div>`,
    present("entity").length ? `<div><b>实体</b>${present("entity").map((t) => swatch(ENTITY_COLORS[t] ?? ENTITY_COLORS.other, NAMES[t] || t)).join("")}</div>` : "",
    `<div><b>关系</b>${Object.keys(linkGroups).map((t) => swatch(LINKS[t].color, LINKS[t].name)).join("")}</div>`,
  ].join("");
  const captions = {
    layered: "分层视图 · 光点沿“对话 → 经历 / 记忆 → 整合认识”流动",
    timeline: "时间线视图 · 从左到右是时间，每条泳道是一个 Agent，色带是一段经历",
    entities: "实体关系视图 · 连线上写着实体之间的关系，记忆与经历围绕它们涉及的实体",
  };
  const viewButtons = {};
  const button = (text, onClick) => {
    const b = element(toolbar, "button", `${glass}color:#d9ecf2;font-size:12px;padding:6px 10px;cursor:pointer;`, text);
    b.addEventListener("click", onClick);
    return b;
  };
  let glowLevel = 0.6;
  try {
    const saved = localStorage.getItem("alma-graph-glow");
    const parsed = saved === null ? NaN : Number(saved);
    if (Number.isFinite(parsed) && parsed >= 0 && parsed <= 1) glowLevel = parsed;
  } catch (_error) { /* Storage can be disabled; the slider still works for this view. */ }
  const glowControl = element(toolbar, "label", `${glass}display:flex;align-items:center;gap:7px;padding:6px 10px;`);
  const glowLabel = element(glowControl, "span", "white-space:nowrap;", `发光 ${Math.round(glowLevel * 100)}%`);
  const glowSlider = element(glowControl, "input", "width:86px;accent-color:#7fd3ea;cursor:pointer;");
  glowSlider.type = "range";
  glowSlider.min = "0";
  glowSlider.max = "100";
  glowSlider.step = "5";
  glowSlider.value = String(Math.round(glowLevel * 100));
  glowSlider.setAttribute("aria-label", "调节节点发光强度");
  glowSlider.addEventListener("input", () => {
    glowLevel = Number(glowSlider.value) / 100;
    glowLabel.textContent = `发光 ${glowSlider.value}%`;
    applyGlow();
    try { localStorage.setItem("alma-graph-glow", String(glowLevel)); } catch (_error) { /* no-op */ }
  });

  // ------------------------------------------------------------------ provenance and explanations
  function chain(node) {
    const keep = new Set([node.id]);
    const walk = (start, up) => {
      const queue = [start];
      while (queue.length) {
        const current = queue.shift();
        for (const link of up ? current.in : current.out) {
          if (["about", "relates", "next", "precedes"].includes(link.type)) continue;
          const next = up ? link.a : link.b;
          if (keep.has(next.id)) continue;
          keep.add(next.id);
          queue.push(next);
        }
      }
    };
    walk(node, true);
    walk(node, false);
    for (const link of [...node.in, ...node.out]) keep.add(other(link, node).id);
    return keep;
  }
  function applyGlow(keep = null) {
    bloomPass.strength = 0.85 * glowLevel;
    for (const node of nodes) {
      const on = !keep || keep.has(node.id);
      node.halo.material.opacity = (on ? 0.55 * node.baseOpacity : 0.02) * glowLevel;
    }
  }
  function highlight(keep) {
    for (const node of nodes) {
      const on = !keep || keep.has(node.id);
      node.mesh.material.opacity = on ? node.baseOpacity : 0.05;
      if (node.sprite) node.sprite.material.opacity = on ? 1 : 0.1;
      if (node.ribbon) node.ribbon.material.opacity = on ? 0.35 : 0.04;
    }
    applyGlow(keep);
    for (const info of Object.values(linkGroups)) info.material.opacity = keep ? info.baseOpacity * 0.25 : info.baseOpacity;
    pulseMaterial.opacity = keep ? 0.3 : 0.95;
    activeLinks.clear();
    if (keep) for (const link of links) if (keep.has(link.a.id) && keep.has(link.b.id)) activeLinks.add(link);
  }
  applyGlow();
  function drawActive() {
    const list = [...activeLinks].filter(linkInView);
    const positions = new Float32Array(list.length * 6);
    const colors = new Float32Array(list.length * 6);
    list.forEach((link, i) => {
      const c = new THREE.Color(LINKS[link.type].color).multiplyScalar(1.6);
      positions.set([link.a.pos.x, link.a.pos.y, link.a.pos.z, link.b.pos.x, link.b.pos.y, link.b.pos.z], i * 6);
      colors.set([c.r, c.g, c.b, c.r, c.g, c.b], i * 6);
    });
    activeGeometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    activeGeometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
  }

  const names = (list) => list.map((n) => `<span style="color:${hex(colorOf(n))}">${escapeHTML(short(n.label, 28))}</span>`).join("、");
  const via = (node, type, dir) => (dir === "in" ? node.in : node.out).filter((l) => l.type === type).map((l) => (dir === "in" ? l.a : l.b));
  const agentsOf = (events) => [...new Set(events.flatMap((e) => via(e, "captured", "in")))];
  function describe(node) {
    const title = (kind, text) => `<div style="color:#7d98a3;font-size:11px;letter-spacing:.08em">${kind}</div><div style="font-size:14px;font-weight:600;margin:4px 0 8px;color:${hex(colorOf(node))}">${escapeHTML(text)}</div>`;
    const row = (label, html) => (html ? `<div style="margin-top:6px"><span style="color:#7d98a3">${label}</span> ${html}</div>` : "");
    const open = `<button data-open style="${glass}margin-top:12px;color:#d9ecf2;padding:6px 10px;cursor:pointer;width:100%">查看完整详情、证据与版本</button>`;
    if (node.kind === "agent") {
      const turns = via(node, "captured", "out");
      const memories = new Set(turns.flatMap((t) => via(t, "extracted", "out")));
      const episodes = new Set(turns.flatMap((t) => via(t, "includes", "in")));
      const topics = new Map();
      for (const m of memories) for (const e of via(m, "about", "out")) topics.set(e, (topics.get(e) || 0) + 1);
      const top = [...topics.entries()].sort((a, b) => b[1] - a[1]).slice(0, 6).map(([e]) => e);
      return title(`AGENT · ${NAMES[node.type] || node.type}`, node.label)
        + row("上传对话", `${turns.length} 轮`) + row("参与经历", names([...episodes])) + row("提取出", `${memories.size} 条记忆`) + row("最常涉及", names(top));
    }
    if (node.kind === "event") {
      return title(`原始对话 · ${when(node.t)}`, short(node.label, 120))
        + row("来自", names(via(node, "captured", "in"))) + row("属于经历", names(via(node, "includes", "in")))
        + row("上一轮", names(via(node, "next", "in"))) + row("下一轮", names(via(node, "next", "out")))
        + row("提取出", names(via(node, "extracted", "out")) || "（这一轮没有值得长期记住的内容）");
    }
    if (node.kind === "episode") {
      const steps = (node.steps || []).map((s) => `<div style="margin:4px 0 0 4px"><span style="color:${hex(colorOf(node))}">${s.order}. ${NAMES[s.kind] || s.kind}</span> ${escapeHTML(s.text)} <span style="color:#7d98a3">${when(s.at)} · ${escapeHTML(String(s.agent).split("@")[0])}</span></div>`).join("");
      return title(`经历 · ${NAMES[node.status] || node.status} · ${when(node.t)} – ${when(node.t_end)}`, node.label)
        + row("目标", escapeHTML(node.goal)) + `<div style="margin-top:6px;color:#7d98a3">过程</div>${steps}`
        + row("结果", escapeHTML(node.outcome)) + row("得出", names(via(node, "learned", "out")))
        + row("涉及", names(via(node, "about", "out"))) + row("在此之前", names(via(node, "precedes", "in")))
        + row("在此之后", names(via(node, "precedes", "out"))) + row("沉淀为", names(via(node, "derived_from", "out")));
    }
    if (node.kind === "entity") {
      const memories = via(node, "about", "in");
      const relation = (l, dir) => `<div style="margin:3px 0 0 4px">${dir === "out" ? escapeHTML(node.label) : names([l.a])} <span style="color:${hex(LINKS.relates.color)}">—${escapeHTML(l.label)}→</span> ${dir === "out" ? names([l.b]) : escapeHTML(node.label)}${l.status === "ended" ? ` <span style="color:#7d98a3">（${escapeHTML(l.valid_from)} – ${escapeHTML(l.valid_to)}，已结束）</span>` : l.valid_from ? ` <span style="color:#7d98a3">（${escapeHTML(l.valid_from)} 起）</span>` : ""}</div>`;
      const relations = [...node.out.filter((l) => l.type === "relates").map((l) => relation(l, "out")), ...node.in.filter((l) => l.type === "relates").map((l) => relation(l, "in"))].join("");
      return title(`实体 · ${NAMES[node.type] || node.type}`, node.label) + row("也叫", escapeHTML((node.aliases || []).join("、")))
        + (relations ? `<div style="margin-top:6px;color:#7d98a3">关系</div>${relations}` : "")
        + row(`${memories.filter((m) => m.kind !== "episode").length} 条记忆涉及它`, names(memories.filter((m) => m.kind !== "episode").slice(0, 8)))
        + row("相关经历", names(memories.filter((m) => m.kind === "episode")))
        + row("相关 Agent", names(agentsOf(memories.flatMap((m) => via(m, "extracted", "in"))))) ;
    }
    const sources = via(node, "extracted", "in");
    return title(`${node.kind === "core" ? `整合认识 · 第 ${node.level || 1} 层` : `记忆 · ${NAMES[node.type] || node.type}`} · ${NAMES[node.status] || node.status}`, node.label)
      + row("来源", sources.length ? `${names(agentsOf(sources))} 在 ${sources.map((s) => when(s.t)).join("、")} 的对话中提取` : "")
      + row("出自经历", names(via(node, "learned", "in")))
      + row("整合自", names(via(node, "derived_from", "in"))) + row("涉及", names(via(node, "about", "out")))
      + row("整合进", names(via(node, "derived_from", "out"))) + row("取代了", names(via(node, "supersedes", "out")))
      + row("被取代", names(via(node, "supersedes", "in"))) + open;
  }
  let selected = null;
  function select(node) {
    selected = node;
    highlight(node ? chain(node) : null);
    panel.style.display = node ? "block" : "none";
    if (!node) return;
    panel.innerHTML = describe(node);
    const open = panel.querySelector("[data-open]");
    if (open) open.addEventListener("click", () => onSelect(node));
  }

  // ------------------------------------------------------------------ camera and views
  function fit() {
    const visible = nodes.filter(inView).map((n) => n.layout[view].pos);
    const box = new THREE.Box3().setFromPoints(visible.length ? visible : [new THREE.Vector3()]);
    const centre = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    const span = Math.max(size.x, size.y, size.z, 40);
    const distance = (span / 2 / Math.tan(THREE.MathUtils.degToRad(camera.fov / 2))) * (view === "timeline" ? 1.15 : 1.5);
    const direction = { layered: new THREE.Vector3(0.62, 0.36, 0.72), timeline: new THREE.Vector3(0.05, 0.28, 1), entities: new THREE.Vector3(0.5, 0.45, 0.75) }[view];
    cameraGoal = { position: centre.clone().add(direction.normalize().multiplyScalar(distance)), target: centre };
    scene.fog.density = 0.4 / distance;
  }
  let cameraGoal = null;
  function setView(name) {
    view = name;
    for (const [key, b] of Object.entries(viewButtons)) b.style.borderColor = key === name ? "rgba(255,215,122,.8)" : "rgba(110,200,230,.22)";
    caption.textContent = captions[name];
    controls.autoRotate = name !== "timeline";
    if (selected) select(selected);
    fit();
  }
  viewButtons.layered = button("▤ 分层", () => setView("layered"));
  viewButtons.timeline = button("⟿ 时间线", () => setView("timeline"));
  viewButtons.entities = button("✺ 实体关系", () => setView("entities"));
  let replay = null;
  button("▶ 按时间回放", () => {
    select(null);
    replay = { start: performance.now(), from: tMin, to: tMax };
  });
  button("⟲ 重置视角", () => {
    select(null);
    controls.autoRotate = view !== "timeline";
    fit();
  });

  // ------------------------------------------------------------------ interaction
  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  let downAt = null;
  function pick(event) {
    const rect = renderer.domElement.getBoundingClientRect();
    pointer.set(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    const hit = raycaster.intersectObjects(meshes.filter((m) => inView(m.userData.node)), false)[0];
    return hit ? hit.object.userData.node : null;
  }
  renderer.domElement.addEventListener("pointermove", (event) => {
    const node = pick(event);
    renderer.domElement.style.cursor = node ? "pointer" : "grab";
    if (!node) {
      tooltip.style.display = "none";
      return;
    }
    const kind = { agent: "Agent", event: "原始对话", episode: `经历 · ${NAMES[node.status] || ""}`, memory: NAMES[node.type] || "记忆",
      core: `整合认识 · 第 ${node.level || 1} 层`, entity: NAMES[node.type] || "实体" }[node.kind];
    tooltip.innerHTML = `<div style="color:${hex(colorOf(node))};font-weight:600">${escapeHTML(short(node.label, 90))}</div><div style="color:#7d98a3">${kind}${node.t ? ` · ${when(node.t)}` : ""} · 点击查看来龙去脉</div>`;
    const rect = container.getBoundingClientRect();
    tooltip.style.display = "block";
    tooltip.style.left = `${Math.min(event.clientX - rect.left + 14, rect.width - 330)}px`;
    tooltip.style.top = `${event.clientY - rect.top + 14}px`;
  });
  renderer.domElement.addEventListener("pointerdown", (event) => { downAt = [event.clientX, event.clientY]; cameraGoal = null; });
  renderer.domElement.addEventListener("pointerup", (event) => {
    if (!downAt || Math.hypot(event.clientX - downAt[0], event.clientY - downAt[1]) > 4) return;
    select(pick(event));
  });
  renderer.domElement.addEventListener("wheel", () => { cameraGoal = null; }, { passive: true });

  const resize = () => {
    const w = container.clientWidth || 800;
    const h = container.clientHeight || 600;
    renderer.setSize(w, h, false);
    composer.setSize(w, h);
    renderer.domElement.style.width = "100%";
    renderer.domElement.style.height = "100%";
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  };
  const observer = new ResizeObserver(resize);
  observer.observe(container);
  resize();
  setView("layered");
  camera.position.copy(cameraGoal.position);
  controls.target.copy(cameraGoal.target);
  update(1);

  const clockStart = performance.now();
  let frame = 0;
  let last = performance.now();
  const animate = () => {
    frame = requestAnimationFrame(animate);
    if (container.offsetParent === null) return;
    const now = performance.now();
    // Time-based easing: transitions take about a second whatever the frame rate.
    const ease = 1 - Math.pow(0.004, Math.min((now - last) / 1000, 0.25));
    last = now;
    if (replay) {
      const progress = Math.min(1, (now - replay.start) / 12000);
      visibleUntil = replay.from + (replay.to - replay.from) * progress;
      caption.textContent = `回放中 · ${new Date(visibleUntil).toLocaleString("zh-CN", { hour12: false })}`;
      if (progress >= 1) {
        replay = null;
        visibleUntil = Infinity;
        caption.textContent = captions[view];
      }
    }
    update(ease);
    if (selected) drawActive();
    else if (activeGeometry.attributes.position) activeGeometry.deleteAttribute("position");
    if (cameraGoal) {
      camera.position.lerp(cameraGoal.position, ease);
      controls.target.lerp(cameraGoal.target, ease);
      if (camera.position.distanceTo(cameraGoal.position) < 0.5) cameraGoal = null;
    }
    const seconds = (now - clockStart) / 1000;
    pulses.forEach((pulse, i) => {
      const { a, b } = pulse.link;
      const base = i * TAIL.length * 3;
      if (!linkInView(pulse.link)) {
        for (let j = 0; j < TAIL.length; j += 1) pulsePositions.set([0, -1e5, 0], base + j * 3);
        return;
      }
      const t = (seconds * pulse.speed + pulse.offset) % 1;
      const [from, to] = LINKS[pulse.link.type].reverse ? [b.pos, a.pos] : [a.pos, b.pos];
      TAIL.forEach((lag, j) => {
        // A comet's tail trails behind the head; segments that would fall outside the link are hidden.
        const at = t - lag;
        if (at < 0) {
          pulsePositions.set([0, -1e5, 0], base + j * 3);
          return;
        }
        pulsePositions.set([from.x + (to.x - from.x) * at, from.y + (to.y - from.y) * at,
          from.z + (to.z - from.z) * at], base + j * 3);
      });
    });
    pulseGeometry.attributes.position.needsUpdate = true;
    for (const node of nodes) {
      if (node.orbit) {
        node.orbit.rotation.x = Math.PI / 2 + Math.sin(seconds * 0.8 + node.i) * 0.3;
        node.orbit.rotation.z = seconds * 0.6;
      }
      if (node.kind === "core") node.halo.scale.setScalar(Math.max(node.scale, 0.0001) * (4.2 + Math.sin(seconds * 2 + node.i) * 0.6));
      if (node.kind === "episode") node.mesh.rotation.y = seconds * 0.8 + node.i;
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
