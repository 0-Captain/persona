# 助手（「Persona」tab，原「对话」）

「Persona」tab 的 Persona 是 hub 所在机器上 `~/.persona/assistant` 里**无头运行**的 Claude Code（`claude -p` + stream-json，见
`docs/claude-integration.md`「无头助手」）；启动器跑的是 Codex 时换成 `codex app-server`（下面「Codex」一节）；选的是能当助手的 Agent 运行时的启动器（DSH）时，由那个运行时跑（下面「Agent 运行时（DSH）」一节）。这篇讲它能做什么、怎么做到的，以及 2026-10-26 那次能力升级背后的取舍。

## 2026-10-26 之前它为什么弱（从真实对话记录里看到的）

- **确认机制是坏的**：CLAUDE.md 让它用 AskUserQuestion 确认，但 `-p` 模式下这个工具直接报
  `No such tool available: AskUserQuestion … nobody in this session can answer it`，PreToolUse hook 根本没机会触发。
- **大部分时间在找数据**：一段对话 33 次 `cd`/`ls`；飞书靠 `docker inspect` 抠 token；看 Agent 要 ssh 上去解析 `herdr agent list`。
  hub 手里本来就有这些数据。
- **慢**：一轮 36–136 秒，ssh 命令多次超时（exit 124 / 137）；每段对话冷启动 claude，Persona 工具还要先 ToolSearch。
- **只会被动回答**，开场时也不知道时间、谁在等他、有多少未读。

## 现在的结构

| 能力 | 实现 |
| --- | --- |
| 在手机上问 | MCP `ask_user` → hub 建一个 `question` 交互（`tool_name: ask_user`，session 就是这段对话）→ App 里原有的提问卡片 + 推送（标题「Persona 在问你」）→ 答案作为工具结果返回 |
| 推送 | `notify_user` → APNs（App 关着也到），点开就是这段对话；同一轮结束时不再重复推「完成」；打开了飞书机器人的「推送也发到飞书」时也发一份到飞书（`docs/bots.md`） |
| 在飞书里聊 | 私聊飞书机器人 = 在主对话里说话，回答发回飞书，提问 / 批准在飞书里点卡片（`docs/bots.md`） |
| 自己定时回来 | `schedule_followup`（`at` 一次；`every: "30m"` 按间隔重复）/ `list_followups` / `cancel_followup`；到点 hub 把 prompt（以「⏰」开头）发进原对话（`assistant.send` 会 `--resume`），失败就新开一段 |
| 定时任务 | 一张表（下面「定时任务」一节），默认「早报」工作日 09:00 开、「晚间回顾」工作日 21:30 关；跑完照常推「完成」。对话里说「每天 / 每周几 X 点…」时助手用 `schedule_routine` 建（App 里标「Persona 建的」），`delete_routine` 删 |
| 运行记录 | 每次运行（成功开起对话 / 没跑起来 / 停机错过而跳过）记进 settings `assistant.runs`（最近 200 条），`GET /api/v1/assistant/runs[?ref=]`；定时任务带上次状态 `last_status` |
| 到点 | 调度按下一个到期时间设定时器（最长睡 30 秒，列表一改就重算），不再是 20 秒轮询；hub 停机期间错过的跟进回来后照跑一次，提示词里写明晚了多久 |
| 后台任务 / Monitor | 助手可以用 Bash 的 `run_in_background` 和 Monitor 盯事件，然后结束这一轮；命令跑完 / 事件来时 claude 自己开新一轮（node 把它当成工作中，跑完照常推送）。node 从 stream-json 的 `system/background_tasks_changed` 知道还有哪些在跑：有任务时不回收进程（最长 12 小时），任务列表记在 `node_sessions.tasks`；personad 重启（部署）会把它们连同进程一起杀掉，node 起来后给这些对话发一条说明，让助手决定要不要重开 |
| 不用批准的工具 | 助手进程带 `--allowedTools mcp__jarvis`：Persona 自己的工具（notify_user、schedule_followup、agents_list、kb_*…）不再每次在手机上要批准；会替用户出面的（mail_send、手机写操作）hub 自己先问，飞书写操作由 Bash 闸门先问（见下「飞书：Open Lark skill」）。其他 Bash / Monitor 仍按会话的权限模式 |
| Agents | `agents_list` / `agent_read` / `agent_send` / `agent_start`：直接用 hub 的会话状态（`decorated`）和 node 的 `session.items` / `session.send` / `session.start`，不走 ssh |
| 代答提问 | `interaction_answer`：主人说「帮我回那个问题，选 A」时，助手替他把别的 Agent 的**提问类**交互答掉。只认 `kind: question` 且不是助手自己的对话——`permission` / `plan` / `screen` 一律拒绝并说明只有主人能在 App 里答（批准类不代答是硬边界）。答案逐题核对：每题都要答、键必须是题目原文、选项必须在列表里、单选只能一个，多选按 App 的格式拼成 `A, B`；自由文本拒收（那要在 App 里答，或用 `agent_send`）。过期、已答、已忽略、已取消、不存在各自给出对应错误（后四种查交互历史）。`Resolution.AnsweredBy = "assistant"` 随交互历史（`GET /api/v1/interactions/history`）和 `interaction_resolved` 广播带出去，App 据此标「Jarvis 代答」。`agents_list` 的「等你」行带上 `interaction_id` 和每道题的选项，助手不必再查一次（工具在助手那边，经 `app.tool` 交给 hub 的交互队列答：`hub/interaction_answer.go` `toolInteractionAnswer`，测试 `hub/interaction_answer_test.go`） |
| 派发任务 | `task_plan`：把要 Agent 干的活交给用户，一个任务一个待办（`origin` = 这段对话）；只读的、用户记住过的直接开，其余在对话里成计划卡等用户「开始」，不阻塞这一轮。任务的进展在实时快照的「从对话开的任务」里，完成回执、答过的问题、直接对任务说的话进对话动态（[unified-entry.md](unified-entry.md)，`assistant/tasks.go`） |
| Telegram | 装了 Telegram 扩展（私有扩展市场，#1704）才有：只读 MCP `telegram_chats` / `telegram_messages` / `telegram_search`；更灵活的读和写用扩展带的 telegram skill（Bash 里 `tg …`，即 `personad tool --cli telegram`，经 hub，写操作手机上确认），`tg` 只在 Telegram 登录着时在 PATH 上（`docs/connector-protocol.md`「命令行」） |
| 飞书 | 主要用 Open Lark 自带的 open-lark skill（Bash 里 `ol METHOD PATH [JSON]`，读写都能做），见下「飞书：Open Lark skill」；高频结构化的查询仍有 MCP `lark_chats` / `lark_messages` / `lark_search`（hub 的 Open Lark 客户端）。原来的 `lark_api`（只读）和 `lark_send` 去掉了，和 skill 重复 |
| 操作 Persona 自己 | `jarvis_settings`（先 `list`）：读写分拣规则（全局的 `inbox.rules`，和设置里声明了 `triage_rules` 的插件来源各自的 `inbox.rules.<插件>`，有就代替全局的）、AI 分身规则、关于我、默认启动器、「主对话派的任务只在主对话里通知」（`assistant.main_tasks_quiet`）、各台机器屏蔽的 Claude 配置目录（`agents.blocked_claude_dirs`），以及添加 / 删除邮箱。修改先弹手机确认卡片；加邮箱的密码 / 授权码在手机卡片里填，不经过模型，也不进对话或交互历史。批准后 hub 测试 IMAP / SMTP，都通才加密保存。Gmail 只能在 App 里用 Google 账号登录；启动器写进统一模型配置，保留已有模型和思考等级 |
| 实时快照 | 每条发给助手的消息开头一个 `<jarvis-context>` 块（不进系统提示，见下面「实时快照和前缀缓存」）：时间（手机时区）、在线电脑、需要你 / 完成未看 / 工作中的 Agent、飞书未读和 @我、今天接下来的飞书会议、已安排的跟进。只带和这段对话上一份比变了的部分（时间每次都带）。hub 每个来源 3 秒超时，45 秒内复用上次读的，消息最多等 1.5 秒新的 |
| 更快 | App 显示新对话页时 `POST /api/v1/assistant/warm`，node 先起一个备用进程（`spare`，10 分钟内有效）；新对话直接用它。助手进程带 `ENABLE_TOOL_SEARCH=false`，Persona 工具不再延迟加载 |
| 记忆 | 就是 Claude Code 的 auto memory（`~/.claude/projects/<编码后的目录>/memory/*.md`）；App 设置里能看、改、删（node `assistant.memory`）。跑在 Codex、DSH 上时读写的也是这一份（下面「Codex」「Agent 运行时（DSH）」两节），换启动器记忆不丢 |
| 关于我 | App 里编辑后存 settings `assistant.notes`，覆盖 hub.json 的 `assistant.notes`，进 CLAUDE.md 末尾 |
| 手机不在前台 | `phone_*` 调用时没有手机连着 → hub 发静默推送（`content-available`，`jarvis_wake`）→ App 在后台连上 WS 执行，25 秒后断开；等最多 20 秒。App 进后台时主动断开 WS，否则挂起的 socket 让 hub 以为手机在线、调用干等 2 分钟；断开后在后台什么都不会再把它打开（网络恢复、刷新结束、重连退避，`LiveConnection.suspended`，2026-11-02），只有这条静默推送（`wake()`）能连 |

说明（`~/.persona/assistant/CLAUDE.md`）里「他的电脑本身」那一段按助手**实际所在的机器**写（2026-10-31 修，原来只认 kind local）：
- 助手所在的那台，不管什么 kind，都写「就是你所在的这台机器，直接执行命令」。
- `ssh_host` 是 hub 那台机器的 ssh 别名，所以只有助手跑在 hub 本机（kind local）上时，才给其他 ssh 机器写 `ssh <别名> '<命令>'`。
- 其余情况（助手在别的电脑上，或目标是 link 机器，根本没有 ssh），不给执行不了的命令，写明不能直接执行，要做事用 `agent_start` / `agent_send`。

这份说明在 hub 准备助手时写进那台机器（`assistant.prepare`：新对话、App 打开新对话页的预热、AI 分身）。已经在跑的 claude 进程
用的是它启动时读到的那份，要等它下次启动才读新的：闲置 20 分钟被回收后、或那台 node 的连接重建以后，下一条消息会起新进程。

只有助手能拿到这些工具：node 给助手进程的 MCP 配置是内联 JSON，带 `JARVIS_ASSISTANT=1`、`JARVIS_SESSION_ID=<对话 id>`；
`personad mcp` 把这两个值带给 hub，hub 只在 assistant 为真时列出这些工具、把调用交给助手（`assistant/tools.go`）。herdr 里的普通 Agent 看不到。

