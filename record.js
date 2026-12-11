"use strict";

const $ = (id) => document.getElementById(id);
const input = $("input");
const startBtn = $("start-btn");
const msg = $("msg");
const list = $("task-list");

function showMsg(text, type) {
  msg.textContent = text || "";
  msg.className = type || "";
  delete msg.dataset.conn;   // 用户操作提示覆盖连接错误标记
}

// 连接状态提示：服务不可用时给出可见反馈，恢复后自动清除（不覆盖用户操作提示）
function showConnError(el, text) {
  el.textContent = text;
  el.className = "error";
  el.dataset.conn = "1";
}
function clearConnError(el) {
  if (el.dataset.conn) {
    el.textContent = "";
    el.className = "";
    delete el.dataset.conn;
  }
}

function fmtDuration(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function escapeHtml(v) {
  return String(v == null ? "" : v).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function renderTasks(tasks) {
  if (!tasks || !tasks.length) {
    list.innerHTML = '<div class="empty">暂无录制任务</div>';
    return;
  }
  list.innerHTML = tasks.map((t) => {
    const isRec = t.status === "recording";
    const isReconn = t.status === "reconnecting";
    const isErr = !!t.error;
    const active = isRec || isReconn;   // 仍在进行中，可手动停止
    const dotCls = isRec ? "recording" : isReconn ? "reconnecting" : (isErr ? "error" : "stopped");
    const badge = isRec
      ? '<span class="badge recording">● 录制中</span>'
      : isReconn
        ? '<span class="badge reconnecting">↻ 重连中</span>'
        : isErr
          ? '<span class="badge error">出错</span>'
          : '<span class="badge stopped">已停止</span>';

    const metaParts = [
      escapeHtml(t.nickname || "主播未知"),
      `房间 ${escapeHtml(t.room_id)}`,
      fmtDuration(t.duration),
      escapeHtml(t.size || "0 B"),
    ];
    if (t.reconnects > 0) {
      metaParts.push(`重连 ${t.reconnects} 次`);
    }
    const meta = metaParts.join('<span class="sep">·</span>');

    const parts = (t.parts && t.parts.length) ? t.parts : (t.file ? [t.file] : []);
    const errLine = t.error ? `<div class="task-error">${escapeHtml(t.error)}</div>` : "";
    let fileLine = "";
    if (parts.length > 1) {
      const items = parts.map((p, i) =>
        `<div class="task-file part-item">#${i + 1} <code>${escapeHtml(p)}</code></div>`
      ).join("");
      fileLine = `<div class="task-file">共 ${parts.length} 个片段：</div>${items}`;
    } else if (parts[0] && !active) {
      fileLine = `<div class="task-file">文件：<code>${escapeHtml(parts[0])}</code></div>`;
    }
    let convLine = "";
    if (t.convert !== "off") {
      if (t.conv_status === "pending") {
        convLine = `<div class="task-file">录完自动转 ${t.convert === "h265" ? "MP4（H.265 压缩）" : "MP4（无损）"}…</div>`;
      } else if (t.conv_status === "running") {
        convLine = `<div class="task-file">转换中…</div>`;
      } else if (t.conv_status === "done") {
        const mp4s = (t.converted || []).map((p) =>
          `<div class="task-file part-item"><code>${escapeHtml(p)}</code></div>`
        ).join("");
        convLine = `<div class="task-file" style="color:var(--green)">已转换：</div>${mp4s}`;
      } else if (t.conv_status === "failed") {
        convLine = `<div class="task-error">转换失败：${escapeHtml(t.conv_error || "")}</div>`;
      }
    }
    let repairLine = "";
    if (t.convert === "off") {
      if (t.repair_status === "pending") {
        repairLine = `<div class="task-file">录完自动修复时长…</div>`;
      } else if (t.repair_status === "running") {
        repairLine = `<div class="task-file">修复时长中…</div>`;
      } else if (t.repair_status === "done") {
        repairLine = `<div class="task-file" style="color:var(--green)">时长已修复</div>`;
      } else if (t.repair_status === "failed") {
        repairLine = `<div class="task-error">时长修复失败：${escapeHtml(t.repair_error || "")}</div>`;
      }
    }
    const stopBtn = active
      ? `<button class="stop" data-id="${escapeHtml(t.id)}">停止</button>`
      : "";

    return `
      <div class="task">
        <div class="status-dot ${dotCls}"></div>
        <div class="task-body">
          <div class="task-title">${badge}${escapeHtml(t.title || "（无标题）")}</div>
          <div class="task-meta">${meta}</div>
          ${errLine}${fileLine}${convLine}${repairLine}
        </div>
        ${stopBtn}
      </div>`;
  }).join("");
}

function bindStops() {
  list.querySelectorAll("button.stop").forEach((b) => {
    b.addEventListener("click", async () => {
      const id = b.dataset.id;
      b.disabled = true;
      try {
        const resp = await fetch("/api/record/stop", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ task_id: id }),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.detail || `HTTP ${resp.status}`);
        }
      } catch (e) {
        showMsg("停止失败：" + (e.message || e), "error");
      }
      refresh();
    });
  });
}

