import { settingsEditor } from "./settings.js";

const bridge = window.AstrBotPluginPage,
  $ = (s) => document.querySelector(s);
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const date = (v) => (v ? String(v).replace("T", " ").slice(0, 19) : "暂无记录");
const size = (b) =>
  b >= 1048576
    ? (b / 1048576).toFixed(1) + " MB"
    : b >= 1024
      ? (b / 1024).toFixed(1) + " KB"
      : (b || 0) + " B";
const empty = (t) => '<div class="empty">' + esc(t) + "</div>";
let view = "home",
  data,
  busy = false;
const post = (action, params = {}) =>
  bridge.apiPost("page/action", { action, ...params });
function notify(t = "", fail = false) {
  const n = $("#notice");
  n.textContent = t;
  n.classList.toggle("bad", fail);
  if (t && n.getBoundingClientRect().bottom < 0)
    n.scrollIntoView({ block: "nearest" });
}
function modal(title, body, button = "", destructive = false) {
  const d = $("#dialog");
  $("#dialog h2").textContent = title;
  $("#details").replaceChildren();
  if (typeof body === "string") {
    const pre = document.createElement("pre");
    pre.textContent = body;
    $("#details").append(pre);
  } else $("#details").append(body);
  $("#confirm").textContent = button;
  $("#confirm").classList.toggle("destructive", destructive);
  $("#confirm").hidden = !button;
  $("#cancel").textContent = button ? "取消" : "关闭";
  d.returnValue = "";
  d.showModal();
  return new Promise((resolve) =>
    d.addEventListener("close", () => resolve(d.returnValue === "ok"), {
      once: true,
    }),
  );
}
async function run(fn, status = "正在读取…") {
  if (busy) return;
  busy = true;
  document.body.classList.add("busy");
  $("#content").inert = true;
  $("#content").setAttribute("aria-busy", "true");
  notify(status);
  try {
    await fn();
    if ($("#notice").textContent === status) notify();
  } catch (err) {
    notify(err?.message || String(err), true);
  } finally {
    busy = false;
    document.body.classList.remove("busy");
    $("#content").inert = false;
    $("#content").removeAttribute("aria-busy");
  }
}
function reveal() {
  document
    .querySelectorAll("nav button")
    .forEach((b) =>
      b.setAttribute("aria-current", String(b.dataset.view === view)),
    );
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches)
    $("#content").animate(
      [
        { opacity: 0.3, transform: "translateY(7px)", filter: "blur(2px)" },
        { opacity: 1, transform: "translateY(0)", filter: "blur(0px)" },
      ],
      { duration: 300, easing: "cubic-bezier(.18,.76,.18,1)" },
    );
}
async function reload() {
  if (!bridge) throw new Error("请从 AstrBot 管理面板打开插件页面。");
  await bridge.ready();
  data = await bridge.apiGet("page/overview");
  if (view === "settings") editor = settingsEditor(await post("settings"));
  render();
}

let editor;
const selection = new Set();
let query = "",
  filter = "all";
const button = (act, name, text, cls = "light", id = "") =>
  '<button class="' +
  cls +
  '" data-act="' +
  act +
  '" data-name="' +
  esc(name) +
  '" data-id="' +
  esc(id) +
  '">' +
  text +
  "</button>";
const glyphs = {
  schedule: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18M12 7v5l4 2",
  failures: "M12 3 2 21h20L12 3zm0 6v5m0 3v.5",
  framework: "m2 7 10-5 10 5-10 5L2 7zm0 5 10 5 10-5M2 17l10 5 10-5",
  home: "M3 4h7v7H3zM14 4h7v7h-7zM3 15h7v6H3zM14 15h7v6h-7z",
  backups: "M3 4h18v5H3zM5 9v11h14V9m-9 5h4",
  locks: "M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3m-4 5v2",
  history: "M4 9a9 9 0 1 1 .7 8M4 4v5h5m3-2v6l4 2",
  settings:
    "M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M13 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
  changelog: "M5 3h10l4 4v14H5zM14 3v5h5M9 12h6m-6 4h4",
  unlock: "M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0m-4 15v2",
  backup: "M3 8l9-5 9 5-9 5zM3 8v9l9 5 9-5V8m-9 5v9M7 6l9 5",
  update: "M12 20V4m-6 6 6-6 6 6",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0zm-2 5 6 6",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0zM12 7v5l4 2",
  branch:
    "M7 7a2 2 0 1 0 0-4 2 2 0 0 0 0 4zm0 14a2 2 0 1 0 0-4 2 2 0 0 0 0 4zm10-10a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM7 7v10m10-6q0 4-5 4t-5 2",
  arrow: "M4 12h16m-6-6 6 6-6 6",
};
glyphs.lock = glyphs.locks;
glyphs.sources = glyphs.branch;
function icon(key) {
  return (
    '<svg class="glyph" viewBox="0 0 24 24" aria-hidden="true"><path d="' +
    glyphs[key] +
    '"/></svg>'
  );
}
for (const tab of document.querySelectorAll("nav button"))
  tab.insertAdjacentHTML("afterbegin", icon(tab.dataset.view));