## 和 hub 的边界（2026-11-04，#1446）

hub 只是通道：助手是自己的一个进程（`personad assistant`），经总线（`docs/protocol.md`「总线」）接到 hub。hub 转发 App 的请求、缓存助手报的快照、投递推送和给 App 的消息，自己不跑助手的代码：
`go list -deps ./internal/hub` 里没有 `internal/assistant`，两边共用的只有消息的类型、方法名、错误码和助手的路由表（`server/internal/assistantwire`）。

助手的业务逻辑都在 `server/internal/assistant`，这个包不 import hub：对话（归档、对话之间发消息、`conversation*` 工具）、对话标题、定时任务（调度、运行记录、`schedule_*` 工具、`/api/v1/assistant/tasks` 等路由）、派出去的任务（计划卡、对话动态、回执、自动完成的判断、`今天` 卡片、`/api/v1/task-plans`、`/api/v1/task-trust` 等路由）、它的全部 MCP 工具（`ask_user`、`notify_user`、`agents_*`、`task_plan`…）和每条消息开头的实时快照。

**助手找 hub 只经一个接口** `assistant.Hub`（`assistant/hub.go`），实现是总线的客户端 `assistant.BusHub`（`assistant/bus.go`）。每个方法就是总线上的一个方法：

| 方法 | 参数 → 结果 | hub 用什么回答（`hub/assistant_link.go` 的 `assistantLink`） |
| --- | --- | --- |
| `manager.hello` | `{}` → `{timezone, owner, owner_notes, assistant:{machine_id, main, standby?}, done_delay_ms}` | `userTZName`、`ownerName`，settings `assistant`（`assistantConfigLegacy`），`standby` 是 `isMember`（这台 hub 是互联组的成员，定时任务由中心跑），`done_delay_ms` 是 hub.json notify 的完成推送延迟（任务的 Agent 停多久才算停下）；助手记住答案，这些值变了 hub 发 `manager.updated` |
| `device.call` | `{device, method, params}` → 那台机器的结果 | node 自己的方法（`session.items`、`session.rename`、`session.send`、`session.start`、`assistant.send`、`node.configure`）原样交给那台的 node（`Machine.call`）；hub 自己答的：`devices.list` 和 `interactions.list`（`device` 写 `*`：各台机器、手机在不在线 / 各 Agent 在等用户做什么，`machinesNow`、`phoneClient`、`pendingInteractions`），`sessions.list` 是 App 拿到的那份会话列表（`decorated`），`session.get` 是 node 列出的那一条（`Machine.session`），`assistant.start` 是开一段新对话（`startAssistantOn`：hub 准备目录、按 `purpose` 套上模型配置，再发 node 的 `assistant.send`）。没有这台机器时报 `assistant.ErrNoDevice` |
| `app.call` | `{app_id, method, params}` → 应用的结果 | `models`（hub 的模型配置，`docs/model-config.md`；助手有了自己的模型配置后去掉）：`models.complete`（`purposeModel(purpose).Complete`）、`models.json`（`…JSON`，自动完成的判断）、`models.apply`（`applyModel`）、`models.resolve`（`resolveModel`）、`models.tab_name`（`autoTabName`）、`models.assistant_send`（`assistantSendModel`：发给助手某段对话的消息跑在哪个启动器和模型上，和手机发的一样，跟进用）；`kb`：`kb.status`、`kb.prompt`（`kb.eng.Prompt`）；`connectors`：`connectors.snapshots`（登录了的连接器的实时状态：等用户的聊天、今天的会，快照和今天卡片用，`connectorSnapshots`）；`inbox`：`inbox.replied`（这些条目哪些已经回复、什么时候，消息卡片据此显示已发送）；`todos`（hub 的待办，`hub/assistant_todos.go`）：`todos.load / create / link_agent / fail / auto_done / get / list / of_session / retry / view`（`retry` 重开没开起来的任务、`view` 是 App 拿到的那份待办）；`app.tool {name, arguments, machine_id, session_id}` → `{content, is_error}`：`kb_*`（`runKBTool`）、`interactions` 的 `interaction_answer`（替用户答别的 Agent 的提问）、`inbox` 的 `inbox_draft`、`settings` 的 `jarvis_settings`，这几个工具的实现还在 hub |
| `notify.request` | `{notification:{id, kind:"assistant", title, body, subtitle, device_id, session_id, asked?}}` → `{ok}` | 推送，和 Agent 的一样按各设备的设置推（`notifyDone`）；`asked` 是 `notify_user` 自己要推的：也发到飞书机器人（`botPush`），这段对话这一轮结束时不再推「完成」（`notified`） |
| `ws.broadcast` | `{message}`，单向 | 给 App 的实时更新，`message` 原样发出（`broadcast`）：`assistant_schedule`、`assistant_feed`、`task_plan` |
| `manager.snapshot` | `{epoch, seq, at, partial?, sessions:[{machine_id, session_id, title?, archived?, queued?}], interactions:[…], tasks:[…]}` → `{ok, seq}` | hub 只留最新的一份（同一个 epoch 里 seq 不比上一份大的回 `stale_snapshot`），`decorated` 照它给会话列表填标题、归档、排队的消息，哪台机器的对话变了就推一次那台的会话列表；`interactions` 是助手在手机上问的（`ask_user`，无头的 Claude 没有 AskUserQuestion），hub 照旧当一张提问卡片显示、推送、到期（`waitInteraction`），答案经 `manager.action` 回给助手，从列表里消失的就撤下；`tasks` 读不出来时是 `null`：模型配置的「定时任务」用途、飞书机器人认出任务自己的对话、node 连上时要常驻列出的会话（`keptSessions`）读它 |

**hub 找助手只经** `assistant.Handler`（`assistant/handler.go`；hub 那头是 `assistantRemote`，同一组消息），每个方法是一条消息：App 的请求（助手的路由 `assistantwire.Routes`，经总线是 `http.request`，hub 原样转过去，调用方的角色放在 `X-Persona-Role`，客户端自己带的会被盖掉）、
`assistant.tools`（hub 把它们和自己的工具一起列给助手的对话）、`assistant.tool`、`assistant.context`（node 每条消息前要的实时快照）、`manager.action`（用户回答了助手的提问）、`assistant.tasks`（收件箱的判断要链接到正在做的任务）、`assistant.card_sent`（消息卡片上的「发送」只发一次：hub 按卡片加锁，先问它这张发过没有）、`assistant.cards_sent`（某个收件箱条目的回复发出去了，卡片记下）、
hub 看到的事（`conversation.started`、`conversation.renamed`、`session.user_spoke`、`session.turn_started`、`session.turn_ended`、`sessions.changed`、`interaction.resolved` 用户处理了某个 Agent 的卡片、`interaction.raised` 安静的任务的 Agent 在问（#1731）、`inbox.message` 收件箱给某个任务的消息拟好了回复、`manager.updated` 握手的回答变了），
以及 `manager.resync`（hub 还没有快照或只有一份不完整的：hub 刚起来、数据库没答）。hub 的错误带码过总线（`no_device`、`machine_offline`、`node_closed`、`stale_snapshot`、`model_paused`），助手认回原来的错误，判断照旧。App 看到的路由、事件、字段和推送都和以前一样。

**状态**经助手自己的 `assistant.Store`（`assistant/store.go`）：settings 的 `assistant.titles`、`assistant.archived`、`assistant.relay`、`assistant.tasks`、`assistant.runs`、`tasks.trust`（旧的 `assistant.routines` / `assistant.followups` 照旧只在第一次读时搬），表 `task_plans`、`assistant_feed`。
它就是 hub 的 Postgres，键和表都和以前一样、不迁数据；助手的进程自己连这个库（和 hub 读同一个 `database_url`），只有助手读写这些键和表，hub 不碰。
定时任务的循环是助手自己的（`Service.Run`，第一次连上 hub、拿到握手的回答后才开始）；任务的对话要 node 常驻列出时，助手自己发 `device.call node.configure`，和以前 `keepMain` 发的时机一样。

**为什么照总线来画**：接口就是线上的消息，hub 那头的 `assistantLink` 是唯一的实现，总线上只多了编解码；hub 这边不再算助手的状态（标题、归档、排队、提问都是助手报什么就显示什么），也不再懂助手的语义（工具清单、提示词、提问的意思都在助手那边）。
好处：谁管什么清楚了；助手崩了、卡住了不拖垮 hub（反过来也一样），可以单独重启、单独升级；助手可以跑在别处，以后可以接不止一个；hub 不再随助手的功能长出新的状态。

**还留在 hub 的**（后续再挪）：

- settings `assistant`（助手在哪台机器、主对话、启动器、时区、关于我、`main_tasks_quiet`）：飞书机器人、AI 分身、`/agent`、模型配置、`jarvis_settings` 都读写这一条，助手经 `manager.hello` 读。用户的时区（`userLocation`，`hub/usertz.go`）同理。
- 主对话在列表里叫「Persona」（`mainTitle`），App 的重命名接口（`renameSession`，改完告诉助手），`GET/PUT /api/v1/assistant`、预热、记忆、新对话的接口和起对话（`POST /api/v1/assistant/conversations`；`startAssistant` / `prepareAssistant` 在 `device.call assistant.start` 后面：CLAUDE.md 还是用 hub 的状态写的）。收件箱的 AI 分身照旧直接用 `prepareAssistant` 在助手目录里起 Claude，不经过助手。
- 待办本身（`todos.go`）：助手经 `app.call todos` 读写；交互卡片上标出任务（`withTask`）、收件箱拟的回复做成任务的卡片（`messageCardOf`）这两处只读待办，还在 hub（`hub/assistant_todos.go`）。
- 只给助手用、但做的是 hub 的事的工具：`kb_*`、`inbox_draft`、`jarvis_settings` 经 `app.tool` 回到 hub 执行；飞书的工具是飞书插件（连接器）的，本来就不是助手的。
- `clip`、`oneLine`、`agentLabel`、`findAgent` 这类小函数两边各一份（hub 的给飞书机器人、操控电脑用，`hub/tools_shared.go`）；飞书机器人用的 `conversationName` 也是。

和以前能看出来的差别：

