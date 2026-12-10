(() => {
  "use strict";

  const STATUS = {
    ok: { label: "完成", tone: "ok" },
    confirmation_required: { label: "等待确认", tone: "warn" },
    cancelled: { label: "已取消", tone: "muted" },
    fallback_confirmation: { label: "需要重新确认", tone: "warn" },
    confirmed_not_executed: { label: "已确认 · 待写入", tone: "warn" },
    budget_exceeded: { label: "达到运行上限", tone: "danger" },
    model_timeout: { label: "模型超时", tone: "danger" },
    model_error: { label: "模型错误", tone: "danger" },
    plan_mismatch: { label: "计划不匹配", tone: "danger" },
    no_pending: { label: "无待确认计划", tone: "muted" },
    bad_request: { label: "请求错误", tone: "danger" },
    draft_incomplete: { label: "待补全", tone: "warn" },
  };

  const state = { pending: null, busy: false, baseDate: null, lastUserText: "" };
  const $ = (id) => document.getElementById(id);
  const messages = $("messages");
  const input = $("input");
  const form = $("chatForm");
  const sendBtn = $("sendBtn");
  const pendingCard = $("pendingCard");
  const pendingRows = $("pendingRows");
  const confirmBtn = $("confirmBtn");
  const cancelBtn = $("cancelBtn");
  const traceList = $("traceList");
  const warningBar = $("warningBar");

  function h(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }

  // ---------- Markdown 渲染：只创建 DOM 文本节点，不使用 innerHTML ----------
  function mdEl(tag, className) {
    return h(tag, className);
  }

  function mdText(text) {
    return document.createTextNode(text);
  }

  function safeHref(raw) {
    try {
      const url = new URL(raw.trim(), window.location.origin);
      return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
    } catch {
      return null;
    }
  }

  function appendInline(parent, text) {
    const pattern = /(\*\*[^*]+\*\*|__[^_]+__|`[^`]+`|~~[^~]+~~|\[[^\]]+\]\([^)]+\)|\*[^*]+\*|_[^_]+_)/g;
    let last = 0;
    let match;
    while ((match = pattern.exec(text)) !== null) {
      if (match.index > last) parent.append(mdText(text.slice(last, match.index)));
      const token = match[0];
      if (token.startsWith("**") || token.startsWith("__")) {
        const strong = mdEl("strong");
        appendInline(strong, token.slice(2, -2));
        parent.append(strong);
      } else if (token.startsWith("`")) {
        const code = mdEl("code");
        code.textContent = token.slice(1, -1);
        parent.append(code);
      } else if (token.startsWith("~~")) {
        const del = mdEl("del");
        appendInline(del, token.slice(2, -2));
        parent.append(del);
      } else if (token.startsWith("[")) {
        const link = token.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
        const href = link ? safeHref(link[2]) : null;
        if (link && href) {
          const anchor = mdEl("a");
          anchor.href = href;
          anchor.target = "_blank";
          anchor.rel = "noopener noreferrer";
          appendInline(anchor, link[1]);
          parent.append(anchor);
        } else {
          parent.append(mdText(token));
        }
      } else {
        const em = mdEl("em");
        appendInline(em, token.slice(1, -1));
        parent.append(em);
      }
      last = pattern.lastIndex;
    }
    if (last < text.length) parent.append(mdText(text.slice(last)));
  }

  function splitTableRow(line) {
    let text = line.trim();
    if (text.startsWith("|")) text = text.slice(1);
    if (text.endsWith("|")) text = text.slice(0, -1);
    return text.split("|").map((cell) => cell.trim());
  }

  function renderMarkdown(source) {
    const root = document.createDocumentFragment();
    const lines = String(source ?? "").replace(/\r\n?/g, "\n").split("\n");
    let index = 0;

    const isHr = (line) => /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/.test(line);
    const listMatch = (line) => line.match(/^\s{0,3}([-*+]|\d+\.)\s+(.*)$/);
    const isOrdered = (line) => /^\s{0,3}\d+\.\s+/.test(line);

    const tableStart = (lineIndex) => {
      if (lineIndex + 1 >= lines.length || !lines[lineIndex].includes("|")) return false;
      const separator = splitTableRow(lines[lineIndex + 1]);
      return separator.length > 0 && separator.every((cell) => /^:?-{3,}:?$/.test(cell));
    };

    const blockStart = (lineIndex) => {
      const line = lines[lineIndex];
      if (!line || !line.trim()) return true;
      if (/^\s*```/.test(line)) return true;
      if (/^\s{0,3}#{1,6}\s+/.test(line)) return true;
      if (/^\s{0,3}>\s?/.test(line)) return true;
      if (isHr(line)) return true;
      if (tableStart(lineIndex)) return true;
      if (listMatch(line)) return true;
      return false;
    };

    while (index < lines.length) {
      const line = lines[index];
      if (!line.trim()) {
        index += 1;
        continue;
      }

      const fence = line.match(/^\s*```(.*)$/);
      if (fence) {
        const language = fence[1].trim();
        const codeLines = [];
        index += 1;
        while (index < lines.length && !/^\s*```\s*$/.test(lines[index])) {
          codeLines.push(lines[index]);
          index += 1;
        }
        if (index < lines.length) index += 1;
        const pre = mdEl("pre");
        const code = mdEl("code");
        if (language) code.dataset.language = language;
        code.textContent = codeLines.join("\n");
        pre.append(code);
        root.append(pre);
        continue;
      }

      const heading = line.match(/^\s{0,3}(#{1,6})\s+(.*)$/);
      if (heading) {
        const title = mdEl(`h${heading[1].length}`);
        appendInline(title, heading[2]);
        root.append(title);
        index += 1;
        continue;
      }

      if (isHr(line)) {
        root.append(mdEl("hr"));
        index += 1;
        continue;
      }

      if (/^\s{0,3}>\s?/.test(line)) {
        const quoteLines = [];
        while (index < lines.length && /^\s{0,3}>\s?/.test(lines[index])) {
          quoteLines.push(lines[index].replace(/^\s{0,3}>\s?/, ""));
          index += 1;
        }
        const quote = mdEl("blockquote");
        quote.append(renderMarkdown(quoteLines.join("\n")));
        root.append(quote);
        continue;
      }

      if (tableStart(index)) {
        const headers = splitTableRow(line);
        const alignments = splitTableRow(lines[index + 1]).map((cell) => {
          const left = cell.startsWith(":");
          const right = cell.endsWith(":");
          if (left && right) return "center";
          if (right) return "right";
          return "left";
        });
        index += 2;
        const table = mdEl("table");
        const thead = mdEl("thead");
        const headRow = mdEl("tr");
        headers.forEach((cell, column) => {
          const th = mdEl("th", `md-align-${alignments[column] || "left"}`);
          appendInline(th, cell);
          headRow.append(th);
        });
        thead.append(headRow);
        table.append(thead);

        const tbody = mdEl("tbody");
        while (index < lines.length && lines[index].includes("|") && lines[index].trim()) {
          const cells = splitTableRow(lines[index]);
          if (cells.length === 1 && cells[0] === "") break;
          const row = mdEl("tr");
          headers.forEach((_, column) => {
            const td = mdEl("td", `md-align-${alignments[column] || "left"}`);
            appendInline(td, cells[column] || "");
            row.append(td);
          });
          tbody.append(row);
          index += 1;
        }
        table.append(tbody);
        const wrap = mdEl("div", "md-table-wrap");
        wrap.append(table);
        root.append(wrap);
        continue;
      }

      if (listMatch(line)) {
        const ordered = isOrdered(line);
        const list = mdEl(ordered ? "ol" : "ul", "md-list");
        while (index < lines.length) {
          const itemMatch = lines[index].match(/^\s{0,3}([-*+]|\d+\.)\s+(.*)$/);
          if (!itemMatch || isOrdered(lines[index]) !== ordered) break;
          const item = mdEl("li");
          let content = itemMatch[2];
          const task = content.match(/^\[([ xX])\]\s+(.*)$/);
          if (task) {
            const checkbox = document.createElement("input");
            checkbox.type = "checkbox";
            checkbox.disabled = true;
            checkbox.checked = task[1].toLowerCase() === "x";
            item.append(checkbox, mdText(" "));
            content = task[2];
          }
          appendInline(item, content);
          list.append(item);
          index += 1;
          while (index < lines.length && /^\s{2,}\S/.test(lines[index]) && !listMatch(lines[index])) {
            item.append(mdEl("br"));
            appendInline(item, lines[index].trim());
            index += 1;
          }
        }
        root.append(list);
        continue;
      }

      const paragraphLines = [];
      while (index < lines.length && !blockStart(index)) {
        paragraphLines.push(lines[index].trim());
        index += 1;
      }
      if (!paragraphLines.length) {
        index += 1;
        continue;
      }
      const paragraph = mdEl("p");
      paragraphLines.forEach((lineText, lineIndex) => {
        if (lineIndex) paragraph.append(mdEl("br"));
        appendInline(paragraph, lineText);
      });
      root.append(paragraph);
    }

    return root;
  }

  function badge(status) {
    const info = STATUS[status] || { label: status || "未知", tone: "muted" };
    return h("span", `status status-${info.tone}`, info.label);
  }

  function pretty(value) {
    if (typeof value === "string") {
      try {
        return JSON.stringify(JSON.parse(value), null, 2);
      } catch {
        return value;
      }
    }
    try {
      return JSON.stringify(value, null, 2);
    } catch {
      return String(value);
    }
  }

  function timeLabel(iso) {
    if (!iso) return "";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function scrollToBottom() {
    messages.scrollTop = messages.scrollHeight;
  }

  let toastTimer = null;
  function toast(message, tone = "info") {
    const el = $("toast");
    el.textContent = message;
    el.className = `toast toast-${tone}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 4200);
  }

  async function api(path, options = {}) {
    const response = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const text = await response.text();
    let data;
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      throw new Error(`服务返回非 JSON（HTTP ${response.status}）`);
    }
    if (!response.ok) {
      const message = data?.error?.message || data?.result?.reply || `HTTP ${response.status}`;
      throw new Error(message);
    }
    return data;
  }

  function setBusy(busy) {
    state.busy = busy;
    sendBtn.disabled = busy;
    sendBtn.textContent = busy ? "处理中…" : "发送";
    confirmBtn.disabled = busy;
    cancelBtn.disabled = busy;
  }

  function addUserMessage(text) {
    state.lastUserText = text;
    const article = h("article", "message message-user");
    const head = h("div", "message-head");
    head.append(h("span", "message-author", "你"), h("span", "message-time", timeLabel(new Date().toISOString())));
    const body = h("div", "message-text", text);
    article.append(head, body);
    messages.append(article);
    scrollToBottom();
  }

  function addSystemMessage(text) {
    const article = h("article", "message message-system");
    article.append(h("div", "message-text", text));
    messages.append(article);
    scrollToBottom();
  }

  function pad2(value) {
    return String(value).padStart(2, "0");
  }

  function addDays(isoDate, days) {
    const date = new Date(`${isoDate}T00:00:00`);
    date.setDate(date.getDate() + days);
    return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
  }

  function defaultDueDate() {
    const base = state.baseDate || new Date().toISOString().slice(0, 10);
    return addDays(base, 7);
  }

  const TASK_FIELD_STOP =
    /(?=[；;。]|课程\s*[：:是]|截止日期\s*[：:]|截止日\s*[：:]|优先级\s*[：:]|供你确认|请你确认|请确认|待你确认|等待你确认|确认后(?:才|再)?(?:会)?(?:写入|创建)|是否创建|需要我创建|要我创建|如需创建)/;

  function cleanTaskField(value) {
    let text = String(value || "")
      .replace(/\*\*/g, "")
      .replace(/^[\s:：\-•·]+/, "")
      .replace(/\s+/g, " ")
      .trim()
      .replace(/[；;，,。.、\s]+$/, "");
    const opens = () => (text.match(/[（(]/g) || []).length;
    const closes = () => (text.match(/[）)]/g) || []).length;
    // 只去掉不配对的尾部括号，保留“复习（第一章）”这类正常标题。
    while (/[）)]$/.test(text) && opens() < closes()) {
      text = text.slice(0, -1).replace(/[；;，,。.、\s]+$/, "").trim();
    }
    while (/[（(]$/.test(text) && opens() > closes()) {
      text = text.slice(0, -1).replace(/[；;，,。.、\s]+$/, "").trim();
    }
    return text;
  }

  function taskField(reply, label) {
    const match = String(reply || "")
      .replace(/\*\*/g, "")
      .match(new RegExp(`${label}[：:]\\s*([^\\n]+)`));
    if (!match) return "";
    return cleanTaskField(match[1].split(TASK_FIELD_STOP)[0]);
  }

  function extractUserTaskHints(text) {
    const source = String(text || "");
    const title = source.match(/(?:待办|任务)[：:]\s*([^，。,；;\n]+)/)?.[1]?.trim() || "";
    const course = source.match(/(?:课程是|课程[：:])\s*([^，。,；;\n]+)/)?.[1]?.trim() || "";
    return { title, course };
  }

  function looksLikeTaskClarification(result) {
    if (!result || result.pending || (result.writes && result.writes.length)) return false;
    const reply = String(result.reply || "");
    const asksForTaskInfo = /(要创建|创建待办|创建任务|还差|补充|待办信息|任务信息)/.test(reply);
    return asksForTaskInfo && /(截止日期|截止日|什么时候|哪天)/.test(reply);
  }

  function parseTaskDraft(reply, userText = "") {
    const source = String(reply || "");
    const hints = extractUserTaskHints(userText);
    const dueText = `${taskField(source, "截止日期")} ${taskField(source, "截止日")}`;
    const dueMatch = dueText.match(/20\d{2}-\d{2}-\d{2}/);
    const priorityRaw = taskField(source, "优先级").toLowerCase();
    let priority = "";
    if (priorityRaw.includes("high") || priorityRaw.includes("高")) priority = "high";
    else if (priorityRaw.includes("normal") || priorityRaw.includes("中") || priorityRaw.includes("正常")) priority = "normal";
    else if (priorityRaw.includes("low") || priorityRaw.includes("低")) priority = "low";
    return {
      title: taskField(source, "标题") || hints.title || "新待办",
      course: taskField(source, "课程") || hints.course || "未分类",
      due_at: dueMatch ? dueMatch[0] : "",
      priority: priority || "normal",
    };
  }

  function addAssistantMessage(result) {
    const article = h("article", "message message-assistant");
    const head = h("div", "message-head");
    head.append(h("span", "message-author", "StudyAgent"), badge(result.status));
    head.append(h("span", "message-time", timeLabel(new Date().toISOString())));
    const body = h("div", "message-text markdown");
    try {
      body.append(renderMarkdown(result.reply || "（无回复）"));
    } catch (error) {
      console.warn("Markdown 渲染失败，回退为纯文本", error);
      body.textContent = result.reply || "（无回复）";
    }
    article.append(head, body);

    if (looksLikeTaskClarification(result)) {
      const fill = h("button", "ghost-button small fill-task-button", "用表单补全");
      fill.type = "button";
      fill.addEventListener("click", () => openTaskDialog(parseTaskDraft(result.reply, state.lastUserText)));
      article.append(fill);
    }

    if (Array.isArray(result.writes) && result.writes.length) {
      const box = h("div", "write-box");
      box.append(h("div", "write-title", `已创建 ${result.writes.length} 项任务`));
      const list = h("ul", "write-list");
      for (const task of result.writes) {
        list.append(
          h("li", "", `${task.title} · ${task.course} · ${task.due_at} · ID ${task.id} · ${priorityLabel(task.priority)}`)
        );
      }
      box.append(list);
      article.append(box);
    }

    if (Array.isArray(result.events) && result.events.length) {
      const details = h("details", "event-details");
      details.append(h("summary", "", `本轮工具调用（${result.events.length}）`));
      const list = h("div", "event-list");
      for (const event of result.events) {
        const row = h("div", "event-row");
        const title = h("div", "event-title");
        title.append(h("code", "", event.tool || "(unknown)"));
        const errorCode = event.result?.error?.code;
        title.append(h("span", `event-state ${event.ok ? "ok" : "fail"}`, event.ok ? "ok" : errorCode || "failed"));
        title.append(h("span", "event-duration", `${Math.round(event.duration_ms || 0)} ms`));
        row.append(title);
        const pre = h("pre", "event-json", pretty(event.args));
        row.append(pre);
        if (!event.ok && event.result?.error) {
          row.append(h("div", "event-error", `${event.result.error.code}: ${event.result.error.message}`));
        }
        list.append(row);
      }
      details.append(list);
      article.append(details);
    }

    messages.append(article);
    scrollToBottom();
  }

  function priorityLabel(value) {
    return { high: "高", normal: "中", low: "低" }[value] || value || "—";
  }

  function renderPending(pending) {
    state.pending = pending || null;
    if (!pending) {
      pendingCard.classList.add("hidden");
      pendingCard.classList.remove("pending-draft");
      pendingRows.replaceChildren();
      return;
    }
    pendingCard.classList.remove("hidden");
    pendingCard.classList.toggle("pending-draft", !!pending.draft);
    $("pendingTitle").textContent = pending.draft
      ? `共 ${pending.count} 项，待补全后创建`
      : `共 ${pending.count} 项，尚未写入数据库`;
    $("pendingPlanId").textContent = `plan ${pending.plan_id}`;
    $("pendingNote").textContent = pending.draft
      ? "该计划缺少截止日期或优先级。请在下方补全；只有点击“确认创建”后才会写入数据库。"
      : "请核对标题、课程、截止日期与优先级；日期和优先级可直接在下方修改。只有点击“确认创建”后才会写入数据库。";
    pendingRows.replaceChildren();
    for (const task of pending.tasks || []) {
      const tr = h("tr");
      tr.dataset.title = task.title;
      tr.dataset.course = task.course;

      const dateCell = h("td");
      const dateInput = document.createElement("input");
      dateInput.type = "date";
      dateInput.className = "pending-date";
      dateInput.value = task.due_at || "";
      dateInput.required = true;
      dateInput.setAttribute("aria-label", `截止日期：${task.title}`);
      dateCell.append(dateInput);

      const priorityCell = h("td");
      const prioritySelect = document.createElement("select");
      prioritySelect.className = "pending-priority";
      prioritySelect.required = true;
      prioritySelect.setAttribute("aria-label", `优先级：${task.title}`);
      for (const [value, label] of [["", "请选择"], ["high", "高"], ["normal", "中"], ["low", "低"]]) {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        prioritySelect.append(option);
      }
      prioritySelect.value = task.priority || "";
      priorityCell.append(prioritySelect);

      tr.append(h("td", "", task.title), h("td", "", task.course), dateCell, priorityCell);
      pendingRows.append(tr);
    }
    pendingCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function collectPendingTasks() {
    const rows = [...pendingRows.querySelectorAll("tr")];
    const tasks = [];
    for (const row of rows) {
      const dateInput = row.querySelector(".pending-date");
      const prioritySelect = row.querySelector(".pending-priority");
      if (!dateInput?.value || !prioritySelect?.value) {
        (dateInput?.value ? prioritySelect : dateInput)?.focus();
        toast("请补全每一项的截止日期和优先级后再确认。", "warn");
        return null;
      }
      tasks.push({
        title: row.dataset.title,
        course: row.dataset.course,
        due_at: dateInput.value,
        priority: prioritySelect.value,
      });
    }
    return tasks.length ? tasks : null;
  }

  function renderResult(result) {
    addAssistantMessage(result);
    renderPending(result.pending);
  }

  async function sendMessage(text) {
    if (state.busy) return;
    const value = (text ?? input.value).trim();
    if (!value) return;
    addUserMessage(value);
    input.value = "";
    setBusy(true);
    try {
      const data = await api("/api/chat", {
        method: "POST",
        body: JSON.stringify({ message: value }),
      });
      renderResult(data.result);
      await loadHealth(false);
      await loadTrace();
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setBusy(false);
      input.focus();
    }
  }

  async function confirmPlan(approve) {
    if (state.busy || !state.pending) return;
    const planId = state.pending.plan_id;
    const tasks = approve ? collectPendingTasks() : null;
    if (approve && !tasks) return;
    setBusy(true);
    try {
      const payload = { plan_id: planId, approve };
      if (approve) payload.tasks = tasks;
      const data = await api("/api/confirm", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (data.result) renderResult(data.result);
      if (!data.ok) toast(data.result?.reply || "操作未完成", "error");
      await loadHealth(false);
      await loadTrace();
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setBusy(false);
    }
  }

  async function loadHealth(showToast = true) {
    try {
      const data = await api("/api/health");
      state.baseDate = data.base_date;
      $("metaDate").textContent = `基准日 ${data.base_date}（${data.weekday}）`;
      $("metaBudget").textContent = `预算 ${data.budget.max_model_steps} 模型 / ${data.budget.max_tool_calls} 工具`;
      const model = $("metaModel");
      model.textContent = data.model_configured ? `模型 ${data.model}` : "模型未配置";
      model.classList.toggle("meta-warn", !data.model_configured);

      const warnings = [...(data.warnings || [])];
      if (data.faults && Object.keys(data.faults).length) {
        warnings.push(`故障注入已开启：${JSON.stringify(data.faults)}（仅用于 C-17/C-18 演示）`);
      }
      if (warnings.length) {
        warningBar.textContent = warnings.join("  ");
        warningBar.classList.remove("hidden");
      } else {
        warningBar.classList.add("hidden");
      }
      if (data.session?.pending) renderPending(data.session.pending);
      if (showToast && !data.model_configured) {
        toast("未配置 DEEPSEEK_API_KEY：聊天会返回明确错误，离线测试不受影响。", "warn");
      }
    } catch (error) {
      toast(`健康检查失败：${error.message}`, "error");
    }
  }

  function renderTrace(events) {
    if (!events || !events.length) {
      traceList.replaceChildren(h("p", "empty-state", "还没有工具调用。"));
      return;
    }
    traceList.replaceChildren();
    for (const event of [...events].reverse()) {
      const details = h("details", "trace-item");
      const summary = h("summary", "trace-summary");
      summary.append(h("span", "trace-time", timeLabel(event.ts)));

      let title = event.event || "event";
      if (event.event === "tool_call") title = event.tool || "tool";
      else if (event.event === "turn_summary") title = "轮次摘要";
      summary.append(h("span", "trace-title", title));

      if (event.event === "tool_call") {
        summary.append(h("span", `event-state ${event.ok ? "ok" : "fail"}`, event.ok ? "ok" : event.error?.code || "failed"));
      } else if (event.event === "turn_summary") {
        summary.append(h("span", "trace-meta", `${event.status} · 模型 ${event.model_steps} · 工具 ${event.tool_calls}`));
      } else {
        summary.append(h("span", "trace-meta", event.pending_source || event.plan_id || ""));
      }
      details.append(summary);

      const payload = { ...event };
      delete payload.ts;
      details.append(h("pre", "trace-json", pretty(payload)));
      traceList.append(details);
    }
  }

  async function loadTrace() {
    try {
      const data = await api("/api/trace?limit=50");
      renderTrace(data.events || []);
    } catch (error) {
      toast(`轨迹加载失败：${error.message}`, "error");
    }
  }

  async function resetSession() {
    if (state.busy) return;
    if (!window.confirm("重置当前会话？对话上下文与待确认计划会清空，但数据库中的作业/任务不会删除。")) return;
    setBusy(true);
    try {
      await api("/api/reset", { method: "POST", body: "{}" });
      messages.replaceChildren();
      addSystemMessage("会话已重置。数据库中的作业与任务未删除，可以重新开始提问。");
      renderPending(null);
      await loadHealth(false);
      await loadTrace();
      toast("会话已重置", "info");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setBusy(false);
    }
  }

  // ---------- 新建待办表单 / 待确认卡片补全 ----------
  const taskDialog = $("taskDialog");
  const taskForm = $("taskForm");
  const taskMessage = $("taskMessage");

  function setTaskMessage(text, tone = "info") {
    taskMessage.textContent = text;
    taskMessage.className = `task-message task-message-${tone}`;
  }

  function openTaskDialog(prefill = {}) {
    if (taskDialog.open) return;
    taskForm.reset();
    const due = prefill.due_at || defaultDueDate();
    const priority = ["high", "normal", "low"].includes(prefill.priority)
      ? prefill.priority
      : "normal";
    $("taskTitleInput").value = prefill.title || "";
    $("taskCourseInput").value = prefill.course || "";
    $("taskDueInput").value = due;
    $("taskPriorityInput").value = priority;
    $("taskDefaults").textContent =
      `已预填：截止日期 ${due}（${prefill.due_at ? "来自当前对话" : "基准日后 7 天"}），` +
      `优先级 ${priorityLabel(priority)}。可直接修改；清空后提交会生成待补全卡片。`;
    taskMessage.textContent = "";
    taskMessage.className = "task-message hidden";
    if (typeof taskDialog.showModal === "function") taskDialog.showModal();
    else taskDialog.setAttribute("open", "");
    setTimeout(() => $("taskTitleInput").focus(), 0);
  }

  function closeTaskDialog() {
    if (typeof taskDialog.close === "function") taskDialog.close();
    else taskDialog.removeAttribute("open");
  }

  async function submitTaskForm(event) {
    event.preventDefault();
    if (!taskForm.reportValidity()) return;
    const payload = {
      title: $("taskTitleInput").value.trim(),
      course: $("taskCourseInput").value.trim(),
      due_at: $("taskDueInput").value,
      priority: $("taskPriorityInput").value,
    };
    const submit = $("taskSubmit");
    submit.disabled = true;
    submit.textContent = "生成中…";
    try {
      const data = await api("/api/tasks/draft", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      closeTaskDialog();
      addSystemMessage(
        `已通过表单提交待办：${payload.title} · ${payload.course}` +
          (payload.due_at ? ` · ${payload.due_at}` : " · 截止日期待补全") +
          (payload.priority ? "" : " · 优先级待补全")
      );
      renderResult(data.result);
      await loadHealth(false);
      await loadTrace();
    } catch (error) {
      setTaskMessage(`生成失败：${error.message}`, "error");
    } finally {
      submit.disabled = false;
      submit.textContent = "生成待确认";
    }
  }

  // ---------- 运行配置面板：读写 config.json（不接触 .env） ----------
  const configDialog = $("configDialog");
  const configForm = $("configForm");
  const configMessage = $("configMessage");

  function setConfigMessage(text, tone = "info") {
    configMessage.textContent = text;
    configMessage.className = `config-message config-message-${tone}`;
  }

  async function openConfig() {
    if (configDialog.open) return;
    configMessage.textContent = "";
    configMessage.className = "config-message hidden";
    if (typeof configDialog.showModal === "function") configDialog.showModal();
    else configDialog.setAttribute("open", "");
    setConfigMessage("正在读取配置…", "info");
    try {
      const data = await api("/api/config");
      const values = data.values || {};
      $("cfgBaseDate").value = values.test_base_date || "";
      $("cfgModelSteps").value = values.max_model_steps ?? 6;
      $("cfgToolCalls").value = values.max_tool_calls ?? 16;
      $("cfgSessionTurns").value = values.max_session_turns ?? 12;
      $("cfgTimeout").value = values.model_timeout_seconds ?? 30;
      const sourceLabel = { config: "config.json", system: "系统时间", system_fallback: "系统时间（配置非法）" }[
        data.effective?.base_date_source
      ] || data.effective?.base_date_source || "未知";
      $("configHint").textContent =
        `当前生效基准日 ${data.effective?.base_date || "—"}（来源：${sourceLabel}）。留空表示使用系统真实时间，日期敏感用例可能失效。`;
      if (Array.isArray(data.warnings) && data.warnings.length) {
        setConfigMessage(data.warnings.join("  "), "warn");
      } else {
        configMessage.textContent = "";
        configMessage.className = "config-message hidden";
      }
    } catch (error) {
      setConfigMessage(`读取配置失败：${error.message}`, "error");
    }
  }

  async function saveConfig(event) {
    event.preventDefault();
    const saveBtn = $("configSave");
    const payload = {
      test_base_date: $("cfgBaseDate").value.trim(),
      max_model_steps: Number($("cfgModelSteps").value),
      max_tool_calls: Number($("cfgToolCalls").value),
      max_session_turns: Number($("cfgSessionTurns").value),
      model_timeout_seconds: Number($("cfgTimeout").value),
    };
    if (!configForm.reportValidity()) return;
    saveBtn.disabled = true;
    saveBtn.textContent = "保存中…";
    try {
      const data = await api("/api/config", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setConfigMessage(data.message || "配置已保存，重启服务后生效。", "ok");
      toast("运行配置已保存，重启 Web 服务后生效", "info");
    } catch (error) {
      setConfigMessage(`保存失败：${error.message}`, "error");
    } finally {
      saveBtn.disabled = false;
      saveBtn.textContent = "保存配置";
    }
  }

  function closeConfig() {
    if (typeof configDialog.close === "function") configDialog.close();
    else configDialog.removeAttribute("open");
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    sendMessage();
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  confirmBtn.addEventListener("click", () => confirmPlan(true));
  cancelBtn.addEventListener("click", () => confirmPlan(false));
  $("resetBtn").addEventListener("click", resetSession);
  $("refreshTrace").addEventListener("click", loadTrace);
  $("newTaskBtn").addEventListener("click", () => openTaskDialog());
  $("taskClose").addEventListener("click", closeTaskDialog);
  $("taskCancel").addEventListener("click", closeTaskDialog);
  taskForm.addEventListener("submit", submitTaskForm);
  taskDialog.addEventListener("click", (event) => {
    if (event.target === taskDialog) closeTaskDialog();
  });
  $("configBtn").addEventListener("click", openConfig);
  $("configClose").addEventListener("click", closeConfig);
  $("configCancel").addEventListener("click", closeConfig);
  configForm.addEventListener("submit", saveConfig);
  configDialog.addEventListener("click", (event) => {
    if (event.target === configDialog) closeConfig();
  });

  document.querySelectorAll(".example").forEach((button) => {
    button.addEventListener("click", () => {
      if (button.dataset.action === "new-task") {
        openTaskDialog();
        return;
      }
      input.value = button.dataset.prompt || "";
      input.focus();
    });
  });

  loadHealth(true);
  loadTrace();
})();