const src = {
  market: "插件市场",
  repository: "原仓库",
  custom: "自定义源",
  release: "正式发布",
};
const verb = {
  framework: "框架更新",
  update: "更新",
  rollback: "回滚",
  delete_backup: "删除备份",
  backup: "备份",
  repair: "修复",
  reinstall: "重装",
  lock: "锁定",
  unlock: "解除锁定",
};
function visible() {
  const needle = query.toLowerCase();
  return data.items
    .filter(
      (i) =>
        (i.name + " " + i.label + " " + i.repository)
          .toLowerCase()
          .includes(needle) &&
        (filter === "all" ||
          (filter === "available" && i.available) ||
          (filter === "locked" && data.locks[i.name]) ||
          (filter === "blocked" && i.blocked && !data.locks[i.name])),
    )
    .sort(
      (a, b) =>
        Number(b.available) - Number(a.available) ||
        a.label.localeCompare(b.label, "zh"),
    );
}
function selectionState(list = visible()) {
  const subset = list.filter((i) => i.available);
  const all = $("#all");
  all.disabled = !subset.length;
  all.checked = !!subset.length && subset.every((i) => selection.has(i.name));
  all.indeterminate = !all.checked && subset.some((i) => selection.has(i.name));
  $("#apply").textContent = selection.size
    ? "更新选中 (" + selection.size + ")"
    : "更新选中";
  $("#apply").disabled = !selection.size;
}
function rows(list = visible()) {
  document
    .querySelectorAll("[data-state]")
    .forEach((b) =>
      b.setAttribute("aria-pressed", String(b.dataset.state === filter)),
    );
  $("#rows").innerHTML =
    list
      .map((i, index) => {
        const locked = !!data.locks[i.name];
        const status = locked
          ? "locked"
          : i.blocked
            ? "blocked"
            : i.available
              ? "available"
              : i.online
                ? "current"
                : "unseen";
        const label = {
          locked: "已锁定",
          blocked: i.blocked,
          available: "可更新",
          current: "已是最新",
          unseen: "未检查或已跳过",
        }[status];
        const hash = Array.from(i.name).reduce(
          (n, c) => (Math.imul(n, 31) + c.charCodeAt(0)) >>> 0,
          0,
        );
        const hue = [219, 267, 166, 26, 337, 201, 245][hash % 7];
        const controls = [
          ["changelog", "版本日志"],
          locked ? ["unlock", "解除锁定"] : ["lock", "锁定版本"],
          ["backup", "备份源码"],
        ];
        return `<div class="plugin" data-status="${status}" style="--delay:${Math.min(index * 23, 160)}ms">
          <input type="checkbox" aria-label="选择 ${esc(i.label)}" data-select="${esc(i.name)}" ${selection.has(i.name) ? "checked" : ""} ${i.available ? "" : "disabled"}>
          <div class="label"><span aria-hidden="true" class="monogram" style="--hue:${hue}">${esc(Array.from(i.label)[0])}</span>
            <div><b>${esc(i.label)}</b><small>${esc(i.name)}</small></div></div>
          <div class="version"><code>${esc(i.version)}${i.online && i.online !== i.version ? icon("arrow") + "<strong>" + esc(i.online) + "</strong>" : ""}</code>
            <small class="status">${esc(label)}</small>${i.available && i.dependency_note ? `<small>${esc(i.dependency_note)}</small>` : ""}</div>
          <div class="source"><div>${icon("branch")}${esc(src[i.source] || i.source || "本机")}${i.ref ? "<code>" + esc(i.ref) + "</code>" : ""}</div>
            <small>${esc([i.repository, i.sha].filter(Boolean).join(" · "))}</small></div>
          <div class="actions">${controls.map(([act, text]) => `<button class="utility" title="${text}" aria-label="${text} · ${esc(i.label)}" data-act="${act}" data-name="${esc(i.name)}">${icon(act)}<span>${{ lock: "锁定", unlock: "解锁", backup: "备份", changelog: "日志" }[act]}</span></button>`).join("")}
           ${i.available ? button("update", i.name, icon("update") + "更新", "install") : ""}</div></div>`;
      })
      .join("") || empty("没有符合条件的插件");
  selectionState(list);
}
function chosenBackups() {
  return [...document.querySelectorAll("[data-backup]:checked")].map(
    (el) => el.value,
  );
}
function backupSelection() {
  const ids = new Set(chosenBackups());
  const total = data.backups.reduce(
    (n, x) => n + (ids.has(x.id) ? x.size : 0),
    0,
  );
  $("#all-backups").checked = ids.size === data.backups.length;
  $("#all-backups").indeterminate =
    ids.size > 0 && ids.size < data.backups.length;
  $("#delete-selected").disabled = !ids.size;
  $("#delete-selected").textContent = ids.size
    ? `删除选中 (${ids.size} · ${size(total)})`
    : "删除选中";
}
let pollTimer,
  frameworkProgress,
  sourceQuery = "";