- 发给一段正在跑的对话的消息在它这一轮结束后送进去时，会话列表马上推一次（排队的那条消失）；以前要等那段对话开始工作的那次推送才一起变。
- 助手没连着的时候（hub 刚起来、助手的进程在重启）：它的接口回 `503 assistant_offline`「助手暂时连不上，稍后再试」，它的工具同样失败；会话列表照常（hub 留着它最后报的快照），只是 hub 刚起来、助手还没报的那一两秒里助手对话没有标题。
- `ws.broadcast` 的消息原样转发（加上 hub 给每条消息编的 `event_seq`），字段的顺序是助手写的顺序（以前 hub 重新编一次，键按字母排）。

## 进程（2026-11-04，#1446）

`personad assistant` 就是助手：读 hub.json（`~/.persona/hub.json`，环境变量同 hub：`PERSONA_DATABASE_URL`、`PERSONA_LISTEN`）连同一个 Postgres，用总线 token 连 hub 的 `/api/v1/bus`，
握手、报整份快照，然后开始跑定时任务；连接断了就自己重连（1 秒起翻倍到 1 分钟），每次连上再报一次整份快照。

- **默认（用户什么都不用改）**：`personad hub` 启动时用 `createBusToken` 给助手生成一个新 token，从自己的二进制起一个 `personad assistant` 子进程，token 写进它的 stdin（不放命令行，`ps` 看不到），
  `PERSONA_ASSISTANT_HUB` 是 hub 自己的本机地址。子进程的输出进 hub 的日志（stderr，以 `assistant:` 开头）。它退出了 hub 再起：1 秒起翻倍到 1 分钟，跑满 1 分钟后再退出就从 1 秒算。
  hub 停的时候先 SIGTERM，10 秒没退就杀掉；hub 没了（崩了也一样）它的 stdin 就关了，它跟着退出，不会留一个连不上的助手。systemd 单元、Docker 镜像和 `deploy.sh` 都不用改。
- **跑在别处**：hub.json 写 `"assistant": {"external": true}`，hub 就不起它（`docs/config.md`）；在要跑它的机器上用 `personad hub assistant-token` 生成 token，
  再 `PERSONA_ASSISTANT_TOKEN=<token> PERSONA_ASSISTANT_HUB=<hub 地址> personad assistant`。它要能连到 hub 的 Postgres。
- 助手没连着的时候 hub 的表现见上一节最后。hub 每次启动都换一次 token，所以 `external` 没打开时别处跑的助手会被挤掉（旧 token 失效）。

## 飞书：Open Lark skill（2026-10-30）

> **2026-11-04 起（#1468）**：闸门是通用的「命令闸门」：命令名、脚本、凭据、规则都由插件的 `assistant.gate` 给（`docs/plugins.md`「助手」），
> node 里不再有 Open Lark 的默认规则；装了经 Open Lark 接飞书的插件时 `ol` 的闸门和凭据来自插件，没装时 hub 自己的 Open Lark 合成同样的闸门（3c 删掉）。
> 下面说的行为（读放行、别人看得到的写在手机上确认、拒绝 token / 直接 curl）不变。3c（#1520）之后 hub 不再合成这个闸门，open-lark 技能、
> 闸门规则和凭据只来自插件；仓库里的 `skills/open-lark` 副本和同步脚本已删。

用户要求：「open-lark 自带 skill……现在只走我们的 MCP lark_* 工具，自由度低」「skill 弄一个副本就行，不搞整个 open-lark 仓库丢进去」。

- **副本**：仓库的 `skills/open-lark/` 是 Open Lark 仓库 `.agents/skills/open-lark` 的原样副本（`SKILL.md`、`references/`、
  `scripts/ol.sh`；不要 `evals/` 和要 Node 的 `*.mjs`，hub 上没有 Node），来源 commit 记在 `skills/SOURCE.md`。
  同步上游：`scripts/deploy/sync_openlark_skill.sh <open-lark checkout>`，看 diff 后提交。
- **怎么到助手手里**（2026-11-02 起，`docs/hub-update.md`「skill 从二进制里拿出来」）：它**不在 personad 里**（不能再分发），
  放在跑助手那台机器的 `~/.persona/skills/open-lark`（用户自己的 skill 空间），node 每次起助手进程时把它链接到 `~/.persona/assistant/.claude/skills/open-lark`。
  旧版本 jarvisd 装进去的副本，node 第一次起助手时自动搬到 `~/.persona/skills/`。没有这个 skill 时没有 `ol`，助手的 CLAUDE.md 也改成只用 MCP 的 `lark_*`。
  有的话 `~/.persona/assistant-bin/ol` 是一行包装，放在助手进程的 PATH 最前，助手直接 `ol GET /me`。
- **token**：node 起进程前向 hub 要（RPC `assistant.lark`，只回给 assistant 所在的机器）：hub.json `lark.base_url` 去掉 `/agent/v1` 作为
  `OPEN_LARK_AGENT_BASE`，`lark.token`（没写就照旧从 Open Lark 容器读）作为 `OPEN_LARK_AGENT_TOKEN`，只放进这个进程的环境变量，不落盘、不进日志。
  ol.sh 找 token 的顺序是这个环境变量 → `OPEN_LARK_ENV_FILE` → 所在仓库的 `.env`；副本不在仓库里，只靠环境变量（实测通）。
- **闸门**（`node/larkgate.go`）：助手进程用单独的一组 hooks（插件 `assistant-hooks`，更老的 Claude Code 是 `assistant-settings.json`，`docs/claude-integration.md`「Hooks」），多一个 Bash 的 PreToolUse hook（herdr 里的 Agent 不受影响）。
  hook 读整条命令：
  - 只有 `ol` 调用（和 jq / head / grep / echo / cd / `timeout N` 这类只输出的命令）时逐个判断：读（GET、只读的 POST 如 `/context/harvest`、
    `/search/page`）直接放行；只影响他自己的（标已读、`/todos/*/complete` 带 `scope:self`、找单聊 `POST /conversations {type:p2p}`）放行；
    其余写（发 / 回复 / 撤回 / 转发、表情、文档、日程、审批、邮件、群设置……）在手机上弹「飞书」批准卡片：做什么（发消息 / 表情回复 / 建改日程…）、
    会话名（hub 查）、method、路径和要发的 body（`@file` 会读出来）。拒绝时把用户的话作为原因还给助手；「本会话总是允许」记住这类路由（id 抹掉）。
  - 碰 `OPEN_LARK_AGENT_TOKEN`、`/proc/*/environ`、直接 curl Open Lark、给 ol 加 `-v` / `--trace` / `-w` 这类会把请求头打出来的参数：直接拒绝。
  - 别的命令（接 python、写到 /tmp 以外、`$(…)`）：闸门不管，按权限模式走普通的 Bash 批准；但只要里面有 `ol` 的写（`ol POST …`），
    不管权限模式（包括 bypass）都弹「飞书」卡片，整条命令给他看。
  - 规则是配置：写在 hub.json `connector_gate`，和其他连接器的写操作一个写法，`connector` 写 `lark`，`action` 写「方法 路径」（path 里 `*` 一段、`**` 剩下的全部，
    `"*"` 是任何调用），`match` 按 body 的顶层字段，`decision` 是 `allow|confirm|deny`；排在内置规则前面，第一条匹配的说了算。
    比如以后想让发消息不再确认：`{"connector":"lark","action":"POST /conversations/*/messages","decision":"allow"}`。
    老的 `lark_gate`（`{method, path, body?, action}`）照样生效，排在 `connector_gate` 的飞书规则后面；hub 把两份合成一份交给 node（`connector.LarkRules`，2026-11-03 迁移 M5）。
- 早报、「今天要我处理什么」可以用 `ol POST /context/harvest '{"preset":"today"}'`（@我、日程、待办、我的审批，一次拿到）。

## 飞书：lark-cli（2026-11-03，#273 的 L1）

没有 Open Lark 的 hub 也能让助手读写飞书：用飞书官方的开放平台命令行 lark-cli（`@larksuite/cli`），方案和后面几步见 `docs/plan-lark-cli.md`。
这一步只做助手，收件箱、知识库、`/agent` 还是只认 Open Lark。

- **怎么开**：hub.json `lark.cli`（`docs/config.md`），lark-cli 装在助手所在的机器上，用户自己 `lark-cli auth login --domain all` 登录一次。
  Open Lark 可以同时配着，`lark.prefer` 定提示词里谁优先。
- **怎么到助手手里**：node 起助手进程前向 hub 要配置（RPC `assistant.lark` 多了 `cli`、`prefer`；只配 lark-cli 时不去问 Open Lark，也就没有它的 token），
  在 `~/.persona/assistant-bin/lark-cli` 写一行包装：配置的那个 lark-cli（不是绝对路径时在登录 shell 里找）加上配置的 `--profile`，
  并把 lark-cli 所在目录放进 PATH（npm 的 lark-cli 是 `env node` 的脚本，要找得到 node）。没配 `lark.cli` 或找不到 lark-cli 就不写。
  lark-cli 的凭据留在它自己的 `~/.lark-cli`，hub 和 node 都不碰。
- **说明书**：不往助手目录拷 skill。CLAUDE.md（`prompts/assistant/claude_md.md`）多一段，让它先 `lark-cli skills read lark-<领域>` 读 lark-cli 自带、
  跟版本走的领域说明，参数用 `--help` / `lark-cli schema`。只有 lark-cli 时说明没有未读和公司圈、`lark_*` MCP 工具用不了，找要处理的消息用
  `im +messages-search --is-at-me / --chat-type p2p`；两个都有时按 `lark.prefer` 分工（golden `assistant_claude_md.lark_cli`、`.both`）。
  发消息、回复消息让它用应用的机器人（`--as bot`）：用户身份要应用开 `im:message.send_as_user`，默认的应用没有（2026-11-04 实测）；其余读写用用户身份。
  只配了 lark-cli 时，机器上留着的 open-lark skill（旧版 jarvisd 拷进助手目录的）不算：没有 Open Lark 可连，CLAUDE.md 里不提 `ol`
  （2026-11-03 部署到 hub 机器时撞上：说明书先推荐 `ol`，又说没有 Open Lark）。
