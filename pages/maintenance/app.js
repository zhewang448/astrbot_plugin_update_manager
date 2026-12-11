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
document.documentElement.dataset.theme =
  document.documentElement.dataset.theme ||
  new URLSearchParams(location.search).get("theme") ||
  (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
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
  $("#rows").innerHTML =
    list
      .map((i, index) => {
        const locked = !!data.locks[i.name];
        return (
          '<div class="plugin" style="--delay:' +
          Math.min(index * 28, 225) +
          'ms"><input type="checkbox" aria-label="选择 ' +
          esc(i.label) +
          '" data-select="' +
          esc(i.name) +
          '" ' +
          (selection.has(i.name) ? "checked " : "") +
          (i.available ? "" : "disabled") +
          '><div class="label"><span aria-hidden="true" class="monogram">' +
          esc(Array.from(i.label)[0]) +
          "</span><div><b>" +
          esc(i.label) +
          "</b><small>" +
          esc(i.name) +
          '</small></div></div><div class="version">' +
          esc(i.version) +
          (i.online && i.online !== i.version
            ? " <span>→ " + esc(i.online) + "</span>"
            : "") +
          '<small class="' +
          (i.blocked ? "bad" : i.available ? "good" : "") +
          '">' +
          esc(
            locked
              ? "已锁定"
              : i.blocked ||
                  (i.available
                    ? "可更新"
                    : i.online
                      ? "无需更新"
                      : "未检查或已跳过"),
          ) +
          '</small></div><div class="source">' +
          esc(src[i.source] || i.source || "本机") +
          "<small>" +
          esc([i.repository, i.ref, i.sha].filter(Boolean).join(" · ")) +
          '</small></div><div class="actions">' +
          button("changelog", i.name, "日志") +
          button(locked ? "unlock" : "lock", i.name, locked ? "解锁" : "锁定") +
          button("backup", i.name, "备份") +
          (i.available ? button("update", i.name, "更新", "primary") : "") +
          "</div></div>"
        );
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
    content =
      '<div id="overview"><svg viewBox="0 0 40 40" aria-hidden="true"><circle cx="20" cy="20" r="16" stroke-width="4" stroke="var(--soft)" fill="none"/><circle class="ring" pathLength="100" cx="20" cy="20" r="16" fill="none" stroke="var(--brand)" stroke-linecap="round" stroke-width="4" style="--amount:' +
      (100 * data.items.filter((i) => i.online).length) /
        Math.max(1, data.items.length) +
      '"/><text x="20" y="23.1" text-anchor="middle" fill="var(--brand)" font-weight="650" font-size="9" transform="rotate(90 20 20)">' +
      Math.round(
        (100 * data.items.filter((i) => i.online).length) /
          Math.max(1, data.items.length),
      ) +
      "%</text></svg><div><strong>" +
      (count
        ? count + " 个插件可更新"
        : "已安装 " + data.items.length + " 个插件") +
      "</strong><p>已核对 " +
      data.items.filter((i) => i.online).length +
      " / " +
      data.items.length +
      "　锁定 " +
      Object.keys(data.locks).length +
      "　备份 " +
      data.backups.length +
      '</p></div><div class="overview-chart"><div class="matrix" aria-hidden="true">' +
      ["available", "blocked", "locked", "other"]
        .map((key, k) =>
          counts[key]
            ? '<i style="flex:' +
              counts[key] +
              ";--delay:" +
              80 * k +
              'ms" class="' +
              key +
              '"></i>'
            : "",
        )
        .join("") +
      '</div><div class="keys">' +
      ["available", "blocked", "locked"]
        .map(
          (key) =>
            '<button data-state="' +
            key +
            '">' +
            { available: "可更新", blocked: "已阻止", locked: "已锁定" }[key] +
            " <b>" +
            counts[key] +
            "</b></button>",
        )
        .join("") +
      '</div></div><div class="window"><small>自动维护时段 · 主机时间</small><code>' +
      esc(data.maintenance_window || "不限时段") +
      '</code></div></div><section class="sheet"><div class="toolbar"><input type="search" id="query" aria-label="搜索插件" placeholder="搜索名称、插件 ID 或仓库" value="' +
      esc(query) +
      '"><select aria-label="状态" id="filter"><option value="all">全部状态</option><option value="available">可更新</option><option value="locked">已锁定</option><option value="blocked">已阻止</option></select><button data-act="update" id="apply" class="primary">更新选中</button></div><div class="plugin labels"><input type="checkbox" id="all" aria-label="全选当前可更新插件"><span>插件</span><span>版本</span><span>来源与分支</span><span>操作</span></div><div id="rows"></div></section>';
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
