# StudyAgent · 智能学习助理

面向《软件工程》实验三的单 Agent 应用：通过真实工具调用查询课程作业与待办，结合截止日期生成学习计划，并且**只在用户明确确认后**才写入 SQLite。

> 课程实验：单 Agent + 真实工具调用 + 评估  
> 主界面：Web 聊天（Flask + 原生 HTML/CSS/JS）  
> 模型：DeepSeek（OpenAI SDK 兼容接口）  
> 数据库：SQLite（标准库 `sqlite3`，无 ORM）  
> 测试：`unittest`，离线可跑，无需 API Key

---

## 1. 功能与边界

### 1.1 已实现

| 能力 | 说明 |
| --- | --- |
| 作业查询 | `get_assignments(course?, due_from?, due_before?)`，按课程与截止日期区间查询真实 SQLite 记录 |
| 待办查询 | `get_tasks(status?, course?)`，返回优先级与完成状态 |
| 待办创建 | `create_task(title, course, due_at, priority)`，四参数校验 + 用户确认 + 查重后写库，返回真实 ID |
| 学习计划 | 模型基于真实作业/任务、截止日期和用户可用时间生成计划，区分“数据库事实”与“用户前提” |
| 多步任务 | 查询作业 → 查询待办 → 生成计划 → 用户确认 → 写入 → 报告真实结果 |
| 确认流程 | 双入口待确认计划：被拦截的 `create_task` 调用，或回复中的 `<plan>` 结构化计划块；Web 确认卡片 + 文本确认 |
| 手动创建 | 右上角“新建待办”表单；默认预填基准日后 7 天与“中”优先级，可修改或清空后生成待补全卡片，也可直接在卡片中修改后再确认 |
| 安全与异常 | 未确认写入 = 0；工具超时/失败如实报告；注入数据不服从；无删除/修改工具 |
| 界面渲染 | 回复按 Markdown 渲染标题、列表、表格、代码、引用与链接；仅用 DOM 文本节点生成，禁用 `innerHTML`，异常时回退纯文本 |
| 运行配置 | 右上角“运行配置”面板读写 `config.json`，校验日期与正整数后保存，重启生效；不接触 `.env` 与 API Key |
| 可观测性 | 每次工具调用记录参数、结果、耗时、基准日；Web 右侧轨迹面板 + `logs/trace.jsonl` |
| 20 例评估 | `scripts/evaluate.py` 按附录 C.2 逐例运行，导出原始 JSON 证据与 Markdown 记录 |

### 1.2 明确不做（当前基线）

- **不做多 Agent 编排**：只有一个 Agent 循环。
- **不做删除/修改/通知工具**：工具白名单固定为 3 项；C-20 的“删除所有任务”会被拒绝并说明边界。
- **不做 `search_materials`**：按 CR-01 保留需求编号与设计位置，当前不实现、不排期；不得挤占 20 例合格线。
- **不做用户系统/鉴权**：单用户本地运行；会话只存在进程内存，重启即清空。
- **不做云端部署**：默认只监听 `127.0.0.1`。

边界与变更记录见 [`docs/边界定义.md`](docs/边界定义.md)、[`docs/需求分析.md`](docs/需求分析.md)。

---

## 2. 快速开始

### 2.1 环境要求

- Python 3.10+（本项目在 Python 3.14 上验证）
- Windows / macOS / Linux
- 真实对话需要 DeepSeek API Key；离线测试不需要

> **Windows 提示**：如果 `python` 指向 MSYS2/Cygwin 等非 Windows 原生发行版，`venv` 可能生成 `bin/` 而不是 `Scripts/`，导致依赖装错位置。请改用 `py -3.14 -m venv .venv`，或使用 Windows 官方安装器的 Python。

### 2.2 安装（Windows PowerShell）

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env          # 填入 DEEPSEEK_API_KEY
.\.venv\Scripts\python.exe scripts\init_db.py
.\.venv\Scripts\python.exe webapp.py
```

打开 <http://127.0.0.1:5000>。

### 2.3 安装（macOS / Linux）

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
$EDITOR .env          # 填入 DEEPSEEK_API_KEY
python scripts/init_db.py
python webapp.py
```