- **闸门**（`node/larkcligate.go`，接在 `ol` 的闸门里，同一个 `larkCheck`，Codex 也走它）：lark-cli 自己知道哪些命令会写，每个命令的 `--help` 都打印
  `Risk: read / write / high-risk-write`，node 第一次见到一个命令时问一次（按命令缓存，约 50 ms）：
  - `read` 直接放行；`write`、`high-risk-write`、问不出来的都在手机上弹「飞书」卡片，写的是谁做（带 `--as bot` 是「以机器人身份」，否则「以你的身份」）、做什么（发消息、回复、表情、撤回…）和整条命令，
    高风险、没给风险等级的另外标出来。拒绝时把他的话还给助手；「本会话总是允许」记住这个命令。
  - 只打印的直接放行：`--help`、`--version`、`--dry-run`、`schema`、`skills`、`whoami`、`doctor`、`auth status / check / scopes / list`、`event list / schema / status`；
    `lark-cli api` 按 HTTP 方法：GET / HEAD 放行，其余确认（卡片上是方法、路径和 `--data`）。
  - 拒绝：`auth login / logout`（登录他自己做）、`config`、`profile`、`update`、自己传 `--profile`、碰 `~/.lark-cli/`。
  - 闸门读不懂的命令（循环、`$(…)`、接 python）里有 lark-cli：只要有一个不是已知的读，就整条命令在手机上确认，不管权限模式。
  - hub.json 的规则先匹配：`connector_gate` 里 `{"connector":"lark","action":"CLI /im/+messages-send","decision":"allow"}`（老的 `lark_gate` 写法
    `{"method":"CLI","path":"/im/+messages-send","action":"allow"}` 也行）。
- **还没做**：runtime 助手（DSH、pi）的提示词和 `open_lark` 工具还只认 Open Lark；设置页的 lark-cli 状态、缺的权限（L2）。

## 主对话、知识库和上下文流动（2026-10-30）

提示词都在 `server/internal/prompts/assistant/`（`docs/prompts.md`）：CLAUDE.md 是 `claude_md.md`，快照是 `snapshot.md`（主对话那句在 `context.md`），定时任务到点的消息是 `task_run.md`，默认的早报 / 晚间回顾是 `routine_*.md`。


- **主对话**：第一段对话是主对话（hub settings `assistant.main`），Persona tab 默认打开它；快照开头写明「这是主对话」，提示词要求接着之前聊的往下做。
  node 的会话列表里离线会话只列 7 天内最新的 80 个，忙的机器上安静两天的主对话就被挤掉了，侧边栏没有「主对话」（2026-11-01）。
  hub 在 node 连上时、主对话换了时用 `node.configure` 的 `keep_sessions` 告诉 node，这几个会话不管多旧都列出来。
  其他页面交给 Persona 的东西（Agents 长按「交给 Persona」、知识库「问 Persona」）都以 `<jarvis-context>` 发进主对话。
- **知识库**（`docs/knowledge.md`）：工具 `kb_search` / `kb_list` / `kb_get` / `kb_update`；快照带重点项目和会话；提示词要求把对话里得出的结论写回
  （项目进展写时间线、项目代码目录写 `dirs` 让 Agents 对上项目、给 Agent 派活前先读项目档案）。
- **AI 分身**：处理一件事时提示词附上这个会话和它前 3 个项目的档案，处理完把新结论写回项目。
- 助手和 AI 分身的默认启动器在 hub.json `assistant.launcher` / `inbox.agent.launcher`（这台机器的具体值见 `CLAUDE.local.md`）。
- 「设置 › 模型配置 › 主对话」选的启动器（存在 `model_config.assistant`，旧的 settings `assistant.launcher` 兼容；#1291 起「设置 › 助手」不再有这个入口）管主对话和新对话：hub 给主对话发消息、App 没指定启动器时用它，
  node 发现和正在跑的不一样就用新启动器 `--resume` 接着原来的会话（2026-11-01 修：以前只影响新对话，主对话一直用最初的启动器，
  看起来「换了不生效」）。主对话每条消息都按这个设置，不看它上一轮在跑什么：#1355 一度改成沿用正在跑的，被一条跟进切到别的启动器后就一直回不来（#1518）。
  助手用 `schedule_followup` 给自己定的跟进发回原对话时走同一套规则（主对话按设置，其他对话沿用自己的），不按 Agents 分类（`hub/send.go` 的 `assistantSendModel`）。定时任务自己的对话（早报等）也按「主对话」分类，在里面发消息、跟进发回来都和主对话一样每条按设置（#1544）。顶栏菜单里的「启动器」只换当前这一段对话的下一条消息；点开启动器还能选它模型列表里的模型（`/model` 那份），
  随消息的 `model` 发出，hub 据此算执行指纹并让 node 重启进程；不选就是该启动器的默认模型。
- **对话在忙时不换**（#1554）：进程正在回答或有后台任务时，启动器 / 模型变了也照样把这条消息交给正在跑的进程（会话状态仍记它实际在跑的），
  等它空闲后的第一条消息再重启换过去；以前直接拒收「模型配置已更新，请等当前任务结束后再发送」，助手又不断起新的后台任务时用户一直发不出去。
  重启后 node 自己告诉对话「后台任务丢了」那条也先问 hub（`assistant.model`，和手机发的消息同一套 `assistantSendModel`），不再按会话上次跑的模型起进程。

## 坑

- 模型会把 ask_user 和别的工具**并行**调用（实测：ask_user 和 schedule_followup 同一毫秒发出），所以 ask_user 不能当「先确认再做」的唯一闸门；
  真正有副作用的工具（`lark_send`、`mail_send`）自己在 hub 里要批准。
- 定时任务错过太久不补跑：hub 停了一上午，不会中午才发早报（晚于计划 30 分钟就跳过，只记录）。
- 定时任务、跟进、运行记录只有从库里读成功才算加载完：读失败时不会退回默认的两条定时任务，相关接口回 503，工具报错，调度这一轮跳过，什么都不写，
  下次调用再读。以前读失败也算加载完，下一次保存就把库里真实的定时任务和跟进覆盖掉了（2026-11-02 评审发现，`TestScheduleReadFailureNeverOverwrites`）。
- 静默推送会被系统限流，强制退出的 App 收不到；唤醒失败时工具结果会告诉模型「请他打开 App」。
- 快照以前放在 `--append-system-prompt`，以为每次重启都会换成新的；其实 Claude Code 续聊时一直用对话第一次启动时记下的系统提示（见下节），
  助手看到的一直是那段对话第一天的时间和未读。现在每条消息都带。
- Go 的零时间 `0001-01-01T00:00:00Z` 会出现在 `last_run` / `next_run` 里，App 用 `Date.realDate` 当作「没有」。
- **无人值守的运行不能卡在批准上**（2026-10-30 实测）：助手默认权限模式下，连 `notify_user`、`schedule_followup` 都要在手机上点「允许」，
  夜里到点的跟进、Monitor 事件就停在批准那一步，推出去的只有一条「需要批准」。现在 Persona 自己的工具预先放行（见上表）。
- **systemd 重启 hub 服务（兼容 unit `jarvisd`）会杀掉整个 cgroup**：助手的 claude 和它的后台命令、Monitor 一起没了，node 来不及做任何收尾，所以「哪些任务在跑」
  要随时落库（`node_sessions.tasks`），不能等关机时再记。
- 中文环境下 `.hour(.twoDigits(amPM: .omitted))` 是 12 小时制（17:00 显示成「05:00」）：时刻一律用 `AssistantScheduleText.hm`（固定 `HH:mm`）。

## 实时快照和前缀缓存（2026-11-01）

**为什么快照不能放系统提示**：提示词缓存是按前缀匹配的，一次请求从前往后依次是系统提示（含工具定义）、项目上下文（CLAUDE.md、记忆）、
整段对话；前面任何一个字节不同，后面的整段历史都读不到缓存，要按「写缓存」的价钱和速度重算一遍。助手进程空闲 20 分钟就回收，下次说话
`--resume` 重新起，所以「每次启动都一样」的东西才能放在前面：快照（时间、未读、会议）每次都不同，只能跟着消息走，放在对话末尾。

**实际的情况比这更绕**（Claude Code 2.1.314 实测，hub 机器、走同一个启动器）：

- Claude Code 续聊时**不用**新给的 `--append-system-prompt`，一直用对话第一次请求时记下的系统提示，压缩后才换（文档「System prompt flags in
  resumed conversations」，实测换了文字后模型答的还是第一次的暗号、缓存全读到）。所以以前的快照并没有让缓存失效，而是**一直是第一天那份**。
- 真正让重启后读不到缓存的是**工具定义变了**：把一段 27.5 万 token 的真实助手对话复制一份（换个会话 id、放在临时目录，Persona 工具用导出的
  同一份定义）后重启，结果见下表。schema 里键的顺序不影响；少一个 MCP 工具就整段重写。hub 上 Persona 的工具定义来自提示词文件（部署时改了就变）
  和手机上报的 `phone_*`（哪台设备最后连上、授权了哪些就是哪些），所以 node 现在在每次启动时比较工具列表，变了就在日志里写
  「tools changed since its last start」，每次启动后的第一次请求也记下读到 / 重写了多少（`assistant_context.go`、`readAssistant`）。
- 空闲超过一小时（缓存的寿命）无论如何都要重写：这时只能靠上下文小，见下面「压缩」。

| 主对话的副本（27.5 万 token） | 首字 | cache_read | cache_creation |
| --- | --- | --- | --- |
| 冷启动（缓存过期） | 9.8 s | 0 | 275,373 |
| 重启，什么都没变 | 7.0 s | 275,327 | 91 |
| 重启，换了 `--append-system-prompt` 的文字 | 5.2 s | 275,418 | 46 |
| 重启，工具 schema 的键换了顺序 | 7.7 s | 275,464 | 46 |
| 重启，少了一个 MCP 工具 | 8.5 s | 0 | 275,385 |
| `/compact`（缓存还热） | 35 s 压完 | 275,393 → 3,507（压缩后的历史） | |
| 压缩后冷启动 | 5.3 s | 0 | 36,195 |
| 压缩后再重启 | 4.1 s | 32,886 | 3,354 |

改之前线上的记录（transcript 里空闲 20 分钟以上之后的第一条回复）：10-28 起那段长对话 10-29～10-30 有 5 次空闲 39–59 分钟（缓存还没过期）后
`cache_read` 为 0、重写 30–37 万 token，第一段回复 10–320 秒，同样空闲的另外几次读到了缓存；空闲超过一小时的都是全量重写，最后一次 51 万。
现在的主对话 11-01 空闲 46 小时后第一条：重写 25.4 万，12.6 秒。

**做法**：

- node 每发一条消息先问 hub 要快照（`assistant.context`，和起进程并行），按节（顶格的一行加下面缩进的几行）和这段对话上次带过的比，
  只带变了的和时间，包成 `<jarvis-context>`（`prompts/assistant/turn_context.md`）放在消息的第一个文本块。带过什么记在 node 内存里，
  对话压缩（`compact_boundary`；Codex 的 `contextCompaction`）后清掉，下一条带全量；node 重启也是全量一次。App、网页、标题、知识库都从
  transcript 解析里拿掉这个块（`transcript.ContextRe`），用户看不到。定时任务、飞书 `/agent`、重启后告诉对话丢了后台任务……都走 `assistant.send`，
  一样带上。