const taskName = (kind) =>
  kind === "plugins" ? "插件更新" : "AstrBot 框架更新";
const configLink = (group, text = "修改配置") =>
  '<button class="light" data-view="settings" data-group="' +
  group +
  '">' +
  text +
  "</button>";

function schedulePanel() {
  const s = data.schedule;
  const days = {
    mon: "一",
    tue: "二",
    wed: "三",
    thu: "四",
    fri: "五",
    sat: "六",
    sun: "日",
  };
  const rows = s.tasks
    .map((t) => {
      const period =
        t.mode === "interval"
          ? t.hours > 0
            ? "每 " + t.hours + " 小时"
            : "检查间隔为 0"
          : (t.days.length === 7
              ? "每天"
              : "周" + t.days.map((d) => days[d]).join("、")) +
            " " +
            t.times.join("、") +
            (t.startup ? " · 启动时检查" : "");
      const state = !t.enabled ? "未启用" : t.paused ? "已暂停" : "已启用";
      return `<div class="line task">
    <div class="grow"><h3>${taskName(t.kind)} <small class="${t.enabled && !t.paused ? "good" : ""}">${state}</small></h3>
    <p>${esc(period)}</p><p>${t.automatic ? "维护时段内自动安装" : "仅检查并通知"}</p></div>
    <div class="next-time"><small>下次执行 · 主机时间</small><div>${t.next ? esc(date(t.next)) : "—"}</div></div>
    <div class="actions">${configLink(t.kind === "plugins" ? "plugin_updates" : "framework_updates", "设置")}
    ${t.enabled ? button("schedule_pause", t.kind, t.paused ? "恢复" : "暂停", "") + button("schedule_run", t.kind, "立即运行", "primary") : ""}</div></div>`;
    })
    .join("");
  return `<section class="sheet ops"><div class="bar"><div><h2>定时任务</h2>
 <p>主机时间 ${esc(s.host_time.replace("T", " "))}　·　自动维护 ${esc(data.maintenance_window || "不限时段")}</p></div>
 <small>暂停后保留时间表，可单独运行一次</small></div>${rows}
 ${s.running ? '<div class="line good" role="status">正在执行任务，结果将自动刷新…</div>' : s.last ? `<div class="line"><div><b>最近手动运行 · ${taskName(s.last.kind)}</b><pre>${esc(s.last.message)}</pre></div></div>` : ""}</section>`;
}

