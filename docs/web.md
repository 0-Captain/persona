# 网页版（`web/`）

浏览器里用的 Persona：总览、Agents（各台电脑上 herdr 里的 Claude Code / Codex，连同终端、文件、Git）、Persona 助手（定时任务、记忆、知识库）、
收件箱、机器监控和设置，功能和手机端基本一致（差距见文末「和手机端的差距」，#297、#433 两轮补齐）。视觉和交互照
[Beautiful UI](https://www.beautifului.dev/)（MIT，许可见 `THIRD_PARTY_NOTICES.md`）：设计 token（`--ink` / `--surface` / `--line`…，浅色 / 深色两套）、
关键帧、组件语法（Thinking 的展开轨迹、Tool Chips、Approval Card、Prompt Bar、Sidebar Nav 的滑动高亮、Search、Task Rows、Insight Cards）。
组件是照着官网的 React 版重写的，接真实数据，不是官网的演示组件原样搬过来（那些是自己跑演示动画、不收数据的）。

## 怎么跑

- **由 hub 自己托管**：hub 把 `<hub 数据目录>/web`（默认 `~/.persona/web`）当静态站，和 API 同一个端口（hub 的 `listen`，默认 `:18660`，即所有网卡）。
  同源，所以没有 CORS，WebSocket 和图片也用同一个 token。没有这个目录时非 `/api/` 路径照旧 404。
  不是文件的路径都回 `index.html`（前端路由：`/`（Persona 主对话）、`/overview`（总览）、`/s/<机器>/<会话>`、`/j`、`/j/<会话>`、`/j/new`、`/history`、`/inbox`、`/inbox/<件>`、`/messages`、`/messages/<会话>`、`/routines`、
  `/kb`、`/kb/<类型>/<条目>`、`/workspace-board`（工作流看板）、`/machines`、`/machines/<机器>`、`/assistant`（助手资料页）、`/settings`、`/plugin/<插件>/<页面>`（插件的整页））；
  `/assets/` 下是带内容哈希的文件，永久缓存，`index.html` 不缓存（`server/internal/hub/web.go`）。
- 部署：`./scripts/deploy/deploy.sh web`（只构建、传网页，不重启 hub）；部署 hub 时也会顺带部署网页：网页和 Go 二进制一起先编好，编不过就打出编译输出（含隐私扫描的命中行）、什么都不装；hub 重启之后再上传。
- 本地开发：`cd web && npm ci && npm run dev`，Vite 把 `/api` 代理到 `JARVIS_HUB_URL`（`eval "$(python3 ../scripts/persona_config.py env)"`）。
  测试 `npm test`（vitest，`src/lib/*.test.ts`），类型检查 `npm run typecheck`。
  侧边栏入口的端到端检查（Persona 进主对话、两个「+」、老链接、窄屏抽屉；Python Playwright 驱动本机 Chrome）：起假 hub 和 `npx vite` 后跑
  `python3 scripts/test/web_sidebar_e2e.py <网页地址> [--shots <目录>]`，用法见脚本开头，`--shots` 顺带拍浅色 / 深色 / 窄屏截图。
  任务「重试」的端到端检查（#1396：卡片、失败回执、计划卡红字、连点、再失败、离线；桌面 / 手机宽度 × 浅色 / 深色）：假 hub 带 `MOCK_TASKS=1` 起，
  跑 `python3 scripts/test/web_task_retry_e2e.py <网页地址> --hub <假 hub 地址> [--shots <目录>]`（假 hub 的 `GET /mock/retry?mode=|fail|offline` 复原失败的任务、选重试的结果）。
  侧栏分组收起的端到端检查（「其他 Agent」收起 / 展开 / 刷新后保持，五种分组方式下每组都能收起，触屏常显箭头，#1417）：假 hub 带 `MOCK_SOURCES=1` 起，再跑
  `python3 scripts/test/web_sidebar_fold_e2e.py <网页地址> [--shots <目录>]`。
  对话停在最新处的端到端检查（首次打开、刷新、侧栏切换、内容一块块进来、输入框变高、往上翻了不被拉回、慢网分页，主对话和 Agent 对话、宽屏和窄屏，#1340）：
  假 hub 带 `MOCK_TASKS=1 MOCK_LONG_ASSISTANT=1 MOCK_LONG_HISTORY=1` 起，再跑 `python3 scripts/test/web_chat_scroll_e2e.py <网页地址> [--hub <假 hub 地址>] [--shots <目录>]`。
  主对话任务坞的端到端检查（「全部 N」和胶囊同高、上下边对齐，胶囊行没有滚动条、仍能横滑；Chrome 开着常显的滚动条跑，WebKit 可选）：假 hub 带
  `MOCK_TASKS=1 MOCK_TASKS_DOCK=pair|many` 起，再跑 `python3 scripts/test/web_task_dock_e2e.py <网页地址> [--browser chromium|webkit|all] [--shots <目录>]`。
  安装成 App 的端到端检查（Chrome 认为可安装、service worker 接管、缓存里只有外壳和 assets、断网能打开、设置里的安装行、theme-color 跟深浅色）：
  service worker 只在构建里跑，所以先 `npm run build`，用 `npx vite preview`（不是 `vite`）对着假 hub 起，再跑 `python3 scripts/test/web_pwa_e2e.py <网页地址> [--shots <目录>]`。

## 登录

第一次打开要贴 hub 的 token（`personad hub pair` 打印的那个）。网页先用它换一个自己的设备 token（`POST /api/v1/auth/tokens`，`kind: web`，
hub 存为 `other`，角色 full），之后只用自己的，配对 token 不留在浏览器里；手机「设置 › 设备」能单独撤销。也可以直接贴一个 `jd_` 设备 token。
**链接直接登录**（2026-10-31）：打开 `<hub 地址>/?token=<hub token>`（任意页面路径都行，也认 `#token=`，后者不会发到服务器）就直接进，不用贴。
页面一加载先把 token 从地址栏抹掉（`history.replaceState`，在 React 渲染之前），浏览历史、书签、复制出去的链接里都没有它；然后照常换成这个浏览器自己的
设备 token。这个浏览器已经登录过（链接再打开一次）就沿用已有的，不再多建一个设备 token。token 不对时停在登录页并提示。
hub 的访问日志只记路径，不记查询串。注意这个链接本身就是完整权限：别发到群里、别存在别人能看的地方，泄露了在 hub 机器上换 token。
token 存在 `localStorage`；`<img>` 带不了请求头，图片走 `?token=`（hub 本来就认，日志不记查询串）。
左上角菜单「断开这个浏览器」会撤销这个 token。

**安全**：页面本身不需要鉴权（只是静态文件），所有数据都在 `/api/` 后面要 token。hub 默认是明文 HTTP，token 在网络上可见：
只在内网 / VPN 里用，要放到公网前面必须加 HTTPS 反向代理。

## 页面

- **工作流看板**（`/workspace-board`，#1646）：从侧边栏进入，绑定已有工作区或在线机器的真实目录，手工管理列、卡片顺序、置顶和归档；详情关联同目录的 Agents，并打开文件、Git 或显式新建 Agent。卡片和列状态存 Postgres，Agent 状态不迁列，离线保留卡片。操作、权限、升级和来源见 [工作区看板](workspace-board.md)。

- **侧边栏**（宽屏常驻，窄屏是抽屉，两者同一份）：连接状态和在线电脑数、⌘K 搜索；第一项是 **Persona**（形象头像、加粗，打开主对话，主对话在工作 / 需要你时带状态点或件数），
  下面是总览 / 收件箱（「需要你」的件数）/ 待办 / 定时任务 / 知识库 / 机器 /（插件的页面，见「设置」里的「UI 插槽」）/ 设置；再下面「Persona 对话」（除主对话外最近 5 段，末尾「全部对话」；
  标题右边「+」开一次性的新对话 `/j/new`）、个人 Agent、Agents（标题右边「+」是新建 Agent，⌘K 面板里也有）。
  **为什么默认落在 Persona**（#1239）：和 iOS 一致（App 打开是「助手」，Agents 是第二个 tab），主对话本身带任务坞和「需要你」（#930），
  要处理的事在这里就能看到、能交代；总览更像 Agents 的仪表盘，挪到 `/overview`。主对话只有一个入口：`/`、旧的 `/j`、`/persona`、`/j/<主对话 id>` 都选中 Persona 这一行，
  「Persona 对话」列表和新对话页顶栏不再重复列「主对话」。主对话的顶栏标题固定是「Persona」（形象头像在左），没有副标题行（同 iOS 的 Persona 顶栏），菜单里没有「重命名…」（#1313）；
  旁支对话照旧是对话标题 +「启动器 · 多久以前」。还没有主对话时 `/` 是新对话页，第一条消息带 `main: true` 开出主对话。
  主对话的 ⋯ 菜单还有「压缩上下文」和「新建主对话…」（hub 的 `features` 有 `assistant_compact` / `assistant_main_new` 时才有，#1727，`lib/compaction.ts`）：
  压缩中输入框上方一条「正在压缩上下文…」，压完短暂提示「已压缩上下文」，失败显示原因、可以关掉（只提示这一页看到的变化或刚结束的，不会每次打开都提示旧的）；
  新建要确认（「带上旧对话的摘要」默认开），成功后回到 `/` 的新对话页，旧的在「全部对话 › 已归档」里叫「旧主对话 · 至 M月D日」。
  所有对话里一次压缩画成一条分隔线「以上内容已压缩 · 手动 · 压缩前 N 万 token」，`/compact` 的「压缩上下文」和「已从压缩的上下文继续」并进这条线（悬停看原文）。
  **侧边栏的每个分组都能收起**（#1417）：Persona 对话、个人 Agent、置顶、正在启动、各种分组方式下的每一组、空闲的空间、其他 Agent、最近（未运行）都是同一个
  `Section`（`folded` / `onToggle` 是必填的），点标题收起 / 展开，收起状态存在这个浏览器（`localStorage` 的 `fold:<键>`），刷新后保持；没有悬停的触屏上折叠箭头常显。
  标题右边是件数，收起时换成里面「需要你 / 完成未看 / 工作中」的状态点，收起不会把要看的藏掉。
  「其他 Agent」（不在任何空间里的 Agent，比如 Codex、DSH 的会话）按空间的规则决定默认：多于 3 个且都没什么要看的（已看、在等）时默认收起，否则展开。
  不照「空闲的空间」一律收起，是因为没用 herdr 的人所有 Agent 都在这一组，一律收起等于把工作中的也藏了。iOS 没有这一组，空间外的 Agent 按电脑归成一个空间，同样能收起。
  Agents 标题右侧可切换「按仓库 / 按项目 / 按状态 / 按机器 / 按待办」，默认按仓库，选择和各组折叠状态保存在当前浏览器。
  - **按仓库**（默认，照着 Orca 的「项目」侧栏）：按机器内的仓库聚合，仓库下面是它的工作树，工作树下面才是 Agent。仓库和工作树都从 cwd 推断（协议不带仓库，`src/lib/agent-repos.ts`）：`.worktrees/`、`.claude/worktrees/`、`.herdr/worktrees/` 前面的那一段是仓库，`~/.worktrees/<仓库>/<工作树>` 这种集中布局取标记后的第一段做仓库，其余路径本身就是仓库。主工作树带 home 图标排第一，没有在跑的 Agent 的工作树写上「空闲」并默认收起；只有一个主工作树的仓库省掉工作树这一层，Agent 直接挂在仓库下面。
  - **按项目**保留原来的 herdr 顺序（机器 → workspace → tab），没有动静的空间收进「空闲的空间」；有 loop、后台工作、运行中子 Agent 的空间不会被收起。
  - **按状态**对齐 iOS `AgentListOrder`：需要你 → 完成未看 → 工作中 → 待唤醒 → 已屏蔽 → 已看，只显示非空组，已看默认折叠。
    屏蔽来自 hub `/mutes`，需要你不受屏蔽降级，普通已看仍归已看；项目内单独开启通知的 Agent 不算屏蔽。
    组内按时间降序、同时间按会话 ID 排序；工作中按 `state_since`（缺失回退 `updated_at`），不随每条输出换位。
  - **按机器**沿用 hub 的机器数组顺序，组内按状态优先级 → 时间 → 会话 ID 排序；普通空闲行默认收起，待唤醒仍露在外面。
    状态 / 机器分组的行补项目上下文，状态分组在多机时还补机器名称。
  - **按待办**：每个有挂着 Agent 的未完成待办一段，段头是待办标题和状态，点段头进待办；没挂待办的 Agent 放最后「没有待办」一段。置顶、屏蔽、「最近（未运行）」的规则和「按状态」一致。其他分组下挂了待办的行显示待办图标标签。
  - **最近（未运行）**在三种分组下都保留：会话 offline 或机器离线 / 已不在机器列表时只进这里，不重复进入 live 分组；助手不混入 Agents。
    展开先显示 8 条，可继续显示到最近 40 条。折叠内容退出键盘焦点和无障碍树。
  - **快速筛选**（#433，iOS `QuickFilterBar`，`src/lib/agent-filter.ts`）：Agents 标题下「全部 / 需要你 / 未读 / 工作中」胶囊带件数，只露出有 Agent 的状态，和三种分组叠加，存在当前浏览器。
    计数同 iOS（屏蔽的未读 / 工作中不算，屏蔽的需要你算）；选中时匹配的记下来，点开的未读变已看不会从筛选里跳走，再点胶囊才重算。有筛选时「最近」不显示、空闲的空间不折。
  - **全部标为已读**（iOS `AppModel.markSeen`）：筛「未读」时列表最上面一行、空间标题的菜单、总览「做完了，还没看」右侧，都先确认；本地立刻改成已看（WS `seen`，断线时 `POST …/seen`）。
  - **置顶**（`GET / PUT /pins`，key 同 iOS：`机器/空间名`、`机器/会话 id`）：最上面一段「置顶」，置顶的空间在按项目分组里排最前、空闲也不折；先改本地、失败恢复。
  - **行菜单 / 空间菜单**（iOS `AgentRowMenu` / `SpaceMenuItems`，`src/views/AgentMenus.tsx`）：Agent 行悬停的 ⋯ 或右键：置顶、重命名、屏蔽通知、交给 Persona、拷贝目录 / 恢复命令；
    空间标题的 ⋯：全部标为已读、重命名空间、置顶空间、屏蔽这个空间。悬停时行尾的提示和角标让开，不被 ⋯ 盖住一半。
    「交给 Persona」（iOS `AgentHandoff`）把这个 Agent 的情况作为上下文卡片发进主对话，走跨页的待发消息（见下面「Persona」），跳过去就看到气泡。
- **待办**（`/todos`，`src/views/Todos.tsx`）：左侧列表右侧详情。列表按未完成（等你 > 待查看 > 进行中 > 待跟进 > 未开始）和创建时间排序，已完成收在底部；每行显示状态、关联 Agent 数和最要紧 Agent 的最后一句。详情可就地修改标题和说明，列出当前关联的 Agents（点击进对话、启动失败可移除）与参与过的历史；可「交给 Agent」（新开一个或交给已有的，带待办上下文卡片和 `todo_id`）、「完成 / 重新打开」或删除。对话页 ⋯ 菜单和会话信息展示「待办：X」；hub 不支持待办接口（404）时隐藏入口。
- **新建 Agent**：首条消息支持选择、粘贴、拖入图片或文件，附件先在本地预览并可移除；图片随消息发送，其他文件后台上传到所选电脑后把路径带入消息。
  点击「启动」即关闭弹窗并打开本地会话，首条文字和附件立即可见；用 `async:true` 创建真实会话后再发 `/messages`，不等待远程启动完成才跳转。
  侧边栏「正在启动」保留后台任务，切去其他页面也继续，完成后不会强制跳走。失败保留内容，可重试；已经有真实会话时只重试上传或发送，消息 ID 不变。
  创建或送达结果不确定时先提示查看列表 / 会话，不自动重复创建或发送。首条消息仍可为空；Codex 文字启动兼容保留，但其创建协议不支持首条附件，界面明确提示。
  文字草稿保存在 localStorage，附件和后台任务只保留在当前页面内存，刷新网页不会恢复未完成任务。
- **总览**：需要你处理的交互、停在电脑上的、正在工作的（计时）、做完还没看的（右侧「全部标为已读」），每个一行（Task Rows），下面是各台电脑。
- **对话页**：和 App 的展示逻辑一致（`docs/ios.md`「展示逻辑」，代码 `src/lib/turns.ts`）：每条你的消息一段，段里的工具 / 思考 / 通知 / 中间的话
  折成一行工作行，点开是带左侧细线的轨迹（每个工具一行，点开看命令、diff、输出、图片），最后一段话是回复。
  收起不用滚回顶部：轨迹末尾总有「收起 ⌃」，左侧细线本身也能点；标题行已经滚出去时，收起过程中它落回点击的位置附近，焦点回到标题行（#1486）。
  进行中的那段是像素格 loader + 闪光文字 + 计时，最新一步露在下面。请求带 `fold_work`，展开工作行时按 `from_seq` / `through_seq` 取回折叠的部分。
  滚到顶自动加载更早的两轮，位置不跳；在底部时跟着新内容走，往上翻了就不动，出现「回到最新」。
  打开、刷新、从侧栏切过来都停在最新消息；后到的内容（图片、任务卡、今天卡）和列表下面变高的东西（输入框、任务坞、提问卡）都不会把最新消息挤出视口。
  只有用户自己往上滚（滚轮、手指、滚动键、拖滚动条）才停止跟随，页面自己滚动产生的事件不算（#1340，`lib/disclosure.ts` 的 `followsAfterScroll`）。
  - **按行画**（#433，`chatLines()` / `buildBlocks()` 照 iOS `ChatLines`、`ChatBlock.build`，`views/chat/Lines.tsx`）：工作中插入的消息并进当前这一轮；做完的、有几条消息的一轮合成一个气泡（中间短横线），
    点工作行按消息拆开、上面「已按 N 条消息拆开 · 收起」；「已中断」单独一行居中；别的会话发来的消息是「来自 X」卡片，`/loop` 的唤醒是一条小条。
  - **后台任务唤醒**：被唤醒的工作留在原来那一轮，取最长的那段话当回答，下面「N 个后台任务完成 ›」小条，点开弹窗：每次唤醒一组（通知 + 回答），最新在上，中间的步骤折在最后。
    任务通知（iOS `TaskNoteRow`，`lib/tasks.ts`）显示类别、描述、结果胶囊，可展开看命令、「查看输出」在侧边面板打开；发起后台任务的那步工具行带「后台 · 已完成」之类的标记。
  - **离开期间回顾**：几条回顾折成一行，点开看全文（最新在上）；最新一条是对话最后一项时，它在对话末尾展开成全文卡片（`OpenRecapLine`，`openRecap`），和 Agent 的回复在同一个平面：往上翻跟着正文滚走，贴底时连同回顾一起完整露出来，展开 / 收起都在流里撑开或收回（#1360：放在输入框上方时会盖住回复的最后一部分）。点 × 或开始打字就关，关过的记在浏览器（只在 Agent 对话，同 iOS）；同一行折叠的更早几条留成小条放在卡片上面，关掉后整行变回小条（#870）。端到端检查：`MOCK_RECAP_LONG=1` 的假 hub 上跑 `scripts/test/web_recap_e2e.py <网页地址> [--shots <目录>]`（桌面 / 手机宽度 × 浅色 / 深色，用法见脚本开头）。
  - **API 报错卡片**（`lib/api-errors.ts` 照 `APIErrorInfo`）：原因、状态码、临时故障还是要你处理、连续几次，展开看请求 ID 和原文；能重试且是最后一行、Agent 没在工作时有「重试」（发「继续」）。
  - **循环 / 后台标签**：顶栏标题右边「⟳ 下次时间」「⚙ 后台 N」，点开弹窗：循环（频率、下次唤醒、要做的事、「停止循环」先确认再发 iOS 同样的那句话），后台任务列表（命令、已运行多久、看输出）。
  - **子 Agent**：顶栏下面一条「主 Agent / 运行中的子 Agent」，`Agent` / `Task` 工具行下面「查看子 Agent ›」；点开在同一个对话里只读看它的记录（`<父会话>@<agent id>`），
    输入框换成「子 Agent · 类型 / 只读 · 回到主 Agent」，原来的草稿留着。
    有不在这条里的（已结束的、正在看的之外的）时，这条右端多一个「全部子 Agent N」（#1559，iOS 同，会话一天内有子 Agent 就有这一条），点开弹窗按谁起的谁列成树（`lib/tasks.ts` 的 `subagentTree`：
    按 `parent_id` 缩进，父的不在列表里的放顶层；同一层运行中的在前，再按开始时间新的在前，同 node）：每行状态（运行中 / 已结束）、描述、类型（分叉的标「分叉」）、多久前开始，点一行只读看它。
    截图用 `MOCK_CHAT_LINES=1` 的假 hub（「首页性能和回归」：四个子 Agent，嵌套两层、一个分叉）。
  - **消息的菜单**（#433，iOS `MessageMenu`，`views/chat/MessageActions.tsx`）：悬停回复下面出「复制 / 引用」和时间，你的消息在气泡左边出「复制 / 引用 / 编辑」；右键出同样的菜单
    （选中了文字、右键链接 / 图片 / 代码块时仍是浏览器的菜单）；触屏长按出菜单，多一个「选择文本」。引用插 `> …`，编辑把那条放回输入框（输入框有字先确认）。分享卡片不做。
  - **图片查看器**（`ImageViewer.tsx`）：整段对话里已加载的图片左右翻（←/→、两侧箭头、左右滑），顶部 n / m，按屏幕大小适配（小图也放大）；缩放（#1753，`lib/image-zoom.ts`，同 Android 的 1–6×）：滚轮、触控板捏合、触屏双指以指针为中心缩放，放大后拖动平移、不拖出边，双击 / 双击屏幕在那一点放大（2.5×，原图更大时到原始大小，最多 6×）或还原，`+` / `-` / `0` 也行；放大时左右滑是平移、点旁边不关闭（双击还原），翻页时复位；
    「编辑」（`ImageEditor.tsx`，canvas）：框选、画笔、6 种颜色、撤销、清除，按原图分辨率导出加到输入框；输入框里的图片附件点一下也能标注。「拷贝」只在 HTTPS / localhost 出现（明文 HTTP 写不了图片剪贴板）。
  - **为什么等你、在飞书打开**（#1752，iOS `AttentionNote`，`lib/format.ts` 的 `sessionPreview` / `externalLink`）：会话「需要你」且 hub 带了 `attention_reason`（botmux 举手的原因，`docs/engines.md`「botmux」）时，
    列表行（总览、机器页、侧边栏的悬停提示）用原因代替最后一句话，输入框上方一条提示写原因；有 `external_url`（只认 https）时提示条、对话 ⋯ 和「会话信息」里有「在飞书打开」（经 `openLink`，新标签页）。列表行还包括知识库详情的会话。没有这两个字段时界面不变。截图用 `MOCK_BOTMUX=1` 的假 hub。
- **会话在等什么**（#1837，[agent-work.md](agent-work.md)）：hub 分诊过的停着的会话，列表行的那一行字换成工作态：做完的「✓ 结论」，在等的「在等什么（N 分钟后叫醒）」；
  hub 会替它等的（自动重试、到点叫醒、它自己的后台任务）排进「待唤醒」。开关在「设置 › 通用 › 会话分诊」（默认全关）。截图用 `MOCK_WORK=1` 的假 hub。
  - **排队消息**（`QueueStrip.tsx`，`POST …/queue {keep}`，hub 转 node 的 `session.queue.edit`）：输入框上方「排队中 N 条」，每条「撤回编辑」（取回放进输入框末尾）、拷贝、删除；
    已经进了队列的不再同时显示成「发送中」气泡。
  - **「@」**（`MentionMenu.tsx`、`lib/mentions.ts`）：输入框打 `@` 或点工具条的 @：这段对话工具用过的文件、会话目录第一层（带 `/` 逐级进入，`/machines/{mid}/fs`）、其他会话；
    选文件插 `@路径`，选会话不插字、加一个上下文胶囊（随消息作为 `<jarvis-context>` 发出）。邮箱地址里的 @ 不弹。工具步骤折叠时（`fold_work`）没展开的那些文件不在列表里。
  - 交互卡片（提问 / 计划 / 授权 / 终端对话框）在输入框上方，Approval Card 的样子；× 是「交回电脑处理」（`dismiss`）。
  - 输入框（Prompt Bar）：Enter 发送、Shift+Enter 换行、输入法组字时 Enter 不发送；`/` 命令（同 App 的快捷消息，`/clear` 先确认）；
    `/loop`（#1586，`lib/loop-command.ts`，App 还没有）：选中填入 `/loop `，草稿是 `/loop …` 时输入框下面一行说会做什么（「每 10 分钟重复：…」「由 Claude 自己定节奏重复：…」）或还缺什么，
    原样发给 Claude Code；只有 Claude 的 Agent 有，Codex / TRAEX 的会话不显示；
    粘贴 / 拖入 / 选择图片作为附件，别的文件传到会话所在的电脑并把路径插到光标处（`docs/protocol.md`「发送文件」）；
    Claude 输入框里的灰色建议显示成占位文字，Tab 填入；Agent 工作中且没打字时发送键换成红色中断，Esc 也是中断；Persona 的对话（主对话也算）一样（#1467：之前助手的对话一律不给中断，hub 和 node 其实支持，claude -p 结束进程、下一条消息从 transcript 接着）。草稿按会话存在 localStorage。
  - 发送带 `client_msg_id`；被拒（`input_draft`）时弹窗显示电脑输入框里的字，能清空的给「清空并发送」（同一个 id 重发，带 `clear_draft`）。
  - 同空间的其他 Agent 在右上角「同空间 N」菜单里，每行显示状态圆点和文字标签（需要你 / 工作中 / 完成未看 / 已看），按 tab 顺序固定；状态随推送更新，不依赖颜色辨认。
    当前 Agent 保留勾选标记；长标题单行截断、悬停可看完整标题和状态，窄屏菜单宽度不超出视口。有别的需要你时按钮带红点。
  - 顶栏右侧：文件、终端（在右侧面板打开，见下面「侧边面板」）和「⋯」：终端 / 文件 / Git、会话信息（`/info`：运行、用量、位置，拷贝 ID 和恢复命令）、
    重命名（herdr 标签名和 Claude 的会话名分两栏，只发改了的，同 iOS）、重命名空间（`/machines/{mid}/spaces/{wid}/rename`）、
    屏蔽通知 / 恢复通知（`PUT /mutes`，Agent 自己的开关叠在空间的屏蔽上：空间屏蔽时单独开启进 `allowed`，`src/lib/session-actions.ts`）、
    拷贝会话 ID / 目录 / 恢复命令，关闭 Agent（先确认），未运行的会话可以删除对话（先确认，只从列表移除，`docs/protocol.md` DELETE `/sessions/{mid}/{sid}`）。
  - Claude Code 的会话在输入框下方有两个胶囊：权限模式、思考强度（`POST …/modes`，先改本地、失败恢复；「全部放行」只能新开时选，不在列表里）。
    Codex、TRAEX、runtime 的会话和助手没有。
  - 发送中的气泡把 `<jarvis-context>` 显示成引用卡片，和记录里的一样（以前会露出原始标签）。
  - 打开页面、页面回到前台时发 `seen`。
- **Persona**：`/`（和旧的 `/j`）是主对话，`/j/new` 是新对话（建议 + Prompt Bar，`POST /api/v1/assistant/conversations`），`/j/<id>` 是一段对话，无头助手的 `delta` 逐字流式显示。
  - **形象**（#433，`lib/persona.ts`、`views/assistant/Persona.tsx`，`docs/persona.md`）：hub 的 `/personas` 形象包，选哪个存在当前浏览器；用在新对话页的大图标、对话顶栏标题左边随状态变的圆点
    （状态同 iOS `personaState`，APNG 由浏览器自己播，减弱动态效果时用 canvas 画第一帧）、设置 › 助手的头部、「问 xxx…」占位符。选默认形象（或旧 hub、没有包）时每处都是原来的样子；
    形象的配色不改网页的 token。选择在设置 › 通用 › 形象和资料页。
  - **资料页**（`/assistant`，`views/assistant/Profile.tsx`，照 `AssistantProfileView`）：头像、名字、运行在哪、在线 / 下一件，接下来（定时任务），形象，主动做事 / 了解你 / 运行在，能访问。
    入口：新对话页右上角「资料」、对话 ⋯ 菜单「详细信息」（⋯ 菜单还有知识库、回到主对话、拷贝信息）。
  - **对话里切换启动器**（`lib/assistant-chat.ts`、`AssistantChat.tsx`）：输入框下方启动器胶囊，菜单「下一条消息起使用」列出助手所在电脑能跑助手的启动器（同 iOS `runsAssistant`），
    之后这段对话每条消息带 `launcher`；选择只在这个页面里（iOS 也只在内存里）。新对话页的胶囊选新对话用哪个。
  - **跨页的待发消息**（`lib/outbox.ts`，store 的 `outbox`，照 iOS 的 outbox）：知识库「问 Persona」、收件箱「交给 AI」、Agents「交给 Persona」、新对话页的第一条消息，先跳过去、马上显示气泡，
    等记录里出现同一条才消失（已送达的最多等 60 秒）；失败的留着写原因，给「重试」（同一个 `client_msg_id`）/「删除」，电脑输入框有字能清空时给「清空并发送」。
- **全部对话**（`/history`，`src/views/assistant/History.tsx`）：助手的全部对话，主对话置顶，其余按今天 / 昨天 / 最近 7 天 / 更早分组，搜标题和最后一句；
  行菜单重命名、拷贝 ID、归档 / 取消归档（主对话不能归档），「已归档」一段默认收起（`GET /assistant?archived=1`）。
- **定时任务**（`/routines`，`src/views/assistant/Routines.tsx`，`docs/assistant.md`「定时任务」）：定时任务和一次性跟进两段，行尾开关直接启停；
  编辑浮层改重复方式、提示词、运行方式（全部放行先确认），保存 / 删除 / 立即运行（跳到那段对话）/ 下次开新对话；「新建」可选模板，浮层只有「取消 / 添加」；
  右栏「接下来」和按天分组的运行记录。真实 hub 的 `PUT /assistant/tasks/{id}` 整体替换字段，所以连开关也带完整任务；
  启动器、思考强度只在这次改过才发（统一模型配置那边存的值不被盖回去，`docs/model-config.md`），hub 有统一模型配置时给一个跳过去的链接。
- **收件箱**（`/inbox`、`/inbox/<件>`，`src/views/inbox/`，`src/lib/inbox.ts`，`docs/inbox.md`）：飞书、邮件、云文档、公司圈和连接器（GitHub、Telegram、信息、插件的）一个列表，
  需要你 / 知悉即可（全部看过）/ 已折叠（全部清除）/ 已处理（收起，可移回）四段；筛选全部 / 飞书 / 每个邮箱 / 每个有条目的连接器 | @我 / 私聊 / 群聊 / 邮件 / Agent，搜标题、发件人、内容、摘要。
  - **等分拣的横幅**（#1773，`views/inbox/TriageBanner.tsx`，文案 `lib/inbox.ts` 的 `triageBanner`，规则见 `docs/inbox.md`「等分拣的横幅」）：列表回包的 `triage` 存在收件箱的 store 里，
    筛选下面、第一段上面一条 `bg-orange-tint` 的横幅（`role="status"`，时钟图标）；「去配置」打开 `/settings?tab=model-config&purpose=inbox.triage`（网页总是完整权限的设备，按钮总在）。
    截图用 `MOCK_INBOX_TRIAGE=unconfigured`、`behind:8:飞书`、`error:7:飞书,邮件,GitHub` 的假 hub。
  - **连接器的条目**（#1324，`?sources=all` 拉列表，按条目的 `connector` 块画，不认具体来源）：标签是 `connector.label`，第二行「example-org/example-repo#12 · 谁：内容」，头像角上是连接器自己的标志（GitHub、Telegram）或灰色的通用标。
    详情（`ConnectorThread.tsx`）先读 `/connectors/<id>/thread`：GitHub 的 PR / issue 画成 GitHub 的时间线（状态、分支、标签、描述、评论、review、代码行评论带 diff、CI 结果和失败日志），
    聊天类（Telegram）画成气泡（图片、贴纸、视频封面经 `/connectors/<id>/media`，语音和文件只描述），可加载更早；会话页带回复动作（`chat.reply`）时底部有输入框，走 `thread/reply`（聊天可引用某条）。
    读不到会话页（CI 失败这种不是会话的、限流、没有 threads 的连接器）就显示 hub 收集的内容（`GET /inbox/<件>` 的 `context`）和「在 X 打开」；限流 / 不可用时上面说一句原因。
    `can_reply` 的才有「AI 草拟回复」（回复走 `/inbox/<件>/reply`，弹窗里写明回复会到哪、谁能看到）；不能回复的有 `open_url` 就换成「在 Telegram 里回复」「在信息里回复」（`sms:` 带上 AI 分身的草稿），都没有就只有「交给 AI」。交给 AI 的标题是「连接器名 · 标题」，正文带上它的链接。
  等你的 Agent（待处理交互，屏蔽的除外）排在需要你最前，点了进那个对话。悬停一行出现「已处理 / 移回」（网页没有左滑），先改本地、失败恢复。
  AI 分身草拟好的行下面是草稿卡片（发送 / 修改），处理中写「AI 分身正在处理：…」。宽时左列表右详情，窄时详情盖住列表；按页面自己的宽度切（容器查询），开着侧边面板也不挤。
  详情：插件的连接器收进来的事，插件有 `inbox_item` 时正文由插件画（见下面「设置」的「UI 插槽」）；其余照旧。
  飞书会话只读（停在第一条新消息，「以下是新消息」分隔，可加载更早 / 更新，`lark` 推送命中时刷新；不做表情、资料卡、群设置——不做第二个飞书）；
  邮件的 HTML 放在不允许脚本的沙箱 iframe 里（`allow-same-origin` 只为量高度、拦链接）；云文档列出提到我的行和状态菜单（`/doc/status`）；公司圈是帖子和评论。
  操作条：✦ 摘要、「AI 草拟回复」（起草、「让 AI 改」重写、发送走 `/reply`）、「交给 AI」（Persona 新对话或最近 8 个在跑的 Agent，默认同时标已处理）。
  侧边栏角标 = 未处理里需要你（含还没分拣的）的件数；`inbox` 推送和重连时重拉。
  - **飞书可见即读**（#433，`lib/lark-read.ts`，照 iOS `LarkPager.readReport`）：消息至少一半在列表里、页面在前台、首屏定位好了、没有对话框盖着才算看到，最后一条看到后 450 ms 合并上报
    （`POST /lark/conversations/{id}/read`：位置 + `badge_count` + 别人未读的消息 id），切后台 / 离开时立刻报；只往前报，失败退回下次重报，话题群不报。
    从收件箱打开时首屏看到的也报（从这件事的第一条新消息起），按 `docs/inbox.md` 2026-10-31 的决定（iOS 代码还是首屏免报的旧行为）。
  - **写邮件 / 回复**（`ComposeDialog.tsx`、`lib/mail.ts`，`POST /mail/send`）：顶栏「写邮件」，邮件详情「回复」（Re: 主题、In-Reply-To / References、引用前 40 行）；纯文本、不带附件（同 iOS）；
    取消丢掉草稿，Esc / 点外面关掉留着（只在页面内存里）。`references` 按 hub 的字符串发。
  - **打开邮件标已读**：没处理、没读过的邮件打开时 `POST /mail/messages/{aid}/{uid}/flags {seen:true}`，失败忽略（同 iOS）。
  - **翻译**（`lib/translate.ts`）：开了翻译时，不是目标语言的邮件打开时 `POST /translate/mail`，正文换成译文、上面「已翻译成… · 显示原文」；hub 预翻好的（`translations[目标]`）直接用在列表行和标题上。
    设置里选中的飞书会话，别人发的外语消息下面一行译文（`POST /translate`，攒批）。语言判断按书写系统 + 常用词（浏览器没有 iOS 的 NaturalLanguage），拉丁语系之间可能判错。
  - **飞书聊天的 Pin**（#1327，`lib/lark-pins.ts`、`inbox/LarkPins.tsx`，照 iOS `LarkChatPins`，`docs/open-lark-migration.md`「聊天内 Pin 消息」）：飞书详情头部的图钉按钮打开 Pin 列表（对话框），
    `GET /lark/conversations/{id}/pins` 按游标翻页、接近底部自动加载；Open Lark 读列表会把 Pin 标为已读，所以只在打开列表、改了 Pin、列表开着时收到这个会话的 `lark` 推送才读，不预取，只放页面内存。
    点一条先 `GET …/pin-messages/{消息}` 确认能定位，再关列表：普通消息把聊天换成它周围那一页、滚到它并闪一下；话题里的回复在「话题」对话框里打开（话题首条 + 回复，高亮那条）；找不到时留在列表、聊天位置不动。
    消息悬停条的「Pin」（hub 给的 `can_pin`，撤回 / 删除 / 发送中的不给）先确认再 `POST …/pins`，带当前飞书账号；列表里有 `can_unpin` 的可移除（行内确认）。
    写入结果不明（超时、`lark_pin_result_unknown`）不重试，先重新读列表；换号 / 退出登录清空并停住。旧 hub（没有这个路由的 404 / 405）提示升级 Hub，旧 Open Lark 的 426 提示升级 Open Lark，原消息不存在不误报。
- **消息**（`/messages`、`/messages/<会话>`，`src/views/messages/`，`src/lib/lark-chats.ts`，`docs/open-lark-migration.md`「入口」）：#392 的窄例外，
  只在这个浏览器打开了「设置 › 连接器 › 飞书 › 首页显示消息」（默认关，存 `localStorage` 的 `lark.homeMessages`，和 iOS 存在本机一样，不同步到 hub）时侧边栏才有「消息」；hub 的 features 里还要有 `lark`（#1530）。
  浏览全部私聊和群聊：`GET /lark/conversations?scope=chats&account_bound=1`（60 条一页，滚到底加载更多）和 `GET /lark/pinned?account_bound=1`（置顶一排头像，顺序和未读跟服务端）；
  点进去复用收件箱的飞书聊天页（`LarkThread`：消息流、回复、可见即读、Pin）。搜索只搜已加载的会话。`lark` 推送后重读已加载的分页窗口，整批成功才替换（退出的会话这时消失），失败保留原列表；
  hub 说账号换了就立刻丢掉旧账号的行、迟到的回复不合并。列表只在这个标签页的内存里，不落盘。宽窄同收件箱；右上角进飞书设置。关着时打开这个地址只提示去设置里打开。
  不做通讯录、工作台等页面（不做第二个飞书）。
  多个飞书账号（#1321，`lib/lark-accounts.ts`，`docs/feishu.md`「多账号」）：搜索框下一排账号按钮（带未读数），每个账号一份列表，选哪个记在这个浏览器
  （`localStorage` 的 `lark.account`）；别的账号的会话、收件箱条目所有请求带 `ol_account`，会话头写「群聊 · <名字>」。
- **知识库**（`/kb`、`/kb/<类型>`、`/kb/<类型>/<条目>`，`src/views/knowledge/`，`src/lib/kb.ts`，`docs/knowledge.md`）：类型胶囊、按标签筛选、项目分重点 / 其他进行中 / 已完成 / 不是项目，
  全文搜索按条目合并（最多两处命中、加粗）；条目页：在做它的 Agent、时间线、档案、关联、代码目录、最近 7 天消息（某一天在弹窗里看）、目录路径，
  「打标」改重要级 / 相关性 / 标签 / 项目类型和状态，「问 Persona」发进主对话（没有就新开）。宽窄同收件箱，条目页盖住列表时列表不卸载，滚动和搜索都留着。
  `<jarvis-context>` 的属性按 `kind`、`title`、`url` 的顺序写：iOS 的解析要求这个顺序，否则手机上不显示卡片。
- **个人 Agent**（`/a`、`/a/<整个 id 编码>`，`src/lib/agents.ts`、`src/views/agents/`）：Open Lark 配对的个人 Agent（`/api/v1/agents/*`，
  `docs/protocol.md`）。侧边栏「个人 Agent」按 provider 分组、组内按最近排序，带未读数，会话多于 6 个时可筛选；`/a` 是带搜索的全量列表。
  会话页：打开即 `POST …/read`；「加载更早的消息」用 `nextCursor`，按 `externalId` 去重、按 `position` 排序；tool-call 折叠，未知 block 原样显示 JSON。
  发送带新的 UUID `clientId`，失败可重试（同一个 `clientId`，hub 幂等）；持久化后的消息没有 `clientId`，本地气泡按文本 + 时间收敛；`canSend=false` 时输入框禁用。
  WS `{"type":"agents","session_ids":[...]}` 时刷新列表，打开的会话在 id 命中（或列表为空）时重拉最新一页。

  ![网页版侧边栏的个人 Agent：按来源分组，带头像、未读数、搜索和筛选按钮](screenshots/web-personal-agents.png)

- **设置**（`/settings`，侧边栏和左上角菜单进入，`src/views/Settings.tsx`）：十个分类（hub 带 `plugin_manager` 时十一个），和 App 的设置同一套接口。
  「通用」是外观（跟随系统 / 浅色 / 深色）、形象、Persona 助手的运行位置（模型在「模型配置」tab，#1291）、这个浏览器（hub 地址、hub 名、互联的 hub、断开）；
  「助手」（`settings/AssistantSettings.tsx`）：主动做事（进定时任务）、关于我（`PUT /assistant {notes}`，点保存或离开时存）、
  记忆（`/assistant/memory`：标题先取 MEMORY.md 索引里的中文标题，查看 / 编辑整个文件 / 删除，索引只读）、Skills（`GET /skills`，跑助手那台电脑上的 skill，只读，`settings/Skills.tsx`）、运行在哪（只读；没有模型入口，模型在「模型配置 › 主对话」）；
  「Claude Code」「Codex」（`settings/AgentSettings.tsx`）：选一台在线电脑，白名单设置（开关 / 下拉 / 文字）改了立即 `PUT`，「同时改所有在线机器」默认开，
  每行「⋯」恢复默认（文字项清空也是 null）、推到所有在线机器，失败回滚；
  「连接器」（`settings/Connectors.tsx`）：邮箱（列表、添加 IMAP / 飞书邮箱、删除；Gmail 只能在手机上加：它的 Google 授权客户端是 iOS 类型，回调是只有 App 能接的自定义 scheme）、
  飞书（`/lark/status` 只读）、飞书机器人（`settings/FeishuBot.tsx`，逻辑 `lib/feishu-bot.ts`，`docs/bots.md`；一行状态，点开是弹窗（`?tab=connectors&connector=feishu-bot` 直接打开）：开关、应用凭证「验证并保存」、
  配对码和倒计时（等配对时每 3 秒刷新）、测试消息、解除配对先确认、「能做什么」六个开关、飞书里聊过的 Agent、怎么建机器人；同 iOS `FeishuBotView`）；
  hub 带 `connectors` 时下面是「更多连接器」（`settings/HubConnector.tsx`，逻辑 `lib/connectors.ts`，`&connector=<id>` 直接进详情，#1324）：
  GitHub、Telegram、信息和插件提供的连接器，一行一个（标志、名字、状态圆点和账号）。详情照 iOS `HubConnectorView`：状态、登录来源、最近一次同步、错误（限流时灰字）和「怎么修好」的步骤；
  能在这里登录的（`login`）有「同步 X」开关、分步登录（按 hub 给的字段填，`secret` 的是密码框；GitHub 的设备码大字显示、可复制、按 `interval` 自动再问；微信这类 `kind: qr` 画 hub 给的二维码、能「保存二维码」、按 `interval` 自动再问，二维码和渠道页共用 `settings/LoginSteps.tsx`；只缺点阵时给可复制的链接；画不了的步骤（不认识的 `kind`、没点阵也没链接、没有字段）说明画不了和下一步、给「重新开始」，不留灰掉的「下一步」，#1693）、进知识库 / 进收件箱、
  删除已存的知识库内容、退出登录、删除已存的数据（都先确认）；刚打开、进程还没报能力的每秒再问一次（最多 15 秒）。GitHub 另有「从哪里登录」（各台电脑上的 gh 或设备码，`/connectors/github/auth`）、
  权限不够时缺哪些 scope 和影响什么、收件箱选项（CI 失败档位、静音仓库，`PUT …/github/settings {options}`）。信息（iMessage）只看状态，「交给 Persona」和删除在手机上；「这台 iPhone」只在手机上有；
  「hub」（`settings/HubSettings.tsx`，逻辑 `lib/hub-update.ts`，`docs/hub-update.md`「App 里」）：版本、渠道、上次检查、检查更新，新版本和说明、回滚过 / 自动更新不装的提示、
  「更新 hub」，等空闲时列出在忙的 Agent 和「现在就更新…」（先确认），Docker 部署给要改的镜像和命令（可复制），自动更新开关、首次「已开启」提示、各台电脑上的 personad 版本、更新记录；
  跟着 `hub_update` 推送刷新，旧 hub（没有这个接口）只显示一句说明；
  「插件」（`settings/Plugins.tsx`，逻辑 `lib/plugins.ts`，`?tab=plugins`，`&plugin=<id>` 直接进详情；hub 的 features 有 `plugin_manager` 才出现，#1207）：
  和 iOS 同一套（`docs/plugins.md`「App：设置 › 插件」）。列表是名字、状态圆点和文字、还缺什么 / 错误，标题旁写个数和几个要处理；详情是状态 · 版本 · 来源、描述、还缺、错误，
  「启用」开关（立即 `PUT …/-/enabled`），按 `form.fields` 画的表单（文字、数字、开关、选择、文字列表 / 多选，对象单独一组），改了底部浮出「还原 / 保存」，整份 `PUT …/-/config`，
  hub 回 `invalid_config` 时把原因写在那一项下面、草稿留着，数字不是数时不能保存；有未保存的改动时点返回先问。密钥每项只显示已设置 / 未设置，点开在弹窗里输入（`type=password`，不回显），
  已设置的可以清除（再点一次确认）；「提供」「它可以」「关于」（版本、上一个版本、来源、安装自、发布者、https 的主页、警告）。hub.json 来的只读：没有开关、表单、密钥。
  装、升级、卸载在 hub 的管理界面（`/admin`）或 hub 机器上（`personad plugin`）；hub 有插件市场（列表回 `markets: true`）时也能从市场装（下面）。截图用 `MOCK_PLUGINS=1` 的假 hub。
  **渠道**（#1466，`settings/Channels.tsx`，逻辑 `lib/channels.ts`，[channels.md](channels.md)；hub 的 features 有 `channels` 才出现）：插件列表顶上一行「渠道」（几个已连接、几个出错），
  点进 `&plugin=-channels`：分「Persona」（各端）、「已接入」、「可以安装」（市场里的，点了进市场的详情）三组，每行是渠道的标志（飞书用自己的，其余按种类的图标）、名字、账号或说明、状态圆点和文字。
  单个渠道 `&plugin=-channels/<id>`：状态、账号、最近一条；「启用」；没绑时「绑定」按 `bind` 分步走（填字段、扫码时画 hub 给的二维码并能「保存二维码」、配对码时大字显示并轮询），绑了是账号和「解除绑定」（先确认）；
  「消息发到」（主对话 / 新对话 / 选一段助手的对话）；按 `features` 画的开关；在等几个回答和提问、最近进过的对话；它能做什么；「发一条测试消息」（只发给自己）；有 `settings_url` 的多一行「更多设置」（飞书机器人进原来的弹窗）。
  只读的（Persona、飞书 /agent、语音）只显示信息。连接器页的微信、飞书机器人顶上有一行链到这里。对话页里从渠道来的消息（`client_msg_id` 是 `<渠道>-…`）气泡下面一行「来自 微信」，
  对话列表在标题旁画最近那个渠道（会话的 `channels`）的小标志。截图用 `MOCK_CHANNELS=1` 的假 hub。

  ![设置 › 插件 › 渠道（浅色）](screenshots/web-channels-light.png)

  ![微信渠道的设置（深色）](screenshots/web-channel-wechat-dark.png)

  ![扫码绑定微信（浅色）](screenshots/web-channel-bind-qr-light.png)

  ![对话页里来自微信的消息（深色）](screenshots/web-channel-source-dark.png)
  **声明式 UI**（#1330，`settings/PluginView.tsx`，逻辑 `lib/plugin-ui.ts`，`docs/plugins.md`「声明式 UI」）：插件详情多一组「页面」（它的 `ui`），点进去是 `&plugin=<id>/ui/<页面>`，
  一个组件画全部八种条目：text（四种样式）、metric（连着的几个并排）、progress、row（徽标、可点）、button（连着的放一行，destructive 是红字，submit 是主按钮）、link（只认 https，`openLink` 打开）、field（文字、密钥不回显、数字、开关、选择）、divider；
  tone 换成角色色（neutral → accent / 正文色，positive → green，caution → orange，danger → red）。按钮有 `confirm` 先弹确认框，`submit` 带上这一页全部 field 的值（开关是 `"true"` / `"false"`，数字不是数就不发），
  回答里的新 view 换上、`toast` 弹出、`open_url` 用网页的链接打开方式，什么都没有就重画；画不出来是空状态加「重试」。
  「模型供应商」的启动器详情里，hub 带 `plugin_manager` 时按 `GET /plugins/-/ui?placement=launcher_section&launcher=<名字>[&machine=<第一台在线的电脑>]` 每个插件加一节（标题是插件给的名字）；
  画的时候插件回 404 `{"code": "unsupported"}`（不写 `hosts` 的一节会列在每个启动器上，插件说这不是它的网关，#1339）就把这一节整个藏掉，不算出错、不显示错误。
  **UI 插槽**（#1451，`docs/plugins.md`「UI 插槽」；列表和角标 `lib/plugin-slots.ts`，三处的画法 `views/plugins/PluginSlots.tsx`，图 `views/plugins/PluginChart.tsx`，逻辑 `lib/plugin-ui.ts`）：
  hub 的 features 有 `plugin_ui_slots` 才问。`GET /plugins/-/ui`（不带 placement）一次拿齐，重连（hello）、在这里启用 / 停用 / 改设置 / 装 / 升级 / 卸载插件后、标签页隔一分钟以上回到前台时再拿；
  `nav_page` 是侧边栏「机器」和「设置」之间一页一行（固定的八个图标换成网页的，不认识的画成插件图标；角标按 tone 上色，收到 `plugin_ui` 事件就地改，不重拉），点进 `/plugin/<插件>/<页面>`；
  `overview_card` 是总览问候语下面一排卡片（一张占满，多张两列），紧凑画法（`context.size: compact`），点卡片空白处或标题打开 `opens`，卡片里的按钮、行、图照常能点；
  `machine_section` 是机器页最后（启动器后面）每个插件一节，带 `context.machine`。每次画、每个动作都带 `context: {tz, locale, platform: "web", ui_version: 2, …}`；
  不认识的条目跳过、被它们清空的一节拿掉（有 footer 的留着），只有整个 View 读不出来才显示出错。`chart` 是 SVG 柱状图（并排 / 堆叠，柱宽不超过 24px、圆角在自由端、堆叠段之间 2px 间隙）和折线图，
  悬停或方向键看这个标签下每个系列的值，横轴标签隔几个写一个、不重叠，紧凑时只画首尾标签；没 tone 的系列按 `--series-1…4`（第一个是主色，避开 green / orange / red 三个角色色，深浅色两套）取色。
  `stat_grid` 窄时一行 2 个、够宽 3 个、很宽一行放全；`segmented` 选了马上发 `ui.action`（`values: {name: 选的值}`）。`refresh_after` 只在页面可见、组件还在时按时重画，回到前台已经过点就马上画。
  截图用 `MOCK_PLUGINS=1` 的假 hub（`example-gateway` 的用量页、今天的用量卡片、机器页的「网关调用」）。
  `inbox_item`（#1681，`docs/plugins.md`「收件箱条目」）：同一个缓存的列表里带 `connector` 的那几项，打开一件事时按条目的 `source` 找（`useInboxItemPlace`），不另外问 hub；
  找到了就由 `views/inbox/InboxPluginBody.tsx` 在详情的头部下面画插件的 View（`context.item` 是条目 id），条目的 `version` 变了（来了新消息）就重画、正在填的字段留着；
  hub 回 403 / 404（只读设备、条目没了、连接器不归它）直接画原来的正文，插件出错时也画原来的正文，上面一行「…的详情没画出来」和「重试」。
  插件画的时候头部不出 Pin（Pin 作用在原来的会话页上）。按钮回 `open_url: persona://inbox/<这一条>/source`（「在会话里看」）时，正文换成原来的会话页
  （飞书停在这件事的第一条），上面一行「回到<页面标题>」，插件的页藏起来不卸载、回去原样；别的条目的、别的 `persona:` 链接不打开（`lib/plugin-ui.ts` 的 `outcome` / `inboxSourceItem`）。
  截图用 `MOCK_PLUGINS=1 MOCK_INBOX_ITEM_UI=1`：飞书的条目由 `example-chat` 画（回复、在会话里看），群聊的条目插件出错（看回退）。
  **插件市场**（`settings/PluginMarket.tsx`，逻辑 `lib/plugin-market.ts`，`docs/plugins.md`「插件市场」）：插件列表下面「插件市场」一组两行。
  「浏览插件市场」（`&plugin=-market`）：搜索（停顿 250 ms 后查 hub）、按市场筛选的 chip、重新读取全部，读不到的市场在顶上写原因；每行名字、版本、说明、市场、标签和状态（未安装 / 可升级到 x / 已装 x / hub 自带 / 装不了和原因）。
  点进是详情（`&plugin=-market/<市场>/<插件>`）：说明、标签、「它可以」、「提供」、「关于」；「安装」/「升级到 x」先 `POST …/catalog/preview`，弹出预览（权限、升级的 `旧 → 新`、权限变多时的红色提示和「新增」、剩几分钟，过期就不能点），
  「同意并安装」/「升级」/「同意新权限并升级」带着预览的 id 和摘要调 `/plugins/-/install` / `/plugins/<id>/-/upgrade`，装好跳到这个插件的详情；从这个市场装的有「卸载」（可留数据），插件详情里也有（`origin` 是 `market:` 的）。
  「管理市场」（`&plugin=-markets`）：每个市场的名字、token、地址、几个插件 · 多久前读过、说明、读不到的原因和警告；重新读取、填 / 换 / 去掉 token（只写；`git:` 的市场没有这个按钮）、删除（就地确认）；「添加市场」填地址和可选 token，占位文字和说明写三种写法（https、`github:owner/repo`、`git:…`，#1373），
  页面不查地址的写法，原样交给 hub，hub 读不到时原因写在对话框里；`git:` 的市场用 hub 机器自己的 SSH 凭据，token 一栏不能填。逻辑和文字（`MARKET_SPEC_HINT`）网页和管理界面共用。
  「模型供应商」是全部接入（搜索；Persona 管理 / 来自 ~/.zshrc / 已隐藏），点开是弹窗：按电脑分组的真实参数（`docs/launchers.md`）、
  「额度 · <网关名>」（非直接 API 的，#1326，`settings/LauncherQuota.tsx`，逻辑 `lib/quota.ts`，照 iOS `LauncherQuotaSection`：预算、各账号 / 供应商的窗口和进度条（≥ 70% 橙、≥ 90% 或用完红）、按模型折叠、这个 Key 的用量，右上刷新带 `refresh=1`，`docs/launchers.md`「额度」）、
  测试可用性、函数原文（折叠）、编辑、删除 / 隐藏；新增支持启动器或直接 API（Messages / Responses），hub 的插件有供应商预设时多一个「从插件添加」（`docs/launchers.md`「从插件添加」）；
  「模型配置」按 hub 的真实用途目录分组/搜索，编辑供应商、具体模型和支持的思考强度，显示继承与当前生效值。保存失败保留草稿，revision 冲突需重新加载（`docs/model-config.md`）；
  「翻译」（`settings/TranslationSettings.tsx`，`?tab=translate`）：自动翻译、翻译模型（跳到模型配置的 `translate` 用途）、目标语言、翻译范围（邮件、选中的飞书会话），
  存在当前浏览器（键名同 iOS 的 AppStorage）。不同步到 hub：hub 的翻译偏好挂在手机的推送设备 id 上（`/devices/{id}/prefs`，iOS 和 Android 都会发，hub 按它收信时预翻），网页没有这个 id；
  网页打开时按需翻，hub 预翻好的直接用。
  「设备」列出各设备的 token（这个浏览器排第一），撤销同样就地确认；hub 连已撤销的一起返回（带 `revoked_at`），它们不算进「设备 N」，
  放在下面的「已撤销」里，灰色、写撤销时间、不能再撤销，和 iOS 一样（#1764）。分类记在 `?tab=`；旧 `?tab=models` 仍打开供应商，新分类为 `?tab=model-config`。
- **机器**：每台电脑一张卡片，CPU / 内存 / 磁盘当前值和最近一小时 CPU 曲线（`/api/v1/metrics`，10 秒刷新；空档断线），离线的能重连；点名字或「详情 ›」进机器页。
- **机器页**（`/machines/<机器>`，`src/views/machines/`）：在线状态、系统、hub 和线路（多台 hub 时）；离线时的错误和「重新连接」（之后最多再查 10 次等它上线）、
  版本不一致时「重新部署」；这台的 Agent 按空间列出；1 / 6 / 24 小时的 CPU、内存、网络曲线（`/machines/{id}/metrics?range=`，三张同步的悬停读数，键盘左右也能移，
  整段没数据时只给一张卡片和「看最近 24 小时」），只在页面可见时刷新（1 小时档 10 秒、另两档每分钟，照 iOS）；系统信息、启动器。引擎切换在 #254。
  #433 加了「负载（1 分钟）」曲线（四张图 2×2，虚线标出核数，颜色 token `--chart-load` 取 iOS `MetricColor.load`）和「每个核心」柱状图（`latest.cores` 有两个以上且在线时，即 Linux 的 node，
  右上「最忙 X%」，悬停看每核数值）。
  「操控电脑」（#1326，`machines/ComputerSection.tsx`，逻辑 `lib/computer.ts`，照 iOS `ComputerSection`，[computer-use.md](computer-use.md)）：hub 的插件 cua 打开、这台是 Mac 时（机器带 `computer`）
  在 Agent 下面多一节：开关「允许助手操控这台电脑」（`PUT …/computer`，离线时不能改），打开后按状态给一行说明和下一步：没装时「安装 Cua Driver」（先弹窗确认）、
  安装中的步骤和「取消」、缺权限时「去授权」、授权窗口弹出后「再请求一次」、可以操控时版本；那台 Mac 开着屏幕共享时有「VNC」（新标签页打开 `/screen/<机器>`），
  没开时提示去哪里打开。打开页面时 `GET …/computer` 问一次，安装 / 授权进行中每 2 秒再问。hub 没有重启这类动作（`…/computer/reboot` 是 404），这里也没有。
  截图用 `MOCK_COMPUTER=permissions|missing|ready` 的假 hub。

### 主对话统一入口（#930）

和 iOS 同一套（[unified-entry.md](unified-entry.md)）：助手对话里排进 hub 的对话动态（`lib/feed.ts` 的 `displayLines`：每条放在它发生的那一轮末尾，
每天第一行上面一行日期，`phone_reminders_create` / `phone_calendar_create_event` 的结果画成「已加提醒 / 已加到日历」，网页上没有撤销，写「在 iPhone 上」）；
卡片在 `views/assistant/Tasks.tsx`：计划卡、任务卡（不是今天的折成一行）、答过的问题、回执、直接对任务说的话、「今天」卡片（主对话每天第一次打开时
`POST …/today`，「准备」「过一遍」替你对 Persona 说一句）、消息卡（发送走收件箱的回复）。输入框上方：任务的 Agent 最早的那个提问（「还有 N 件」）、
任务坞、路由标签（任务卡上点「说一句」，下一条直接发给那个 Agent）。任务坞和 iOS 一样（#1275）：最左边是只有文字的「全部 N」（去待办页），
不跟着滚动，胶囊在它右边单独横向滚动；主对话的坞在任务后面带上手动开的、在做 / 等你的 Agent（`lib/todos.ts` 的 `dockAgents`，规则见
[unified-entry.md](unified-entry.md)「主对话的任务坞里的手动 Agent」），「全部 N」算上它们。任务详情在侧边面板（`kind: "task"`，`TaskPanel` 里就是那个 Agent 的对话；
手动 Agent 的胶囊打开 `kind: "agent"`，`AgentPanel`），换页不关。截图用 `MOCK_TASKS_DOCK=pair`（一个任务 + 一个手动 Agent）/ `many`（九个）。开发时 `?task=<待办 id>` 直接打开某个任务的面板；`MOCK_TASKS=1` 的 mock 有整套假数据。

### 侧边面板

会话的终端、文件、Git，和在页面里打开的链接，都在页面右边的面板里（`src/views/SidePanel.tsx`，选哪个在 `src/lib/panel.ts`）：一次一个，开新的替换旧的。
宽屏（≥ 1024）是一栏、把页面往左推，左边缘能拖宽度（双击恢复，记在 localStorage）；窄屏盖住整页。会话的面板跟着会话走：换到别的页面就关；链接面板留着，直到关掉。
页面里两栏的页（收件箱、知识库）按自己的宽度切单栏，所以开着面板也不挤。

- **终端**（`session/TerminalPanel.tsx`、`session/terminal/`，`docs/terminal.md`）：xterm.js（`@xterm/xterm`，打开终端时才加载，单独一块）。
  hub 有 `terminal_stream` 时订阅实时流：整帧清屏重写、增量按 seq 接上，断档或换了 epoch 就重订（忽略旧流还在路上的帧）；`unsupported` 时每秒读一次屏（`/screen?format=ansi`）。
  默认按面板的列 × 行接管（`terminal_control`），拖面板宽度、缩放窗口后防抖再发新尺寸；电脑上别的程序占着时问「接管 / 只看」，被抢走时给「接管」。
  只有接管时键盘、滚轮（`scroll`，带鼠标所在的格子）、单击（`click`）、粘贴（多行先确认）才发出去；只看时按窗格本身的尺寸画，宽了横向滚动。
  断线、出错、订阅后超过 4 秒没拿到第一屏时，顶部出状态条（上次更新多久前、原因、重试；1、2、4、8 秒退避再每 15 秒），旧画面调暗；窗格只是安静不算过期。配色取页面的 token，跟着深浅色变。
  #433 补上（照 iOS `TerminalKeyBar` / `TerminalFeed` / `TerminalWrap`）：
  - **按键栏**（`terminal/KeyBar.tsx`）：Ctrl / Alt / ⇧（点一下作用于下一个键、双击锁定、按住不放）、Esc、Tab、⌃C、⚡ 快捷命令、粘贴、方向键、回车，字节同 iOS `TerminalKeyBytes`，
    程序开了应用光标键时方向键跟着换编码；修饰键对在终端里打的下一个键也生效。只在接管时能按；触屏默认显示，其他在齿轮「终端设置」里打开。
  - **快捷命令**（`Shortcuts.tsx`）：默认同 iOS，单击输入、↵ 执行，可以添加、排序、删除，存在当前浏览器（iOS 也存本机）。
  - **往上翻 herdr 的历史**：只看时滚到顶再往上（或点「往上滚动加载更早的输出」），`POST …/screen/before`（`anchor` = 已显示的前 20 行、`loaded`、`lines: 200`、`format: ansi`）；
    读历史时画面停住、新帧攒着，「回到最新」时补上；到头提示「已到最前面」或「herdr 只保留最近约 1000 行」。接管时不翻（滚轮照旧发给程序）。
  - **换行开关**：只看时由页面自己画屏幕（`lib/terminal-cells.ts`、`DrawnRows.tsx`），长行在面板宽度折行，续行挂在缩进和列表符号后面，补宽度的横线画到边缘截断。默认关。
  - **中文字之间的空隙**（`terminal/cjk.ts`）：xterm DOM 渲染器给宽字符两格、中文字形只有约 1em，就在后面补字距；用 `FontFace` 以 `local()` 载入系统中文字体、`size-adjust` 放大到正好两格，
    `unicode-range` 只含中日韩，不加依赖；找不到这些字体时保持原样。
  - **字号**：齿轮里 9–20，不占 ⌘+ / ⌘−（浏览器缩放），存在当前浏览器。
  没做：只看时打字（iOS 只看时经 `/keys` 能打字）、终端配色和字体选择、键栏自选键 / 自动收起 / 输入框模式 / 补全、触屏手势（双指切 Agent、双击粘贴、捏合）、换行模式下 OSC 8 链接。
- **文件和 Git**（`session/FilesPanel.tsx`、`GitPanel.tsx`、`FileViewer.tsx`、`session/files/`、`src/lib/files.ts`）：从会话目录逐级进入、面包屑、Git 标记、隐藏文件开关；
  查看器：代码带行号和轻量着色（注释 / 字符串 / 数字，只渲染看得见的行，两万行也不卡）、Markdown（可看源码，README 的 HTML 转成 Markdown，相对图片从那台机器读）、
  JSON（只重新缩进，不改键序、不丢大数精度）、图片、PDF、表格（见下）、分页「继续加载」、打开到某一行、拷贝路径、下载。二进制文件按 `file?stream=1` 只取描述，
  图片 / PDF 直接用 `file/download?inline=1` 的地址（浏览器按 Range 读），下载走附件，不再把整份 base64 放进页面（`docs/protocol.md`「文件预览」）；旧 hub 不认 `stream` 时照旧用 base64。Git：分支和上游、改动和 diff（暂存 / 未暂存切换）、提交历史和每个提交的 diff，只读。
  对话里 Read / Edit / Write / MultiEdit / NotebookEdit 的路径可点，打开查看器（Read 带 offset 时到那一行）。
- **消息里的文件路径**（#1669，`lib/path-refs.ts`、`lib/path-presence.ts`、`ui/PathLinks.tsx`）：用户消息和回答正文里写到的路径，**确认在 Agent 那台电脑上存在后**才变成链接，点开在文件面板里看（Markdown 渲染、代码带行号和着色），写了行号就打开到那一行；⌘ / Ctrl 点是浏览器新标签里的原文件。
  - **认哪些**（同 iOS `FilePaths`）：`~/…`、至少两段的绝对路径（`/tmp` 一个词不算）、带目录和字母开头扩展名的相对路径（`src/a.ts`；`deepseek/v4.1` 不算），相对路径按会话的 cwd 解析。
    后面可以跟行号：`:12`、`:12:5`、`:12-20`（取起始行）、`#L12`。反引号外只认 ASCII，路径后紧跟中文、全角标点就结束（`/tmp/a.md里`），句末的句号不算进去；反引号里的整段算一个路径（可以有中文和空格），
    整段不在时再看里面的路径（`` `/a.md 和 /b.md` ``）。URL 里的、版本号、`and/or` 不算。回答里反引号包着的路径链接整个代码片段，代码块、已有的链接和公式不动。
  - **先问再链**：一条消息的候选（最多 24 个）交给 `path-presence`，60ms 内出现的按「机器 + cwd」合成一次 `GET /machines/{mid}/stat`；file / dir / denied 链接（denied 打开时说怎么授权），在的记 30 分钟、不在的 2 分钟、没回答的 1 分钟后再问。
    答案回来之前、旧 node 不认 `stat`、断网时都是普通文字。回答下面的媒体 / 文档卡片用同一份缓存，不重复问。
- **表格**（#1310，`session/files/SheetView.tsx`、`lib/sheets.ts`、`lib/sheets.worker.ts`；iOS / Mac 是 #1294）：CSV、TSV、xlsx / xlsm / xlsb / xls、ods、numbers 打开成表格。
  列字母和行号固定、首行冻结（可关，记在浏览器里）、列宽按前 300 行的文字估算（文件设得更宽就用文件的），拖表头右边改宽、双击还原；只画看得见的格子，几十万行照样顺；
  合并单元格、单元格自己的数字 / 日期格式（SheetJS 的格式化文本）；点选、拖选、Shift 扩选、点列字母 / 行号选整列 / 整行、⌘A，选中部分合并块时扩到整块；
  ⌘C 复制成 TSV（能直接贴回表格软件）；选区显示计数，有数字时显示求和、平均；多个工作表在底部切换。CSV / TSV 可切「源文件」看原文。
  - **CSV 不猜类型**：自己按 RFC 4180 解析（引号、`""`、引号里的换行、CRLF、BOM），值原样显示，`001` 不会变成 `1`；分隔符按扩展名，否则看前几行哪个多（`,` `;` 制表符）。
  - **解析放 Worker**：大文件读完（CSV 最多 64 MB，工作簿最多 200 MB）交给 `sheets.worker.ts`，小 CSV 直接在主线程；一个工作簿最多留 2000 万格、每表 50 万行，超出提示只显示了前面。
  - **SheetJS 用官方包**：npm 上的 `xlsx` 停在 0.18.5（有原型污染、ReDoS 的公开漏洞），官方新版只从 cdn.sheetjs.com 发 tarball（Apache-2.0）。
    隐私扫描只认 npm 官方源或仓库里的相对路径，所以放在 `web/vendor/xlsx-0.20.3.tgz`，`package.json` 写 `file:vendor/…`；Docker 构建先拷 `web/vendor/` 再 `npm ci`。升级：下载新 tarball 换掉旧的、`npm i ./vendor/<新文件>`。
  - Worker 那块 SheetJS 约 500 KB，只在打开表格时才加载。
- **Office**（#1345，`session/files/OfficeView.tsx`、`lib/pptx.ts`；iOS / Mac 走 QuickLook，是 #1293）：docx / docm / dotx 用 docx-preview（Apache-2.0）排成分页版面（页眉页脚、表格、图片、脚注），
  pptx / pptm / ppsx / potx 用自己写的 `lib/pptx.ts`：幻灯片尺寸、主题色（含亮度调整）、占位符从版式和母版继承位置和字号、母版上的图形、背景、文字（字号、粗斜体、下划线、颜色、对齐、项目符号和级别）、
  形状（填充、边框、矩形 / 圆角 / 椭圆 / 三角 / 线）、图片、表格（合并、底色）、组合、隐藏页、备注；
  图表从图表部件的缓存里读出系列，柱形 / 条形（含堆积）/ 折线 / 面积 / 饼 / 圆环自己画成 SVG（标题、坐标、图例，字号随图表大小），散点、雷达、组合图等画不了的框里写「这张图表在这里看不了，点右上角『转成 PDF』查看」，SmartArt 同理。顶部写页数，「转成 PDF」随时可点。
  - **字体回退**：文档点名的字体本机常常没有（Calibri、等线），浏览器就退到默认字体，中文是发粗的宋体。docx-preview 写出的每个 `font-family` 后面都补上回退（`lib/fonts.ts`）：点名的是衬线字体（Times、宋体、仿宋、楷体……）才补衬线，否则补系统无衬线（PingFang SC / Hiragino Sans GB / Noto Sans CJK / sans-serif）；文档没写字体的地方也用这套无衬线。
  - **iWork**：.pages / .key 先显示文件里 Apple 软件自己存的预览（`QuickLook/Preview.pdf` 是每一页的 PDF；新格式只有第一页的 `preview.jpg` / `QuickLook/Thumbnail.jpg`），按 HTTP Range 只读 zip 的末尾（中央目录）和那一项（`lib/zip-range.ts`，几百 MB 的 Keynote 也只取几百 KB），取不到再交给 LibreOffice。
    .numbers 照旧先用 SheetJS 打开成表格（比一张图有用），读不了再显示自带预览。
  doc / ppt / rtf / odt / odp 以及渲染失败、没有自带预览的，交给那台电脑上的 LibreOffice 转 PDF（`file/convert`，`docs/protocol.md`「文件预览」），用浏览器的 PDF 查看器打开；没装就写清楚装什么，并给下载。
  - **隔离**：渲染结果放进 `srcdoc` 的 iframe，`sandbox` 只给弹出窗口（网页链接在新标签打开），没有 `allow-scripts` 和 `allow-same-origin`，再加 CSP `default-src 'none'; img-src data:`：文件里的东西不能跑脚本、拿不到网页的 token、也不能联网（外链图片、跟踪像素都加载不了）。
    图片用 data URL（docx-preview 的 `useBase64URL`），因为 iframe 读不了本页的 blob URL；非 http(s) 链接去掉。页宽按文档自己的宽度排，再把整个 iframe 缩小到面板宽（只缩不放）。
  - **为什么不用 pptx-preview**：npm 包是 ISC，但源码不公开、README 另加了源码使用限制，而且它在页面里直接写 `innerHTML`，审不了。自己写的只输出转义过的文字和校验过的颜色、数字、自己生成的 data URL。
- **Mermaid**（#1376，`ui/Mermaid.tsx`、`lib/mermaid.ts`；iOS / Mac 是 #1295）：对话和文件查看器的 Markdown 里 ```mermaid 代码块画成图，Mermaid 支持的图都行（流程、时序、类、状态、甘特、饼、ER、思维导图……）。
  Mermaid（MIT）第一次画图时才加载（约 670 KB），`securityLevel: "strict"`（自带 DOMPurify 清洗，没有点击回调、标签里的 HTML 不执行）；一次只画一张（它画的时候有全局状态），按主题缓存 60 张，滚回去不重画。
  跟随深浅色（换主题重画）；饼图换成 App 的图表色（Mermaid 自带的深色饼几乎是黑的、浅色是粉彩）；最高 460px，大图点「放大」全屏看。流式输出时代码停下 350ms 再画，画出来之前显示源码；语法错误显示源码和「这张图有语法错误（第 N 行）」，Mermaid 的英文原文收在可展开的详情里。悬停有看源码 / 看图、放大、拷贝。
- **Jupyter**（#1407，`session/files/NotebookView.tsx`、`lib/notebook.ts`；iOS / Mac 是 #1296）：.ipynb 渲染成笔记本（nbformat 4，兼容 3 的 worksheets），「笔记本 / 源文件」可切。
  Markdown 单元走同一个 Markdown（公式、Mermaid），单元附件里的图在渲染后换上（react-markdown 不放 data: URL，先写成 `#nb-attachment=` 再替换）；代码单元按内核语言上色、带 `[n]:`；
  每个输出只显示一种：图片（PNG / JPEG / GIF / WebP / SVG）> HTML > Markdown > LaTeX（转成 `$$`）> JSON > 纯文本；相邻同名的 stdout / stderr 合并，stderr 红底；报错显示去掉 ANSI 颜色码的完整 traceback（横向滚动，不折行、不截断）；其他单个文本输出超过 2000 行截断并写剩几行。
  HTML 输出（pandas 表格等）放进 `sandbox=""` 的 srcdoc iframe，CSP 禁联网，配色跟随网页深浅色，高度按行数估、可拖。整个文件最多读 64 MB。
- **HTML 预览**（#1413，`session/files/HtmlPreview.tsx`、`lib/html-preview.ts`；iOS / Mac 是 #1297）：.html / .htm / .xhtml 默认「预览」，可切「源码」。页面放进 srcdoc iframe，**任何时候都不给 `allow-same-origin`**（碰不到本页、存储和 token）；
  默认禁脚本（sandbox 不给 `allow-scripts`）、禁联网（在 doctype 后面注入 CSP `default-src 'none'`，只放 data: / blob: 图片、内联样式）。工具条的「脚本」「联网」各自打开，只对这次打开的这个文件有效，旁边写当前状态；「重新加载」重开一次。
  注入 `<base target="_blank">`，链接在新标签打开。页面引用的同目录文件（图片、样式表和其中的 `@import` / `url()` 字体图片、脚本、图标）经 hub 读出来放进页面本身（data: URL、内联 `<style>` / `<script>`，`lib/html-inline.ts`，用 DOMParser 解析，什么都不加载、不执行），隔离框仍不联网、无同源；最多 150 个、单个 10 MB、合计 40 MB，工具条写读入了几个、几个读不到。本机 dev server 的站点预览另算（端口转发那边）。整个文件最多读 16 MB，再大按源码显示。
- **媒体**（#1422，`ui/Media.tsx`、`chat/FileCards.tsx`）：文件页的视频、音频直接播放，地址是 `file/download?inline=1`，浏览器按 Range 取，拖动不用等下载完；浏览器放不了的编码（Chrome / Firefox 里的 HEVC、多数 MKV）说清楚并给下载。
  SVG 按图片显示（`<img>` 里它的脚本不运行），可切源码。HEIC / HEIF：Safari 直接显示；别的浏览器 `<img>` 报错后换成那台电脑画的预览（`file/thumb`，最长边 1024），再不行提示下载。
  对话里手机发来的 `<jarvis-file kind="video" …/>`（`docs/protocol.md`「发送视频」）解析成卡片：视频 / 音频就地播放，带文件名、大小、时长，其他文件点开在文件面板里看；标签本身不显示，和 iOS 一致；时长以文件读出来的为准（向下取整，和播放器一致）。回答里写到的绝对路径（`/…`、`~/…`）如果是视频、音频、图片或文档，经 `stat` 确认那台电脑上有这个文件后，在回答下面画成同样的卡片（最多 8 个）。
- **对比**（#1437，`session/files/CompareView.tsx`、`lib/compare.ts`；iOS / Mac 是 #1299）：Git 面板里图片、PDF、docx、pptx、xlsx 的改动不再只写「二进制」。
  两个版本从 `git/blob` 取（node 把那个版本写进缓存、回路径，再用 `file/download` 读）：未暂存 = 暂存区 → 工作区，已暂存 = HEAD → 暂存区，提交里的文件 = `<提交>^` → 提交；新增 / 删除的只有一边。
  图片并排或叠在一起拖滑块；文档抽文字（PDF 用 pdf.js，Apache-2.0，逐页；docx 段落，表格一行一行（格子用 ` | ` 连起来，改了的行只把改动的格子标成「旧→新」），按分页符分页；pptx 用 `lib/pptx.ts` 逐张，含表格、图表数据和备注；表格按工作表转成制表符分隔的行），
  用 Myers 行 diff（和 git 同一种）显示增删，每处改动标在第几页 / 第几张 / 哪个工作表，没改的折起来；「打开旧版 / 打开新版」在文件查看器里原样看。文字没变就说可能改了格式或图片；改动太多（6000 处以上）就只给两个打开按钮。
- **这一轮看过的图片**（#1540，`chat/TurnImages.tsx`、`lib/turn-images.ts`；App 是 #1543，同一套设计）：放在这一轮的工作行（「工具 9 · 6 分钟」）和回复正文之间，列出这一轮工具带回来的图片：Read / Codex `view_image` 读的图、截图（Cua / computer）、网页截图（browser / playwright）、MCP 返回的图。用户自己发的图在气泡里，不算。
  来源有两处：展开着的工作里带 `tool_use_id` 的 image item，和折起来的工作的 `fold.images`（`docs/protocol.md`「折叠的工作」：`item_id` 走 items/{id}/image，没有的只有 `path` 走 `file/thumb`）。同一路径一次，没路径的按 mime + 大小 + 宽高去重，按第一次出现排。
  只有缩略图，不加标题或说明文字：多张是高 60px 的横滑条，宽度按图的比例（方到 16:9 之间），超出时边缘渐隐；一张就是一个略大的缩略图（高 88px）。名字（文件名或「截图 · 机器」）和尺寸只在悬停和画廊里出现。点开是画廊：← / → 和底部缩略图切换，Esc 关，下载、拷贝路径、在文件页打开。
  缩略图懒加载；条的高度固定、每张有自己的 key，工作中新图追加在末尾，不让上面的内容移动。
- **浏览器登录**（#1304，`machines/BrowserLogins.tsx`、`lib/cookies.ts`）：插件 ego 打开、这台 Mac 的 ego lite 做完首次设置后，机器页列出 ego 里有登录的网站（条数、最晚过期，不显示内容），可按网站或全部清除，可导入 cookies.txt / JSON（页面里解析，勾选网站后经 hub 直转那台 Mac，hub 不保存），见 `docs/plan-ego-browser.md`。
- **链接**：见下面「链接在页面里打开」。

### 链接在页面里打开

CLAUDE.md 要求链接在 App 内打开；网页上浏览器本身就是「App」，按链接分：

- **飞书文档 / 知识库 / 表格 / 思维笔记 / 幻灯片 / 文件、公司圈帖子**：hub 的 features 有 `lark` 时在侧边面板里用原生阅读器打开（判断规则照 iOS 的 `FeishuLinks`；没有 `lark` 时当普通网页开新标签页），
  `GET /lark/raw/documents/read?format=markdown`，作者禁止导出或格式不支持时改取节点树（`format=json`）。指针停在链接上就预读，最近 12 篇缓存在内存里。
  头部：作为上下文（整篇）、在新标签页打开、拷贝链接、重新载入；读不了时分别说明（hub 没接飞书、没登录、没权限、不存在）。多维表格直接开新标签页（iOS 也只是一页「暂不支持」）。
- **其他网页**：新标签页。大多数站点用 X-Frame-Options / CSP 禁止被嵌进 iframe，页面又判断不出被拦了，嵌进面板只会是白屏。
- **`jarvis://session/…`**：在页面内跳到那个会话。⌘ / Ctrl / 中键点任何链接都交给浏览器开新标签页。
- **选中文字**：阅读器里选中后浮出「作为上下文」「AI 修改」。前者在当前活动的输入框上方加一个上下文胶囊（随下一条消息作为 `<jarvis-context>` 发出），
  后者填要求后立即发出（`<jarvis-context kind="edit">` + 要求，正文格式同 iOS）。活动的输入框是最近挂载或获得焦点、能发送的那个；页面上没有时转到 Persona 主对话。
  代码在 `src/lib/links.ts`、`src/views/link/`、`src/views/chat/Composer.tsx`（胶囊和拼装）。

### 互联（多台 hub）

网页由一台 hub 托管、连的就是这台；互联后它把组里别的 hub 的电脑当成自己的列出来（`docs/plan-hub-mesh.md` 2.6），网页不做多组。
不互联的几台 hub 之间用下面的「切换 hub」来回跳。
机器列表里出现两个以上的 `hub_id` 时，机器卡片（hub 胶囊，悬停看线路）、机器页（hub 和线路）、总览的电脑和任务行、侧边栏的空间 / 机器分组、
对话页顶栏、⌘K 搜索结果、新建 Agent 的电脑都写上 hub 名（`src/lib/mesh.ts`：`hubLabel`、`machineWithHub`、`routeText`）；只有一个 `hub_id`（或旧 hub 没有这个字段）时什么都不加，界面不变。
设置 › 通用 › 这个浏览器显示这台 hub 的名字（hello 的 `hub_name`）和互联的 hub（鉴权后 hello 的 `mesh.hubs`）。

### 切换 hub（#1014）

一个人用着几台互不互联的 hub（自己的、家里人的）时，网页在它们之间切换。Android 是同时配对多台（`docs/android.md`「多 hub」），网页不这么做：
一个页面同时连几台要 CORS 和跨源 token，和同源的设计冲突。所以**切换就是打开那台 hub 自己托管的网页**：

- 每台 hub 的登录照旧存在它自己的源里，token 从不跨源；第一次打开某台要贴它的 token（或用登录链接），之后直接进。
- 列表（`src/lib/hubs.ts`）只有名字和地址（`scheme://host:port`，即 `location.origin`），存在这个源的 `localStorage`（`persona.hubs`），最多 20 台。
  打开过的 hub 自动记下：登录页记地址，登录后再记 hello 的 `hub_name`。用户起的名字（`label`）优先于 hub 自己的名字。
- 跳转时把列表放进地址的 fragment（`<那台 hub>/#hubs=<JSON>`，不发到服务器）。对面的页面在 React 渲染之前读出来、合并进自己的列表（自己已有的保留顺序和名字），
  再用 `history.replaceState` 从地址栏抹掉，和登录链接里的 token 一样。读不出来的、不是 http(s) 地址的、带路径的条目一律丢掉。
- 入口：左上角菜单在外观下面列出其他 hub（点一下切过去）；设置 › 通用 › hub 管理列表（「添加 hub」：地址加可选的名字，没写协议按 https，带路径、
  用户名、查询串的不收，输入时预览将打开的地址；改名只改这个浏览器里的叫法；删除只是从列表里拿掉）；登录页列出「其他 hub」，进了一台还没登录过的 hub 也能回去。
- 列表里没有别的 hub 时，菜单和登录页一像素不变；只有设置里多一节「hub」，要从这里添加第二台。

## 连接

一个 WebSocket（`/api/v1/ws?token=`）：`hello` 后整体刷新一次 REST（会话、交互、助手、机器），之后靠推送（`sessions` / `session` /
`interaction*` / `items` / `delta`）。断线指数退避重连（0.6 秒起，最多 15 秒），超过 70 秒没收到任何消息（hub 会 ping）就当连接已死重连，
页面回到前台、网络恢复时也重连；连不上时顶部出现「连不上 hub，正在重试…」。重连后已打开的对话重新订阅，带 `since_seq`（本地连续拿到的最后一行），
`from_seq` 接不上时 1.5 秒后按 `after_seq` 补洞（`docs/protocol.md`「items 的连续性」），`history` 变了就整页重取。
store 自己不存的推送（`inbox`、`lark`、`terminal`、`terminal_control`、`assistant_schedule`……）由用到的页面按类型订阅（`onHubEvent(type, fn)`，`src/lib/store.ts`）；
hello 的 `features`、`hub_name`、`mesh` 存在 store 里。经 Open Lark 的飞书由插件提供（feature `lark`，公司圈 `lark_moments`）：依赖 `/api/v1/lark/…` 的地方——「消息」页和侧边栏入口、设置 › 连接器 › 飞书、翻译里的飞书会话、飞书文档 / 公司圈帖子的阅读器——都按 `store.larkOn()` / `useLarkOn()` 显示；hub 还没说 features（hello 之前）时照旧显示。收件箱里带 `lark` / `doc` / `moment` 块的条目照常画（只有插件在时才有）。知识库的帖子存档带 `feed` 时用它当帖子页标题，没有时叫「公司圈」（#1530）。

## 安装成 App（PWA，#1772）

网页可以装到手机主屏幕 / 电脑桌面，独立窗口打开，图标、名字和 iOS App 一致。

- **manifest**（`public/manifest.webmanifest`）：`standalone`、`start_url` / `scope` 都是 `/`，背景和 theme 色是浅色的 `--page`；
  长按图标的快捷方式：新对话、收件箱、Agents、机器。hub 给 `.webmanifest` 显式设 `application/manifest+json`（Go 的内置表里没有，又开着 nosniff），
  它和 `sw.js` 跟 `index.html` 一样 `no-cache`（`server/internal/hub/web.go`）。
- **图标**全部从 `AppIcon.appiconset` 缩出来，不重画：`app-icon-192/512.png`（`purpose: any`，桌面安装用 Mac 图标那种带圆角和边距的 `mac-512@2x.png`）；
  `app-icon-maskable-192/512.png`（Android 的遮罩：满版的 `icon.png` 缩到 84%，四周用它自己的边缘延展补满，挥手的线落在中间 80% 的安全圆里）；
  `apple-touch-icon.png`（180，满版 `icon.png`，iOS 自己加圆角）。
- **iOS**：`apple-mobile-web-app-capable`、状态栏 `default`（内容从状态栏下面开始，深浅色都不会白字压浅底）；独立运行时 `#root` 让出底部和横屏两侧的安全区（`styles.css` 的 `display-mode: standalone`）。
  主屏幕上的 App 和 Safari 的存储是分开的，第一次打开要重新登录（贴 token 或用 `?token=` 链接）。
- **theme-color**：两条 `<meta name="theme-color">`（浅色 / 深色的 `--page`），跟系统；设置里选了浅色或深色，`index.html` 的首帧脚本和 `views/theme.ts` 把对应那条的 `media` 改成 `all`，地址栏 / 标题栏的颜色跟着页面走。
- **service worker**（`src/sw.ts`，Vite 单独打成根目录的 `sw.js`，规则在 `lib/sw-routes.ts`，有单测）：
  - 打开页面：先等 hub 的 `index.html`（3.5 秒），拿到就用并存一份；hub 慢或连不上就用存的那份，页面照常起来，显示自己的「连不上 hub」。外壳只按 `/` 一个键存，`?token=` 链接不会进缓存。
  - `/assets/` 下带哈希的文件：缓存优先，没有再取；保留最近 400 个（约三次构建，换版本不会删掉正在用的）。外壳一更新就顺带取它首屏要的脚本和 CSS，下一次断网也能打开。
  - 根目录的图标和 manifest：先取 hub 的，取不到用存的。
  - `/api/`（数据、WebSocket、图片）和 `/admin` 一律不经过它，数据永远是实时的。
  - 只在安全上下文注册（https 或 localhost）：内网用明文 http 打开时就是普通网页，iOS 照样能「添加到主屏幕」，但没有离线外壳；Chrome / Edge 要 https 才能安装（公网 TLS 见 `docs/network.md`）。
    开发时（`npm run dev`）不注册。
- **设置 › 通用 ›「这个浏览器」›「安装为 App」**（`lib/pwa.ts`）：浏览器给了安装提示（Chrome、Edge）就是一个「安装」按钮；
  iPhone / iPad 提示 Safari 分享菜单的「添加到主屏幕」，Mac 上的 Safari 提示「文件 › 添加到程序坞」，http 下的其他浏览器说明要 https，别的指向浏览器菜单；已经在独立窗口里时显示「已安装」。

## 细节约定

- 颜色只走 token（`src/styles.css` 的 `:root` / `.dark`），不写死色值；状态色：需要你红（呼吸）、工作中橙（呼吸）、完成未看绿、已看灰。
- 主题：跟随系统 / 浅色 / 深色（左上角菜单），`index.html` 里在首帧前就决定，深色不闪白。
- 品牌标志：侧边栏左上角（32 px、圆角 8）和登录页（44 px、圆角 12）是 iOS App 图标原图（`AppMark`，`public/app-icon.png` / `app-icon-dark.png`，
  从 `AppIcon.appiconset` 的 `icon.png` / `icon-dark.png` 缩出来，不重画），按页面的深浅色换；favicon 是同一份的 64 px 版，按系统深浅色换（`<link media>`），管理页也用它。
  安装成 App 用的图标见下面「安装成 App」。形象里可选的「标志」（黑底白星）是另一回事，不动。
- 按钮文字一律单行（`whitespace-nowrap`），放不下的用图标 + `title`。
- 链接规则和 App 一样（`Links`）：裸链接在空白或非 ASCII 字符处结束，交给 Markdown 前写成 `<url>`（`src/ui/Markdown.tsx` 的 `linkify`），中文里的链接不会吞掉后半句。
- 尊重 `prefers-reduced-motion`：所有动画缩成 1ms。
- 展开 / 折叠（#1124）一律用 `Collapse`：CSS 把 grid 的行在 `0fr` / `1fr` 之间过渡、透明度淡入淡出，箭头转 `transform`，不在 JS 里量高度、不按帧 setState。
  对话里的（工作行、工具步骤、思考、上下文、最新一步的预览）用 `lazy`：展开时内容先在 `0fr` 下排一次版、下一帧才开始过渡（长轨迹第一次排版很重，混进过渡里就一下子开到大半）；
  折叠时内容留到过渡结束再卸载（跟着高度收起，不是直接消失），合上之后才 `inert`。
  对话页按住被点的那一行（`ChatView` 的 `anchor`，`lib/disclosure.ts`）：点下去时记下它在屏幕上的位置，过渡中内容每变一次大小（ResizeObserver，排版后、绘制前）就把滚动补回去，被点的行不动；
  从工作行底部「收起 N 步」折叠时按住这一行的底边，组头落到按钮原来的位置。在最新处时照旧跟随最新处，只有会把这一行推出顶部、或者一帧里要挪超过 64px（折叠的步骤一下子取回来）时才停止跟随、改成按住它。
  滚轮、触摸、按键都会放开；滚动视图本身仍是 `overflow-anchor: none`（浏览器自己挑的锚点可能在展开的行下面，反而把被点的行推走）。
- `useStore(selector)` 的结果按浅比较复用：选择器可以返回新数组，没变就不重渲染（否则 `useSyncExternalStore` 会无限循环）。

## 和手机端的差距（#297、#433，2026-11-03）

以 iOS 为准、Android 参考，逐项对照。#297 做了第一轮，#433 把那一轮标为「不做」的补上。「网页」：有 / 部分 / 没有 / 另有 PR / 不适用（手机专属或浏览器里没有意义）；「轮次」是哪一轮做的。

### Agents 和对话

| 手机端的功能 | 网页 | 轮次 | 说明 |
| --- | --- | --- | --- |
| Agents 列表：按项目 / 状态 / 机器分组、空闲折叠、最近未运行 | 有 | — | 侧边栏 |
| 快速筛选（全部 / 需要你 / 未读 / 工作中）、全部标为已读 | 有 | #433 | 筛选在侧边栏 Agents 标题下；全部标为已读在筛选「未读」、空间菜单、总览 |
| 置顶 Agent / 空间 | 有 | #433 | 侧边栏最上面「置顶」一段，hub `/pins` |
| 屏蔽通知（Agent / 空间） | 有 | #297、#433 | Agent 在对话 ⋯ 和行菜单，空间在空间标题的 ⋯ |
| 重命名 Agent（tab 名、会话名）/ 空间 | 有 | #297 | 对话 ⋯、行菜单、空间菜单 |
| 关闭 Agent | 有 | — | 对话 ⋯；行菜单里没有（还有停止循环、实时接入），iOS 的行菜单有 |
| 删除对话（从列表移除） | 有 | #801 | 未运行的会话：对话 ⋯、行菜单、右键（先确认）；iOS / Mac / Android 也有（#1749） |
| 空间页、机器页（MachineSpacesView） | 部分 | #297 | 机器页按空间列出这台的 Agent，没有单独的空间页 |
| 卡片 / 细列表、全部折叠、按机器筛选 | 没有 | — | 侧边栏只有一种密度；按机器看用「按机器」分组 |
| 新建 Agent（机器、目录、启动器、首条消息和附件） | 有 | — | 互联时电脑旁写 hub 名 |
| 「交给 Persona」（Agents 长按菜单） | 有 | #433 | 行菜单，经跨页的待发消息发进主对话 |
| 对话展示（工作行、折叠、轨迹、diff、图片、待办） | 有 | — | |
| 展示逻辑对齐 `ChatLines`：合并的交换、工作中插入、已中断、来自 X、循环唤醒 | 有 | #433 | `chatLines()` / `buildBlocks()` |
| 交互卡片（提问 / 计划 / 授权 / 终端对话框、Codex） | 有 | — | |
| 输入框（/ 命令、附件、建议、中断、草稿、被拒时清空并发送） | 有 | — | |
| 「@」引用文件和其他会话 | 有 | #433 | 工具步骤折叠（`fold_work`）时没展开的文件不在候选里；没有全目录模糊搜索（iOS 也没有） |
| 权限模式、思考强度 | 有 | #297 | 输入框下方两个胶囊 |
| 会话信息 | 有 | #297 | |
| 排队消息：撤回编辑、删除 | 有 | #433 | 输入框上方的排队条；不做乐观更新，等 hub 推回新队列（同 iOS） |
| 循环、后台任务、子 Agent 的标签和子 Agent 只读查看 | 有 | #433 | 切到子 Agent 再回来会重新取主对话的记录（iOS 两个都订着）；「全部子 Agent」树（已结束的、嵌套的，#1559）iOS 同样有（弹窗换成底部 sheet） |
| 离开期间回顾、后台任务唤醒的小条和抽屉、API 报错卡片 | 有 | #433 | 抽屉是居中弹窗（iOS 是底部 sheet）；通知详情里的「跳到发起的这一步」没做 |
| 长按消息（复制 / 选择 / 引用 / 编辑 / 分享卡片） | 有 | #433 | 悬停菜单 + 右键，触屏长按；分享卡片不做（手机的分享面板） |
| 图片全屏查看 / 编辑 | 有 | #433、#1753 | 左右翻、框选 / 画笔、滚轮 / 捏合缩放和拖动；「这一轮看过的图片」画廊（`TurnImages.tsx`）还不能缩放 |
| 链接在应用内打开 | 有 | #297 | 见「链接在页面里打开」 |
| 文件（可点的路径、查看器、目录浏览） | 有 | #297、#1669 | 消息正文里的路径先 `/stat` 再内联成链接，带行号跳转（iOS 是消息下方的文件块） |
| Git（改动、diff、提交历史） | 有 | #297 | |
| 终端：实时流、接管 / 只看、打字 / 滚轮 / 点击、断线重试 | 有 | #297 | |
| 终端：键栏、快捷命令、往上翻 herdr 历史、换行开关、字号、中文空隙 | 有 | #433 | 见「侧边面板 › 终端」 |
| 终端：只看时打字、配色 / 字体、键栏自选键 / 自动收起 / 输入框模式 / 补全、触屏手势 | 没有 | — | 电脑上有实体键盘；手机上用 App |
| 端口转发（回答里的 localhost 链接） | 没有 | — | 手机是本机监听再经 hub 转发；浏览器不能监听端口，要 hub 做 HTTP 反向代理，安全边界要重新定（`docs/ports.md`），单独评估 |
| 听写 | 不适用 | — | 用系统输入法 / 浏览器自带的听写 |

### Persona 助手

| 手机端的功能 | 网页 | 轮次 | 说明 |
| --- | --- | --- | --- |
| 新对话页（问候、设备、建议）、主对话、逐字流式 | 有 | — | |
| 历史对话：搜索、主对话置顶、重命名、归档 / 取消归档 | 有 | #297 | `/history` |
| 对话里切换启动器 / 模型 | 有 | #433 | 输入框下方的启动器胶囊；选择不跨刷新（iOS 也只在内存里） |
| 定时任务、一次性跟进、运行记录 | 有 | #297 | `/routines` |
| 记忆、关于我 | 有 | #297 | 设置 › 助手 |
| 知识库（类型、标签、搜索、条目、打标、问 Persona） | 有 | #297 | |
| 知识库条目的「开 Agent」 | 有 | #433 | 项目条目；比 iOS 多一步：项目有代码目录、那台电脑在线时把电脑和目录也填好。首条消息是原样的 `<jarvis-context>`（同 iOS） |
| 形象（名字、头像、状态动画）、资料页 | 有 | #433 | `/assistant`；默认形象是和 iOS 同一份图标坐标画的团子（`MochiFace`），原来的星形标志留作可选项「标志」；iOS 的面罩、汇流没移植；形象的配色不进网页的颜色（网页没有主题色）；侧边栏没有资料卡 |
| 「问 Persona」后在对话里看到发送中的气泡 | 有 | #433 | 跨页的待发消息（store `outbox`），收件箱「交给 AI」、Agents「交给 Persona」、新对话页同样 |

### 收件箱

| 手机端的功能 | 网页 | 轮次 | 说明 |
| --- | --- | --- | --- |
| 一个列表：飞书 / 邮件 / 云文档 / 公司圈，AI 分拣三档，已处理，筛选，搜索 | 有 | #297 | |
| 等你的 Agent 并进「需要你」 | 有 | #297 | |
| AI 草拟回复、交给 AI、AI 分身的草稿卡片 | 有 | #297 | |
| 飞书会话页：消息流与直接回复 | 有 | #297, #950 | 支持直接打字回复、引用某条消息、拷贝、让 Persona 总结；乐观上屏与重试；表情回应、资料卡、群设置不做（不做第二个飞书） |
| 飞书「消息」页（首页显示消息，#392） | 有 | #1327 | 开关存在当前浏览器；列表和置顶只在标签页内存（iOS 按 hub 和设备凭据缓存到本机）；置顶一排横滑，没有 iOS 的下拉展开 |
| 飞书聊天的 Pin：列表、定位、添加 / 移除、升级提示 | 有 | #1327 | 话题里的回复在对话框里打开；撤回的 Pin 只写「消息已撤回」，不按防撤回设置显示原文；加密消息只显示 hub 给的对外展示 |
| 飞书可见即读上报 | 有 | #433 | 首屏也报（按 `docs/inbox.md` 的决定，iOS 代码还是旧行为）；话题群不报（同 iOS） |
| 邮件详情、AI 回复 | 有 | #297 | |
| 写新邮件、手动回复、打开后标已读 | 有 | #433 | 纯文本、不带附件、草稿只在页面内存（同 iOS） |
| 邮件翻译、飞书消息翻译 | 有 | #433 | 语言判断是启发式的（浏览器没有 NaturalLanguage） |
| 云文档提到我的行和改状态 | 有 | #297 | |
| 公司圈帖子和评论 | 有 | #297 | 只读 |
| 连接器的条目（GitHub、Telegram、信息、插件）：来源筛选、会话页、回复或「在 X 里打开」、交给 AI | 有 | #1324 | GitHub 时间线和 Telegram 气泡只读加回复；表情回应、转发、下载附件不做 |

### 机器和设置

- **VNC**（`/screen/<机器 id>`，#1184，[computer-use.md](computer-use.md)「实时画面」）：单独的一页，不走登录和侧栏，noVNC 只在这一页按需加载；经 hub 的端口转发连那台 Mac 的屏幕共享（5900），默认只看，「接管」后键鼠交给它；App 在 WebView 里打开同一页，token 放在 fragment 里只留内存。

| 手机端的功能 | 网页 | 轮次 | 说明 |
| --- | --- | --- | --- |
| 机器列表（卡片、曲线、重连、重新部署） | 有 | — | 卡片点进机器页 |
| 机器详情（Agent、1 / 6 / 24 小时曲线、系统信息、启动器） | 有 | #297 | |
| 机器详情的「操控电脑」（开关、安装 Cua Driver、授权、屏幕共享、VNC） | 有 | #1326 | 「VNC」在新标签页打开网页的 `/screen/<机器>`（iOS 在 App 内的 WebView） |
| 负载曲线、Linux 每核柱状图 | 有 | #433 | |
| 终端引擎切换、Orca 启动器 | 另有 PR | — | #254 |
| 外观：跟随系统 / 浅色 / 深色 | 有 | — | |
| 界面风格、主题色、布局 | 不适用 | — | 网页只有 Beautiful UI 一套；新风格按 CLAUDE.md 做成新选项 |
| 形象 | 有 | #433 | 设置 › 通用、资料页 |
| 模型供应商、模型配置 | 有 | — | |
| 模型供应商的「额度」 | 有 | #1326 | 供应商弹窗里，「可用性」上面 |
| 助手（主动做事、关于我、记忆、运行在哪） | 有 | #297 | 换助手所在的机器没做（iOS 也不能改） |
| Claude Code 设置、Codex 设置 | 有 | #297 | |
| 连接器：邮箱 | 有 | #297 | Gmail 只能在手机上加（Google 授权客户端是 iOS 类型） |
| 连接器：飞书 | 有 | #297 | 只读状态 |
| 连接器：飞书 › 首页显示消息 | 有 | #1327 | 只对当前浏览器生效 |
| 连接器：飞书机器人（状态、凭证、配对、能做什么） | 有 | #1325 | 设置 › 连接器，点开是弹窗；拷贝配对码用剪贴板（http 下退回 execCommand） |
| hub 版本和更新（检查、更新、现在就更新、自动更新、记录、Docker 的命令） | 有 | #1325 | 设置 › hub；Agents 列表上方那行 hub 提示没做，提示在设置 › hub 顶部 |
| 助手的 Skills | 有 | #1325 | 设置 › 助手，只读（同 iOS） |
| 连接器：GitHub（登录来源、设备码登录、权限、收件箱选项） | 有 | #1324 | |
| 连接器：Telegram、插件提供的连接器（开关、分步登录、进知识库 / 进收件箱、退出、删除） | 有 | #1324、#1425 | 品牌、页脚、「在 X 里回复」按连接器 id 查 `lib/connectors.ts` 的一张表；表里没有的插件连接器用通用图标和通用文案（带它自己的名字）；微信的品牌图未定，先用通用图标 |
| 连接器：信息（iMessage） | 部分 | #1324 | 只看状态；「交给 Persona」开关和删除数据只在手机上 |
| 插件（列表、开关、按 schema 的表单、只写的密钥） | 有 | #1207 | 安装、升级、卸载在 hub 机器上（同 iOS） |
| 翻译 | 有 | #433 | 存在当前浏览器、不同步到 hub：hub 的翻译偏好挂在手机的推送设备 id 上，网页没有；网页打开时按需翻 |
| 设备（token 列表、撤销） | 有 | — | |
| 扫码连新设备 | 另有 PR | — | #241 |
| 通知偏好 | 不适用 | — | 网页不注册推送；浏览器通知以后再说 |
| 存储空间 | 不适用 | — | 浏览器自己管缓存 |
| 互联：机器、会话标明所属 hub | 有 | #297 | 见「互联（多台 hub）」；网页不做多组 |

### 手机专属（不适用）

手机数据工具（`phone_*`，「这台 iPhone」连接器）、实时活动 / 灵动岛、Apple Watch、推送通知和通知上的操作、手机 / 手表录音和转写、
Siri / 快捷指令 / Spotlight、拍照、相册保存、iPad / iPhone Duo 的布局、「Mac 上的 Persona 已登录」：都依赖系统能力或硬件，浏览器里没有对应的东西。
体验模式（没有 hub 也能看）网页不做：网页由 hub 托管，打得开就有 hub。