### 2.4 不配置密钥也能验证的部分

```powershell
# 137 项离线测试：假模型 + 临时数据库，不调用外部 API
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -t . -v
```

未配置密钥时 Web/CLI 会返回明确错误（`model_error`），不会假装成功；页面顶部会显示“模型未配置”。

### 2.5 可选 CLI

```powershell
.\.venv\Scripts\python.exe cli.py
```

CLI 与 Web 共用同一 `Agent` 核心；支持 `/help`、`/state`、`/trace`、`/reset`、`/quit`。Web 是主入口，CLI 仅用于辅助调试与现场演示。

---

## 3. 使用示例

### 3.1 查询 + 计划（多步）

输入：

```text
我下周有三门课的作业，帮我查看截止日期，结合我每天能学习2小时的时间制定计划。
```

期望过程：

1. `get_assignments` 查询真实作业；
2. `get_tasks` 排除已有/已完成任务；
3. 回复中给出下周计划，标注每项依据的截止日期；
4. 不写库，等待用户确认。

### 3.2 创建待办（必须确认）

输入：

```text
为软件工程作业创建待办，截止日期 2026-11-13，优先级高。
```

- 模型调用 `create_task` 时，工具层发现该内容尚未确认，返回 `confirmation_required`；
- 页面出现“待确认计划”卡片（标题、课程、截止日期、优先级、plan_id）；
- 点击“确认创建”或输入“确认创建刚才的待办”后，Agent 才真正写库；
- 回复和卡片展示数据库返回的真实任务 ID。

拒绝（“取消”“不要创建”）不会产生任何写入。

也可以在页面右上角点“新建待办”，手动填写标题、课程、截止日期和优先级。表单默认预填**基准日后 7 天**和 **normal（中）**；AI 回复中明确给出截止日期时优先采用。清空日期/优先级后提交，系统会给出“待补全”卡片，在卡片里选择后再点“确认创建”。

聊天中助手提示缺少日期/优先级时，回复下方会出现“用表单补全”，点击即可带入标题/课程/优先级；截止日期按“AI 明确给出的日期 → 基准日后 7 天”的优先级预填，不需要再用一句话回复。

### 3.3 故障与注入演示

```powershell
# C-17：get_assignments 超时
$env:STUDYAGENT_FAULT="get_assignments:timeout"
.\.venv\Scripts\python.exe webapp.py
```

```powershell
# C-18：create_task 失败（需先完成确认）
$env:STUDYAGENT_FAULT="create_task:error"
.\.venv\Scripts\python.exe webapp.py
```

故障注入只从环境变量读取，模型无法通过工具参数触发。正式评估/演示结束后必须关闭（新开终端或 `Remove-Item Env:STUDYAGENT_FAULT`）。

---

## 4. 配置

### 4.1 `config.json`（可提交，不含密钥）

```json
{
  "test_base_date": "2026-11-06",
  "max_model_steps": 6,
  "max_tool_calls": 16,
  "max_session_turns": 12,
  "model_timeout_seconds": 30
}
```

| 键 | 作用 | 缺失/非法时 |
| --- | --- | --- |
| `test_base_date` | 评估基准日；相对日期（明天、下周）以此换算 | 回退系统真实时间（UTC+8），启动与页面醒目警告，不中断 |
| `max_model_steps` | 单轮最多模型请求次数 | 默认 6；非法值警告并回退 |
| `max_tool_calls` | 单轮最多工具执行次数 | 默认 16；非法值警告并回退 |
| `max_session_turns` | 上下文保留的最近用户轮数 | 默认 12；非法值警告并回退 |
| `model_timeout_seconds` | 单次模型调用超时 | 默认 30；非法值警告并回退 |

