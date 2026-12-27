# AstrBot 插件更新管理器 v3.1.0

用于批量检查并更新已安装的 AstrBot 插件与 AstrBot 框架，支持手动更新、灵活定时检查、管理员通知和更新后自动重启。

[下载 v3.1.0 安装包](https://github.com/zhewang448/astrbot_plugin_update_manager/releases/download/v3.1.0/astrbot_plugin_update_manager-v3.1.0.zip) · [SHA-256 校验文件](https://github.com/zhewang448/astrbot_plugin_update_manager/releases/download/v3.1.0/astrbot_plugin_update_manager-v3.1.0.zip.sha256) · [版本说明](https://github.com/zhewang448/astrbot_plugin_update_manager/releases/tag/v3.1.0)

## 访问统计

<div align="center">
  <a href="https://count.getloli.com/">
    <img src="https://count.getloli.com/get/@:astrbot_plugin_update_manager?theme=rule34" alt="访问统计">
  </a>
</div>

## 插件介绍

你是否为 AstrBot 插件需要逐个更新而烦恼，或希望机器人能够定时检查、自动更新，并在更新完成后自动重启使新版本立即生效？

本插件集中管理已安装插件的更新。它会核对安装来源、版本锁和兼容性要求；某个市场或仓库不可用时，其他来源仍可继续检查。检查结果会分别说明哪些插件可更新、哪些已跳过、哪些未能完成检查。

## 主要功能

- **批量检查和更新**：通过管理员命令检查并更新符合条件的已安装插件。
- **只检查不更新**：`检查插件更新` 指令仅列出可用更新，不执行更新操作。
- **框架更新**：可检查并更新 AstrBot 核心、WebUI 与依赖。管理页更新后需手动重启，定时任务和管理员更新命令保留原有重启行为。
- **定时框架更新**：可使用独立时间表自动更新 AstrBot 框架。
- **两种定时方式**：支持固定间隔，以及指定星期和每日时间两种调度方式。
- **黑白名单管理**：配置页可从已安装插件中搜索并多选，控制需要更新或跳过的插件。
- **按更新来源检查**：优先使用自定义绑定。市场安装回到原市场，明确的仓库安装只查原仓库，上传安装需先绑定。没有来源记录的旧插件仍可按元数据匹配。
- **修复加载失败的插件**：在 AstrBot 4.30.2 及以上，检查结果会列出加载失败的插件，可按原来源重新安装。
- **歧义保护**：存在多个同名候选时不会任意选择，避免更新到错误插件。
- **更新结果通知**：可向指定管理员会话发送检查和更新摘要。
- **更新日志通知**：更新成功后自动读取各插件本地 CHANGELOG，以合并转发消息发送给管理员。
- **更新后自动重启**：支持在更新成功后通过 AstrBot 本地 Dashboard 接口重启核心。
- **GitHub 代理支持**：`network.github_proxy` 加速地址作用于自定义源的 zip 下载地址。
- **自定义 GitHub 更新源**：可为已安装插件绑定仓库或固定分支，通过远端 `metadata.yaml` 检查版本。

## 安装

可从 AstrBot 插件市场安装，也可从 [GitHub Releases](https://github.com/zhewang448/astrbot_plugin_update_manager/releases/latest) 下载正式安装包并在 WebUI 导入。手动部署时，请将 ZIP 内完整的插件目录解压到 AstrBot 的 `data/plugins/` 下。正式版本来自 `main`，`test` 分支保留测试。

依赖 `APScheduler>=3.10,<4`、`PyYAML>=6.0` 和 `packaging>=21`，安装时由 AstrBot 根据 `requirements.txt` 处理。插件使用 AstrBot 原生的 ZIP 和仓库安装接口。加载失败项的原位修复需要 AstrBot 4.30.2 或更高版本。手动同步开发版时请包含新增的 `dependency_checks.py`，不要把测试目录复制到已安装插件中。

## 从 2.x 升级

1. 升级前备份插件目录、配置和插件数据，核对原有定时任务、自动更新和启动检查设置。请安装完整插件包，不要只替换 `main.py`。首次加载可能迁移并保存旧配置；日历模式下，开启的启动检查在重载插件时也可能执行。升级后先打开管理页核对本地列表，确认可联网后再检查更新。
2. 先选一个插件试用。发送 `备份插件 插件名` 和 `插件备份列表 插件名`，确认有可用的备份 ID，再在管理页勾选更新。
3. 遇到问题时，先查看 `插件更新历史`。需要恢复时发送 `插件回滚 插件名 备份ID`。回滚成功后可用 `锁定插件 插件名` 避免下一次定时更新再次升级。

**恢复范围**仅限插件安装目录。独立配置、数据库、插件数据目录和 Python 依赖需另行备份。管理页更新后请按提示手动重启 AstrBot。

## 管理页面外观

在页面右上角点击外观图标，选择「自动」「浅色」或「深色」。自动模式优先跟随 AstrBot，无法取得面板配色时跟随设备设置。偏好按登录账号保存在插件数据目录。

默认跟随 AstrBot。点击「可更新」「已阻止」或「已锁定」可筛选列表。桌面端悬停在操作图标上可查看名称，手机端直接显示操作文字。

<details>
<summary>查看管理页截图（示例数据）</summary>

**浅色更新计划**

![浅色更新计划](https://raw.githubusercontent.com/zhewang448/astrbot_plugin_update_manager/v3.1.0/.github/screenshots/maintenance-1440-home-light.png)

**深色更新计划**

![深色更新计划](https://raw.githubusercontent.com/zhewang448/astrbot_plugin_update_manager/v3.1.0/.github/screenshots/maintenance-1440-home-dark.png)

</details>

## 插件更新管理页

在已登录的 AstrBot Dashboard 中打开本插件的「插件更新管理」页面。如当前框架没有提供插件页面入口，可以使用下方管理员命令。

### 先看现状，还是重新检查？

| 操作 | 能看到什么 | 是否重新查询更新源 |
| --- | --- | --- |
| 打开「已安装」、点击「刷新列表」、切换到「更新源」 | 本地安装信息、来源配置和已有的页面检查结果 | 否，不生成新计划 |
| 点击「检查更新」 | 重新核对市场与仓库，生成可勾选的页面计划 | 是，不安装 |
| 管理员发送 `插件更新计划` | 返回检查摘要；有可用更新时附来源及可用的仓库、分支或提交信息 | 是，不安装，也不会生成网页勾选计划 |

**只检查不等于不写入。** 完整检查会记录 `maintenance.json` 中的 `last_check`，开启 `debug.test_mode` 时还会写入 `last_check.json`。页面计划只保存在当前插件实例的内存中。重载后即使仍显示上次检查时间，「更新源」也可能显示「待检查」，这不代表所有插件都是最新版。

### 选择并确认更新

1. 点击「检查更新」，按名称、插件 ID、仓库或状态筛选。「已阻止」会列出已知的版本、身份或插件依赖冲突；「依赖待安装前确认」表示市场没有提供完整依赖清单，不代表没有依赖。可在「日志」中对比本地与目标 GitHub 仓库的变更记录。
2. 「全选」和取消全选只作用于当前筛选结果中的可更新项。**筛选隐藏的已选插件仍计入更新总数**，提交前请核对确认框中的完整名单、当前版本和目标版本。执行前会再次检查已选条目的安装目录、版本、来源、提交及下载地址；计划变化时停止安装。
3. 选中更新会重载目标插件。**管理页不会自动重启 AstrBot**，即使开启了 `restart_mode` 也需按提示手动重启。
4. 可在页面备份、恢复或锁定插件，查看历史记录。失败项的「重新检查」会刷新并定位该插件，仍需确认才会安装。

### 任务、异常插件、更新源与框架

- **定时任务** 显示主机时间、执行周期、下次执行时间和安装策略。可以分别暂停和恢复插件、框架任务。暂停状态在重载后保留，也会暂停启动检查。「立即运行」只执行一次，遵循自动更新开关、维护时段和通知设置，执行前会提示是否可能安装更新，不会自动重启。
- **异常插件** 按安装目录展示加载错误。点击「修复」先预览目标版本和来源，确认后重新核对并调用 AstrBot 原生修复。来源不明时可先绑定仓库。修复需要 AstrBot 4.30.2 或更高版本。
- **更新源** 可搜索插件名、市场标识、仓库和分支。检查更新后可查看匹配结果、实际分支或 Release 标签和提交。点击「绑定仓库」或「编辑绑定」可定位到配置中的对应条目，移除并保存后恢复[原来源规则](#市场匹配规则)。
- **框架更新** 显示当前版本、目标版本和发布说明。确认时重新检查版本和通道，发生变化需重新确认。CLI 或 Desktop 托管模式只显示检查入口及更新指引。后台任务完成后请手动重启。关闭框架更新后仍可查看已有任务的进度和结果。

### 备份清理与配置

「备份与回滚」显示源码备份数量、按索引统计的总大小和每个插件的保留份数。可逐条删除或勾选多份，确认前会列出版本、时间和大小。删除不可撤销，操作记录中可查看备份 ID。调整保留数量后，下一次为该插件新建备份或成功回滚时才清理超出的旧备份。

「配置」可编辑插件更新、AstrBot 框架更新、通知、网络和调试五组设置，与 AstrBot 插件配置共用同一份配置文件。可跨组编辑，统一保存或撤销。GitHub Token 只显示设置状态，留空保留原值，清除需单独确认。

保存后配置立即应用，定时方式或时间变更会重新安排任务，启动检查只在下次加载时执行。保存会清空旧更新计划，请重新检查后再更新。若另一页面已保存，请先刷新再编辑。

### 版本保护与恢复

```text
插件更新计划
锁定插件 astrbot_plugin_demo
查看锁定插件
解除锁定 astrbot_plugin_demo
备份插件 astrbot_plugin_demo
插件备份列表 astrbot_plugin_demo
插件回滚 astrbot_plugin_demo v1.2.0
插件更新历史
重试更新 astrbot_plugin_demo
```

- 版本锁定在本插件内生效。可选版本必须与当前安装版本相同。锁定后拒绝更新、重装、修复和回滚，仍可备份。通过其他管理工具或文件系统直接安装不受此锁控制。回滚后如需保持该版本，请再锁定。
- 本插件更新或重装已加载插件前会备份安装目录。备份失败则停止本次更新。安装失败时先由框架恢复，必要时再尝试用备份恢复。加载失败项的修复使用框架自身的临时备份机制。
- 插件身份是元数据里的 `author/name`，不是仓库名或安装目录。新备份在索引中记录 `plugin_id`；旧备份不需要迁移，从校验通过的 ZIP 中读取身份。作者或安装目录变化时停止覆盖，保留备份供人工核对。不要直接修改索引来绕过检查。
- 备份位于 `data/plugin_data/astrbot_plugin_update_manager/backups/`，索引、锁定记录和最近 200 条历史位于同目录上一级的 `maintenance.json`。`plugin_updates.backup_keep_count` 默认每个插件保留 3 份，可设 1–20。恢复前校验 SHA-256、插件名、版本和安装目录。回滚失败时会暂时保留两份备份，以便再次恢复。
- 备份只覆盖插件安装目录，不遍历 `.git`、`__pycache__`、`.pytest_cache`、`.ruff_cache`，也不收录 `.pyc` 和 `.pyo` 文件。安装目录内自行保存的其他文件也会一并恢复，请妥善保护备份。不会还原独立配置、`plugin_data`、KV、外部数据库和 Python 依赖，重要数据请另行备份。包含链接、缺少可恢复元数据或磁盘版本与加载版本不一致时会停止备份。
- `插件更新历史` 显示最近 20 条。`重试更新` 只重查最近一次变更为失败更新的插件，按当前来源、版本锁及名单策略执行，不会重放旧下载链接。

## 指令

| 指令 | 别名 | 功能 | 权限 |
| --- | --- | --- | --- |
| `更新管理帮助` | `updatemanagerhelp` | 返回全部指令的分类帮助 | 管理员 |
| **插件更新** |  |  |  |
| `更新所有插件` | `updateallplugins`、`updateplugins`、`更新全部插件` | 检查并更新所有符合条件的插件 | 管理员 |
| `检查插件更新` | `checkpluginupdates`、`checkplugins`、`插件更新计划` | 只检查可用更新，不执行更新 | 管理员 |
| `修复插件 <插件目录名>` | `repairplugin` | 按确认的来源重新安装加载失败的插件 | 管理员 |
| `测试插件管理日志` | `testpluginchangelog`、`测试插件日志`、`测试插件更新日志` | 直接返回最多 5 个本机插件的测试汇报和最近 CHANGELOG | 管理员 |
| `插件更新历史` |  | 查看近期操作及结果 | 管理员 |
| `重试更新 [插件名]` |  | 重查并更新失败项，可限定单个插件 | 管理员 |
| **插件维护** |  |  |  |
| `锁定插件 <插件名> [版本]` |  | 保护当前版本 | 管理员 |
| `解除锁定 <插件名>` |  | 恢复允许更新 | 管理员 |
| `查看锁定插件` |  | 列出锁定的版本 | 管理员 |
| `备份插件 <插件名>` |  | 备份已安装源码 | 管理员 |
| `插件备份列表 [插件名]` |  | 查询备份时间、版本和 ID | 管理员 |
| `插件回滚 <插件名> [版本或备份 ID]` |  | 恢复指定备份，默认恢复最近一次 | 管理员 |
| `安装插件 <链接>` | `installplugin`、`plugininstall` | 调用 AstrBot 原生接口安装并加载插件 | 管理员 |
| `重新安装插件 <插件名> [地址] [--no-proxy]` | `reinstallplugin`、`reinstall` | 覆盖式重新下载安装指定插件，不进行版本比较 | 管理员 |
| `重新安装插件 <仓库链接> [--no-proxy]` | `reinstallplugin`、`reinstall` | 从仓库 metadata.name 定位插件并覆盖重装 | 管理员 |
| `清除插件数据 <插件名> --confirm` | `clearplugindata`、`clearplugin` | 清除插件持久化文件和 KV 数据并重载插件，不删除用户配置 | 管理员 |
| **AstrBot 框架** |  |  |  |
| `检查astrbot更新` | `checkastrbotupdates`、`checkastrbot`、`检查AstrBot更新` | 检查 AstrBot 框架更新并显示目标版本的更新日志 | 管理员 |
| `更新astrbot` | `updateastrbot`、`astrbotupdate`、`更新AstrBot` | 更新 AstrBot 核心、WebUI 和依赖，成功后重启 | 管理员 |
| `重启astrbot` | `restartastrbot`、`astrbotrestart` | 调用 Dashboard 接口重启 AstrBot | 管理员 |

### 更新 AstrBot 框架

```
检查astrbot更新
更新astrbot
```

框架更新复用本机 AstrBot Dashboard 的原生更新服务：先下载并校验 WebUI 与核心包，再更新 `requirements.txt` 依赖。插件持续查询该服务的进度；任务成功后才发起重启，并在框架再次启动后向原会话发送完成回告。`framework_updates.send_changelog_to_admin` 开启时，更新成功会将对应 AstrBot 发布版本的更新日志发送到 `notifications.admin_sid_list`。

`更新astrbot`、定时任务和维护页使用相同的选版规则。`framework_updates.include_prerelease` 默认关闭，只选高于当前版本的最高正式版；开启后也考虑预发布版。只提交发行列表中实际存在的小写 `v` 标签，例如 `v4.31.0`。没有可确认的目标时不启动安装，不补写前缀，也不回退到 `latest`。是否配置管理员、是否发送日志都不改变目标。

CLI 启动或 Desktop 托管时仍能检查版本，但不能从插件安装框架。请按[官方更新指南](https://docs.astrbot.app/deploy/update.html)使用原安装方式；图形化 Launcher 请优先使用其版本管理入口。插件不会根据目录名推断运行方式。

框架消息日志限制在 6000 字内；超过 `framework_updates.changelog_forward_threshold`（默认 100 字）时优先使用合并转发。`更新所有插件` 不会更新框架。关闭 `framework_updates.enabled` 后，框架检查、手动更新与定时框架更新都会停止，但 `重启astrbot` 仍可使用。

### 安装插件

```
安装插件 https://github.com/owner/repo
```

该命令通过 AstrBot 原生接口暂存仓库并核对元数据，只允许安装新插件。已安装的同名插件需通过重装或修复命令处理。链接格式与当前 AstrBot 版本支持的插件仓库格式一致。

AstrBot 的插件持久化数据不属于用户配置：插件可使用 `PluginKVStoreMixin` 的 `get_kv_data`、`put_kv_data`、`delete_kv_data`，文件数据位于 `data/plugin_data/<插件目录>`。原生 `uninstall_plugin(plugin_name, delete_config=False, delete_data=True)` 在卸载插件时可清理其文件数据和 KV 数据，同时保留插件配置文件；目前没有“保留插件、仅清理其他插件数据”的独立公开接口。本插件安装命令不会清理任何已有数据。

### 清除插件数据

该命令必须显式带上 `--confirm` 才会执行。首次发送不带确认参数的命令只会显示警告，不会修改任何文件：

```
清除插件数据 astrbot_plugin_demo
清除插件数据 astrbot_plugin_demo --confirm
```

确认后先停用仍在运行的插件，调用 AstrBot 内部清理流程，设置 `delete_config=False` 和 `delete_data=True`。检查文件目录及已知插件 ID 的 KV 后恢复原启用状态。AstrBot 的配置文件不会删除，但插件数据目录和 KV 可能含有用户录入内容，清除后不可恢复；框架未管理的其他路径不会处理。命令拒绝清理本插件、AstrBot 保留插件和不安全目录名；若清理目录仍存在或重载失败，会明确报告，不会宣称操作成功。

### 重新安装插件

用于插件文件损坏、手动改动后需要还原，或需要临时切换到指定版本、指定分支的场景。该指令不比较版本号，直接覆盖安装。

**基本用法**（自动查找）：

```
重新安装插件 astrbot_plugin_demo
```

不带地址时使用日常更新的同一套来源规则。自定义源错误、身份冲突或原市场无法确认时会停止，避免装错同名插件。命令中指定的仓库、分支或下载链接只用于当次重装。若要让后续检查持续使用同一分支，请绑定[自定义更新源](#自定义更新源)。

**指定 GitHub 仓库或分支**：

```
重新安装插件 astrbot_plugin_demo https://github.com/owner/repo
重新安装插件 astrbot_plugin_demo https://github.com/owner/repo/tree/dev
重新安装插件 astrbot_plugin_demo github.com/owner/repo/tree/test
```

**仅提供仓库链接**：

```
重新安装插件 https://github.com/owner/repo/tree/test
```

命令和仓库地址之间请加空格。插件从实际下载的 ZIP 包读取 `metadata.yaml` 或 `metadata.yml` 的 `name`，仅重装唯一匹配的已加载插件。指定名称时也必须与包内名称一致。

- 只给仓库地址时，自动查询并使用默认分支（通常是 `main`）
- 给 `/tree/分支名` 时，使用指定分支
- 插件会自动转换为 `.zip` 归档下载地址

**指定直接下载地址**：

```
重新安装插件 astrbot_plugin_demo https://github.com/owner/repo/archive/v1.0.0.zip
重新安装插件 astrbot_plugin_demo https://github.com/owner/repo/releases/tag/v1.0.0
重新安装插件 astrbot_plugin_demo https://github.com/owner/repo/commit/abcdef123456
重新安装插件 astrbot_plugin_demo https://github.com/owner/repo/releases/download/v1.0.0/plugin.zip
```

**禁用代理加速**：

```
重新安装插件 astrbot_plugin_demo https://github.com/owner/repo --no-proxy
```

默认会使用配置的 `network.github_proxy` 加速，加 `--no-proxy` 可禁用（适合加速服务不稳定或访问内网地址时）。

**说明**：

- 支持 GitHub 仓库地址自动转换，不限于 `.zip` 结尾的直接下载地址
- 未指定分支时自动使用仓库的默认分支（通过 GitHub API 查询）
- 标签页和提交链接转为对应源码包。直接指定 Release ZIP 资产时保留原下载地址。单个直链下载上限为 256 MiB

## 自动维护时段

`plugin_updates.maintenance_window` 同时约束插件与框架的定时更新。使用主机本地时间，如 `23:00-02:00`，包含起点，不包含终点。留空表示随时允许，格式无效或起止相同则只检查不安装。时段外不会补排任务，请将检查时间设在允许的时段内。直接执行更新命令或在页面确认更新不受时段限制；「定时任务 → 立即运行」仍遵循维护时段和自动更新开关。

同时触发的定时任务会排队执行，完成后合并重启请求。框架更新等待超时会保留 Dashboard 任务记录。再次修改插件、更新框架或重启前会先确认该任务结束，无法确认时请查看 Dashboard 进度。

## 插件更新定时

### 方式 1：固定间隔

AstrBot 启动后按“插件更新”配置组中的时间表检查插件更新：

- 默认值为 24。
- 支持浮点数。
- 设置为 0 时关闭定时检查。
- 老配置中的 `schedule_mode` 等扁平字段会自动迁移到 `plugin_updates` 配置组。

### 方式 2：指定星期和时间

适合希望在固定时刻检查插件更新的场景：

- `plugin_updates.check_weekdays`：选择星期一至星期日，可多选。
- `plugin_updates.check_times`：填写一个或多个 24 小时制时间，例如 `04:00`、`16:30`。
- `plugin_updates.check_on_startup`：是否在 AstrBot 启动后额外检查一次。

无效时间会被记录为警告并忽略；重复时间会自动去重。日历模式不会补跑 AstrBot 启动前已经错过的任务。

`plugin_updates.auto_update` 默认开启，保持原有的“检查到更新后自动更新插件”行为。关闭后，定时任务只检查可用更新并向 `notifications.admin_sid_list` 发送汇报，不会更新插件或触发重启；`更新所有插件` 管理员命令不受此配置影响。

## AstrBot 框架定时

在“框架更新”配置组中开启 `schedule_enabled` 后，可单独设置以下时间表，不会读取或修改插件更新的定时配置：

- `framework_updates.schedule_mode`：选择固定间隔或指定星期和时间。
- `framework_updates.interval_hours`：固定间隔模式下的检查间隔，填 `0` 可停用该模式。
- `framework_updates.check_weekdays`、`framework_updates.check_times`：日历模式下的执行日期和时间。
- `framework_updates.check_on_startup`：日历模式下启动后立即额外检查一次。

`framework_updates.auto_update` 默认开启；关闭后发现 AstrBot 新版本时只检查并通知，不下载、不更新、不重启。`framework_updates.schedule_enabled` 默认关闭，保持旧版默认行为；旧配置的 `astrbot_auto_update` 会自动迁移为该开关。

## 配置说明

| 配置项 | 说明 |
| --- | --- |
| `plugin_updates` | 插件更新、定时方式、自动更新、白名单、黑名单和自定义源 |
| `framework_updates` | AstrBot 框架总开关、定时检查、自动更新和发布日志设置 |
| `notifications` | 管理员会话和更新汇报字段 |
| `network` | GitHub 代理与 API Token |
| `debug` | 测试模式将检查摘要写入插件数据目录的 `last_check.json`，不保存完整市场清单或下载链接 |

黑名单优先于白名单。如果需要持续跟踪某个插件的测试分支，请为该插件绑定自定义更新源。希望跳过检查和自动更新的插件可加入黑名单。

### 更新汇报

`notifications.update_report_fields` 默认勾选“插件名称”“插件 ID”和“版本变化”，用于 `检查插件更新` 以及定时检查通知中“发现 N 个插件需要更新”后的插件列表。可额外勾选仓库链接和作者；字段顺序固定，不随勾选顺序改变。

仓库链接来自本次实际命中的更新来源：插件市场使用对应市场条目的 `repo`，自定义 GitHub 更新源使用其绑定仓库地址；缺失的元数据会显示为“未知”，不会使用其他字段补充。

更新成功后发送的 CHANGELOG 不受 `notifications.update_report_fields` 影响。每个插件的日志始终以 `【插件名称】` 开头，随后显示版本范围。

### 测试更新通知

发送 `测试插件管理日志` 会在当前会话直接返回最多 5 个本机已加载插件的模拟更新检查汇报，并以合并转发形式返回各插件最近的 CHANGELOG 小节。`framework_updates.enabled` 开启时，还会附加 Dashboard 返回的最近一次 AstrBot 发布日志。该指令不检查、不下载也不更新任何插件。

框架日志与更新通知的合并转发节点最多 6000 字。部分管理员收不到合并转发时，仅向失败的会话补发有长度限制的普通文本。

## 自定义更新源

在配置页的 `custom_plugin_sources` 中新增条目：

1. 搜索并选择一个已安装插件。
2. 填写标准 GitHub 仓库地址，例如 `https://github.com/owner/repo`。
3. 选择更新通道。`branch` 使用默认或指定分支，`release` 跟踪 GitHub 最新正式 Release 对应的源码提交，`test` 跟踪名为 `test` 的分支。只有 `branch` 使用分支输入框。通道检查仍依据元数据版本号，同版本改动可手动重装。

检查会根据市场或远端元数据中的 `astrbot_version`、`requires_python`、`python_version` 核对当前环境。版本范围请使用如 `>=4.29,<5` 的写法。

更新计划还会依据 [AstrBot 插件依赖](https://docs.astrbot.app/dev/star/plugin-new.html) `dependencies` 检查当前启用和初始化的插件。例如目标要求 `team/lib: ">=2,<3"`，本机只加载了 1.x，就会阻止该项。依赖缺失、禁用、重复启用、循环及升级后不再满足其他运行中插件要求的情况也会提示。请先处理冲突，再重新检查；不会自动安装依赖插件或调整批量更新顺序。

每轮使用同一份已加载插件快照。市场未提供依赖时仍核对本机已知的反向约束，不会为了预览逐个下载 ZIP。旧框架可能缺少依赖信息，最终以 AstrBot 安装检查为准。此检查不解析 `requirements.txt`，也不能预测运行时错误。

### GitHub API 说明

自定义更新源检查会通过 GitHub API 查询仓库默认分支、commit 和远端 metadata。未填写 `network.github_token` 时使用匿名请求，频繁检查或多人共享同一出口 IP 时可能遇到 API 限流。

如遇到 GitHub API 限流，可按以下步骤获取 Token：

1. 登录 GitHub，进入头像菜单中的 **Settings → Developer settings → Personal access tokens → Fine-grained tokens**。
2. 点击 **Generate new token**，为 Token 设置合适的有效期，并只授予目标仓库所需的只读权限；不需要授予写入或管理仓库权限。
3. 创建后立即复制 Token，在插件配置的 `network.github_token` 中填写，然后重载插件。

Token 仅用于 GitHub API 请求认证，不会显示在运行日志中。请勿将 Token 提交到公开仓库、发到聊天消息或截图中；如发生泄露，应立即在 GitHub 中撤销并重新生成。

插件会读取远端 `metadata.yaml` 或 `metadata.yml` 的 `name`、`version`，与本地插件版本比较。发现新版本时会锁定检查时的 commit 下载，避免检查后仓库变化造成版本不一致。

同一插件只能绑定一个自定义源。绑定后自定义源优先于插件市场；配置无效或请求失败时只跳过该插件，不会回退到同名市场条目，也不会阻断其他插件检查。远端插件名必须与本地插件名一致；metadata 中填写了 `repo` 时，也必须与绑定仓库一致。

## 市场匹配规则

需要查询默认市场时，先访问 `cloud.astrbot.app`，失败后尝试 `api.soulter.top`。两者都不可用时报告市场请求失败，不使用过期的静态清单。已登记其他市场的插件只查询对应市场。

1. 自定义源优先。绑定错误或请求失败时不会转查市场。
2. 市场安装只查原市场。[Schema v1](https://docs.astrbot.app/dev/plugin-market/2026-11-25.html) 按 `author/name` 确认身份，兼容以插件名作根键的记录，不采用条目中额外填写的客户端 ID。已登记的身份或仓库冲突时停止，即便同仓同名也不跨作者替换。
3. 明确记录为仓库、Git 或 URL 安装的插件只查可核对的 GitHub 原仓库及分支；上传安装、未知方式或无法识别的仓库请先绑定。也可通过 AstrBot 将插件显式绑定到市场源。
4. 没有安装记录、仅有宿主推测信息，或旧式仓库记录仅保留一次性下载地址（无来源格式版本和安装时间）时，仍按插件元数据匹配默认市场。旧索引可按原 ID、仓库、作者、唯一名称等兼容匹配。找不到市场记录时可查元数据声明的 GitHub 仓库，不追踪上次重装使用的临时分支。此兼容处理不会改写安装记录。

仓库地址匹配支持大小写差异、`.git`、末尾斜杠、GitHub `tree/分支` 地址及常见 GitHub 代理 URL。GitHub 账号 `Zhalslar` 改名为 `Zhalstar` 后，旧仓库链接和旧市场 ID 仍可识别。

### 修复加载失败的插件

发送 `检查插件更新` 获取失败项的目录名，再发送 `修复插件 <插件目录名>`。手动修复按确认的原安装来源重新安装，保留仓库链接指定的分支，支持重新安装同一版本，并使用 AstrBot 原生的备份与恢复流程。批量或定时更新只处理确认有新版本的条目，并遵守配置的黑白名单。Dashboard 暂时不可用时，仍会检查已加载插件并提示本次无法读取完整列表。

## 常见问题

| 现象 | 排查方法 |
| --- | --- |
| 找不到「插件更新管理」入口 | 确认插件已加载，安装目录下有 `manager_page.py` 和完整的 `pages/maintenance/`，并从支持插件页面的 Dashboard 打开。直接双击 `index.html` 无法使用面板接口。 |
| 提示计划失效，或本地升级后目标版本消失 | 其他标签页重新检查、保存配置或重载插件会使旧计划失效。本地版本变化后，列表和日志也不再沿用旧目标。请重新检查，核对来源后再选择。 |
| 显示「部分来源本次未检查」或「无法读取 Dashboard 完整列表」 | 前者请核对对应市场或仓库的可达性；后者表示仅取得已加载插件，不能据此排除加载失败项。两者都不等于全部插件已是最新。 |
| 提示原市场条目不一致或自定义源失败 | 在「更新源」核对市场 ID、仓库、分支和通道。对比本地和目标版本的 `author/name`。若原作者确实更换身份，先保留备份并人工核实迁移方式，不要仅凭同名改选仓库。 |
| 提示「依赖待安装前确认」或「反向依赖」 | 前者表示信息不足；后者表示当前其他插件依赖此插件的特定版本。先核对其兼容范围，处理后重新检查。 |
| 框架有更新但无法确认目标 | 检查发布列表是否可用、是否有符合通道的有效标签。不要通过开启预发布选项来绕过正式版缺失。 |

## 更新日志

版本变更记录请查看 [CHANGELOG.md](CHANGELOG.md)。

## 注意事项

- 自动更新会修改插件文件。重要插件建议先备份。
- `network.github_proxy` 仅作为 GitHub 下载加速前缀。仅使用可信来源，避免将签名链接发往不可信代理。
- GitHub API 出现 `403 rate limit exceeded` 时，在配置页填写 `network.github_token` 后重载插件；Token 仅用于 GitHub API 请求，不会写入日志。
- 插件市场不可访问时会明确提示；已成功检查到的自定义源更新仍可继续执行。
- 插件版本无法比较或来源无法确认时，会跳过该插件并在结果中说明。
- 重启功能通过 AstrBot 本地 Dashboard 接口完成，不需要安装其他重启插件。
- 框架更新由 AstrBot 原生更新器执行；`更新astrbot` 会等待任务成功后再重启，等待超时则保留任务运行状态，不会强制重启。
- `framework_updates.send_changelog_to_admin` 开启且配置了管理员时，框架更新成功后会发送对应发布版本的日志。日志正文缺失不影响安装；发行列表不可用、无法确定目标版本时会停止安装。

## 致谢

重启功能参考并移植自 [Zhalstar](https://github.com/Zhalstar) 的
[`astrbot_plugin_restart`](https://github.com/Zhalstar/astrbot_plugin_restart) 项目。感谢原作者的开源贡献。

## 本地验证与发布

在含 `tests/` 的开发副本中运行，不要在机器人安装目录中测试。先按 `.github/workflows/verify.yml` 准备 Python 测试依赖；页面测试还需 Playwright 和已安装的 Chromium。以下命令分别检查更新来源、维护与页面操作、完整回归、静态规则和桌面/手机交互：

```sh
python -m pytest -q tests/test_update_sources.py tests/test_v282_regression.py tests/test_github_owner_rename.py
python -m pytest -q tests/test_dependency_checks.py tests/test_dashboard_client.py
python -m pytest -q tests/test_maintenance.py tests/test_page_extensions.py tests/test_operations.py
python -m pytest -q tests
ruff check --target-version py310 --select E4,E7,E9,F . .github/package.py
python tests/check_dashboard.py ./dist/screens
```

测试使用临时插件目录、模拟网络和模拟安装器。页面脚本使用本地模拟的 Dashboard 接口，检查 1440 和 390 像素宽度下的布局、筛选、勾选、依赖提示和托管模式的按钮状态；不能据此判断运行实例已加载新代码。

若本机另有 AstrBot 4.30.5 源码及其已装好依赖的 Python 环境，可从插件开发目录单独运行以下 PowerShell 命令。将路径替换为含 `astrbot/` 的框架根目录：

```powershell
$root = 'D:\AstrBot'
& "$root\venv\Scripts\python.exe" -I -B -X utf8 tests/check_astrbot.py "$root"
```

脚本从开发树复制运行文件到临时目录，设置独立的 `ASTRBOT_ROOT` 和 `data` 包，用真实插件管理器验证加载、接口注册、来源计划、依赖提示、框架选版和卸载。库存、发行列表、市场、持久化服务与消息接收器使用模拟数据，禁用自动安装、出站网络和子进程，不连接正在运行的 Dashboard。

`python .github/package.py dist` 从当前 Git 提交构建插件安装包并生成 SHA-256 校验文件，未提交的修改不会打包。安装包不含测试和 GitHub 工作流。

推送到 `test` 或 `main` 时，GitHub Actions 会验证 Python 3.10 和 3.13。发布前保持两个分支除 `tests/` 外的文件一致，`main` 不保留测试目录。只有在 `main` 手动运行 **Verify plugin** 并勾选 **publish**，工作流才会在验证通过后创建新标签和 GitHub Release。已有标签不会被覆盖。