- 系统提示不再有 `--append-system-prompt`；Codex 的 `developerInstructions` 只剩记忆（索引变了会不同，Codex 续聊时怎么处理没有实测）。
- hub 的快照：数据 45 秒内复用；过期了就后台去读，消息最多等 1.5 秒，等不到就用上一份（30 分钟内），时间总是现在的、已经结束的会去掉。

## 压缩（2026-11-01）

助手的长对话从没压缩过（10-28 起的一段到了 52 万 token，现在的主对话 27.5 万）：模型是 1M 上下文，Claude Code 默认要到快满才自动压缩。

- **自动压缩**：`CLAUDE_CODE_AUTO_COMPACT_WINDOW=200000`（node 起 claude 时设，文档「Set the auto-compact window」，可设 10 万–100 万，
  环境变量优先于设置和 `--autocompact`）。实测 `-p` stream-json 下也会自动压缩：上一轮的上下文超过窗口，下一条消息开始前先压（`system/status`
  `compacting` → `compact_boundary`，`trigger: auto`），这一轮要等压缩（haiku 压 21 万约 19 秒）。
- **空闲时压缩**：Claude Code 自己的 idle compaction（`idleCompaction`，默认 20 万）只在交互式会话里跑，`-p` 不跑。所以 node 回收空闲进程时，
  上下文超过 15 万 token（低于自动压缩的点，否则永远轮不到）就先发一条 `/compact`（stream-json 的 user 消息，实测可用，`trigger: manual`），
  趁缓存还热压掉，压完这个进程不再压、下次空闲照常回收。这不是一轮对话：App 里状态不变、不推送；transcript 里的 `/compact` 显示成
  「压缩上下文」提示（以前显示成用户发的消息，还会让对话变成未看）。
- **Codex**：`-c model_auto_compact_token_limit=200000`（Codex 配置文档的顶层键）。Codex 有 `thread/compact/start`，空闲压缩暂时没接。

### 手动压缩（2026-11-04，#1727）

用户在主对话的菜单里点「压缩上下文」：`POST /api/v1/assistant/conversations/{id}/compact` → node 的 `assistant.compact`（`node/assistant_compact.go`）。

- 和空闲压缩同一条路：进程在就直接写一条 `/compact`，不在就先 `--resume` 起一个（启动器、模型按这段对话上次的）；Codex 是 `thread/compact/start`；runtime 跑的对话不支持。
  正在回答、已经在压的回 409，不排队：排在一轮后面的 `/compact` 用户看不到什么时候开始。
- 进度记在 node 的会话状态里（落 hub 的 Postgres），随会话列表下发 `compaction`：`running` → 看到 `compact_boundary`（Codex 的 `thread/compacted` / `contextCompaction`）是 `done`；
  这一轮的 `result` 先到、没有边界是 `failed`，错误是 Claude Code 的原话（对话太短时是「Not enough messages to compact」之类）；
  10 分钟没结果、进程退出、node 重启都算 `failed`（`reapAssistants` 每分钟查一次）。这一轮里自己触发的自动压缩不改它。
- 它不是一轮对话：会话状态不变成「工作中」、不推送、不取消归档；transcript 里 `/compact` 和边界照旧是「压缩上下文」「上下文已压缩」两条提示，
  各端把一次压缩画成一条分隔线「以上内容已压缩 · 手动 · 压缩前 N 万 token」。

### 新建主对话（2026-11-04，#1727）

主对话用久了上下文很大，用户可以换一段新的：`POST /api/v1/assistant/main/new`（`hub/assistant_main.go`）。

1. 旧主对话正在回答或压缩时拒绝（409 `busy`）；App 带上它看到的主对话 id（`expect`），别的设备已经换过时拒绝（409 `main_changed`），不会把新的又换掉。
2. 带背景（`carry: summary`，默认）：node 的 `assistant.handoff` 从旧对话的 transcript 里取最近一次压缩的摘要（Claude 的 `isCompactSummary` 行、Codex 的 `compacted` 行，最多 1.2 万字）
   和之后的几条文字消息（最多 12 条、6000 字，去掉 `<jarvis-context>`），存进 settings `assistant.main_handoff`。
3. 清掉 `assistant.main`，旧 id 记进 `assistant.former_main`（最多 10 个，`keptSessions` 让 node 一直列出它们，安静多久都找得到），
   改名「旧主对话 · 至 M月D日」（算用户起的，自动命名不覆盖），归档。助手要过一会儿才知道主对话换了（`assistantUpdated` 有 200 ms 合并），
   这期间它拒绝归档「主对话」，hub 隔 200 ms 再试，最多 3 秒。
4. 下一条发给主对话的消息开新的会话（App 的 `POST /api/v1/assistant/conversations` 带 `main:true`、飞书机器人和渠道插件发给主对话的，都走 `startMain`），
   `assistant/main_handoff.md` 把带过去的背景写成 `<jarvis-context kind="context" title="接上旧主对话">` 放在第一条消息前（App 里是一个上下文标签），用完就清掉；
   没带背景（`carry: none`）也写一句旧主对话的 id，助手要翻可以用 `conversation_read`。
   安卓开新主对话是先用空的 `prompt` 建、再单独发消息：这时背景记上新会话的 id（`for`），等发给它的第一条消息（`POST …/messages`）再带上，不单独成一轮。

为什么这样定：

- **不当场开新会话**：没有用户的第一句话就得替用户编一句，新主对话第一条就成了机器写的。延到第一条消息，和「还没有主对话」的流程一样，各端本来就支持。
- **带压缩摘要，不带知识库**：人、群、项目、记忆、实时快照每个助手对话本来就有（CLAUDE.md、工具、每条消息的快照），再带一遍是重复；
  换对话会丢的是这段对话里的结论和还在进行的事，正是压缩摘要。没压缩过的只带最近几条，确认框里提示可以先压缩再新建。
- **旧的不删**：归档只是不在列表里，用户再给它发消息就自动回到列表（`unarchiveOnSend`）。

iOS / macOS（#1762）：主对话顶栏头像的菜单（Mac 同一个菜单，侧栏主对话那行的右键菜单也有）加「压缩上下文」「新建主对话…」，hub 的 features 带 `assistant_compact` / `assistant_main_new` 才显示。
输入框上方一条状态（`MainConversationActionsView.swift`）：压缩中「正在压缩上下文…」，`done` 显示 4 秒「已压缩上下文」，`failed`「压缩失败：…」可以关掉；
`done` / `failed` 只在这个页面看着它从 `running` 变过来、或刚结束（1 分钟 / 10 分钟内）时显示，打开页面不会提示很久以前的结果（判断在 `MainConversationActions.shown`，和网页一致）。
新建前的确认是一个表单 sheet，「带上旧对话的摘要」默认开；成功后回到空的主对话页，第一条消息照「还没有主对话」的流程开新的。分隔线文案和网页、安卓统一。

## 定时任务（2026-10-31 合成一张表）

以前是两套：定时任务（routines，每天几点）和跟进（follow-ups，助手用 `schedule_followup` 安排的一次性唤醒），分存在两个 settings 里，
App 的「定时任务」页只列前者的开关。用户让助手「每 30 分钟巡检一次」，它只能在每一轮结尾再 `schedule_followup` 下一次接力：
一轮开始时那条跟进就从列表里拿掉了，这一轮卡在 Bash 审批上（没人点）的一个多小时里，页面上什么都没有，没法看、改、停。

现在只有一张表 `Task`（`assistant/schedule.go`，settings `assistant.tasks`），`repeat` 三种：

- `once`：一次性跟进，跑完关掉，再留一天（App 不显示）好让「它自己再安排下一次」接得上，然后清掉；
- `daily`：每天 / 每周几的几点，错过 30 分钟以上跳过并记录；
- `interval`：每 N 分钟（5 分钟到 7 天），`at` 是下一次，跑的时候按原节奏往后挪；停机错过了就回来跑一次，再从现在起算。

每个任务可以单独设**启动器（模型）、权限模式、思考强度**（空 = 助手的默认，和以前一样），只能在 App 里改，助手的工具改不了
（不能自己给自己提权）。`bypassPermissions` 只能在 claude 启动时用 `--permission-mode` 给（控制请求切不过去）：node 新开时不用备用进程，
已经在跑的进程不是这个模式就重启续上（`node/assistant.go`）。App 里选「全部放行」先弹确认，选上以后选择器标红、下面写明后果。
接着原对话跑的任务（`session_id`）会把那段对话也切到这些设置。

**同一个任务在同一段对话里跑**（2026-11-01 用户要求：「同一个定时任务，用同一个 session 跑」）：以前没有 `session_id` 的任务
（App 里建的早报、巡检、`schedule_routine` 建的）每次都开一段新对话，「和昨天比」「上次说的那个还在吗」无从比起。现在：

- 第一次运行开一段新对话，记在任务上（`run_machine_id` / `run_session_id` / `run_launcher`，和任务一起存 settings，hub 重启后照样续）；
  之后每次都 `assistant.send` 进这段对话。node 上这些对话和主对话一样常驻列表（`keptSessions`），隔一周才跑一次的任务也打得开、判得出忙不忙。
- 续上去的消息只写「⏰ 标题（定时任务）」、晚了多久、一句「还是这个任务自己的对话，前几次的结果都在上面，和上次比有变化的地方说清楚」，
  再加任务的提示词（可能改过，也可能被压缩掉了，所以每次都带）；知识库那段说明和「不用再安排下一次」只在第一次说（`task_run.md` 的 `Continued`）。
- 续不上就开新的，并把新对话记成这个任务的：对话没了（transcript 被 Claude Code 30 天清理、从没写下来：hub 发 `resume_only`，node 找不到进程也找不到
  transcript 就报错，不会在旧 id 上悄悄开一段空白对话）、机器不在线、发送失败、任务或助手的启动器换了（claude ↔ codex 续不上）、助手换了机器。日志写明是哪一种。
- 上一轮还没跑完（对话在跑，或在等用户批准 / 回答）时又到点：**跳过**这一次，运行记录里记「上一轮还在运行，这次跳过」，不排进同一段对话
  （排进去会连着回答两遍，第二轮只看到第一轮做了一半）。一次性的跟进照样发进去（跳过就丢了）；App 里「立即运行」碰到忙时回 409、说明原因。
  同一个任务同一时刻只会有一次在发送（`schedule.sending`），立即运行和到点撞在一起也不会叠。