async function refresh() {
  try {
    const resp = await fetch("/api/record/list");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    renderTasks(data.items || []);
    bindStops();
    clearConnError(msg);
  } catch (e) {
    console.error("刷新任务列表失败:", e);
    showConnError(msg, "无法连接录制服务，请确认服务已启动");
  }
}

$("record-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const val = input.value.trim();
  if (!val) { input.focus(); return; }

  startBtn.disabled = true;
  showMsg("正在解析并获取直播流…", "");
  try {
    const resp = await fetch("/api/record/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ input: val, convert: $("convert").value }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `HTTP ${resp.status}`);
    }
    const who = data.nickname ? `${data.nickname} · ` : "";
    showMsg(`已开始录制：${who}${data.title || ""}（最高清 FLV）`, "ok");
    input.value = "";
    refresh();
  } catch (e) {
    showMsg(e.message || String(e), "error");
  } finally {
    startBtn.disabled = false;
  }
});

refresh();
setInterval(refresh, 1000);

// ---------- 监控开播 ----------
const monitorInput = $("monitor-input");
const monitorBtn = $("monitor-btn");
const monitorMsg = $("monitor-msg");
const monitorList = $("monitor-list");

function showMonitorMsg(text, type) {
  monitorMsg.textContent = text || "";
  monitorMsg.className = type || "";
  delete monitorMsg.dataset.conn;
}

function renderMonitors(items) {
  if (!items || !items.length) {
    monitorList.innerHTML = '<div class="empty">暂无监控目标</div>';
    return;
  }
  monitorList.innerHTML = items.map((m) => {
    const isRec = m.status === "recording";
    const isErr = m.status === "error";
    const badge = isRec
      ? '<span class="badge recording">● 已开播录制中</span>'
      : isErr
        ? '<span class="badge error">出错</span>'
        : '<span class="badge waiting">⏱ 等待开播</span>';

    const meta = [
      escapeHtml(m.nickname || "主播未知"),
      `房间 ${escapeHtml(m.room_id)}`,
      `已录 ${m.record_count} 次`,
      m.last_check ? `上次检查 ${escapeHtml(m.last_check.replace("T", " "))}` : "",
    ].join('<span class="sep">·</span>');

    const errLine = m.error ? `<div class="task-error">${escapeHtml(m.error)}</div>` : "";
    const title = m.title ? escapeHtml(m.title) : "（无标题）";

    return `
      <div class="task">
        <div class="status-dot ${isRec ? "recording" : isErr ? "error" : "stopped"}"></div>
        <div class="task-body">
          <div class="task-title">${badge}${title}</div>
          <div class="task-meta">${meta}</div>
          ${errLine}
        </div>
        <button class="stop" data-id="${escapeHtml(m.id)}">停止监控</button>
      </div>`;
  }).join("");
}

