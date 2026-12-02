(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const PAGE_SIZE = 20;
  const state = {
    status: null,
    memories: [],
    memoryPage: 1,
    memoryFilters: "",
    expandedMemoryId: "",
    pendingMemoryId: "",
    pendingMemoryFocus: false,
    model: { providers: [], purposes: {} },
    selectedProviderId: "",
    memoryRequest: 0,
    toastTimer: null,
  };

  const labels = {
    ready: "已就绪",
    needs_model: "未配置模型（只保存原文）",
    not_configured: "未配置远程同步",
    synced: "已同步",
    offline: "离线",
    conflict: "同步冲突",
    active: "有效",
    review: "待复核",
    disputed: "有争议",
    superseded: "已被取代",
    deprecated: "已弃用",
    pending: "待处理",
    running: "运行中",
    failed: "失败",
    done: "已完成",
    ok: "正常",
    warning: "需注意",
    error: "错误",
    openai: "OpenAI 兼容服务",
    cli: "借用 Agent 订阅",
    extract: "提取",
    consolidate: "整理",
    embedding: "向量",
    decision: "决定",
    convention: "约定",
    preference: "偏好",
    fact: "事实",
    experience: "经验",
    event: "经历",
    todo: "待办",
    insight: "整合认识",
    user: "用户原话",
    assistant: "Agent 回复",
    tool: "工具结果",
    user_instruction: "用户指令",
    user_fact: "用户事实",
    agent_action: "Agent 操作",
    agent_observation: "Agent 观察",
    explicit: "用户明说",
    observed: "观察所得",
    inferred: "推断",
  };

  function make(tag, className = "", text = "") {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== "" && text !== null && text !== undefined) element.textContent = String(text);
    return element;
  }

  function append(parent, ...children) {
    for (const child of children) {
      if (child === null || child === undefined) continue;
      parent.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return parent;
  }

  function jsonText(value) {
    try {
      return JSON.stringify(value, null, 2) || "—";
    } catch (_error) {
      return String(value);
    }
  }

  function textValue(value) {
    if (value === null || value === undefined || value === "") return "—";
    if (typeof value === "boolean") return value ? "是" : "否";
    if (typeof value === "object") return jsonText(value);
    return String(value);
  }

  function label(value) {
    return labels[value] || textValue(value);
  }

  function number(value) {
    return Number.isFinite(Number(value)) ? Number(value).toLocaleString("zh-CN") : "0";
  }

  function date(value) {
    if (!value) return "—";
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) return String(value);
    return parsed.toLocaleString("zh-CN", { hour12: false });
  }

  function timestamp(value) {
    const numeric = Number(value);
    if (!Number.isFinite(numeric)) return "—";
    return date(new Date(numeric * 1000));
  }

  function truncate(value, length = 360) {
    const text = String(value || "");
    return text.length > length ? `${text.slice(0, length)}…` : text;
  }

  function hideNotice(element) {
    element.hidden = true;
    element.replaceChildren();
  }

  function setNotice(element, message, type = "info") {
    element.className = `notice ${type}`;
    element.textContent = String(message);
    element.hidden = false;
  }

  function showToast(message, type = "success") {
    const toast = $("toast");
    window.clearTimeout(state.toastTimer);
    setNotice(toast, message, type);
    toast.classList.add("toast");
    state.toastTimer = window.setTimeout(() => hideNotice(toast), 5000);
  }

  function showGlobalError(error, prefix = "操作失败") {
    $("global-error-text").textContent = `${prefix}：${error.message || String(error)}`;
    $("global-error").hidden = false;
  }

  function showError(target, error, prefix = "操作失败") {
    setNotice(target, `${prefix}：${error.message || String(error)}`, "error");
  }

  function detailMessage(payload) {
    if (!payload) return "";
    if (typeof payload === "string") return payload;
    const detail = payload.detail;
    if (Array.isArray(detail)) {
      return detail.map((item) => {
        if (typeof item === "string") return item;
        const location = Array.isArray(item.loc) ? item.loc.filter((part) => part !== "body").join(".") : "";
        return `${location ? `${location}: ` : ""}${item.msg || jsonText(item)}`;
      }).join("；");
    }
    if (typeof detail === "string") return detail;
    if (detail !== undefined) return jsonText(detail);
    if (typeof payload.message === "string") return payload.message;
    return jsonText(payload);
  }

  async function api(path, options = {}) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), options.timeout || 20000);
    const request = {
      method: options.method || "GET",
      headers: { Accept: "application/json" },
      signal: controller.signal,
    };
    if (options.body !== undefined) {
      request.headers["Content-Type"] = "application/json";
      request.body = JSON.stringify(options.body);
    }
    try {
      const response = await fetch(path, request);
      const raw = await response.text();
      let payload = null;
      if (raw) {
        try {
          payload = JSON.parse(raw);
        } catch (_error) {
          payload = raw;
        }
      }
      if (!response.ok) {
        let message = detailMessage(payload);
        if (response.status === 409) {
          message = `${message || "仓库存在同步冲突"}。请先在记忆仓库中处理 Git 冲突，再重试。`;
        } else if (response.status === 401) {
          message = `凭据未通过验证${message ? `：${message}` : ""}。请检查 Agent ID 和令牌。`;
        } else if (response.status === 404) {
          message = message || "没有找到请求的内容，它可能已被移除。请刷新后重试。";
        } else if (response.status === 422) {
          message = `提交内容不符合要求：${message || "请检查表单字段"}`;
        } else if (!message || response.status >= 500) {
          message = `${message || "服务暂时无法完成操作"}（HTTP ${response.status}）。请查看本地 Hub 日志，处理后重试。`;
        }
        const error = new Error(message);
        error.status = response.status;
        error.payload = payload;
        throw error;
      }
      return payload || {};
    } catch (error) {
      if (error.name === "AbortError") {
        throw new Error("请求超时。请确认本地 Hub 仍在运行，或稍后再试。");
      }
      if (error instanceof TypeError) {
        throw new Error("无法连接本地 Memory Hub。请确认服务已经启动，然后重试。");
      }
      throw error;
    } finally {
      window.clearTimeout(timeout);
    }
  }

  async function withBusy(button, work, busyText = "处理中…") {
    const original = button.textContent;
    button.disabled = true;
    button.textContent = busyText;
    try {
      return await work();
    } finally {
      button.disabled = false;
      button.textContent = original;
    }
  }

  function fillKV(element, rows) {
    element.replaceChildren();
    for (const [key, value] of rows) {
      append(element, make("dt", "", key), make("dd", "", textValue(value)));
    }
  }

  function emptyState(text) {
    return make("div", "empty", text);
  }

  function syncSummary(sync) {
    if (!sync) return "未知";
    const parts = [label(sync.state)];
    if (sync.state !== "not_configured") {
      parts.push(`领先 ${number(sync.ahead)}`, `落后 ${number(sync.behind)}`);
    }
    return parts.join(" · ");
  }

  function statCard(name, value, note) {
    const card = make("article", "stat");
    append(card, make("div", "stat-label", name), make("div", "stat-value", value), make("div", "stat-note", note));
    return card;
  }

  function renderOverview(data) {
    const runtime = data.runtime || {};
    const model = data.model || {};
    const stats = $("overview-stats");
    stats.replaceChildren(
      statCard("记忆总数", number(data.memories), `${number(data.active_memories)} 条启用中`),
      statCard("已接入 Agent", number(data.agents), `${number(data.projects)} 个项目`),
      statCard("待办任务", number(runtime.jobs_pending), `${number(runtime.jobs_running)} 个运行中 · ${number(runtime.jobs_failed)} 个失败`),
      statCard("模型", model.mode === "ready" ? "已配置" : "未配置", model.mode === "ready" ? `${number(data.unprocessed_turns)} 轮对话待理解` : "对话只保存原文，运行 mem setup 配置"),
    );

    const db = data.database || {};
    fillKV($("storage-details"), [
      ["工作库", db.store === "neo4j"
        ? `Neo4j · ${number(db.entities)} 个实体 · ${number(db.vectors)} 条向量 · ${db.in_sync ? "已追上 Git" : "落后于 Git"}`
        : "内置索引（Neo4j 未运行，图与向量不可用）"],
      ["同步", syncSummary(data.sync)],
      ["索引代号", data.index_generation],
      ["仓库位置", data.repository],
      ["Git HEAD", data.repository_head || "尚无提交"],
      ["设备", `${textValue(data.device_name)}（${textValue(data.device_id)}）`],
      ["上次整理", date(data.last_consolidated_at)],
    ]);

    const models = runtime.models || {};
    fillKV($("runtime-details"), [
      ["运行状态", label(data.ready)],
      ["任务", `待处理 ${number(runtime.jobs_pending)} · 运行中 ${number(runtime.jobs_running)} · 失败 ${number(runtime.jobs_failed)} · 完成 ${number(runtime.jobs_done)}`],
      ["模型调用", `${number(models.calls)} 次 · 成功 ${number(models.ok)}`],
      ["模型 Token", `输入 ${number(models.input_tokens)} · 输出 ${number(models.output_tokens)}`],
      ["记忆投递", `${number(runtime.deliveries)} 次`],
    ]);

    const attention = [];
    if (Number(runtime.jobs_failed) > 0) {
      attention.push(`有 ${number(runtime.jobs_failed)} 个任务失败，请到“任务与同步”查看错误并处理。`);
    }
    if (data.database && data.database.store !== "neo4j") {
      attention.push("Neo4j 没有运行，召回只用内置全文索引。请运行 mem db start，然后重启 Hub。");
    }
    if (data.sync && ["offline", "conflict"].includes(data.sync.state)) {
      attention.push(data.sync.state === "conflict" ? "同步发生冲突，请先在 Git 仓库中解决冲突。" : "当前无法连接同步远程，请检查网络与远程配置。");
    }
    if (attention.length) {
      setNotice($("overview-attention"), attention.join(" "), "warning");
    } else {
      hideNotice($("overview-attention"));
    }
  }

  async function loadOverview() {
    hideNotice($("overview-error"));
    $("connection").textContent = "正在读取状态…";
    try {
      const data = await api("/v1/status");
      state.status = data;
      renderOverview(data);
      $("connection").textContent = "本地服务已连接";
    } catch (error) {
      $("connection").textContent = "连接失败";
      showError($("overview-error"), error, "无法读取状态");
    }
  }

  function updateSpaceSuggestions(items) {
    const spaces = new Set(["user/shared"]);
    for (const memory of items) {
      if (memory.space) spaces.add(memory.space);
    }
    const datalist = $("space-suggestions");
    datalist.replaceChildren();
    for (const space of [...spaces].sort()) {
      const option = document.createElement("option");
      option.value = space;
      datalist.append(option);
    }
  }

  function statusPill(status) {
    let kind = "neutral";
    if (["deprecated", "superseded"].includes(status)) kind = "danger";
    if (["review", "disputed"].includes(status)) kind = "warning";
    return make("span", `pill ${kind}`, label(status));
  }

  function memoryPageCount() {
    return Math.max(1, Math.ceil(state.memories.length / PAGE_SIZE));
  }

  function syncPagination() {
    const nav = $("memory-pagination");
    const pages = memoryPageCount();
    const total = state.memories.length;
    const page = Math.min(Math.max(1, state.memoryPage), pages);
    state.memoryPage = page;
    nav.hidden = total <= PAGE_SIZE;
    $("memory-prev").disabled = page <= 1;
    $("memory-next").disabled = page >= pages;
    $("memory-page-status").textContent = `第 ${page} / ${pages} 页 · 共 ${total} 条 · 每页 ${PAGE_SIZE} 条`;
  }

  function closeInlineDetail() {
    state.expandedMemoryId = "";
    for (const open of $("memory-list").querySelectorAll(".inline-detail")) open.remove();
    for (const item of $("memory-list").querySelectorAll(".list-item.expanded")) {
      item.classList.remove("expanded");
      if (item.dataset.placeholder === "true") item.remove();
    }
    for (const button of $("memory-list").querySelectorAll(".item-actions .button[aria-expanded]")) button.setAttribute("aria-expanded", "false");
  }

  function renderMemories() {
    const list = $("memory-list");
    list.replaceChildren();
    // Inline details do not survive a list rebuild (new page or new search).
    state.expandedMemoryId = "";
    const total = state.memories.length;
    $("memory-result-note").textContent = `找到 ${total} 条记忆`;
    if (!total) {
      $("memory-pagination").hidden = true;
      state.expandedMemoryId = "";
      list.append(emptyState("没有匹配的记忆。可以尝试更短的关键词，或勾选“包含已停用”。"));
      return;
    }
    const pages = memoryPageCount();
    state.memoryPage = Math.min(Math.max(1, state.memoryPage), pages);
    const start = (state.memoryPage - 1) * PAGE_SIZE;
    for (const memory of state.memories.slice(start, start + PAGE_SIZE)) {
      const item = make("article", "list-item");
      item.dataset.memoryId = memory.id;
      const top = make("div", "item-top");
      const heading = make("p", "item-title", truncate(memory.content));
      top.append(heading, statusPill(memory.status));
      const meta = make("div", "item-meta");
      append(
        meta,
        make("span", "", `${label(memory.type)}${memory.layer === "core" ? " · 整合" : ""}`),
        make("span", "", `版本 ${textValue(memory.revision)}`),
        make("span", "", textValue(memory.space)),
        make("span", "", date(memory.updated_at)),
      );
      const actions = make("div", "item-actions");
      const toggle = make("button", "button small", "查看依据与版本");
      toggle.type = "button";
      toggle.setAttribute("aria-expanded", "false");
      toggle.addEventListener("click", () => {
        if (state.expandedMemoryId === memory.id) {
          closeInlineDetail();
          return;
        }
        void loadMemoryDetail(memory.id);
      });
      actions.append(toggle);
      append(item, top, meta, actions);
      list.append(item);
    }
    syncPagination();
  }

  async function loadMemories({ resetPage = false } = {}) {
    const requestId = ++state.memoryRequest;
    const filters = JSON.stringify([
      $("memory-query").value.trim(),
      $("memory-space").value.trim(),
      $("include-inactive").checked,
    ]);
    if (filters !== state.memoryFilters) {
      state.memoryFilters = filters;
      state.memoryPage = 1;
    }
    if (resetPage) state.memoryPage = 1;
    state.expandedMemoryId = "";
    hideNotice($("memory-error"));
    $("memory-result-note").textContent = "";
    $("memory-pagination").hidden = true;
    $("memory-list").replaceChildren(make("div", "loading", "正在读取记忆…"));
    const params = new URLSearchParams({
      query: $("memory-query").value.trim(),
      space: $("memory-space").value.trim(),
      include_inactive: String($("include-inactive").checked),
    });
    try {
      const data = await api(`/v1/memories?${params.toString()}`);
      if (requestId !== state.memoryRequest) return;
      const pending = state.pendingMemoryId;
      const pendingFocus = state.pendingMemoryFocus;
      state.pendingMemoryId = "";
      state.pendingMemoryFocus = false;
      state.memories = Array.isArray(data.items) ? data.items : [];
      if (pending) {
        // Show the page that contains the memory opened from another tab.
        const index = state.memories.findIndex((m) => m.id === pending);
        if (index >= 0) state.memoryPage = Math.floor(index / PAGE_SIZE) + 1;
      }
      updateSpaceSuggestions(state.memories);
      renderMemories();
      if (pending) void loadMemoryDetail(pending, { focus: pendingFocus });
    } catch (error) {
      if (requestId !== state.memoryRequest) return;
      $("memory-list").replaceChildren();
      $("memory-pagination").hidden = true;
      $("memory-result-note").textContent = "";
      showError($("memory-error"), error, "搜索失败");
    }
  }

  function evidenceBlock(title, evidence, counter = false) {
    const wrapper = make("section");
    wrapper.append(make("h4", "", title));
    if (!Array.isArray(evidence) || !evidence.length) {
      wrapper.append(make("p", "help", "无"));
      return wrapper;
    }
    for (const item of evidence) {
      const block = make("div", `evidence${counter ? " counter" : ""}`);
      const meta = item.role === "memory"
        ? `整合自记忆 ${textValue(item.event_id)}`
        : `${label(item.role)} · 事件 ${textValue(item.event_id)} · 版本 ${textValue(item.revision)}`;
      append(block, make("div", "help", meta), make("p", "", item.quote));
      wrapper.append(block);
    }
    return wrapper;
  }

  function revisionsBlock(revisions) {
    const wrapper = make("section");
    wrapper.append(make("h4", "", `历史版本（${revisions.length}）`));
    if (!revisions.length) {
      wrapper.append(make("p", "help", "暂无版本记录。"));
      return wrapper;
    }
    const sorted = [...revisions].sort((a, b) => Number(b.revision) - Number(a.revision));
    for (const revision of sorted) {
      const details = make("details", "revision");
      const summary = make("summary", "", `版本 ${textValue(revision.revision)} · ${textValue(revision.reason)} · ${date(revision.created_at)}`);
      const memory = revision.memory || {};
      const meta = make("p", "help", `操作者：${textValue(revision.actor)} · 状态：${label(memory.status)} · 基准版本：${textValue(revision.base_revision)}`);
      const content = make("pre", "", memory.content);
      append(details, summary, meta, content);
      wrapper.append(details);
    }
    return wrapper;
  }

  async function refreshChangedMemory(memoryId) {
    // Jump to the page that now contains the touched memory (edits re-sort it by
    // update time), then reopen its inline detail without stealing focus.
    state.pendingMemoryId = memoryId;
    await loadMemories();
  }

  function correctionForm(memory) {
    const form = make("form");
    const heading = make("h4", "", "修正这条记忆");
    const help = make("p", "help", `将基于版本 ${textValue(memory.revision)} 创建新版本。原始内容仍保留在历史中。`);
    const field = make("div", "field");
    const textareaId = `correction-${memory.id}`;
    const labelElement = make("label", "", "修正后的内容");
    labelElement.htmlFor = textareaId;
    const textarea = make("textarea");
    textarea.id = textareaId;
    textarea.required = true;
    textarea.value = memory.content || "";
    append(field, labelElement, textarea);
    const actions = make("div", "actions");
    const submit = make("button", "button primary", "确认修正");
    submit.type = "submit";
    actions.append(submit);
    const result = make("div");
    result.hidden = true;
    append(form, heading, help, field, actions, result);

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const content = textarea.value.trim();
      if (!content) {
        setNotice(result, "修正内容不能为空。", "error");
        return;
      }
      if (!window.confirm("确认修正这条记忆？系统会保留当前版本并创建一个新版本。")) return;
      void withBusy(submit, async () => {
        setNotice(result, "正在保存修正…", "info");
        try {
          await api(`/v1/memories/${encodeURIComponent(memory.id)}/correct`, {
            method: "POST",
            body: { content, base_revision: memory.revision },
          });
          showToast("修正已保存为新版本。");
          await refreshChangedMemory(memory.id);
        } catch (error) {
          showError(result, error, "修正失败");
        }
      }, "保存中…");
    });
    return form;
  }

  function renderMemoryDetail(data, detail) {
    const memory = data.memory || {};
    const revisions = Array.isArray(data.revisions) ? data.revisions : [];
    detail.replaceChildren();

    const head = make("div", "detail-head");
    const headingWrap = make("div");
    const heading = make("h3", "", "记忆详情");
    heading.tabIndex = -1;
    append(headingWrap, heading, make("div", "help mono", memory.id));
    const close = make("button", "button small", "关闭详情");
    close.type = "button";
    close.addEventListener("click", () => closeInlineDetail());
    append(head, headingWrap, close);

    const content = make("div", "memory-content", memory.content);
    const tags = make("div", "tags");
    append(tags, statusPill(memory.status), make("span", "pill neutral", label(memory.type)), make("span", "pill neutral", `可信度 ${number(memory.confidence)}`));
    if (memory.claim && memory.claim !== "user_fact") tags.append(make("span", "pill neutral", label(memory.claim)));

    const metadata = make("dl", "kv");
    fillKV(metadata, [
      ["空间", memory.space],
      ["来源 Agent", memory.source_agent],
      ["认知来源", memory.epistemic],
      ["归属", label(memory.claim || "user_fact")],
      ["层级", memory.layer === "core" ? "整合记忆" : "单次对话"],
      ["当前版本", memory.revision],
      ["适用条件", memory.conditions],
      ["状态说明", memory.status_reason],
      ["整合自", Array.isArray(memory.derived_from) ? memory.derived_from.join("、") : ""],
      ["关键词", Array.isArray(memory.keywords) ? memory.keywords.join("、") : memory.keywords],
      ["涉及实体", (data.entities || []).map((e) => `${e.name}（${e.type}）`).join("、")],
      ["创建时间", date(memory.created_at)],
      ["更新时间", date(memory.updated_at)],
    ]);

    append(detail, head, content, tags, metadata);
    detail.append(evidenceBlock("支持依据", memory.evidence));
    if (Array.isArray(memory.relations) && memory.relations.length) {
      const relations = make("section");
      relations.append(make("h4", "", "关联记忆"));
      for (const relation of memory.relations) {
        relations.append(make("p", "help", `${textValue(relation.type)} → ${textValue(relation.target_id)}${relation.note ? ` · ${relation.note}` : ""}`));
      }
      detail.append(relations);
    }

    const events = Array.isArray(data.events) ? data.events : [];
    if (events.length) {
      const raw = make("section");
      raw.append(make("h4", "", "原始对话"));
      for (const event of events) {
        const block = make("div", "evidence");
        append(block, make("div", "help", `${textValue(event.agent_id)} · ${date(event.occurred_at)} · 事件 ${textValue(event.event_id)}`),
          make("p", "", `用户：${truncate(event.user_text, 600)}`));
        if (event.assistant_text) block.append(make("p", "help", `助手：${truncate(event.assistant_text, 600)}`));
        raw.append(block);
      }
      detail.append(raw);
    }

    detail.append(revisionsBlock(revisions));
    detail.append(correctionForm(memory));

    const actionZone = make("section");
    const result = make("div");
    result.hidden = true;
    const buttons = make("div", "actions");
    if (revisions.length > 1) {
      const undo = make("button", "button", "撤销上一次修改");
      undo.type = "button";
      undo.addEventListener("click", () => {
        if (!window.confirm("恢复到上一个版本？当前版本仍会保留在历史中。")) return;
        void withBusy(undo, async () => {
          try {
            await api(`/v1/memories/${encodeURIComponent(memory.id)}/undo`, { method: "POST" });
            showToast("已恢复到上一个版本。");
            await refreshChangedMemory(memory.id);
          } catch (error) {
            showError(result, error, "撤销失败");
          }
        }, "撤销中…");
      });
      buttons.append(undo);
    }
    if (!["deprecated", "superseded"].includes(memory.status)) {
      const deprecate = make("button", "button danger", "弃用这条记忆");
      deprecate.type = "button";
      deprecate.addEventListener("click", () => {
        if (!window.confirm("确认弃用？它不再被召回，但内容和历史都会保留；由它整合出的记忆会被标记为待复核。")) return;
        void withBusy(deprecate, async () => {
          try {
            await api(`/v1/memories/${encodeURIComponent(memory.id)}/deprecate`, { method: "POST", body: { reason: "用户在管理页弃用" } });
            showToast("已弃用，历史版本仍保留。");
            await refreshChangedMemory(memory.id);
          } catch (error) {
            showError(result, error, "弃用失败");
          }
        }, "处理中…");
      });
      buttons.append(deprecate);
    }
    if (buttons.childElementCount) {
      actionZone.append(make("h4", "", "弃用与撤销"));
      actionZone.append(make("p", "help", "记忆不会被删除：弃用、撤销都会生成新的版本，并作为一次 Git 提交记录下来。"));
      append(actionZone, buttons, result);
      detail.append(actionZone);
    }
    detail.hidden = false;
  }

  async function loadMemoryDetail(memoryId, { focus = false } = {}) {
    closeInlineDetail();
    const list = $("memory-list");
    let item = null;
    for (const candidate of list.querySelectorAll(".list-item[data-memory-id]")) {
      if (candidate.dataset.memoryId === memoryId) {
        item = candidate;
        break;
      }
    }
    if (!item) {
      // Reached from the activity or graph tab: show the details at the top of the
      // memory list instead of dumping the user at the bottom of the page.
      item = make("article", "list-item expanded");
      item.dataset.memoryId = memoryId;
      item.dataset.placeholder = "true";
      append(item, make("p", "help", "这条记忆不在当前搜索结果中，以下是直接打开的依据与版本。"));
      list.prepend(item);
    }
    item.classList.add("expanded");
    const button = item.querySelector(".item-actions .button[aria-expanded]");
    if (button) button.setAttribute("aria-expanded", "true");
    const detail = make("div", "inline-detail");
    detail.setAttribute("role", "region");
    detail.setAttribute("aria-label", "记忆详情");
    detail.append(make("div", "loading", "正在读取记忆详情…"));
    item.append(detail);
    state.expandedMemoryId = memoryId;
    item.scrollIntoView({ behavior: "smooth", block: "nearest" });
    try {
      const data = await api(`/v1/memories/${encodeURIComponent(memoryId)}`);
      if (state.expandedMemoryId !== memoryId) return;
      renderMemoryDetail(data, detail);
      if (focus) detail.querySelector("h3")?.focus({ preventScroll: true });
    } catch (error) {
      if (state.expandedMemoryId !== memoryId) return;
      detail.replaceChildren();
      const notice = make("div");
      showError(notice, error, "无法读取详情");
      const close = make("button", "button small", "关闭");
      close.type = "button";
      close.addEventListener("click", () => closeInlineDetail());
      append(detail, notice, close);
    }
  }

  const activity = { view: "conversations", agent: "" };
  const commitKinds = { extract: "对话提取", explicit: "主动记住", consolidate: "睡眠整理", revise: "修订" };
  const opLabels = {
    add: "新增", support: "确认", update: "更新", supersede: "取代", superseded: "被取代", dispute: "存疑",
    disputed: "存疑", explicit: "记住", revise: "修订", deprecate: "弃用", review: "待复核", undo: "撤销",
    merge: "合并", insight: "提炼", expire: "过期", keep: "保留",
  };

  function memoryBrief(memory) {
    const block = make("div", "evidence");
    const tags = make("div", "tags");
    append(tags, statusPill(memory.status), make("span", "pill neutral", label(memory.type)));
    for (const name of memory.entities || []) tags.append(make("span", "pill neutral", `# ${name}`));
    const link = make("a", "", memory.content);
    link.href = "#";
    link.addEventListener("click", (event) => {
      event.preventDefault();
      // Let the memories tab load the search results, then open the detail inline
      // on the page that contains this memory.
      state.pendingMemoryId = memory.id;
      state.pendingMemoryFocus = true;
      activateTab("memories");
    });
    append(block, tags, link);
    return block;
  }

  function memoriesOrEmpty(memories, emptyText) {
    const wrap = make("div");
    if (!memories.length) wrap.append(make("p", "help", emptyText));
    for (const memory of memories) wrap.append(memoryBrief(memory));
    return wrap;
  }

  function renderConversations(data) {
    const agents = Array.isArray(data.agents) ? data.agents : [];
    const select = $("activity-agent");
    select.replaceChildren(new Option("全部 Agent", ""), ...agents.map((a) => new Option(a.agent_id, a.agent_id)));
    select.value = activity.agent;
    $("activity-agents").replaceChildren(...agents.map((a) =>
      make("span", "", `${a.agent_id}：最近上传 ${a.last_capture ? timestamp(a.last_capture) : "从未"} · `
        + `最近召回 ${a.last_recall ? timestamp(a.last_recall) : "从未"}`
        + (a.unparsed ? ` · ${a.unparsed} 个会话文件未解析` : ""))));
    const list = $("activity-list");
    list.replaceChildren();
    const items = Array.isArray(data.items) ? data.items : [];
    if (!items.length) list.append(emptyState("还没有对话。接入的 Agent 每轮结束后，对话会出现在这里。"));
    for (const item of items) {
      const card = make("article", "list-item");
      const top = make("div", "item-top");
      const state = item.deprecated ? statusPill("deprecated")
        : make("span", `pill ${item.processed ? "neutral" : "warning"}`, item.processed ? "已理解" : "待理解");
      append(top, make("p", "item-title", item.user_text || item.assistant_text || "（空）"), state);
      const meta = make("div", "item-meta");
      append(meta, make("span", "", item.agent_id), make("span", "", date(item.occurred_at)),
        make("span", "", item.project_id ? `项目 ${item.project_id}` : "个人空间"),
        item.privacy_mode === "local_only" ? make("span", "", "仅本机") : null);
      append(card, top, meta);
      if (item.assistant_text && item.user_text) card.append(make("p", "help", `Agent：${item.assistant_text}`));
      const more = make("details");
      more.append(make("summary", "", "完整原文与提取出的记忆"));
      more.addEventListener("toggle", () => {
        if (!more.open || more.dataset.loaded) return;
        more.dataset.loaded = "1";
        void api(`/v1/events/${encodeURIComponent(item.event_id)}`).then((detail) => {
          const event = detail.event || {};
          append(more, make("pre", "", `用户：${event.user_text || ""}\n\nAgent：${event.assistant_text || ""}`),
            memoriesOrEmpty(detail.memories || [], item.processed ? "这一轮没有值得长期记住的内容。" : "还没处理到这一轮。"));
        }).catch((error) => { const note = make("div"); showError(note, error, "无法读取原文"); more.append(note); });
      });
      card.append(more);
      list.append(card);
    }
  }

  function renderExtractions(items) {
    const list = $("activity-list");
    list.replaceChildren();
    if (!items.length) list.append(emptyState("还没有形成记忆。配置模型后，每次提取的结果会出现在这里。"));
    for (const item of items) {
      const card = make("article", "list-item");
      const top = make("div", "item-top");
      const ops = make("div", "tags");
      for (const [op, count] of Object.entries(item.summary || {})) ops.append(make("span", "pill neutral", `${opLabels[op] || op} ${count}`));
      append(top, make("p", "item-title", `${commitKinds[item.kind] || item.kind} · ${item.actor}`), ops);
      const meta = make("div", "item-meta");
      append(meta, make("span", "", date(item.created_at)), item.model_version ? make("span", "", item.model_version) : null,
        item.event_refs && item.event_refs.length ? make("span", "", `来自 ${item.event_refs.length} 轮对话`) : null);
      append(card, top, meta, memoriesOrEmpty(item.memories || [], "涉及的记忆已不存在。"));
      list.append(card);
    }
  }

  function renderRecalls(items) {
    const list = $("activity-list");
    list.replaceChildren();
    if (!items.length) list.append(emptyState("还没有召回记录。Agent 每轮开始前取记忆时会记录在这里。"));
    for (const item of items) {
      const card = make("article", "list-item");
      const top = make("div", "item-top");
      append(top, make("p", "item-title", item.query || "（为下一次工具调用准备的记忆）"),
        make("span", "pill neutral", `${(item.memories || []).length} 条`));
      const meta = make("div", "item-meta");
      append(meta, make("span", "", item.agent_id), make("span", "", date(item.created_at)), make("span", "", item.strategy));
      append(card, top, meta, memoriesOrEmpty(item.memories || [], "无相关记忆：库里没有和这个问题相关的内容，本轮没有注入。"));
      list.append(card);
    }
  }

  async function loadActivity() {
    hideNotice($("activity-error"));
    for (const button of document.querySelectorAll("[data-activity]")) {
      button.classList.toggle("primary", button.dataset.activity === activity.view);
    }
    $("activity-agent").hidden = $("activity-agents").hidden = activity.view !== "conversations";
    $("activity-list").replaceChildren(make("div", "loading", "正在读取…"));
    try {
      if (activity.view === "conversations") {
        renderConversations(await api(`/v1/activity/conversations?agent=${encodeURIComponent(activity.agent)}`));
      } else if (activity.view === "extractions") {
        renderExtractions((await api("/v1/activity/extractions")).items || []);
      } else {
        renderRecalls((await api("/v1/activity/recalls")).items || []);
      }
    } catch (error) {
      $("activity-list").replaceChildren();
      showError($("activity-error"), error, "无法读取活动");
    }
  }

  let graphView = null;
  // Module imports ignore Cache-Control in some browsers; a per-load query keeps upgrades visible.
  const pageLoadedAt = Date.now();

  async function loadGraph() {
    hideNotice($("graph-error"));
    const canvas = $("graph-canvas");
    try {
      const data = await api(`/v1/graph?include_inactive=${$("graph-inactive").checked}`);
      const nodes = data.nodes || [];
      const count = (...kinds) => number(nodes.filter((n) => kinds.includes(n.kind)).length);
      $("graph-summary").textContent = `${count("agent")} 个 Agent · ${count("event")} 轮对话 · ${count("episode")} 段经历 · `
        + `${count("memory")} 条记忆 · ${count("core")} 条整合认识 · ${count("entity")} 个实体 · ${number((data.links || []).length)} 条关系`;
      if (graphView) graphView.dispose();
      graphView = null;
      if (!nodes.length) {
        canvas.replaceChildren(emptyState("还没有记忆。Agent 对话被理解之后，记忆和实体会出现在这里。"));
        return;
      }
      const { mountGraph } = await import(`/static/graph.js?v=${pageLoadedAt}`);
      graphView = mountGraph(canvas, data, {
        onSelect: (node) => {
          state.pendingMemoryId = node.id;
          activateTab("memories");
        },
      });
    } catch (error) {
      showError($("graph-error"), error, "无法绘制图谱（需要支持 WebGL 的浏览器）");
    }
  }

  function renderJobs(items) {
    const container = $("jobs-list");
    container.replaceChildren();
    if (!items.length) {
      container.append(emptyState("暂无任务。新的提取工作会显示在这里。"));
      return;
    }
    const wrap = make("div", "table-wrap");
    const table = make("table");
    const thead = make("thead");
    const header = make("tr");
    for (const title of ["任务", "状态", "尝试", "更新时间", "错误与详情"]) header.append(make("th", "", title));
    thead.append(header);
    const tbody = make("tbody");
    for (const job of items) {
      const row = make("tr");
      const name = make("td");
      append(name, make("div", "", job.kind), make("div", "help mono", job.id));
      const status = make("td");
      status.append(statusPill(job.status));
      const attempts = make("td", "", job.attempts);
      const updated = make("td", "", date(job.updated_at));
      const detail = make("td");
      if (job.last_error) detail.append(make("div", "job-error", job.last_error));
      if (job.payload) {
        const disclosure = make("details");
        append(disclosure, make("summary", "", "任务参数"), make("pre", "", jsonText(job.payload)));
        detail.append(disclosure);
      }
      if (!job.last_error && !job.payload) detail.textContent = "—";
      if (job.status === "pending" && job.available_at) {
        detail.append(make("div", "help", `可执行时间：${timestamp(job.available_at)}`));
      }
      append(row, name, status, attempts, updated, detail);
      tbody.append(row);
    }
    append(table, thead, tbody);
    wrap.append(table);
    container.append(wrap);
  }

  async function loadJobs() {
    hideNotice($("jobs-error"));
    $("jobs-list").replaceChildren(make("div", "loading", "正在读取任务…"));
    try {
      const [status, jobs] = await Promise.all([api("/v1/status"), api("/v1/jobs")]);
      state.status = status;
      fillKV($("job-sync-details"), [
        ["状态", syncSummary(status.sync)],
        ["索引代号", status.index_generation],
        ["仓库位置", status.repository],
      ]);
      renderJobs(Array.isArray(jobs.items) ? jobs.items : []);
    } catch (error) {
      $("jobs-list").replaceChildren();
      showError($("jobs-error"), error, "无法读取任务");
    }
  }

  async function runJobOperation(operation, button) {
    const result = $("job-operation-result");
    if (operation === "rebuild" && !window.confirm("确认从记忆文件重建本地索引？这不会改写记忆内容。")) return;
    await withBusy(button, async () => {
      setNotice(result, "正在执行，请稍候…", "info");
      try {
        if (operation === "process") {
          const data = await api("/v1/process?limit=20", { method: "POST", timeout: 90000 });
          setNotice(result, `处理完成，共处理 ${number(data.processed)} 个任务。`, "success");
        } else if (operation === "sync") {
          const data = await api("/v1/sync", { method: "POST", timeout: 90000 });
          setNotice(result, `同步完成：${syncSummary(data)}。`, data.state === "conflict" ? "warning" : "success");
        } else {
          const data = await api("/v1/rebuild", { method: "POST", timeout: 90000 });
          setNotice(result, `索引已重建。新索引代号：${textValue(data.generation)}`, "success");
        }
        await loadJobs();
      } catch (error) {
        showError(result, error, operation === "sync" ? "同步失败" : "操作失败");
        await loadJobs();
      }
    });
  }

  function renderAgents(items) {
    const list = $("agents-list");
    list.replaceChildren();
    if (!items.length) {
      list.append(emptyState("还没有 Agent。使用左侧表单注册第一个。"));
      return;
    }
    for (const agent of items) {
      const card = make("article", "list-item");
      const top = make("div", "item-top");
      append(top, make("p", "item-title", agent.agent_id), agent.disabled ? statusPill("deprecated") : statusPill("active"));
      const meta = make("div", "item-meta");
      append(meta, make("span", "", `类型：${textValue(agent.kind)}`), make("span", "", `设备：${textValue(agent.device_name)}`),
        make("span", "", `接入时间：${date(agent.created_at)}`));
      append(card, top, meta);
      list.append(card);
    }
  }

  async function loadAgents() {
    hideNotice($("agents-error"));
    $("agents-list").replaceChildren(make("div", "loading", "正在读取 Agent…"));
    try {
      const data = await api("/v1/agents");
      renderAgents(Array.isArray(data.items) ? data.items : []);
    } catch (error) {
      $("agents-list").replaceChildren();
      showError($("agents-error"), error, "无法读取 Agent");
    }
  }

  function showAgentCredentials(data) {
    const agent = data.agent || {};
    $("new-agent-id").textContent = textValue(agent.agent_id);
    $("new-agent-token").textContent = textValue(data.token);
    const example = {
      "POST /v1/hook/recall": { session_id: "example-session", prompt: "支付方案用的是哪家？", cwd: "/path/to/project" },
      "POST /v1/turns": {
        session_id: "example-session",
        cwd: "/path/to/project",
        turns: [{ native_turn_id: "1", user_text: "支付改用 Polar", assistant_text: "好的，已切换到 Polar。", tools: [] }],
      },
      header: `Authorization: Bearer ${data.token || ""}`,
    };
    $("hook-json").textContent = jsonText(example);
    $("agent-credentials").hidden = false;
  }

  async function copyText(text, successMessage) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const textarea = make("textarea");
        textarea.value = text;
        textarea.setAttribute("readonly", "");
        textarea.className = "sr-only";
        document.body.append(textarea);
        textarea.select();
        const copied = document.execCommand("copy");
        textarea.remove();
        if (!copied) throw new Error("浏览器未允许复制");
      }
      showToast(successMessage);
    } catch (_error) {
      showGlobalError(new Error("浏览器未允许自动复制，请手动选中文本并复制。"), "复制失败");
    }
  }

  function selectedProvider() {
    return (state.model.providers || []).find((provider) => provider.id === state.selectedProviderId) || null;
  }

  function providerOptions(select, purpose, current) {
    select.replaceChildren();
    const empty = make("option", "", "暂不配置");
    empty.value = "";
    // The API merges purpose mappings and has no removal operation.
    empty.disabled = Boolean(current && current.provider_id);
    select.append(empty);
    for (const provider of state.model.providers || []) {
      const option = make("option", "", `${provider.name || provider.id} · ${provider.model || "未设模型"}`);
      option.value = provider.id;
      select.append(option);
    }
    if (!state.selectedProviderId) {
      const currentForm = make("option", "", "当前表单提供方（保存后生效）");
      currentForm.value = "__current__";
      select.append(currentForm);
    }
    if (current && current.provider_id && ![...select.options].some((option) => option.value === current.provider_id)) {
      const missing = make("option", "", `${current.provider_id}（未找到）`);
      missing.value = current.provider_id;
      select.append(missing);
    }
    select.value = current && current.provider_id ? current.provider_id : "";
  }

  function renderPurposeRows() {
    const purposes = state.model.purposes || {};
    for (const purpose of ["extract", "consolidate", "embedding"]) {
      const current = purposes[purpose] || null;
      providerOptions($(`purpose-provider-${purpose}`), purpose, current);
      $(`purpose-model-${purpose}`).value = current && current.model ? current.model : "";
    }
  }

  function fillFallbackForm() {
    const purpose = $("fallback-purpose").value;
    const fallback = ((state.model.purposes || {})[purpose] || {}).fallback || null;
    const provider = fallback ? (state.model.providers || []).find((p) => p.id === fallback.provider_id) : null;
    $("fallback-url").value = provider ? provider.base_url || "" : "";
    $("fallback-model").value = fallback ? fallback.model || (provider && provider.model) || "" : "";
    $("fallback-key").value = "";
    $("fallback-note").textContent = fallback
      ? `已设置兜底：${provider ? provider.name || provider.id : fallback.provider_id}，已保存密钥：${provider && provider.has_key ? "是" : "否"}。`
      : "当前未设置兜底模型。";
  }

  async function saveFallback(submit) {
    const result = $("fallback-result");
    const purpose = $("fallback-purpose").value;
    await withBusy(submit, async () => {
      try {
        const url = $("fallback-url").value.trim().replace(/\/+$/, "");
        const model = $("fallback-model").value.trim();
        if (!url || !model) throw new Error("请填写兜底模型的 API Base URL 和模型");
        const providerId = `fallback-${purpose}`;
        const existing = (state.model.providers || []).find((p) => p.id === providerId);
        const provider = { id: providerId, name: `兜底（${label(purpose)}）`, api_type: "openai", base_url: url, model };
        if (existing && existing.secret_ref) provider.secret_ref = existing.secret_ref;
        await api("/v1/models/providers", { method: "POST", body: { provider, api_key: $("fallback-key").value, purposes: {} } });
        await api("/v1/models/fallback", { method: "POST", body: { purpose, provider_id: providerId, model } });
        await loadSettings();
        setNotice(result, "兜底模型已保存。可以在下方选择「兜底」测试连接。", "success");
      } catch (error) {
        showError(result, error, "保存失败");
      }
    }, "保存中…");
  }

  async function removeFallback(button) {
    const result = $("fallback-result");
    const purpose = $("fallback-purpose").value;
    await withBusy(button, async () => {
      try {
        await api("/v1/models/fallback", { method: "POST", body: { purpose } });
        await loadSettings();
        setNotice(result, "已删除兜底模型。", "success");
      } catch (error) {
        showError(result, error, "删除失败");
      }
    }, "删除中…");
  }

  function fillProviderForm() {
    const provider = selectedProvider();
    $("provider-name").value = provider ? provider.name || "" : "";
    $("provider-url").value = provider ? provider.base_url || "" : "";
    $("provider-model").value = provider ? provider.model || "" : "";
    $("provider-key").value = "";
    $("provider-key").placeholder = provider && provider.has_key ? "留空则保留已保存的密钥" : "可选；本地兼容服务可留空";
    $("provider-key-note").textContent = provider
      ? `已保存密钥：${provider.has_key ? "是（内容不会回显）" : "否"}。留空不会显示密钥。`
      : "密钥仅提交给本地 Hub，不会回显；无需密钥的兼容服务可留空。";
    renderPurposeRows();
    fillFallbackForm();
  }

  function renderModelMode() {
    const container = $("model-mode");
    container.replaceChildren();
    const ready = state.model.mode === "ready";
    container.append(make("span", `pill ${ready ? "" : "warning"}`, ready ? "模型已配置" : "未配置模型"));
    container.append(make("span", "help", ready ? "每轮对话会被理解并整合进记忆；整理未单独配置时沿用提取的模型。" : "对话原文照常保存；配置模型后会自动补处理。"));
  }

  async function loadSettings(preferredProviderId) {
    hideNotice($("settings-error"));
    try {
      const data = await api("/v1/models");
      state.model = {
        mode: data.mode || "basic",
        providers: Array.isArray(data.providers) ? data.providers : [],
        purposes: data.purposes && typeof data.purposes === "object" ? data.purposes : {},
        presets: data.presets || {},
      };
      const presetSelect = $("preset-select");
      const chosen = presetSelect.value;
      presetSelect.replaceChildren(...Object.entries(state.model.presets).map(([id, p]) =>
        new Option(`${p.name}${p.embedding_model ? " · 含向量" : ""}${p.needs_key ? "" : " · 无需 Key"}`, id)));
      if (chosen) presetSelect.value = chosen;
      void loadRepo().catch((error) => showError($("repo-result"), error, "无法读取仓库状态"));
      void loadDb().catch((error) => showError($("db-result"), error, "无法读取 Neo4j 状态"));
      const select = $("provider-select");
      select.replaceChildren();
      const fresh = make("option", "", "新建提供方");
      fresh.value = "";
      select.append(fresh);
      for (const provider of state.model.providers) {
        const option = make("option", "", `${provider.name || provider.id} · ${provider.base_url || "无 URL"}`);
        option.value = provider.id;
        select.append(option);
      }
      const desired = preferredProviderId !== undefined ? preferredProviderId : state.selectedProviderId;
      const exists = state.model.providers.some((provider) => provider.id === desired);
      state.selectedProviderId = exists ? desired : (state.model.providers[0] ? state.model.providers[0].id : "");
      select.value = state.selectedProviderId;
      renderModelMode();
      fillProviderForm();
    } catch (error) {
      showError($("settings-error"), error, "无法读取模型设置");
    }
  }

  async function savePreset(submit) {
    const result = $("preset-result");
    await withBusy(submit, async () => {
      setNotice(result, "正在保存并测试连接…", "info");
      try {
        const preset = $("preset-select").value;
        await api("/v1/models/preset", { method: "POST", body: { preset, api_key: $("preset-key").value.trim() } });
        $("preset-key").value = "";
        const chat = await api("/v1/models/test", { method: "POST", body: { purpose: "extract" }, timeout: 90000 });
        let text = `已保存。大模型连接成功：${textValue(chat.model || chat.provider)}。`;
        if ((state.model.presets[preset] || {}).embedding_model) {
          const embedding = await api("/v1/models/test", { method: "POST", body: { purpose: "embedding" }, timeout: 90000 });
          text += ` 向量模型可用：${number(embedding.dimensions)} 维，用时 ${embedding.seconds} 秒。`;
        }
        setNotice(result, text, "success");
      } catch (error) {
        showError(result, error, "配置或连接测试失败");
      }
      await loadSettings();
    }, "测试中…");
  }

  async function loadRepo() {
    const sync = await api("/v1/repository");
    fillKV($("repo-details"), [
      ["当前仓库", sync.remote || "未设置"],
      ["同步状态", syncSummary(sync)],
      ["上次拉取", date(sync.last_pull_at)],
      ["上次推送", date(sync.last_push_at)],
    ]);
  }

  function repoMessage(data) {
    if (data.ok) return [`连接成功：${textValue(data.remote || "")}${data.empty ? "（空仓库，首次推送时写入）" : ""}`, "success"];
    return [`无法访问仓库：${textValue(data.error)}。SSH 地址请确认本机公钥已添加到 GitHub；HTTPS 地址请确认已配置 Git 凭据。`, "error"];
  }

  async function repoAction(button, work) {
    const result = $("repo-result");
    await withBusy(button, async () => {
      setNotice(result, "正在连接 GitHub…", "info");
      try {
        const [message, kind] = await work();
        setNotice(result, message, kind);
      } catch (error) {
        showError(result, error, "操作失败");
      }
      await loadRepo().catch(() => {});
    }, "处理中…");
  }

  async function loadDb() {
    const db = await api("/v1/db");
    const mode = { external: "已有实例", docker: "Docker", native: "本机托管" }[db.mode] || "";
    fillKV($("db-details"), [
      ["状态", db.store === "neo4j" ? `运行中 · ${mode}` : db.configured ? "未运行，正在使用内置索引（图与向量不可用）" : "还没有安装，运行 mem setup 或 mem db install"],
      ["地址", db.uri],
      ["实体 / 向量", `${number(db.entities)} 个实体 · ${number(db.vectors)} 条向量`],
      ["与 Git", db.in_sync ? "已追上" : "落后，重启或重建后补齐"],
    ]);
    if (!$("db-uri").value) $("db-uri").value = db.uri || "";
  }

  async function dbAction(button, path, body) {
    const result = $("db-result");
    await withBusy(button, async () => {
      setNotice(result, "正在连接 Neo4j，首次切换会从 Git 重建…", "info");
      try {
        const db = await api(path, { method: "POST", body, timeout: 180000 });
        setNotice(result, db.store === "neo4j" ? "已切换到 Neo4j。" : "Neo4j 仍不可用，请查看 mem doctor。", db.store === "neo4j" ? "success" : "warning");
      } catch (error) {
        showError(result, error, "连接失败");
      }
      $("db-password").value = "";
      await loadDb().catch(() => {});
    }, "连接中…");
  }

  function validatedProviderURL() {
    const raw = $("provider-url").value.trim().replace(/\/+$/, "");
    let parsed;
    try {
      parsed = new URL(raw);
    } catch (_error) {
      throw new Error("API Base URL 必须是完整的 HTTP(S) 地址，例如 https://example.com/v1。");
    }
    if (!["http:", "https:"].includes(parsed.protocol) || !parsed.host) {
      throw new Error("API Base URL 仅支持完整的 HTTP(S) 地址。");
    }
    if (parsed.username || parsed.password || parsed.search || parsed.hash) {
      throw new Error("API Base URL 不能包含账号、密码、查询参数或片段。");
    }
    return raw;
  }

  async function saveProvider(submit) {
    const result = $("provider-form-result");
    await withBusy(submit, async () => {
      setNotice(result, "正在保存模型设置…", "info");
      try {
        const baseURL = validatedProviderURL();
        const model = $("provider-model").value.trim();
        if (!model) throw new Error("请填写默认模型。");
        const existing = selectedProvider();
        const providerId = existing ? existing.id : `provider-${Date.now().toString(36)}`;
        const provider = {
          id: providerId,
          name: $("provider-name").value.trim() || providerId,
          base_url: baseURL,
          model,
          api_type: "openai",
        };
        if (existing && existing.secret_ref) provider.secret_ref = existing.secret_ref;
        const purposes = {};
        for (const purpose of ["extract", "consolidate", "embedding"]) {
          const selected = $(`purpose-provider-${purpose}`).value;
          if (!selected) continue;
          if (purpose === "embedding" && !$("purpose-model-embedding").value.trim()) {
            throw new Error("向量用途需要填写向量模型名，例如 doubao-embedding-vision-251215；对话模型不能用来生成向量。");
          }
          purposes[purpose] = {
            provider_id: selected === "__current__" ? providerId : selected,
            model: $(`purpose-model-${purpose}`).value.trim(),
          };
        }
        await api("/v1/models/providers", {
          method: "POST",
          body: { provider, api_key: $("provider-key").value, purposes },
        });
        $("provider-key").value = "";
        setNotice(result, "模型设置已保存。现在可以在下方测试连接。", "success");
        await loadSettings(providerId);
      } catch (error) {
        showError(result, error, "保存失败");
      }
    }, "保存中…");
  }

  async function testModel(submit) {
    const result = $("model-test-result");
    const [purpose, which] = $("test-purpose").value.split(":");
    await withBusy(submit, async () => {
      setNotice(result, "正在测试已保存的配置…", "info");
      try {
        const data = await api("/v1/models/test", { method: "POST", body: { purpose, fallback: which === "fallback" }, timeout: 90000 });
        setNotice(result, `连接成功：${label(purpose)} · ${textValue(data.provider)} · ${textValue(data.model)} · ${label(data.mode)}`, "success");
      } catch (error) {
        showError(result, error, "连接测试失败。请检查该用途的提供方、模型和已保存密钥");
      }
    }, "测试中…");
  }

  function renderDoctor(data) {
    const summary = $("doctor-summary");
    const type = data.status === "error" ? "error" : data.status === "warning" ? "warning" : "success";
    setNotice(summary, `检查完成：${label(data.status)}。`, type);
    const container = $("doctor-checks");
    container.replaceChildren();
    const checks = Array.isArray(data.checks) ? data.checks : [];
    if (!checks.length) container.append(emptyState("没有返回检查项目。"));
    for (const check of checks) {
      const item = make("section", "check");
      const title = make("div", "check-title");
      append(title, statusPill(check.status), make("span", "", check.name));
      const message = make("p", "", check.message);
      const action = make("p", "action", `建议：${textValue(check.action)}`);
      append(item, title, message, action);
      if (check.details && Object.keys(check.details).length) {
        const details = make("details");
        append(details, make("summary", "", "技术详情"), make("pre", "", jsonText(check.details)));
        item.append(details);
      }
      container.append(item);
    }
    $("doctor-results").hidden = false;
  }

  const tabLoaders = {
    overview: loadOverview,
    memories: loadMemories,
    activity: loadActivity,
    graph: loadGraph,
    jobs: loadJobs,
    access: loadAgents,
    settings: () => loadSettings(),
    maintenance: async () => {},
  };

  function activateTab(name, focus = false) {
    for (const tab of document.querySelectorAll("[role='tab']")) {
      const selected = tab.dataset.tab === name;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      if (selected && focus) tab.focus();
    }
    for (const panel of document.querySelectorAll("[role='tabpanel']")) {
      panel.hidden = panel.id !== `panel-${name}`;
    }
    $("global-error").hidden = true;
    const loader = tabLoaders[name];
    if (loader) void loader().catch((error) => showGlobalError(error, "页面加载失败"));
  }

  function bindTabs() {
    const tabs = [...document.querySelectorAll("[role='tab']")];
    for (const tab of tabs) {
      tab.addEventListener("click", () => activateTab(tab.dataset.tab));
      tab.addEventListener("keydown", (event) => {
        const index = tabs.indexOf(tab);
        let next = null;
        if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
        if (event.key === "ArrowLeft") next = (index - 1 + tabs.length) % tabs.length;
        if (event.key === "Home") next = 0;
        if (event.key === "End") next = tabs.length - 1;
        if (next !== null) {
          event.preventDefault();
          activateTab(tabs[next].dataset.tab, true);
        }
      });
    }
  }

  function bindEvents() {
    $("dismiss-error").addEventListener("click", () => { $("global-error").hidden = true; });
    $("refresh-overview").addEventListener("click", (event) => withBusy(event.currentTarget, loadOverview, "刷新中…"));
    $("memory-search").addEventListener("submit", (event) => {
      event.preventDefault();
      const submit = event.currentTarget.querySelector("button[type='submit']");
      // A new search keeps the current page when the filters are unchanged and
      // starts over at page 1 when they changed.
      void withBusy(submit, () => loadMemories(), "搜索中…");
    });
    $("include-inactive").addEventListener("change", () => { void loadMemories({ resetPage: true }); });
    $("memory-prev").addEventListener("click", () => {
      if (state.memoryPage <= 1) return;
      state.memoryPage -= 1;
      renderMemories();
      $("memory-list").scrollIntoView({ behavior: "smooth", block: "start" });
    });
    $("memory-next").addEventListener("click", () => {
      if (state.memoryPage >= memoryPageCount()) return;
      state.memoryPage += 1;
      renderMemories();
      $("memory-list").scrollIntoView({ behavior: "smooth", block: "start" });
    });
    $("refresh-activity").addEventListener("click", (event) => withBusy(event.currentTarget, loadActivity, "刷新中…"));
    $("refresh-graph").addEventListener("click", (event) => withBusy(event.currentTarget, loadGraph, "绘制中…"));
    $("graph-inactive").addEventListener("change", () => { void loadGraph(); });
    for (const button of document.querySelectorAll("[data-activity]")) {
      button.addEventListener("click", () => { activity.view = button.dataset.activity; void loadActivity(); });
    }
    $("activity-agent").addEventListener("change", (event) => { activity.agent = event.currentTarget.value; void loadActivity(); });
    $("refresh-jobs").addEventListener("click", (event) => withBusy(event.currentTarget, loadJobs, "刷新中…"));
    $("process-jobs").addEventListener("click", (event) => { void runJobOperation("process", event.currentTarget); });
    $("sync-now").addEventListener("click", (event) => { void runJobOperation("sync", event.currentTarget); });
    $("rebuild-index").addEventListener("click", (event) => { void runJobOperation("rebuild", event.currentTarget); });
    $("refresh-agents").addEventListener("click", (event) => withBusy(event.currentTarget, loadAgents, "刷新中…"));

    $("agent-form").addEventListener("submit", (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const submit = form.querySelector("button[type='submit']");
      const result = $("agent-form-result");
      void withBusy(submit, async () => {
        setNotice(result, "正在注册 Agent…", "info");
        try {
          const data = await api("/v1/agents", {
            method: "POST",
            body: { name: $("agent-name").value.trim(), kind: $("agent-kind").value.trim() },
          });
          showAgentCredentials(data);
          setNotice(result, `注册成功：${textValue(data.agent && data.agent.agent_id)}。凭据也保存在 ${textValue(data.config_path)}。`, "success");
          $("agent-name").value = "";
          await loadAgents();
        } catch (error) {
          showError(result, error, "注册失败");
        }
      }, "注册中…");
    });
    $("copy-token").addEventListener("click", () => copyText($("new-agent-token").textContent, "令牌已复制。"));
    $("copy-hook").addEventListener("click", () => copyText($("hook-json").textContent, "Hook JSON 已复制。"));

    $("refresh-settings").addEventListener("click", (event) => withBusy(event.currentTarget, () => loadSettings(), "读取中…"));
    $("provider-select").addEventListener("change", (event) => {
      state.selectedProviderId = event.currentTarget.value;
      hideNotice($("provider-form-result"));
      fillProviderForm();
    });
    $("provider-form").addEventListener("submit", (event) => {
      event.preventDefault();
      void saveProvider(event.currentTarget.querySelector("button[type='submit']"));
    });
    $("fallback-purpose").addEventListener("change", () => { hideNotice($("fallback-result")); fillFallbackForm(); });
    $("fallback-form").addEventListener("submit", (event) => {
      event.preventDefault();
      void saveFallback(event.currentTarget.querySelector("button[type='submit']"));
    });
    $("fallback-remove").addEventListener("click", (event) => void removeFallback(event.currentTarget));
    $("preset-form").addEventListener("submit", (event) => {
      event.preventDefault();
      void savePreset(event.currentTarget.querySelector("button[type='submit']"));
    });
    $("repo-form").addEventListener("submit", (event) => {
      event.preventDefault();
      void repoAction(event.currentTarget.querySelector("button[type='submit']"),
        async () => repoMessage(await api("/v1/repository/remote", { method: "POST", body: { url: $("repo-url").value }, timeout: 60000 })));
    });
    $("repo-test").addEventListener("click", (event) => {
      void repoAction(event.currentTarget, async () => repoMessage(await api("/v1/repository/test", { method: "POST", timeout: 60000 })));
    });
    $("repo-sync").addEventListener("click", (event) => {
      void repoAction(event.currentTarget, async () => {
        const data = await api("/v1/sync", { method: "POST", timeout: 120000 });
        return [`同步完成：${syncSummary(data)}`, data.state === "conflict" || data.state === "offline" ? "warning" : "success"];
      });
    });
    $("db-form").addEventListener("submit", (event) => {
      event.preventDefault();
      void dbAction(event.currentTarget.querySelector("button[type='submit']"), "/v1/db/connect", {
        uri: $("db-uri").value.trim(), user: $("db-user").value.trim(), password: $("db-password").value,
        database: $("db-database").value.trim() || "neo4j",
      });
    });
    $("db-start").addEventListener("click", (event) => { void dbAction(event.currentTarget, "/v1/db/start"); });
    $("model-test-form").addEventListener("submit", (event) => {
      event.preventDefault();
      void testModel(event.currentTarget.querySelector("button[type='submit']"));
    });

    $("backup-form").addEventListener("submit", (event) => {
      event.preventDefault();
      const submit = event.currentTarget.querySelector("button[type='submit']");
      const result = $("backup-result");
      void withBusy(submit, async () => {
        setNotice(result, "正在创建备份，请勿关闭本地 Hub…", "info");
        try {
          const data = await api("/v1/backup", {
            method: "POST",
            body: { destination: $("backup-destination").value.trim() },
            timeout: 120000,
          });
          setNotice(result, `备份完成：${textValue(data.backup)}。包含 ${number(data.pending_jobs)} 个待办任务和 ${number(data.config_entries)} 项配置；密钥与令牌未包含。`, "success");
        } catch (error) {
          showError(result, error, "备份失败。请确认目标目录不存在或为空，并检查磁盘权限");
        }
      }, "备份中…");
    });
    $("run-doctor").addEventListener("click", (event) => {
      void withBusy(event.currentTarget, async () => {
        setNotice($("doctor-summary"), "正在运行本地检查…", "info");
        try {
          const data = await api("/v1/doctor", { timeout: 60000 });
          renderDoctor(data);
        } catch (error) {
          $("doctor-results").hidden = true;
          showError($("doctor-summary"), error, "诊断失败");
        }
      }, "检查中…");
    });
  }

  bindTabs();
  bindEvents();
  void loadOverview();
})();