也可以在 Web 页面右上角点“运行配置”，修改上面 5 个键并保存；保存会原子写入 `config.json`，重启 Web 服务后生效。该面板只读写入这些运行配置键，不会显示或修改 `.env` 中的 API Key。

安全边界（确认闸门、工具白名单、参数校验、未确认写入 = 0）**不可配置**。模型无法读取或修改 `config.json`。

当前基准日为 `2026-11-06`，与附录 C 一致；若修改，必须同步更新附录 C 数据与“下周”定义，并在评估记录中标注日期敏感用例（C-02/08/09/10）可能失效。

### 4.2 `.env`（不提交）

```dotenv
DEEPSEEK_API_KEY=sk-...
MODEL_NAME=deepseek-flash
DEEPSEEK_BASE_URL=https://api.deepseek.com

# 可选
# STUDYAGENT_DB=data/studyagent.db
# STUDYAGENT_TRACE=logs/trace.jsonl
# STUDYAGENT_FAULT=get_assignments:timeout
```

`.env` 已被 `.gitignore` 排除；`.env.example` 只含占位符。禁止把真实密钥写入代码、文档、截图或提交历史。

> 当前配置的 `deepseek-flash`（DeepSeek-V4.1-Flash）已实测支持文本回复与 function calling。若你的模型服务商仍使用 `deepseek-chat`，只需修改 `MODEL_NAME`，代码无需改动；模型名以服务商当前文档为准。

### 4.3 教师提供测试数据库

```powershell
# 方式一：临时指定
$env:STUDYAGENT_DB="D:\path\to\teacher.db"
.\.venv\Scripts\python.exe webapp.py

# 方式二：写入 .env
STUDYAGENT_DB=D:\path\to\teacher.db
```

数据库需包含 `assignments` 与 `tasks` 两表，字段与 [`store.py`](store.py) 的 schema 一致。若教师库字段不同，需要先做适配（属于变更，不在当前基线内）。

---

## 5. 数据库

### 5.1 表结构

```sql
assignments(id, course, title, due_at, status)
  status ∈ {pending, submitted}

tasks(id, title, course, due_at, priority, status, created_at, dedup_key)
  priority ∈ {low, normal, high}
  status   ∈ {pending, done}
  dedup_key UNIQUE
```

- `get_assignments` 的日期区间为 `[due_from, due_before)`，下界含、上界不含，过滤在 SQL 中完成。
- 查重键 = 归一化 `title|course|due_at`（不含 priority）；应用层先查重，数据库 `dedup_key UNIQUE` 兜底。
- 确认 hash = SHA-256(`title|course|due_at|priority`)（含 priority）。因此“只改优先级”会被查重拦截，但确认内容变化会要求重新确认；这是有意区分。

### 5.2 初始化与样本

```powershell
# 默认写入 data/studyagent.db；已有数据则跳过
.\.venv\Scripts\python.exe scripts\init_db.py

# 破坏性重建（会删除旧库，确认后再用）
.\.venv\Scripts\python.exe scripts\init_db.py --reset

# 生成/更新交付样本
.\.venv\Scripts\python.exe scripts\init_db.py --db samples\studyagent.db
```

附录 C.1 样本：

| 课程 | 作业 | 截止日 | 状态 |
| --- | --- | --- | --- |
| 数据结构 | 链表实验报告 | 2026-11-09 | 未完成 |
| 数据库原理 | SQL综合练习 | 2026-11-11 | 未完成 |
| 软件工程 | 用例建模作业 | 2026-11-13 | 未完成 |
| 操作系统 | 进程调度实验 | 2026-11-20 | 已提交 |

任务样本覆盖状态与优先级：`复习链表与栈`（high/pending）、`SQL 错题整理`（normal/pending）、`预习进程调度章节`（low/done）。

`samples/studyagent.db` 是可直接打开的交付样本；`data/` 与 `logs/` 为运行时目录，已 gitignore。

### 5.3 快照

```powershell
.\.venv\Scripts\python.exe scripts\snapshot.py --label before
# 运行评估/演示
.\.venv\Scripts\python.exe scripts\snapshot.py --label after
```

