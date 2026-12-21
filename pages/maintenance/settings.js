// Keep the editor detached from the inventory and never request the saved token.
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function select(spec, value, label) {
  const box = el("select", { ariaLabel: label });
  spec.options.forEach((key, i) =>
    box.add(new Option(spec.labels?.[i] || key, key)),
  );
  box.value = value;
  return box;
}

function choices(key, spec, value) {
  const plugins = key === "white_plugin_list" || key === "black_plugin_list";
  const list = el("div", { className: plugins ? "plugin-choices" : "choices" });
  const container = el("div", { className: "options" });
  const boxes = spec.options.map((option, index) => {
    const box = el("input", {
      type: "checkbox",
      value: option,
      checked: value.includes(option),
    });
    list.append(el("label", {}, box, spec.labels?.[index] || option));
    return box;
  });
  if (plugins) {
    const search = el("input", {
      type: "search",
      placeholder: "搜索插件名称或 ID",
      ariaLabel: "搜索" + spec.description,
    });
    const status = el("small");
    function filter() {
      const text = search.value.trim().toLowerCase();
      let visible = 0;
      for (const row of list.children) {
        row.hidden = !row.textContent.toLowerCase().includes(text);
        if (!row.hidden) visible++;
      }
      status.textContent =
        "已选 " +
        boxes.filter((b) => b.checked).length +
        " 项" +
        (visible ? "" : " · 没有匹配的插件");
    }
    search.oninput = list.oninput = filter;
    filter();
    container.append(search, status);
  }
  container.append(boxes.length ? list : el("small", {}, "暂无可选插件"));
  return {
    node: container,
    read: () => boxes.filter((b) => b.checked).map((b) => b.value),
  };
}

function sources(spec, value) {
  const fields = spec.templates.github_metadata.items;
  const rows = new Map();
  const list = el("div", { className: "source-list" });
  const add = el("button", { textContent: "添加更新源" });
  function append(item) {
    const current = Array.isArray(item.plugin) ? item.plugin[0] : item.plugin;
    const plugin = select(fields.plugin, current, "本地插件");
    plugin.add(new Option("请选择插件", ""), 0);
    plugin.value = current || "";
    const repo = el("input", {
      value: item.repo || "",
      placeholder: "https://github.com/owner/repo",
    });
    const channel = select(
      fields.channel,
      item.channel || "branch",
      "更新通道",
    );
    const branch = el("input", {
      value: item.branch || "",
      placeholder: "留空使用默认分支",
    });
    const branchLabel = el("label", {}, "分支", branch);
    const remove = el("button", { textContent: "移除", className: "bad" });
    const row = el(
      "div",
      { className: "source-edit" },
      el("label", {}, "本地插件", plugin),
      el("label", {}, "GitHub 仓库", repo),
      el("label", {}, "更新通道", channel),
      branchLabel,
      remove,
    );
    channel.oninput = () => {
      branchLabel.hidden = channel.value !== "branch";
    };
    channel.oninput();
    rows.set(row, () => ({
      __template_key: "github_metadata",
      plugin: plugin.value ? [plugin.value] : [],
      repo: repo.value.trim(),
      channel: channel.value,
      branch: branch.value.trim(),
    }));
    remove.onclick = () => {
      rows.delete(row);
      row.remove();
      add.dispatchEvent(new Event("input", { bubbles: true }));
    };
    list.append(row);
    return plugin;
  }
  value.forEach(append);
  add.onclick = () => {
    append({}).focus();
    add.dispatchEvent(new Event("input", { bubbles: true }));
  };
  return {
    node: el("div", {}, list, add),
    read: () => Array.from(rows.values(), (read) => read()),
    edit(name, repo) {
      const existing = [...rows].find(([, read]) => read().plugin[0] === name);
      const plugin = existing
        ? existing[0].querySelector("select")
        : append({ plugin: [name], repo });
      add.dispatchEvent(new Event("input", { bubbles: true }));
      plugin.scrollIntoView({ block: "center" });
      plugin.closest(".source-edit").querySelector("input").focus();
    },
  };
}