- 从对话里排的任务（`session_id`）照旧先发进原来的对话；那段对话失败时退到任务自己的对话，同样记下来，下次接着用。
- App：定时任务页「对话」一节写「在同一个对话里运行」，点开就是这段对话（旧布局和新外壳都回到 Persona 的对话上）；「下次开新对话」
  （`POST /api/v1/assistant/tasks/{id}/fresh`）清掉记下的对话，用于上下文太长或想重来，原来的对话还在「对话」里。还没跑过的任务写「第一次运行时开一段新对话」。

部署：hub 和 node 要一起更新（`resume_only` 是 node 的新参数；旧 node 会忽略它，在找不到的旧 id 上开一段新对话）。

**一轮自己安排下一轮**（「最后用 schedule_followup（at=30m，prompt 和本条相同）安排下一次」）：hub 从运行记录认出这段对话是哪个任务跑出来的，
标题或提示词一样就不新建：一次性的、用相对时间（`30m`）重排的变成每 30 分钟的 `interval`，之后再收到同样的请求只更新提示词、不动时间，
用户在 App 里关掉的也不会被它重新打开。提示词开头抄过来的「⏰ …（你之前安排的跟进）」这类行会去掉，不会越叠越长。
`interval` 的消息里写明「会按时再运行，不用再安排下一次」，助手的说明里也让它用 `every`。

迁移：第一次启动读到没有 `assistant.tasks` 时，把 `assistant.routines` 和 `assistant.followups` 搬进来（id、时间、上次状态不变），
然后把旧的 follow-ups 清空，免得旧版 hub 再起来时重跑一遍；之后只读新表。读 Postgres 失败时不保存任何东西（以前会用默认值盖掉）。
旧版 App 用的 `routines` / `followups` 接口还在，读写的是同一张表（`docs/protocol.md`）。

## 对话标题（2026-11-01）

用户要求：「开启新对话后，生成标题。「MMDD | 类型 | 主题」格式的对话标题规范化」。按这个理解做：

- 标题 = `MMDD | 类型 | 主题`。MMDD 是对话开始那天，按**用户的时区**（`Hub.userLocation()`；hub 跑在 UTC 上，上海 00:30 开的对话是当地的日期）。
  类型只能是 功能 / 设计 / 修复 / 优化 / 发布 / 探索 / 文档 / 研究 / 评审 / 定时；主题 ≤ 14 个字，不写项目名 / 仓库名。例：`1101 | 修复 | 搜索框和顶栏重叠`。
- **什么时候起**：hub 开的新对话（App 的新对话 `POST /api/v1/assistant/conversations`）记一笔「待命名」；第一轮结束（会话从 working 变成 done / idle）时，
  hub 在后台用小任务模型（`h.ai`，和 herdr 标签名同一个，实测 2–3 秒）读第一条消息和回复起「类型 | 主题」。不打断对话、不让助手自己做，回复不等它。
  定时任务开的对话一开始就是 `MMDD | 定时 | 任务名`，不调模型；同一个任务续在同一段对话里（上一节），标题就一直是这个。
- **格式校验**（`parseTitle`）：取第一行，容忍引号、全角竖线、模型多写的日期；类型不在表里或主题超长就带上「上一次回的不合格式」再问一次；
  第二次类型对、主题还长就截到 14 个字；都不行就是 `MMDD | 探索 | 第一条消息的前 14 个字`（去掉标签和 Markdown 符号）。没配模型也走这个兜底。
- **存在哪**：助手的 store（就是 hub 的 settings `assistant.titles`：会话 id → 标题、谁起的、开始时间），经快照交给 hub，发给 App 的会话列表里替换 `title`（`decorated`）。
  不写进 transcript：Claude 和 Codex 两种对话一样处理，不用动 node。
- **只起一次，用户的优先**：App 里 重命名（抽屉里长按对话 › 重命名…，`POST /api/v1/sessions/{mid}/{sid}/rename`）记成用户起的，以后不再覆盖；
  第一轮结束前就改了名的也不会被替换。Codex 对话改名只记在 hub（node 会往 Codex 的 rollout 里写 Claude 的 custom-title 行）。
- 已有的旧对话不补（没有「待命名」那一笔）。
- **主对话没有标题**（#1313）：发给 App 的会话列表里主对话的 `title` 一律是「Persona」（`mainTitle`，按 settings `assistant.main` 认），
  不是 node 给的（无头跑的 transcript 没有 Claude Code 的 ai-title，node 拿第一条消息当标题）、不起「MMDD | 类型 | 主题」（开主对话时记的「待命名」在第一轮结束时直接丢掉，不调模型），
  App 给它改标题返回 400「主对话没有标题可以改」（`conversation_rename` 本来就拒绝）。各端顶栏在主对话上显示形象：iOS / Mac / 安卓是形象名（默认「Persona」），网页是「Persona」。
- App：抽屉的对话行里 `MMDD | 类型 | ` 用次要色、主题用主色，窄的时候从主题末尾截断（`ConversationTitle`）；别的标题照旧。

## 管理自己的对话（2026-11-01）

用户要求：「jarvis 助手是否支持操作助手本身的会话历史，比如 rename title，delete（archive），new，send message to session/thread」。
助手的 MCP 工具（`assistant/conversations.go`，描述在 `prompts/mcp/assistant/conversation*.md`），Claude 和 Codex 两种对话一样：

| 工具 | 做什么 |
| --- | --- |
| `conversations_list` | 对话列表（侧边栏那些）：id、标题、最后活动时间、是不是主对话 / 这段对话 / 在跑 / Codex、最后一句话；`query` 按标题和最后一句过滤；默认不含已归档的（`include_archived`） |
| `conversation_read` | 读另一段对话最近 N 轮（默认 2，最多 10），和 `agent_read` 同一套截断（`transcriptText`：工具调用一行、只列失败的结果、整体最后 4 万字节） |
| `conversation_rename` | 改标题：给 `kind` + `topic`，hub 拼成「MMDD \| 类型 \| 主题」（MMDD 是对话开始那天，上一节）。用户起的标题不动，除非用户明说要改（`user_asked`，改完算用户的）；助手起的记成 `assistant`，自动命名不再覆盖，用户在 App 里改名照样优先。主对话没有标题可改 |
| `conversation_archive` / `conversation_unarchive` | 归档 / 取消归档（下面） |
| `conversation_new` | 带一条开场消息新开一段对话，立刻返回 id，不等它跑完；第一轮结束后照常自动起标题（开场消息里的来源说明不算） |
| `conversation_send` | 给另一段对话发消息；不能发给自己 |

- **归档只是不显示**：hub 的 settings `assistant.archived`（会话 id → 机器、时间、谁归档的），会话列表里带 `archived: true`；
  `GET /api/v1/assistant` 默认不列，`?archived=1` 才列。不删 transcript，不做硬删除。主对话不能归档（接口 400，工具报错）；要换掉它用「新建主对话」（上面「压缩」一节）。
  - **归档自己**：允许（用户在一段支线对话里说「聊完了，归档吧」是最自然的用法）。这一轮照常跑完，App 里开着的对话不会被关掉，只是不在列表里了；
    用户再在里面发消息就自动回到列表（`sendMessage` 里 `unarchiveOnSend`），别的对话 `conversation_send` 给它也一样。
  - node 只列最近的会话：很久以前归档的对话会从「已归档」里消失（和不归档时从列表里消失一样），归档记录还在，`conversation_unarchive` 给 id 就能取回。
- **对话之间发消息**（`conversation_send`、`conversation_new` 的开场消息）：
  - 消息前面带一段 `<jarvis-context kind="context" title="来自对话「…」">`（`prompts/assistant/relay.md`）：说明不是用户本人说的、从哪段对话来、第几跳，
    要回话就 `conversation_send` 发回去，只是确认收到就别回。App 里显示成一张「上下文 · 来自对话「…」」卡片。
  - **在跑就排队**：对方正在跑（或已经有排着的）时，消息存在 hub（settings `assistant.relay`，重启不丢），在 App 里像打字排队一样显示在它的输入框上方
    （会话的 `queued`）；它这一轮结束（会话列表里不再是 working）时 hub 发进去，一次一条。不直接写进正在跑的进程：Codex 会把它并进当前这一轮（`turn/steer`），不是排队。
  - **防循环**：每段对话记着它正在处理的消息离用户本人那条有几跳（用户自己发的是 0，转一次 +1，1 小时后作废）；超过 3 跳不发。
    同一段对话 10 分钟内最多给同一段对话发 3 条、一共发 10 条（只在内存里计数，hub 重启清零）。用户在一段对话里发消息，它就回到 0 跳。
  - 发给已归档的对话会把它取回列表。
- **App**：侧边栏的对话左滑「归档」（主对话没有；长按菜单里也有「归档」）。侧边栏从 `ScrollView` + `LazyVStack` 换成 `List`（行的 inset、分隔线、背景都清掉，
  外观不变），这样行有系统的左滑。抽屉开着时，从**有左滑的对话行**上开始的左拖交给行（`SwipeRowMark` 标记行，`DrawerPan` 让行的滑动手势等它先放弃），
  其余地方左拖照旧关抽屉。列表最后有「已归档（N）」（没有就不显示），「最近」的 ⋯ 菜单里也有；点开是 `ArchivedConversationsView`：点一下打开对话，
  左滑或长按「取消归档」。Mac 版用同一份代码（触控板双指左滑）。
- 这些工具的调用在对话里照常是工具卡片，名字是中文（`ToolPresentation`：新开对话、发到对话、重命名对话、归档对话……）。
- 实测（2026-11-01，hub 机器上的测试 hub：假 HOME、独立端口和库、启动器拷贝指向假 HOME 里的 Claude 配置目录）：让助手依次新开对话 → 列表 → 改名 → 发消息 → 归档 → 带归档的列表 → 取消归档 → 读回，8 步都成功；新对话两条消息都带来源说明、第 1 跳，它只回了「OK」、没有回发。第一轮还没起名的对话原来在列表和来源说明里叫「assistant」（node 用目录名当标题），改成「新对话」。

## Codex（2026-11-01，`codex app-server`）

设置 › 助手（或顶栏菜单、定时任务）选一个启动 Codex 的启动器时，助手不再是 `claude -p`，而是 Codex 给 IDE 用的常驻 JSON-RPC 服务
`codex app-server`（stdio，一行一条 JSON；协议以 `codex app-server generate-ts [--experimental]` 导出的为准，hub 机器上是 codex-cli 0.159.3）。
代码：`server/internal/node/assistant_codex.go`；`assistant.go` 按启动器探测出的 agent（`launcherProbeCached`）选 Claude 或 Codex；能当助手的运行时的启动器交给运行时（下一节），别的（TRAEX…）拒绝并说明。