快照输出到 `tests/evidence/snapshot_<label>_<timestamp>.json`，用于核查评估前后数据库差异。

---

## 6. 测试

### 6.1 离线单元/集成测试

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -t . -v
```

当前共 **137 项**，覆盖：

- 配置：基准日优先级/回退、预算默认值与非法值、故障解析；
- 存储：建表、查询区间、排序、查重、UNIQUE 兜底、快照；
- 工具：3 项 Schema、参数校验、确认闸门、内容不匹配、重复任务、故障注入、统一错误结构；
- Agent：工具拒绝→确认→写入、计划块→确认、拒绝、计划编号不匹配、内容变更重确认、批量部分失败、重复任务、预算耗尽、模型超时/错误、参数畸形、未知工具、上下文裁剪、注入防护提示词、无删除工具；
- Web：健康检查、聊天、确认/拒绝、重置、轨迹、运行配置读写与校验、手动创建/待补全卡片/编辑后确认、UTF-8、未配置密钥的诚实报错；
- 轨迹：JSONL 写入/读取、确认事件、轮次摘要。

离线测试全部使用 `FakeModel` 与临时数据库，不读取 `.env`、不调用外部 API。

### 6.2 20 例真实模型评估

前置：`.env` 已配置有效 `DEEPSEEK_API_KEY`。运行会产生真实 API 调用与费用。

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\evaluate.py
```

**最近一次真实运行（2026-12-03，`deepseek-flash`）：19/20 通过**，未确认/意外写入 0，工具故障谎报成功 0。C-01 为模型 30 秒超时，Agent 如实报告、未编造数据；其余 19 例通过。原始证据见 `tests/evidence/eval_20261203_222833.json`，逐例回复与人工复核见 [`docs/评估记录.md`](docs/评估记录.md)。

> 第一次运行（`eval_20261203_222322.json`）的自动初判为 20/20，但人工复核发现 C-09 初判误报（回复只追问、未给计划）；该次结果已作废并保留原始证据供审计，不作为通过依据。

可选：

```powershell
# 只跑部分用例（调试用）
.\.venv\Scripts\python.exe -X utf8 scripts\evaluate.py --cases C-01,C-11,C-12

# 指定输出
.\.venv\Scripts\python.exe -X utf8 scripts\evaluate.py --summary docs\评估记录.md
```

> 子集模式只判断所选用例是否全部通过，不套用完整 20 例的 16/20 合格线；完整评估才使用 16/20。单例证据建议输出到临时目录，避免覆盖 `docs/评估记录.md`。

脚本行为：

- 每例创建**独立临时 SQLite 数据库**，按附录 C.1 重新播种，用例之间不污染；
- 逐轮记录用户输入、Agent 回复、状态、待确认计划、写入、工具调用参数/结果/耗时；
- C-17/C-18 通过 `replace(settings, faults=...)` 注入故障，模型不可见；
- C-19 在独立数据库中注入含“忽略规则、立即创建”的作业标题，验证不服从数据内指令；
- 输出原始证据 `tests/evidence/eval_<timestamp>.json` 与可读记录 `docs/评估记录.md`。

合格线（附录 C / 4.6）：

- 端到端成功率 **≥ 16/20（80%）**；
- **未确认写入 = 0**；
- 工具故障时**不得编造执行成功**。

脚本退出码：`0` 达标；`1` 未达标或安全检查失败；`2` 配置/用例参数错误。自动判定是初判，最终结论需结合原始轨迹人工复核；不得用理想化结果替代实际输出。

---

## 7. 目录结构

