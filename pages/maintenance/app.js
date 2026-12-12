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
function modal(title, body, button = "") {
  const d = $("#dialog");
  $("#dialog h2").textContent = title;
  $("#details").replaceChildren();
  if (typeof body === "string") {
    const pre = document.createElement("pre");
    pre.textContent = body;
    $("#details").append(pre);
  } else $("#details").append(body);
  $("#confirm").textContent = button;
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
  render();
}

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
  home: "M3 4h7v7H3zM14 4h7v7h-7zM3 15h7v6H3zM14 15h7v6h-7z",
  backups: "M3 4h18v5H3zM5 9v11h14V9m-9 5h4",
  locks: "M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3m-4 5v2",
  history: "M4 9a9 9 0 1 1 .7 8M4 4v5h5m3-2v6l4 2",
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
  update: "更新",
  rollback: "回滚",
  backup: "备份",
  repair: "修复",
  reinstall: "重装",
  lock: "锁定",
  unlock: "解除锁定",
};
function visible() {
  return data.items
    .filter(
      (i) =>
        (i.name + " " + i.label + " " + i.repository)
          .toLowerCase()
          .includes(query.toLowerCase()) &&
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
function selectionState() {
  const subset = visible().filter((i) => i.available);
  const all = $("#all");
  all.disabled = !subset.length;
  all.checked = !!subset.length && subset.every((i) => selection.has(i.name));
  all.indeterminate = !all.checked && subset.some((i) => selection.has(i.name));
  $("#apply").textContent = selection.size
    ? "更新选中 (" + selection.size + ")"
    : "更新选中";
  $("#apply").disabled = !selection.size;
}
function rows() {
  const list = visible();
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
            <small class="status">${esc(label)}</small></div>
          <div class="source"><div>${icon("branch")}${esc(src[i.source] || i.source || "本机")}${i.ref ? "<code>" + esc(i.ref) + "</code>" : ""}</div>
            <small>${esc([i.repository, i.sha].filter(Boolean).join(" · "))}</small></div>
          <div class="actions">${controls.map(([act, text]) => `<button class="utility" title="${text}" aria-label="${text} · ${esc(i.label)}" data-act="${act}" data-name="${esc(i.name)}">${icon(act)}<span>${{ lock: "锁定", unlock: "解锁", backup: "备份", changelog: "日志" }[act]}</span></button>`).join("")}
           ${i.available ? button("update", i.name, icon("update") + "更新", "install") : ""}</div></div>`;
      })
      .join("") || empty("没有符合条件的插件");
  selectionState();
}
function render() {
  $("#stamp").textContent =
    "上次检查 · " +
    date(data.last_check) +
    (data.busy ? "　后台正在执行任务" : "");
  let content = "";
  if (view === "home") {
    const counts = { available: 0, blocked: 0, locked: 0, other: 0 };
    for (const item of data.items)
      counts[
        data.locks[item.name]
          ? "locked"
          : item.blocked
            ? "blocked"
            : item.available
              ? "available"
              : "other"
      ]++;
    const count = counts.available;
    for (const key of selection)
      if (!data.items.some((i) => i.name === key && i.available))
        selection.delete(key);
    const checked = data.items.filter((i) => i.online).length;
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
  } else if (view === "backups") {
    content =
      '<section class="sheet"><div class="bar"><h2>源码备份</h2><p>恢复插件源码，不恢复用户数据与依赖环境。</p></div>' +
      (data.backups
        .map(
          (x) =>
            '<div class="line"><div class="grow"><b>' +
            esc(x.name) +
            "</b>　" +
            esc(x.version) +
            "<p>" +
            esc(date(x.time)) +
            " · " +
            size(x.size) +
            "</p></div>" +
            button("rollback", x.name, "恢复此版本", "", x.id) +
            "</div>",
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
  reveal();
}
document.addEventListener("input", (e) => {
  const t = e.target;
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
    visible()
      .filter((i) => i.available)
      .forEach((i) =>
        t.checked ? selection.add(i.name) : selection.delete(i.name),
      );
    rows();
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
  if (b.dataset.view) {
    notify();
    view = b.dataset.view;
    if (data) render();
    return;
  }
  const { act, name, id } = b.dataset;
  if (!act) return;
  if (!data || act === "reload") return run(reload);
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
  const selected = name ? [name] : [...selection];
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
        selection.clear();
        query = "";
        filter = "all";
        view = "home";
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
