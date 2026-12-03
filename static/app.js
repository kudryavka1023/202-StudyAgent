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
  };

  const state = { pending: null, busy: false };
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

  function addAssistantMessage(result) {
    const article = h("article", "message message-assistant");
    const head = h("div", "message-head");
    head.append(h("span", "message-author", "StudyAgent"), badge(result.status));
    head.append(h("span", "message-time", timeLabel(new Date().toISOString())));
    const body = h("div", "message-text", result.reply || "（无回复）");
    article.append(head, body);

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
      pendingRows.replaceChildren();
      return;
    }
    pendingCard.classList.remove("hidden");
    $("pendingTitle").textContent = `共 ${pending.count} 项，尚未写入数据库`;
    $("pendingPlanId").textContent = `plan ${pending.plan_id}`;
    pendingRows.replaceChildren();
    for (const task of pending.tasks || []) {
      const tr = h("tr");
      tr.append(
        h("td", "", task.title),
        h("td", "", task.course),
        h("td", "mono", task.due_at),
        h("td", "", priorityLabel(task.priority))
      );
      pendingRows.append(tr);
    }
    pendingCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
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
    setBusy(true);
    try {
      const data = await api("/api/confirm", {
        method: "POST",
        body: JSON.stringify({ plan_id: planId, approve }),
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

  document.querySelectorAll(".example").forEach((button) => {
    button.addEventListener("click", () => {
      input.value = button.dataset.prompt || "";
      input.focus();
    });
  });

  loadHealth(true);
  loadTrace();
})();