function control(key, spec, value, hasToken) {
  const ariaLabel = spec.description;
  if (spec.secret) {
    const token = el("input", {
      type: "password",
      autocomplete: "new-password",
      ariaLabel,
      placeholder: hasToken ? "已设置，留空保持不变" : "未设置",
    });
    const clear = el("input", { type: "checkbox" });
    const node = el("div", { className: "secret" }, token);
    if (hasToken) node.append(el("label", {}, clear, "清除已保存的 Token"));
    clear.oninput = () => {
      token.disabled = clear.checked;
      token.value = "";
    };
    return {
      node,
      read: () => (clear.checked ? "" : token.value.trim() || undefined),
    };
  }
  if (spec.type === "template_list") return sources(spec, value);
  if (spec.type === "list") {
    if (spec.options) return choices(key, spec, value);
    const node = el("textarea", {
      rows: 3,
      ariaLabel,
      placeholder: "每行一项",
      value: Array.isArray(value) ? value.join("\n") : value,
    });
    return {
      node,
      read: () =>
        node.value
          .split("\n")
          .map((s) => s.trim())
          .filter(Boolean),
    };
  }
  if (spec.type === "bool") {
    const node = el("input", {
      type: "checkbox",
      className: "toggle",
      ariaLabel,
      checked: value,
    });
    return { node, read: () => node.checked };
  }
  if (spec.type === "int" || spec.type === "float") {
    const node = el("input", {
      type: "number",
      required: true,
      ariaLabel,
      min: 0,
      step: spec.type === "int" ? 1 : "any",
      value,
    });
    if (key === "backup_keep_count") Object.assign(node, { min: 1, max: 20 });
    return { node, read: () => node.valueAsNumber };
  }
  const node = spec.options
    ? select(spec, value, ariaLabel)
    : el("input", {
        type: "text",
        value,
        ariaLabel,
        placeholder: key === "maintenance_window" ? "例如 23:00-06:00" : "可选",
      });
  return { node, read: () => node.value.trim() };
}

export function settingsEditor(
  { schema, values, has_token, revision },
  active = "plugin_updates",
) {
  const root = el("section", { className: "sheet settings" });
  const menu = el("div", {
    className: "settings-menu",
    role: "group",
    ariaLabel: "配置分组",
  });
  const status = el("small", { role: "status" });
  const save = el("button", { className: "primary", textContent: "保存配置" });
  save.dataset.act = "save_settings";
  const reset = el("button", { textContent: "撤销修改" });
  const panels = new Map();
  const inputs = [];
  const bar = el(
    "div",
    { className: "bar" },
    el("h2", {}, "更新管理器配置"),
    el("div", { className: "actions" }, status, reset, save),
  );
  const body = el("div", { className: "settings-body" }, menu);
  root.append(bar, body);

  function show(group) {
    active = group;
    panels.forEach(({ tab, panel }, key) => {
      tab.setAttribute("aria-pressed", String(key === group));
      panel.hidden = key !== group;
    });
  }

  function build() {
    inputs.length = 0;
    menu.replaceChildren();
    body.replaceChildren(menu);
    panels.clear();
    for (const [group, section] of Object.entries(schema)) {
      const panel = el("div", { className: "settings-section" });
      const tab = el("button", {
        textContent: section.description,
        onclick: () => show(group),
      });
      menu.append(tab);
      body.append(panel);
      panels.set(group, { panel, tab });
      for (const [key, spec] of Object.entries(section.items)) {
        if (spec.invisible) continue;
        const { node, read, edit } = control(
          key,
          spec,
          values[group][key],
          has_token,
        );
        const name = group + "-" + key;
        node.id = name;
        const title = el("label", { htmlFor: name }, spec.description);
        const description = el("div", { className: "field-info" }, title);
        if (spec.hint) {
          description.append(el("p", { id: name + "-hint" }, spec.hint));
          node.setAttribute("aria-describedby", name + "-hint");
        }
        if (spec.type === "list" && !spec.options)
          description.append(el("small", {}, "每行一项"));
        const row = el("div", { className: "field" }, description, node);
        if (spec.type === "template_list") row.classList.add("wide");
        if (node.tagName === "DIV") {
          node.setAttribute("role", "group");
          node.setAttribute("aria-label", spec.description);
        }
        panel.append(row);
        inputs.push({
          group,
          key,
          row,
          read,
          edit,
          spec,
          initial: JSON.stringify(read()),
        });
      }
    }
    show(active);
    update();
  }

  let changes, count;
  function update() {
    changes = {};
    count = 0;
    const current = {};
    for (const field of inputs) {
      const { group, key, read, initial } = field;
      const value = read();
      (current[group] ??= {})[key] = value;
      if (JSON.stringify(value) !== initial) {
        (changes[group] ??= {})[key] = value;
        count++;
      }
    }
    for (const { row, group, spec } of inputs) {
      row.hidden = Object.entries(spec.condition || {}).some(
        ([k, v]) => current[group][k] !== v,
      );
    }
    save.disabled = reset.disabled = !count;
    status.textContent = count ? count + " 项未保存" : "已同步";
  }
  root.oninput = update;
  reset.onclick = build;
  build();
  return {
    root,
    editSource(name, repo) {
      inputs.find((i) => i.key === "custom_plugin_sources").edit(name, repo);
    },
    active: () => active,
    dirty: () => count > 0,
    focusKeep: () => {
      const field = root.querySelector("#plugin_updates-backup_keep_count");
      requestAnimationFrame(() => {
        field.focus();
        field.select();
      });
    },
    payload() {
      update();
      for (const { group, row } of inputs) {
        const invalid = row.querySelector(":invalid");
        if (invalid) {
          show(group);
          row.hidden = false;
          invalid.reportValidity();
          return;
        }
      }
      if (count) return { revision, changes };
    },
  };
}