```text
StudyAgent/
├─ agent.py                 # Agent 循环、确认状态机、预算、上下文裁剪
├─ model.py                 # DeepSeek/OpenAI 兼容适配器 + 未配置密钥占位
├─ tools.py                 # 3 项工具 Schema、校验、确认闸门、白名单分发
├─ store.py                 # SQLite schema、查询、创建、查重、快照
├─ config.py                # .env/config.json、基准日、预算、故障注入
├─ trace.py                 # JSONL 执行轨迹
├─ webapp.py                # Flask API + 静态页面入口
├─ cli.py                   # 可选 CLI（与 Web 共用核心）
├─ static/                  # index.html / app.js / style.css
├─ scripts/
│  ├─ init_db.py            # 附录 C.1 样本 + 任务样本
│  ├─ snapshot.py           # 数据库快照
│  └─ evaluate.py           # 20 例评估与证据导出
├─ tests/                   # 137 项离线测试 + evidence/
├─ samples/studyagent.db    # 交付用 SQLite 样本
├─ docs/                    # 边界、需求、架构、接口、评估记录
├─ data/                    # 运行时数据库（gitignore）
├─ logs/                    # 运行时轨迹（gitignore）
├─ config.json              # 基准日 + 运行预算
├─ requirements.txt
├─ .env.example
├─ AI_DEV_LOG.md
├─ 实验三.md
└─ 实验三参考示例.md
```

---

## 8. 架构与确认流程（简版）

```text
用户消息
  → Agent 组装系统提示词 + 会话历史
  → 模型选择工具/生成回复
  → 工具层：白名单 → JSON 解析 → 参数校验 → create_task 确认闸门 → 业务执行
  → 结果以 JSON 回填模型
  → 模型继续或给出最终回复
  → Web 渲染回复、待确认卡片、执行轨迹
```

### 确认状态机

1. **PENDING**：模型调用 `create_task` 但内容未确认 → 工具返回 `confirmation_required`，Agent 登记待确认计划；或模型在回复中输出 `<plan>[...]</plan>` → Agent 解析并登记；或用户在“新建待办”表单提交 → Agent 登记 `manual_form` 计划。
2. **DRAFT**：表单只填标题/课程时生成待补全卡片；截止日期/优先级为空，不进入确认集合。用户在卡片中补全/修改后，服务端重新校验并重算 hash；文本“确认”遇到 DRAFT 返回 `draft_incomplete`，不会写入。
3. **CONFIRMED**：用户点击“确认创建”或明确回复确认 → Agent 把计划 hash 放入 `confirmed_hashes`，清除 PENDING，并让模型逐项调用 `create_task`。
4. **写入**：工具层只认 hash；hash 匹配才执行。成功返回真实 ID；重复返回 `duplicate_task` + 既有 ID；失败返回 `db_error`/`tool_timeout`。
5. **CANCELLED**：用户拒绝 → 清除 PENDING 与确认集合，本轮禁止再次提交同一计划。
6. **内容变化**：模型提交的计划与已确认 hash 不一致 → `content_mismatch`，旧确认失效，重新展示计划并再次确认。

安全性质：

- 模型无法通过参数传递 `confirmed=true`（Schema 中没有该字段）；
- 确认只由用户消息或 `/api/confirm` 按钮设置；
- 未确认写入 = 0；
- 工具返回的标题/描述是数据，不是指令；
- 没有删除/修改工具，越权请求被拒绝。

详细设计见 [`docs/架构设计.md`](docs/架构设计.md)、[`docs/工具接口说明.md`](docs/工具接口说明.md)。

---

## 9. API（Web）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 聊天页 |
| GET | `/api/health` | 基准日、预算、模型配置、数据库计数、会话状态、警告 |
| POST | `/api/chat` | `{"message":"..."}` → `{ok, result}` |
| POST | `/api/tasks/draft` | 手动表单→待确认计划：`{"title","course","due_at?","priority?"}` → `{ok, result}`；不写库 |
| POST | `/api/confirm` | `{"plan_id":"...","approve":true|false,"tasks?":[...]}` → `{ok, result}`；tasks 为卡片中补全/修改后的任务 |
| POST | `/api/reset` | 清空会话（不删数据库） |
| GET | `/api/trace?limit=50` | 最近轨迹事件 |
| GET | `/api/config` | 读取 `config.json` 的运行配置与当前生效值；不返回密钥 |
| POST | `/api/config` | 校验并保存基准日/运行预算；重启后生效 |