function failurePanel(rows) {
  return `<section class="sheet ops"><div class="bar"><div><h2>加载失败 · ${rows.length} 个插件</h2><p>按安装目录定位，修复前会核对仓库和版本。</p></div></div>
 ${
   rows
     .map(
       (
         i,
       ) => `<div class="line"><div class="grow"><b>${esc(i.label)}　${esc(i.version)}</b><p>目录　${esc(i.directory)}</p>
 <p class="bad">${esc(i.error)}</p></div><div class="actions">${button("edit_source", i.name, "设置来源")}${button("repair", i.directory, "修复", "primary")}</div></div>`,
     )
     .join("") || empty("当前没有加载失败的第三方插件。")
 }</section>`;
}

function sourceRows() {
  return (
    data.items
      .filter((i) =>
        [i.label, i.name, i.repository, i.ref, i.market, i.registered_market]
          .join(" ")
          .toLowerCase()
          .includes(sourceQuery.trim().toLowerCase()),
      )
      .map((i) => {
        const policy = i.custom
          ? "自定义源"
          : src[i.source] || (i.registered_market ? "已绑定市场" : "自动匹配");
        const channel = {
          test: "测试分支",
          release: "最新正式 Release",
          branch: "指定或默认分支",
        }[i.channel];
        const detail = [
          channel,
          i.ref,
          i.sha,
          i.market || (!i.custom && i.registered_market),
        ]
          .filter(Boolean)
          .join(" · ");
        return `<div class="line origin"><div class="grow"><b>${esc(i.label)}</b><p>${esc(i.name)}</p></div>
 <div class="grow"><b>${esc(policy)}</b><p>${esc(i.repository || "未登记 GitHub 仓库")}</p></div>
 <div class="grow">${esc(detail || (i.source ? "已核对" : "待检查"))}<p class="bad">${esc(i.source_note || i.blocked)}</p>${i.available && i.dependency_note ? `<small>${esc(i.dependency_note)}</small>` : ""}</div>
 ${button("edit_source", i.name, i.custom ? "编辑绑定" : "绑定仓库")}</div>`;
      })
      .join("") || empty("没有匹配的插件")
  );
}
function sourcePanel() {
  return `<section class="sheet ops"><div class="bar"><div><h2>更新源</h2>
 <p>自定义绑定优先。检查更新后显示实际匹配的市场条目、分支或提交。</p></div>
 <input type="search" id="source-query" aria-label="搜索更新源" placeholder="搜索插件、仓库或分支" value="${esc(sourceQuery)}"></div>
 <div id="source-rows">${sourceRows()}</div></section>`;
}

function frameworkPanel() {
  const f = data.framework,
    plan = data.framework_plan,
    last = f.last,
    progress = frameworkProgress;
  const current = plan?.current || f.current || "待检查";
  const target = f.pending ? f.versions[1] : plan?.target;
  const blocked = f.blocked || plan?.blocked;
  return `<section class="sheet ops framework"><div class="bar"><div><h2>AstrBot 框架</h2>
 <p>${f.enabled ? (f.prerelease ? "包含预发布版本" : "仅正式版本") : "框架更新已关闭"} · 从页面更新后需手动重启</p></div>
 <div class="actions">${configLink("framework_updates", "框架设置")}
 ${f.enabled && !f.pending ? button("framework_check", "", "检查框架更新", target ? "" : "primary") : ""}
 ${f.enabled && plan?.target && !f.pending && !blocked ? button("framework_update", "", "更新至 " + esc(plan.target), "primary", plan.id) : ""}</div></div>
 ${f.enabled && blocked ? `<p role="status">${esc(blocked)}</p>` : ""}
 <div class="line"><div class="grow"><small>当前运行版本</small><h2>${esc(current)}</h2></div>
 <div class="grow"><small>目标版本</small><h2>${esc(target || (plan ? "已是最新" : "—"))}</h2></div></div>
 ${
   f.pending
     ? `<div class="line"><div class="grow" role="status"><b>${esc(progress?.message || "正在读取更新进度…")}</b>
 <progress max="100" ${progress?.percent != null ? 'value="' + Number(progress.percent) + '"' : ""}></progress>
 ${progress?.percent != null ? esc(progress.percent) + "%" : ""}</div></div>`
     : ""
 }
 ${plan?.target ? `<div class="line"><div class="grow"><h3>版本日志</h3><pre>${esc(plan.notes || "此版本未提供更新日志。")}</pre></div></div>` : ""}
 ${last ? `<div class="line"><div class="grow"><b class="${last.ok ? "good" : "bad"}">上次更新 · ${last.ok ? "成功" : "未完成"}</b><p>${esc(date(last.time))}　${esc(last.version)} → ${esc(last.target)}</p><p>${esc(last.message)}</p></div></div>` : ""}</section>`;
}