**怎么起**：node 经交互式 zsh 跑启动器函数，但先把 `codex` 换成 `codex <启动器自己的参数> app-server <Jarvis 的 -c>`（`codexShell`，
`command codex …` 也接住），所以启动器设的环境、`-c model_provider=…`、`-m` 照样生效。一段对话一个 app-server 进程、里面一个 thread：
thread id 就是会话 id（Codex 自己定，新对话要先 `thread/start` 才知道 id），rollout 就是对话记录（`docs/codex.md`），App 照常显示。
握手：`initialize`（打开 experimentalApi）→ `skills/extraRoots/set` → `thread/start`（新对话）/ `thread/resume`（续聊、重启后）。
实时快照和 Claude 一样随每条消息带（`turn/start` / `turn/steer` 的第一个输入），`developerInstructions` 只放记忆。

| 能力 | Claude（`claude -p`） | Codex（`codex app-server`） |
| --- | --- | --- |
| 流式输出 | `stream_event` 的 text_delta | `item/agentMessage/delta` → 同一个 `session.delta` |
| 续聊 / 重启后 | `--resume <id>` | 进程还在就接着用；没了就新起一个 `thread/resume`（hub / node 重启后实测能续上） |
| 停止按钮 | 杀掉进程，下一条消息 `--resume` | `turn/interrupt`，进程留着；再 `thread/backgroundTerminals/clean`：`turn/interrupt` 不停正在跑的命令（实测 `sleep 120` 留在后台） |
| 回复过程中插话 | 排队消息，被这一轮中途吸收 | `turn/steer` 进正在跑的这一轮（效果一样，实测插话在同一轮回复里生效）；这一轮刚好结束就开新一轮 |
| Persona MCP 工具 | `--mcp-config` + `--allowedTools mcp__jarvis` | `-c mcp_servers.jarvis.*`；Codex 用 `mcpServer/elicitation/request`（`codex_approval_kind: mcp_tool_call`）问能不能调，node 对兼容 MCP server `jarvis` 一律同意；`tool_timeout_sec` 给到一天（默认 60 秒，ask_user 等手机会超时） |
| ask_user | 阻塞的 MCP 工具 | 同一个工具。MCP 进程启动时 thread 还没有 id，环境变量里给的是一个 key（`proc-…`），node 收到调用时换成会话 id（`resolveAssistantKey`） |
| Codex 自己的提问（request_user_input） | — | `item/tool/requestUserInput` → 手机上的提问卡片，答案按题目 id 回去 |
| 命令 / 改文件的审批 | PermissionRequest hook → 手机 | app-server 发 `item/commandExecution/requestApproval` / `item/fileChange/requestApproval` / `item/permissions/requestApproval` 给 node，node 走同一个手机确认（`ask`） |
| 飞书写操作的确认 | Bash PreToolUse hook（`larkgate.go`） | 命令审批里先过同一个闸门（`larkCheck`，去掉 `/bin/zsh -lc '…'` 外壳再读）：读放行、写弹「飞书」卡片、碰 token 拒绝。Codex 的 decline 不带理由，拒绝的理由（手机上写的话、闸门的说明）用 `turn/steer` 交给模型，对话里会显示成一条「（没有执行）…」 |
| 权限模式 | `--permission-mode` / 控制请求 | 每一轮 `turn/start` 带上（`codexPolicy`）：默认 / 自动接受编辑 = `untrusted` + workspace-write（开网络）；自动 = `on-request` + workspace-write（不开网络，出沙箱、上网要升级，升级请求过闸门）；计划 = `untrusted` + read-only；全部放行 = `untrusted` + danger-full-access、node 一律同意（**不用 Codex 的 never**：never 下命令不经过 node，飞书闸门就没了）。模式切换下一轮生效，审批的同意与否按当时的模式；rollout 里记的审批策略 + 沙箱能反推回模式，node 重启后不丢 |
| 思考强度 | `--effort` / 控制请求 | `turn/start` 的 `effort`（原样传 low…max，网关认不认看模型） |
| 图片 | base64 image 块 | 存成文件（`~/.persona/uploads/日期/`），`localImage`；rollout 记路径，App 当缩略图显示 |
| 指令 | `CLAUDE.md` | `AGENTS.md`（`assistant.prepare` 同时写两份，内容一样）；Codex 还会读用户自己的 `~/.codex/AGENTS.md` |
| open-lark skill | `.claude/skills/open-lark` | 同一个目录作为 extra skill root（格式相同，`skills/list` 里能看到）；`ol` 在 PATH 上，token 在进程环境里（`shell_environment_policy.ignore_default_excludes=true`，否则 Codex 默认把 `*TOKEN*` 变量从命令环境里去掉） |
| 记忆 | Claude Code 的 auto memory（助手目录专属） | **同一份**（2026-11-01 用户选的）：`developerInstructions` 里带上目录、格式（一条一个文件 + `MEMORY.md` 索引，和 Claude 一样）和当前的索引（`codexMemoryPrompt`）；目录加进沙箱的 `writableRoots`，在里面改文件（apply_patch）和只读它的命令（cat / head / rg …，`readsOnlyMemory`）不问，计划模式下写也要问。Codex 自己的记忆（`~/.codex/memories`，整台机器所有 Codex 共用一份，由它自己从 rollout 提炼）对助手关掉（`features.memories=false`） |
| 后台任务 / Monitor | `background_tasks_changed`，任务跑完 claude 自己开新一轮 | 每轮结束读 `thread/backgroundTerminals/list` 记成任务（有就不回收进程，重启后告诉对话丢了什么）；**跑完不会自己唤醒对话**，Codex 没有 Monitor |
| 备用进程（预热） | 有 | 有（预先 `thread/start`，新对话直接用它的 thread，实测 50 ms 返回） |

和 Claude 版的差别（用户要知道的）：

- **默认模式下问得更多**：Codex 的 `untrusted` 只放行它自己的只读命令清单，`timeout 20 head …` 这种也会在手机上问（Claude 默认模式下读文件不问）。嫌多就用「自动」。
- 后台命令跑完不会叫醒对话；要定时回来看用 `schedule_followup`。
- 拒绝时的理由会以一条「（没有执行）…」出现在对话里（Codex 的拒绝本身不带话）。
- 用户自己 `~/.codex/config.toml` 里的 MCP server、`hooks.json`、`AGENTS.md` 也会加载（和 claude 读用户自己的设置一样）；别的 MCP server 的调用在非「全部放行」时要在手机上批准。

实测（2026-11-01，hub 机器上的测试 hub：假 HOME、独立端口和库，真实的 cx_gpt 启动器和 Open Lark）：新对话（快照、`agents_list` 不用批准）、续聊、
ask_user 卡片答完拿到答案、`ol GET /me` 直接放行、`ol POST …/messages` 弹「飞书」卡片并在卡片上拒绝（模型停下没重试，消息没发出）、
全部放行下命令不问、插话进同一轮、中断（即时，`sleep` 一起停掉）、hub + node 重启后续聊记得上文、思考强度和模式重启后读回、流式输出约 120 ms 一段、
发图片认出颜色、预热的备用进程；记忆（同一天补测）：预置的「喜欢的茶」默认模式下直接读到（不弹卡片），
让它记「花生过敏」后建了文件、更新了索引，「记忆」接口列得出来，新开的对话不读文件凭索引答对，`~/.codex/memories` 没被写。单测：`assistant_codex_test.go`（假的 app-server 按真实帧回放：握手、turn/start / steer / interrupt、
各种审批和闸门、request_user_input）。

## Agent 运行时（DSH）（2026-11-02，issue #282）

选一个声明了助手能力的 Agent 运行时的启动器（现在是 DSH 插件的 `dsh`，`launchers.list` 带 `assistant: true`）时，对话跑在那个运行时里：
node 的 `server/internal/node/assistant_runtime.go` 用 runtime 协议的 `session.start` / `session.send` / `session.interrupt` 驱动它，
每条消息带上实时快照（`context`）、权限模式（`mode`）和记忆目录；对话内容、逐字、授权和提问走 runtime 本来的那几条（`docs/runtimes.md`「助手」）。
这一层没有哪个运行时的代码：别的运行时声明了 `caps.assistant`、做到那份约定，也能当助手。

和 Claude、Codex 一样的：实时快照、`ask_user` 和其他 Persona 工具（只给助手对话）、授权和提问一律先到手机、权限模式、共用的记忆
（新对话第一条消息前带上目录、格式和索引：`prompts/assistant/runtime_instructions.md`）、助手目录的指令文件和 skill（`.agents/skills/`）、
AI 分身 / 飞书 `/agent` / 定时任务（都走 `assistant.send`）。

不一样的：

- **飞书**：token 不进运行时。模型用 `open_lark` 工具（参数就是 `ol` 后面的词），node 先过同一个飞书闸门（`larkCheck`），再在 node 上
  带 token 跑 open-lark skill 的 `ol.sh`；shell 里直接跑 `ol` 被拦下（拿不到 token，也绕不过闸门）。
- **模型和思考强度**在运行时里选（DSH 的 Web GUI），模型配置对这种启动器不选具体模型；**预热**不需要（运行时常驻）。
- 关闭对话只停正在跑的这一轮，对话留在运行时里；一段对话换成 Claude / Codex（或反过来）要新建对话。
- 运行时没连上（`dsh web` 没在跑）时发消息回 `runtime_away`，什么都没发。

DSH 的细节（权限预设的对应、要常驻 `dsh web`）见 `docs/dsh.md`「助手」；端到端 `integrations/dsh/e2e/assistant.mjs`。

## 资料页和头像（2026-10-30）

- Persona tab 右上角是 Persona 的头像，点开是资料页（`AssistantProfileView`）：身份和运行在哪台机器、在线 / 工作中、「接下来」要做的 3 件事，
  主动做事（定时任务、运行记录）、了解你（关于我、记忆）、设置（Skills、运行在、工作目录；模型在「设置 › 模型配置 › 主对话」，#1291）、能访问。设置 › 助手打开的是同一页。
- 定时任务页：「接下来」时间线（左边大号时刻，像「提醒事项」）、「定时任务」（每天 / 每隔，规则的人话「每个工作日 上午 9:00」「每 30 分钟」）、
  「一次性跟进」，每行图标、下次、不是默认时的运行方式（「claude-fast · 自动 · 思考 低」，全部放行标红）、上次结果、开关，左滑删除、长按立即运行；
  最近运行。点开是同一个编辑页：重复（一次 / 每天 / 每隔）、提示词、运行方式（模型、权限模式、思考强度）、接着原来的对话（能关，关了每次新开）、
  立即运行、历史记录。