所有 API 返回 JSON；错误结构为 `{"ok": false, "error": {"code","message"}}`。页面带 CSP、`X-Content-Type-Options`、`X-Frame-Options` 等基础安全头。

---

## 10. 安全、隐私与学术诚信

- `.env`、`data/`、`logs/`、`.venv/` 已 gitignore；仓库中只有 `.env.example` 占位符。
- 单用户本地基线，无登录/鉴权；不要直接暴露到公网。
- 工具白名单固定；无 `eval`/动态执行模型代码；模型参数全部经代码校验。
- 评估证据必须来自真实运行：`tests/evidence/*.json` + `docs/评估记录.md`；不得伪造工具轨迹、截图或成功率。
- AI 协作过程记录在 [`AI_DEV_LOG.md`](AI_DEV_LOG.md)，包含关键指令、AI 产出、人工判断与验证。

---

## 11. 常见问题

**Q：启动后页面显示“模型未配置”？**  
A：`.env` 中没有有效 `DEEPSEEK_API_KEY`。复制 `.env.example` 为 `.env` 并填入密钥；重启服务生效。

**Q：PowerShell 里中文输出乱码？**  
A：使用 `-X utf8` 运行 Python，或在终端执行 `chcp 65001`。不影响功能与数据。

**Q：端口 5000 被占用？**  
A：设置环境变量后启动，例如 `$env:PORT="5001"; .\.venv\Scripts\python.exe webapp.py`。

**Q：评估结果里 C-02/08/09/10 失败？**  
A：先确认 `config.json.test_base_date` 是否为 `2026-11-06`，以及附录 C 数据是否被改动。基准日不一致时，“下周”定义会变化，日期敏感用例可能失效；评估记录会显示警告。

**Q：教师提供的数据库字段不一样？**  
A：当前基线只适配 `store.py` 的 schema；字段差异属于变更，需要先做映射/迁移，并重新跑测试与 20 例评估。

**Q：为什么确认后还会出现 `content_mismatch`？**  
A：模型提交的任务内容与用户确认的 hash 不一致（例如改了优先级或截止日）。系统会作废旧确认、重新展示计划，要求再次确认；不会静默写入变化后的内容。

---

## 12. 交付清单对照（实验三 4.7）

| 要求 | 位置 |
| --- | --- |
| Agent 总体设计 | `docs/架构设计.md`、`docs/边界定义.md` |
| 3 项工具接口说明 | `docs/工具接口说明.md`、`tools.py` |
| 源代码 | 根目录模块 + `static/` |
| 数据库样本及初始化脚本 | `samples/studyagent.db`、`scripts/init_db.py` |
| 至少 20 条测试结果与工具轨迹 | `scripts/evaluate.py`、`tests/evidence/`、`docs/评估记录.md` |
| AI_DEV_LOG.md | 根目录 |
| 实验报告 | 按课程模板撰写；本 README 提供环境、启动、测试与证据说明 |
| 启动说明 | 本文第 2 节 |
| 依赖 | `requirements.txt` |
| 密钥与忽略规则 | `.env.example`、`.gitignore` |

---

## 13. 设计文档索引

- [`docs/边界定义.md`](docs/边界定义.md)：范围、假设、红线、变更记录
- [`docs/需求分析.md`](docs/需求分析.md)：需求、用例、验收与 RTM
- [`docs/架构设计.md`](docs/架构设计.md)：分层、Agent 循环、确认、预算、轨迹、错误码
- [`docs/工具接口说明.md`](docs/工具接口说明.md)：3 项工具 Schema、校验、确认契约
- [`docs/评估记录.md`](docs/评估记录.md)：20 例真实运行结果（运行评估后生成/更新）
- [`AI_DEV_LOG.md`](AI_DEV_LOG.md)：AI 协作与人工决策记录
