# freehand-less-context-buttons —— 手动折叠 / 隐藏消息（Freehand 0.2.2）

> Upstream feature request: [microsoft/FreeHand#1396](https://github.com/microsoft/FreeHand/issues/1396)（已提交，OPEN）

把 DSH 里的「折叠 / 隐藏对话消息」做成 Freehand 的原生界面与后端功能：**逐条折叠只影响显示，隐藏则把消息从模型读取的 transcript 中移出并可随时恢复**，同时提供批量管理面板。

> 本补丁基于 **Freehand 0.2.2 + conversation-recall 补丁**（仅 7 个文件，不改 recall 逻辑）。
> 核对日期：2026-12-31。

## 一、官方 Freehand 有没有这个功能？

官方仓库：[microsoft/FreeHand](https://github.com/microsoft/FreeHand)（当前 main，最新 release 为 [v0.2.2 / 2026-12-30](https://github.com/microsoft/FreeHand/releases/tag/v0.2.2)）。仓库中没有独立的 roadmap 文件，GitHub milestones 也为空，所以下面的判断以官方功能文档和最新 release 为准：

| 官方现有能力 | 它实际做什么 | 是不是逐条手动折叠/隐藏 |
|---|---|---|
| 模型自己编辑 transcript | 官方 [usage.md](https://github.com/microsoft/FreeHand/blob/main/docs/usage.md)：“**By default, the model decides what to keep by editing its own transcript.**” 并由 `context_edit` 记录 | 否，决定权在模型 |
| 终端 `/context` | “open the model's editable transcript in `$EDITOR`”，直接改 `transcript.json` | 是手改 JSON，不是消息级 UI |
| Web/桌面 “Look inside the model's context” | 只读列出 transcript 条目和 token 占比；“**It is for looking; nothing there changes it.**” | 否，只读 |
| 对话里的 “Worked for …” 折叠 | 把一轮的命令/思考折成一行，属于显示层 | 否，不改变模型上下文，也不是按消息操作 |
| `show_thinking` / Going back（rewind） | 隐藏思考显示 / 回退整轮 | 否 |
| Settings → Context 自动 compaction | 固定阈值滚动摘要 | 否，自动且整段摘要 |

同一份官方文档还明确写着：

> **Not there:** editing the transcript by hand (`/context` in the terminal opens it in your editor).

**结论：官方目前没有等价的「手动折叠/隐藏（移出模型上下文）单条消息 + 恢复」功能。** 这正好补上细粒度上下文管理的缺口。

## 二、本补丁新增的能力

### 1. 消息上的操作

- 每条**用户消息**：悬停后，在原有 copy / rewind 旁多出 **折叠**（只影响显示）和 **隐藏**（移出模型上下文）两个按钮。
- 每轮的**最终回复**：底部操作栏同样多出这两个按钮。
- **折叠**：消息变成一条紧凑占位条（显示预览），点击占位条或再次点按钮即可展开。**不修改 transcript**。
- **隐藏**：消息从对话视图中消失，并从模型读取的 `transcript.json` 中替换为同角色占位符；原文归档在本机，可在管理面板里点「恢复」。
- 隐藏前有确认对话框，明确说明将要发生什么。

### 2. 对话管理面板

入口（三选一）：

- 顶栏的折叠图标按钮（悬停显示“消息管理：折叠或隐藏消息”）
- 会话菜单 `…` →「消息管理：折叠或隐藏」
- 输入框输入 `/prune`

面板内容：

- 统计：消息数 / 仍在上下文 / 已折叠 / 已隐藏 / 不在上下文
- 消息列表：角色、用户消息序号或助手轮次、预览、状态标签（已折叠 / 已隐藏 / 不在上下文）
- 逐条：折叠/展开、隐藏/恢复
- 批量：全选、清空、折叠所选、展开所选、隐藏所选、恢复所选
- 顶部：展开全部、刷新

### 3. 状态与 API

| 接口 | 说明 |
|---|---|
| `GET /api/sessions/<id>/pruner` | 返回该会话的 pruner 状态 |
| `POST /api/sessions/<id>/pruner` | `{"action": "collapse"\|"expand"\|"hide"\|"restore", "keys": ["user:0", "assistant:3"]}` |
| `GET /api/sessions/<id>?history=recent` | 响应额外带 `pruner` 字段 |
| SSE `hello` / `pruner` 事件 | 页面加载 / 其他标签页修改 / turn 结束后同步；`external` 事件也带 `pruner` |

状态文件：

```
$FREEHAND_HOME/storages/less-context-buttons/sessions/<session-id>.v1.json
```

其中 `originals` 保存隐藏前的原始 transcript item；`hidden` / `excluded` / `collapsed` 分别是页面可见性、是否仍在模型上下文、折叠状态。状态只影响当前机器，不随会话同步/导出。

旧版目录 `storages/conversation-pruner/` 在新路径不存在时仍会被读取，之后保存写入 `storages/less-context-buttons/`，避免改名丢失已有归档。

### 4. 关键行为

- **隐藏 = 占位符替换**：`transcript.json` 中该条目的 `content` 变为 `[hidden by user: user:<n>]` 或 `[hidden by user: assistant:<turn>]`，保留原 `role` 和 item 结构；推理字段（`reasoning_content`、Anthropic `thinking` 等）一并移除。随后调用 Freehand 自己的 `Agent.load_transcript_if_edited(when="between turns")`，所以下一次请求立即使用新上下文，并产生原生 `context_edit` 审计记录。
- **journal 不改**：`log/journal.jsonl` 里的对话历史、`/context`、导出、recall 索引仍保留原文；只有模型读取的 transcript 变了。因此“隐藏”不是删除，历史仍可查。
- **可恢复**：恢复时在 transcript 中按 key 找到占位符，把归档的原始 item 放回原位；若占位符已被 compaction / 模型删改，则只把消息重新显示出来并标记“不在模型上下文”，不会凭空插回（原文仍在归档中）。
- **分支继承**：从会话「Branch in new chat」时，被分支保留的隐藏消息的状态与归档一起带入新会话，在新分支里仍保持隐藏且可恢复；被分支切掉的消息状态不会带过去。
- **首个用户消息的 `<context>` 保留**：Freehand 注入的 environment / skills 前缀是 harness 上下文，不属于用户正文；隐藏用户正文时该前缀保留。
- **忙碌保护**：本窗口正在跑、正在停止，或另一个 Freehand 窗口/终端占用该会话时，拒绝修改并返回可读提示。
- **手改 transcript 不覆盖**：每次 pruner 动作前先 `load_transcript_if_edited`，把用户手改的 `transcript.json` 接管进来，再做 pruner 修改。
- **原子与回滚**：先把归档/状态写入，再原子写 transcript；transcript 写入失败则回滚状态。
- **SSE 多标签同步**：按 action 后广播 `{"type":"pruner","state":…}`，其他标签页立即更新视图。
- **provider 兼容**：占位符保持原 item 形状，覆盖 OpenAI Chat（字符串 content）、OpenAI Responses（`message` + `input_text/output_text`）、Anthropic（content blocks，含 `thinking`）。本机实际使用 Kimi（`openai-chat`）已实测。

## 三、应用与重启

### uv CLI 安装（已打 recall 补丁）

```powershell
cd <本仓库根目录>
powershell -NoProfile -ExecutionPolicy Bypass -File .\apply.ps1 `
  -Target "$env:APPDATA\uv\tools\freehand-ai\Lib\site-packages\freehand"
```

（Windows 默认执行策略可能禁止直接运行未签名 `.ps1`；`-ExecutionPolicy Bypass` 只对这一次生效。）

桌面版如果已由之前的 recall 补丁改为指向 `~/.local/bin/freehand.exe` 启动器，会自动使用这个 uv 包；无需再改桌面 exe。

重启后台 Web 服务（会热替换空闲的旧 build；有运行中的回合时不会打断）：

```powershell
freehand web --background --json
```

然后刷新浏览器页面，或退出并重新打开桌面版。

> 注意：本补丁只替换 `less_context_buttons.py`、`control.py`、`server.py`、`web/app.js`、`web/index.html`、`web/app.css`、`web/i18n.js`。
> `server.py` / `app.js` 等文件同时包含 recall 补丁的改动，因此干净安装上需要先打 conversation-recall 补丁；`recall.py` 和 locale 文件不包含在这 7 个差异文件中。

### 上游源码检出

```powershell
git clone https://github.com/microsoft/FreeHand.git
cd FreeHand
# 先确认 src/freehand/recall.py 存在（recall 补丁），再：
powershell -NoProfile -ExecutionPolicy Bypass -File `
  ..\freehand-less-context-buttons\apply.ps1 -Target (Resolve-Path .\src\freehand)
```

## 四、测试

```powershell
python -m unittest discover -s tests -v
```

（在本仓库根目录运行。）

当前 20 项 `unittest` 全部通过，覆盖：

- 状态文件默认值、损坏/外来状态归一化、归档持久化、旧状态目录回退读取
- 会话事件 → 可见消息（每轮只取最终回复）、顺序对齐（重复文字「继续」不会串位）
- 隐藏：占位替换、原文归档、推理字段移除、`<context>` 前缀保留、tool_calls 目标拒绝、整批全有或全无
- 恢复：原位还原；占位符消失时降级为“仅重新显示且仍不在上下文”
- 折叠/展开为纯显示；折叠后隐藏会清掉折叠标记
- compaction 后自动识别“不在上下文”
- 分支（branch）只继承被保留消息的隐藏/归档状态
- Responses / Anthropic item 形状

另外做了本机隔离服务的实际浏览器验收（临时 `FREEHAND_HOME` + 复制的会话，不碰真实会话）：折叠占位条、隐藏后视图消失、管理抽屉统计、批量全选/折叠/隐藏/恢复、逐条恢复、页面刷新持久化、服务重启持久化、`/prune` 命令、隐藏后原文归档与 transcript.json 占位检查、占位符被删后的降级提示。

## 五、已知边界

- 管理粒度是**用户消息**和**每轮最终助手回复**。一轮中间的进度旁白、命令、思考、工具调用/结果本来就被 Freehand 折进 “Worked for …”，不在逐条管理范围内。
- 如果某轮最终回复仍带 `tool_calls`（例如用户打断在工具调用中间），**隐藏会被拒绝**并提示原因（避免留下孤立的 tool result 让 API 拒绝），**折叠仍可用**。
- 排队/steer 消息（`queued: true`）不单独列出。
- 隐藏只替换可见回复本身；OpenAI Responses 中独立的 `reasoning` item 不会被一起删除（其可见回答文本已移除）。
- 归档不会自动过期；`$FREEHAND_HOME/storages/less-context-buttons/` 中保存有原文，注意隐私，不需要时可手动清理。
- 未包含 DSH 插件中的 AI 主题分组/标签；本次复刻的是手动折叠/隐藏、批量管理、归档与恢复。