function followProgress() {
  const origin = view;
  pollTimer = setTimeout(async () => {
    if (view !== origin) return;
    if (busy || document.hidden) {
      followProgress();
      return;
    }
    const prior = data;
    try {
      let fresh, progress;
      if (origin === "framework" && !data.busy && !data.schedule.running) {
        const result = await post("framework_progress");
        fresh = result.state;
        progress = result.progress;
      } else fresh = await bridge.apiGet("page/overview");
      if (view !== origin || busy || prior !== data) return;
      data = fresh;
      frameworkProgress = progress;
      if (origin === "schedule" && !data.schedule.running)
        notify("任务已结束，请查看运行结果。");
      if (origin === "framework" && !data.framework.pending)
        notify(
          data.framework.last?.message || "框架任务已结束。",
          !data.framework.last?.ok,
        );
      render(false);
    } catch (err) {
      if (view === origin && !busy && prior === data)
        notify("读取进度失败，请点击刷新重试。", true);
    }
  }, 2000);
}

function render(animate = true) {
  clearTimeout(pollTimer);
  const failures = data.failures || [];
  const failureTab = $('nav [data-view="failures"]');
  failureTab.classList.toggle("bad", failures.length > 0);
  failureTab.lastChild.textContent =
    "异常插件" + (failures.length ? " (" + failures.length + ")" : "");
  $("#stamp").textContent =
    "上次检查 · " +
    date(data.last_check) +
    (data.busy ? "　后台正在执行任务" : "");
  let content = "";
  if (view === "home") {
    const counts = { available: 0, blocked: 0, locked: 0, other: 0 };
    const available = new Set();
    let checked = 0;
    for (const item of data.items) {
      if (item.online) checked++;
      if (item.available) available.add(item.name);
      counts[
        data.locks[item.name]
          ? "locked"
          : item.blocked
            ? "blocked"
            : item.available
              ? "available"
              : "other"
      ]++;
    }
    const count = counts.available;
    for (const key of selection)
      if (!available.has(key)) selection.delete(key);
    const caption = count
      ? count + " 个插件可更新"
      : checked === data.items.length && checked && !counts.blocked
        ? "暂无可用更新"
        : "已安装 " + data.items.length + " 个插件";
    content = `
    <section id="overview">
       <div class="digest"><svg class="parcel" viewBox="0 0 110 94" fill="none" aria-hidden="true">
        <path fill="currentColor" opacity=".08" d="m7 66 46-21 49 21-49 23z"/>
        <path fill="#4074e7" d="m22 42 32 15v25L22 66z"/><path fill="#254bbb" d="M54 57 86 42v24L54 82z"/>
        <path fill="#203b92" d="M22 42 54 27 86 42 54 57z"/>
        <g class="lid"><path fill="#4776ed" d="m19 24 35 16v10L19 34z"/><path fill="#2853c4" d="m54 40 35-16v10L54 50z"/>
        <path fill="#8cb7ff" d="M19 24 54 8 89 24 54 40z"/>
        <path fill="#dae8ff" d="m33 17.6 35 16 8-3.65-35-16z"/><path fill="#b6d0ff" d="m68 33.6 8-3.65v10l-8 3.65z"/></g>
        <path stroke="#d2e5ff" stroke-width="2.7" stroke-linecap="round" stroke-linejoin="round" d="m34 59 5-3 5 8m-5-8v13"/>
        <path class="star" fill="currentColor" d="m93 4 2 7 7 2-7 2-2 7-2-7-7-2 7-2zM12 35l1.5 5.5L19 42l-5.5 1.5L12 49l-1.5-5.5L5 42l5.5-1.5z"/></svg>
        <div><h2>${caption}</h2><p>已核对 ${checked} / ${data.items.length}　·　${data.backups.length} 份备份</p></div></div>
       <div class="overview-chart"><div class="keys">${["available", "blocked", "locked"].map((key) => `<button data-state="${key}">${{ available: "可更新", blocked: "已阻止", locked: "已锁定" }[key]} <b>${counts[key]}</b></button>`).join("")}</div>
       <div class="matrix" aria-hidden="true">${["available", "blocked", "locked", "other"].map((key) => (counts[key] ? `<i style="flex:${counts[key]}" class="${key}"></i>` : "")).join("")}</div></div>
       <div class="window"><small>${icon("clock")}自动维护 · 主机时间</small><code>${esc(data.maintenance_window || "不限时段")}</code></div>
    </section>
    <section class="sheet inventory">
     <div class="toolbar"><label class="search">${icon("search")}<input type="search" id="query" aria-label="搜索插件" placeholder="搜索名称、插件 ID 或仓库" value="${esc(query)}"></label>
     <select aria-label="状态" id="filter"><option value="all">全部状态</option><option value="available">可更新</option><option value="locked">已锁定</option><option value="blocked">已阻止</option></select><button data-act="update" id="apply" class="primary">更新选中</button></div>
     <div class="plugin labels"><input type="checkbox" id="all" aria-label="全选当前可更新插件"><span>插件</span><span>版本与状态</span><span>来源与分支</span><span>操作</span></div><div id="rows"></div>
    </section>`;
    if (data.notes)
      content +=
        '<details class="sheet pad"><summary>检查说明</summary><pre id="result">' +
        esc(data.notes) +
        "</pre></details>";
  } else if (view === "schedule") {
    content = schedulePanel();
    if (data.schedule.running) followProgress();
  } else if (view === "framework") {
    content = frameworkPanel();
    if (data.framework.pending) followProgress();
  } else if (view === "sources") {
    content = sourcePanel();
  } else if (view === "failures") {
    content = failurePanel(failures);
  } else if (view === "settings") {
    $("#content").replaceChildren(editor.root);
    reveal();
    return;
  } else if (view === "backups") {
    const total = data.backups.reduce((n, x) => n + x.size, 0);
    content =
      `<section class="sheet archives"><div class="bar">
        <div><h2>源码备份 · ${data.backups.length} 份 · ${size(total)}</h2>
        <p>每个插件保留最近 ${esc(data.backup_keep_count ?? 3)} 份。新建备份或成功回滚后，自动清理该插件的旧备份。</p>
        <p>仅恢复插件源码，用户数据和依赖环境保持不变。</p></div>
        <button data-view="settings" class="light">调整保留数量</button></div>
        ${
          data.backups.length
            ? `<div class="line batch"><label><input id="all-backups" type="checkbox">全选</label>
          <button class="bad" data-act="delete_backup" id="delete-selected" disabled>删除选中</button></div>`
            : ""
        }` +
      (data.backups
        .map(
          (x) =>
            `<div class="line archive"><input type="checkbox" data-backup value="${esc(x.id)}" aria-label="选择 ${esc(x.name)} ${esc(x.version)} ${esc(date(x.time))}"><div class="grow"><b>` +
            esc(x.name) +
            "</b>　" +
            esc(x.version) +
            "<p>" +
            esc(date(x.time)) +
            " · " +
            size(x.size) +
            " · " +
            esc(x.id.slice(0, 8)) +
            "</p></div>" +
            '<div class="actions">' +
            button("rollback", x.name, "恢复此版本", "", x.id) +
            button("delete_backup", x.name, "删除", "bad", x.id) +
            "</div></div>",
        )
        .join("") || empty("暂无备份。可在已安装列表中备份插件。")) +
      "</section>";
  } else if (view === "locks") {
    content =
      '<section class="sheet"><div class="bar"><h2>已锁定版本</h2><p>自动更新将跳过这些插件。</p></div>' +
      (Object.entries(data.locks)
        .map(
          ([k, v]) =>
            '<div class="line"><b class="grow">' +
            esc(k) +
            "</b><code>" +
            esc(v) +
            "</code>" +
            button("unlock", k, "解除锁定") +
            "</div>",
        )
        .join("") || empty("还没有锁定任何版本")) +
      "</section>";
  } else {
    content =
      '<section class="sheet history"><div class="bar"><h2>最近操作</h2><p>失败任务会在重试前重新核对来源。</p></div>' +
      (data.history
        .map(
          (x) =>
            '<div class="line"><time>' +
            esc(date(x.time)) +
            '</time><div class="grow"><b>' +
            esc(x.name) +
            "</b>　" +
            esc(verb[x.action] || x.action) +
            ' <span class="' +
            (x.ok ? "good" : "bad") +
            '">' +
            (x.ok ? "成功" : "失败") +
            "</span><p>" +
            esc([x.version, x.target].filter(Boolean).join(" → ")) +
            "　" +
            esc(x.message) +
            "</p></div>" +
            (!x.ok && x.action === "update"
              ? button("retry", x.name, "重新检查")
              : "") +
            "</div>",
        )
        .join("") || empty("还没有操作记录")) +
      "</section>";
  }
  $("#content").innerHTML = content;
  if (view === "home") {
    $("#filter").value = filter;
    rows();
  }
  if (animate) reveal();
}
document.addEventListener("input", (e) => {
  const t = e.target;
  if (t.id === "source-query") {
    sourceQuery = t.value;
    $("#source-rows").innerHTML = sourceRows();
  }
  if (t.id === "all-backups" || t.hasAttribute("data-backup")) {
    if (t.id === "all-backups")
      document
        .querySelectorAll("[data-backup]")
        .forEach((el) => (el.checked = t.checked));
    backupSelection();
  }
  if (t.id === "query") {
    query = t.value;
    rows();
  }
  if (t.id === "filter") {
    filter = t.value;
    rows();
  }
  if (t.dataset.select) {
    t.checked
      ? selection.add(t.dataset.select)
      : selection.delete(t.dataset.select);
    selectionState();
  }
  if (t.id === "all") {
    const list = visible();
    list
      .filter((i) => i.available)
      .forEach((i) =>
        t.checked ? selection.add(i.name) : selection.delete(i.name),
      );
    rows(list);
  }
});
document.addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b || busy) return;
  if (b.dataset.state) {
    filter = filter === b.dataset.state ? "all" : b.dataset.state;
    query = "";
    $("#query").value = query;
    $("#filter").value = filter;
    rows();
    return;
  }
  const { act, name, id } = b.dataset;
  if (b.dataset.view === view) return;
  if (
    view === "settings" &&
    (b.dataset.view || act === "reload" || act === "check")
  ) {
    if (
      editor.dirty() &&
      !(await modal(
        "放弃未保存的配置？",
        "离开后，本次修改将丢失。",
        "放弃修改",
        true,
      ))
    )
      return;
  }
  if ((b.dataset.view === "settings" || act === "edit_source") && data) {
    return run(async () => {
      editor = settingsEditor(await post("settings"), b.dataset.group);
      view = "settings";
      render();
      if (b.closest(".archives")) editor.focusKeep();
      if (act === "edit_source") {
        const repo = data.items.find((i) => i.name === name)?.repository;
        editor.editSource(name, repo ? "https://github.com/" + repo : "");
      }
    }, "正在读取配置…");
  }
  if (b.dataset.view && data) {
    notify();
    view = b.dataset.view;
    editor = null;
    if (data) render();
    return;
  }
  if (!act) return;
  if (!data || act === "reload") return run(reload);
  if (act === "repair") {
    return run(async () => {
      const plan = await post("repair_preview", { name });
      const source = [src[plan.source], plan.repository, plan.ref, plan.sha]
        .filter(Boolean)
        .join(" · ");
      if (
        !(await modal(
          "确认修复 " + plan.name,
          "安装目录　" +
            name +
            "\n目标版本　" +
            (plan.target || "来源未标明") +
            "\n" +
            source +
            "\n\n将从核对过的来源重新安装并加载该插件。",
          "确认修复",
        ))
      )
        return;
      notify("正在修复插件…");
      const result = await post("repair", {
        name,
        id: plan.id,
        confirmed: true,
      });
      data = result.state;
      render();
      notify(result.message);
    }, "正在核对修复来源…");
  }
  if (act === "schedule_run" || act === "schedule_pause") {
    const task = data.schedule.tasks.find((t) => t.kind === name);
    if (
      act === "schedule_run" &&
      !(await modal(
        "立即运行 · " + taskName(name),
        (task.will_install ? "本次可能安装发现的更新。" : "本次仅检查更新。") +
          "将按通知配置汇报结果，不会自动重启框架，也不会改变暂停状态。",
        "运行一次",
      ))
    )
      return;
    return run(async () => {
      const result = await post(act, {
        name,
        paused: !task.paused,
        will_install: task.will_install,
        revision: data.revision,
        confirmed: true,
      });
      data = result.state;
      render();
      notify(result.message);
    });
  }
  if (
    act === "framework_update" &&
    !(await modal(
      "确认更新 AstrBot",
      data.framework_plan.current +
        " → " +
        data.framework_plan.target +
        "\n\n将更新框架及其依赖，请确保已备份重要数据。完成后请手动重启。",
      "更新框架",
    ))
  )
    return;
  if (act === "framework_update" || act === "framework_check")
    frameworkProgress = null;
  if (act === "save_settings") {
    const payload = editor.payload();
    if (!payload) return;
    if (
      payload.changes.network?.github_token === "" &&
      !(await modal(
        "清除 GitHub Token？",
        "之后将使用未认证的 GitHub API 请求。",
        "确认清除",
        true,
      ))
    )
      return;
    return run(async () => {
      const result = await post(act, payload);
      const active = editor.active();
      editor = settingsEditor(result.settings, active);
      data = result.state;
      selection.clear();
      render();
      notify("配置已保存并生效。请重新检查更新以获取最新计划。");
    }, "正在保存配置…");
  }
  if (act === "changelog")
    return run(async () => {
      const r = await post(act, { name });
      modal(
        "版本日志 · " + name,
        "当前安装版本\n" +
          (r.local || "未找到本地更新日志") +
          "\n\n仓库版本 · " +
          (r.ref || "未识别") +
          "\n" +
          (r.remote || "未发现可对比的日志"),
      );
    }, "正在读取两个版本的更新记录…");
  const selected =
    act === "delete_backup"
      ? id
        ? [id]
        : chosenBackups()
      : name
        ? [name]
        : [...selection];
  if (act === "delete_backup") {
    const ids = new Set(selected);
    const list = data.backups.filter((x) => ids.has(x.id));
    if (
      !list.length ||
      !(await modal(
        `删除 ${list.length} 份备份 · ${size(list.reduce((n, x) => n + x.size, 0))}？`,
        list
          .map(
            (x) =>
              `${x.name} · ${x.version}\n${date(x.time)} · ${size(x.size)} · ${x.id.slice(0, 8)}`,
          )
          .join("\n\n") +
          "\n\n删除后无法恢复这些备份。当前安装的插件和配置不受影响。",
        "永久删除",
        true,
      ))
    )
      return;
  }
  if (
    act === "update" &&
    !(await modal(
      "确认更新 " + selected.length + " 个插件",
      selected
        .map((n) => {
          const i = data.items.find((x) => x.name === n);
          return n + "　" + i.version + " → " + i.online;
        })
        .join("\n") +
        "\n\n将重新检查来源、备份并安装。插件会重新加载，必要时请手动重启框架。",
      "确认更新",
    ))
  )
    return;
  if (
    act === "rollback" &&
    !(await modal(
      "确认恢复源码",
      name +
        " · " +
        data.backups.find((i) => i.id === id).version +
        "\n不会回退数据库、配置或 Python 依赖。",
      "恢复并重载",
    ))
  )
    return;
  return run(
    async () => {
      const r = await post(act === "retry" ? "check" : act, {
        name,
        id,
        selected,
        plan_id: data.plan_id,
        confirmed: true,
      });
      data = r.state;
      if (act === "retry") {
        query = name;
        filter = "all";
        view = "home";
      }
      if (act === "check") {
        editor = null;
        selection.clear();
        query = "";
        filter = "all";
        if (view !== "sources") view = "home";
      }
      render();
      notify(r.message);
    },
    act === "check" || act === "retry"
      ? "正在核对市场、仓库和版本兼容性…"
      : "正在执行维护操作，请稍候…",
  );
});
run(reload);