function bindMonitorStops() {
  monitorList.querySelectorAll("button.stop").forEach((b) => {
    b.addEventListener("click", async () => {
      const id = b.dataset.id;
      b.disabled = true;
      try {
        const resp = await fetch("/api/monitor/stop", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ task_id: id }),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.detail || `HTTP ${resp.status}`);
        }
      } catch (e) {
        showMonitorMsg("停止监控失败：" + (e.message || e), "error");
      }
      refreshMonitors();
    });
  });
}

async function refreshMonitors() {
  try {
    const resp = await fetch("/api/monitor/list");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    renderMonitors(data.items || []);
    bindMonitorStops();
    clearConnError(monitorMsg);
  } catch (e) {
    console.error("刷新监控列表失败:", e);
    showConnError(monitorMsg, "无法连接监控服务，请确认服务已启动");
  }
}

$("monitor-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const val = monitorInput.value.trim();
  if (!val) { monitorInput.focus(); return; }

  monitorBtn.disabled = true;
  showMonitorMsg("正在添加监控目标…", "");
  try {
    const resp = await fetch("/api/monitor/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ input: val }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `HTTP ${resp.status}`);
    }
    const who = data.nickname ? `${data.nickname} · ` : "";
    const state = data.status === "recording" ? "已开播，正在录制" : "等待开播，每 10 分钟检查一次";
    showMonitorMsg(`已开始监控：${who}${data.title || ""}（${state}）`, "ok");
    monitorInput.value = "";
    refreshMonitors();
  } catch (e) {
    showMonitorMsg(e.message || String(e), "error");
  } finally {
    monitorBtn.disabled = false;
  }
});

refreshMonitors();
setInterval(refreshMonitors, 5000);

// ---------- 视频库 ----------
const videoList = $("video-list");

function renderVideos(items) {
  if (!items || !items.length) {
    videoList.innerHTML = '<div class="empty">暂无已录制视频</div>';
    return;
  }
  videoList.innerHTML = items.map((v) => {
    const isMp4 = v.ext === "mp4";
    const badge = isMp4
      ? '<span class="badge stopped">MP4</span>'
      : '<span class="badge waiting">FLV</span>';
    const meta = `${escapeHtml(v.size || "0 B")} · ${escapeHtml((v.mtime || "").replace("T", " "))}`;
    return `
      <div class="task">
        <div class="status-dot ${v.ext}"></div>
        <div class="task-body">
          <div class="task-title">${badge}${escapeHtml(v.name)}</div>
          <div class="task-meta">${meta}</div>
        </div>
        <a class="play" href="/player?name=${encodeURIComponent(v.name)}" target="_blank">播放</a>
        <button class="del" data-name="${escapeHtml(v.name)}">删除</button>
      </div>`;
  }).join("");
}

function bindVideoActions() {
  videoList.querySelectorAll("button.del").forEach((b) => {
    b.addEventListener("click", async () => {
      const name = b.dataset.name;
      if (!confirm(`确定删除 ${name} 吗？此操作不可恢复。`)) return;
      b.disabled = true;
      try {
        const resp = await fetch("/api/videos?name=" + encodeURIComponent(name), {
          method: "DELETE",
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.detail || `HTTP ${resp.status}`);
        }
      } catch (e) {
        alert("删除失败：" + (e.message || e));
      }
      refreshVideos();
    });
  });
}

async function refreshVideos() {
  try {
    const resp = await fetch("/api/videos");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    renderVideos(data.items || []);
    bindVideoActions();
  } catch (e) {
    console.error("刷新视频列表失败:", e);
    videoList.innerHTML = '<div class="empty">无法加载视频列表，请确认服务已启动</div>';
  }
}

refreshVideos();
setInterval(refreshVideos, 5000);