- 头像是 SwiftUI 画的（`AssistantAvatar`），不用位图。2026-11-03 起默认是**团子**（App 图标里招手的白色团子，照图标的配色画，不跟主题色，见 `docs/persona.md`「内置形象」）；
  下面几个跟着主题色的强调色走。之前试过四个方案（`-tab assistant -openAssistantPage avatars` 看对比）：
  **面罩**（2026-11-03 之前的默认，现在是可选项：强调色圆盘 + 深色面罩里两只发光的眼睛，右上一颗火花呼应 App 图标；工作中眼睛左右看）、
  **汇流**（2026-10-31 用户从科技感图标候选里挑的 B2，11-01 定为形象里的一个可选项、不当默认：强调色深底圆里，左边三个焊盘的走线
  汇进一个带两只眼的核心，意思是各台电脑上的 Agent 汇到 Persona；工作中信号沿走线流进核心）、
  火花（App 图标的火花放进深色圆里，和 App 图标太像，小尺寸时像个按钮）、光环（HUD 式断开的光环 + 发光的核心，酷但冷，28pt 下细节糊成一团）。
  没放进消息旁边（助手的回复是整宽的正文，加头像要让出一列）和通知里（要做 Notification Service Extension + communication notification，另做）。
- 2026-10-31 起头像和名字可以换成别的形象（设置 › 外观 › 形象，`docs/persona.md`；形象带的配色在主题色里选「跟随形象」才用）。面罩是默认形象，汇流在形象里紧跟其后，可以选。两个都在顶栏按状态动：
  空闲时眨眼，思考中抬眼加思考气泡，工作中面罩的眼睛左右看、汇流的信号沿三条走线流进核心，等你处理时外圈红色呼吸，离线时变灰。

## Android 的入口（2026-11-02）

Android 的管理都在「设置 › 助手」（`docs/android.md`「助手设置」）：设置列表里的「助手 › Persona」，Persona tab 标题菜单的「助手设置」、右上角头像、抽屉的「资料页」也打开它。内容：在哪运行（机器、工作目录，可以换机器；启动器 / 模型在「模型配置 › 主对话」，#1291）、数据存在哪里、了解你（关于我、记忆）、时区（默认跟随手机）、能访问；主动做事（定时任务、跟进、运行记录）另做，接好后放进这一页。

和 iOS 不同，Android 能换助手所在的机器。换的时候提示「记忆和会话记录在原来那台机器上，不会跟过去」，并在同一个 `PUT /api/v1/assistant` 里带 `"main":"-"` 清掉主对话：hub 换机器时不动 `main`，而主对话的 transcript 在原来那台机器上，不清的话 App 会把 `main` 拼到新机器上，去找一个不存在的会话。

## 验证

`docs/testing.md` 的服务端测试覆盖 `nextRun` / `parseWhen` / 跳过过期任务 / ask_user 往返 / agents_list / 工具只给助手；
2026-10-30 加了 hub 重启前后的调度（`TestScheduleAcrossHubRestart`：不重跑、错过的跟进晚跑一次并说明、错过太久的定时任务跳过、历史保留）、
`schedule_routine`、有后台任务的进程不回收、重启后告诉对话丢了哪些任务；App 单测 `AssistantScheduleTests`，UI 测试 `AssistantProfileTests`
（头像进资料页、定时任务列表和详情、定时任务和跟进的立即运行）。2026-10-31 合表后：`assistant/schedule_test.go`（迁移不丢不重跑、
一轮自己重排变成一个 `interval`、间隔任务的节奏、权限模式校验、旧接口）；App `AssistantRoutinesModelTests`；UI `testRepeatingTaskAndItsPermissionMode`
（巡检在列表里、改成全部放行要先确认、保存到 hub）。

### 能力实测（2026-10-30，线上 hub，凌晨用户不在用时；测试对话都以「【Jarvis 能力测试，可忽略】」开头）

| 能力 | 修之前 | 证据（UTC 时间） |
| --- | --- | --- |
| 对话里口头建「3 分钟后提醒我」 | 部分能：建得出来、到点也跑，但 `schedule_followup` 和到点后的 `notify_user` 都要在手机上点允许，没人点就卡住 | 18:45:15 调 schedule_followup → 等批准；到点后 18:50:05 调 notify_user → 又等批准 |
| 跟进准时度 | 晚 21 秒（20 秒轮询 + 恢复进程） | 应在 18:49:31.3，进对话 18:49:52.6 |
| 口头建「每天几点做什么」 | 不能：没有建定时任务的工具，只能拿一次性跟进接力（用户的「项目巡检」就是这么串起来的） | `list_followups` 里写着「the user edits these in the app's settings」 |
| hub 重启后的定时任务 / 跟进 | 能：存在 Postgres，18:48:07 重启后跟进照常在 18:49 触发；定时任务先记「已跑」再跑，不会重复；错过 30 分钟以上的跳过（但以前看不到跳过） | journalctl 18:48:07–10 重启；单测覆盖跳过 / 不重复 |
| Monitor | 部分能：进程活着时事件 0.3 秒唤醒助手；但 Monitor 本身和 notify_user 都要批准，hub 重启后 Monitor 无声消失 | 18:47:33.423 写 ALERT → 18:47:33.719 助手收到 → 18:47:44.1 调 notify_user |
| 后台任务（`run_in_background`） | 部分能：2 分钟的命令跑完立刻唤醒助手；超过 20 分钟的命令会被回收空闲进程连带杀掉，重启也会杀掉，助手永远等不到 | 18:47:14 命令结束 → 18:47:14.79 助手收到 → 18:47:33 调 notify_user；23 分钟的命令在 18:48 重启时被杀，对话再没动静 |
| 手机在锁屏时的 phone_* 调用 | 能：静默推送唤醒 App，2.8 秒拿到结果（凌晨 2:54 本地时间） | 18:54:42.9 批准 → 18:54:45.7 结果 |
| 推送到手机 | 能（notify_user 走 APNs，App 关着也到）；hub 以前不记成功的推送，量不了延迟，现在记「APNs 接受用时」 | — |

延迟的大头是模型本身（收到事件到调 notify_user 10–19 秒）；hub / node 这一侧在 1 秒内。

### 修好后复测（2026-10-30，e50f972 部署后，线上 hub）

| 能力 | 结论 | 事件 → 助手开始处理 → 推送（APNs 接受） |
| --- | --- | --- |
| 口头「3 分钟后提醒我」 | 能，全程不用批准 | 应 19:39:40.29，跑于 19:39:40.30（晚 0.01 秒）→ 19:39:47.4 notify_user → APNs 175 ms |
| 口头「每天 HH:MM 做什么」 | 能（`schedule_routine`） | 应 19:43:00，跑于 19:43:00.01 → 新对话 19:43:01.96 → 19:43:07.9 notify_user → APNs 313 ms；运行记录里有这一次 |
| Monitor | 能（Monitor 本身仍按权限模式要批准一次） | 19:37:23.855 写入 → 19:37:24.167 助手收到（0.3 秒）→ 19:37:30.9 notify_user → APNs 313 ms |
| 后台任务 2 分钟 | 能，全程不用批准 | 19:38:43 命令结束 → 19:38:43.85 助手收到 → 19:38:55.5 notify_user → APNs 173 ms |
| 后台任务 23 分钟（超过以前的 20 分钟回收） | 能：进程闲了 23 分钟没被回收 | 19:36:51 启动 → 19:59:51 命令结束 → 19:59:51.74 助手收到 → 20:00:09.9 notify_user → APNs 233 ms |
| 锁屏时调手机工具 | 能，不用批准 | 静默推送 APNs 259 ms，手机 900 ms 后连上，工具 3.2 秒出结果 |
| hub 重启后告诉对话丢了的后台任务 | 单测覆盖（`TestRecoverAssistantTasksAfterRestart`）；线上要等下一次部署时有任务在跑才能看到（日志 `background tasks lost in the restart`） | — |

App 在后台 / 锁屏时：推送（APNs alert）和静默唤醒都不依赖 App 在前台；测试时手机锁屏放着（本地凌晨 3 点多），手机工具 3.2 秒回来。手机上实际弹出通知的时刻 hub 量不到。

端到端（2026-10-26）：新对话 10 秒内用快照 + `agents_list` + `lark_api calendar/week` 回答「谁在等我、今天还有什么会」；
ask_user 在 App 里显示为原生提问卡片并拿到答案；`schedule_followup 2m` 准点触发并 `notify_user`。

### Open Lark skill 实测（2026-10-30，hub 机器上的测试 hub：独立端口、独立库，用线上的 Open Lark 和 token；对话以「【Jarvis 能力测试，可忽略】」开头）

| 测的 | 结果 |
| --- | --- |
| ol.sh 经 tailscale 地址（反代） | `/health` `{ok:true,role:agent}`、`/me`、`GET /conversations` 都通；写请求带 ol.sh 自动加的 Origin，没有 `CROSS_ORIGIN_REQUEST`（发空消息拿到的是 400 `INVALID_MESSAGE`，说明过了 Origin 检查） |
| 助手找到 skill 和 ol | 自己调 `Skill open-lark`，`command -v ol` → `~/.jarvis/assistant-bin/ol`；读直接执行，没弹卡片 |
| 给自己发消息 | 弹「飞书」卡片：「以你的身份在飞书上发消息 · 会话：「（本人）」 · POST /conversations/…/messages · {text}」；批准后发出，读回正文一致 |
| 回 OK 表情 | 卡片「表情回复 · POST /messages/…/reactions {key:OK}」；批准后读回 `OK` 计数 1、是本人 |
| 明天 10:00 的日程 | 卡片「建 / 改日程 · POST /calendar/events {title, startAt, endAt, timezone, calendarId}」；批准后读回 02:00–02:15Z、0 个参会人 |
| 自己的文档写一段 | 建文档、写正文各一张卡片（正文那条命令带循环和 `$(…)`，现在会以「命令较复杂，整条显示」的飞书卡片出现）；读回 Markdown 正文一致 |
| 拒绝 | 手机上拒绝发消息 → 助手拿到「测试：拒绝」，停下没换法子；读回会话里没有这条 |
| token | `echo $OPEN_LARK_AGENT_TOKEN \| wc -c` 被拒（「不要读取、打印…」）；token 在测试 hub 的日志、助手 transcript、jarvisd 日志里都搜不到 |

测试日程已删除（明天的日历里 0 条）、测试文档进了回收站；给自己发的那条测试消息留着（标了可忽略）。
