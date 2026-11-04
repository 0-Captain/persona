# iOS / watchOS App

XcodeGen 源头是 `apple/project.yml`，生成 `apple/Persona.xcodeproj`（生成内容不入库）；旧 `apple/Jarvis.xcodeproj` 软链指向它，新旧 schemes 的关系见 [兼容迁移](rename.md)。iOS 26 / watchOS 10（手表 App 要能装在停在 watchOS 10 的旧表上），Swift 6，默认 MainActor 隔离。依赖 MarkdownUI。
Bundle ID 来自配置（`app.bundle_id`，手表 `<id>.watchkitapp`，`docs/config.md`）。界面中文。

## 信息架构

| Tab | 内容 |
| --- | --- |
| Persona | **Persona 助手**（2026-10-30 从「对话」改名）：hub 机器上 `~/.persona/assistant` 里**无头运行**的 Claude（`claude -p` + stream-json，不进 herdr；逐字流式；
点顶栏正中的头像（菜单里「启动器：…」）随时切换启动器 / 模型，下一条消息起用 `--resume` 换过去，同一个菜单里还有「会话信息」；首页模型标签决定新对话用哪个，默认在设置里改），CLAUDE.md 由 hub 生成，告诉它怎么访问各台电脑（ssh）、飞书等公司数据（lark-* 等 skills）、iPhone（phone_*）和邮件（mail_*）。首页是问候 + 可用设备 + 6 个建议；发出第一句立即显示气泡和「正在准备」，后台起会话。对话里隐藏思考，工具调用折成一行「工具 N · 电脑、iPhone…」。顶栏和侧边栏见下面「Persona 顶栏和侧边栏」；知识库（`KnowledgeView`，2026-10-31 重做：顶部一排类型胶囊（项目 / 会话 / 人 / 文档 / 会议 / 日程，选中的带数量），右上角漏斗按标签筛选；项目分「重点」（P0 / P1）「其他进行中」「已完成」，「不是项目」收起；每行是类型图块（人和会话是首字，颜色跟重要级）+ 名字 + 一句话 + P 级 / 长短期 / 相关性 / 放得下的标签；全文搜索按条目合并，一条一行，带名字和最多两处命中、加粗搜索词，点开就是那个条目。详情顶部是图块、名字、徽章、一句话、全部标签和「问 Persona」「开 Agent」；下面依次是在做这个项目的 Agent、竖线时间线（新的在上，默认 6 条）、档案、按类型分组的关联（每类 4 个，可展开）、代码目录、最近 7 天的消息、目录路径；右上角「打标」手动改重要级 / 相关性 / 标签 / 项目类型和状态。截图参数：`-tab assistant -openAssistantPage knowledge`，加 `-showKnowledgeEntry <kind>/<id>` 打开某条、`-showKnowledgeLower YES` 去掉头部直接看时间线、`-showKnowledgeSearch <词>` 搜索）；第一段对话就是**主对话**（`assistant.main`，历史里标「主对话」），之后的新对话是旁支；首次启动打开主对话。其他页面「交给 Persona」（Agents 长按菜单、知识库「问 Persona」）都发进主对话（`AppModel.askJarvis`，没有主对话就新建一个） |
| 开发 | 搜索框打开时收起，下拉显示、上滑收起（见 `docs/lessons/ios.md`「布局与组件」）；手机上的快速筛选是列表首行、随列表滚动，宽屏分栏时仍在列表上方。快速筛选（`AgentFilter`：全部 / 需要你 / 未读 / 工作中，带计数，点一下生效，和机器筛选、搜索叠加；不记住，回来是全部）。筛选下列出选中那一刻符合的 Agent（`kept`），之后看过的不消失，留在原位（灰点），空间和行只按时间排，方便一路往下看；重选筛选或切机器才重算。未读筛选顶部「全部标为已读」（先确认）。需要你处理卡片只在全部 / 需要你下显示，选了机器就只显示那台的。左上角菜单里「卡片 / 细列表」（`dev.compact`，记住；细列表 `CompactSlotRow` 一行：状态点、标题、tab（不按项目时「空间 › tab」）、时间。
细列表整体一套尺度 `CompactList`（2026-10-31 用户要求「整体更协调，不要一些大一些小」）：三级字号（分组标题 = 空间名 / 需要你处理 / 空闲的空间 / 状态 / 机器用 `heading`，行标题 `secondary`，
元信息 = tab、时间、计数、空闲 tab 名用 `caption`）；每一行（Agent、「还有 N 个空闲」、「收起」、空闲的空间、全部标为已读）一样高、一样的内边距，行首记号（状态点、折叠箭头、空间图标）在同一列，标题左缘对齐；
行右侧只放时间，所以时间右对齐成一列；空闲的 tab 名是一行小字，不用胶囊；空闲的空间是一行（名字、几个标签、时间），点开在下面列出它的 Agent，不用 DisclosureGroup（它的行高和箭头和别的行不一样）；
空间标题的 ⋯ 是灰色 `ellipsis`，和计数一样安静；需要你处理也是一行（`CompactInteractionRow`：红色的类型图标、计划等你审批 / Claude 在问你…、会话 · 机器、时间、›，点进对话作答；卡片模式仍是带快捷按钮的卡片）。只有一行的分组是胶囊形，是 iOS 26 分组列表自己的圆角（自定义行背景也会被它裁成胶囊），和「设置」一致，用户 2026-10-31 接受）、「全部折叠 / 全部展开」。点空间标题折叠 / 展开（`dev.folded`，记住；折叠的空间是一行标题，仍显示各状态计数），按状态 / 按机器的分组标题也能折叠；空间页从标题 ⋯ 的「打开空间」进，同一个菜单有「全部标为已读（N）」。左上角菜单选分组方式（`DevGrouping`，记住）：按项目（默认，下面描述的样子）/ 按状态（需要你 → 完成未看 → 工作中 → 待唤醒 → 已屏蔽 → 已看，已看一段默认折叠，展开就是它的全部 Agent，里面没有「还有 N 个空闲」那一层（2026-10-31：原来要点两次）；「待唤醒」是没有新消息要看、但 `/loop` 还没到点或后台命令 / 子代理还在跑的 Agent，过几分钟可能有新消息）/
按机器（每台机器一段，标题有在线状态和状态计数，段内按状态排、同状态按最后更新时间、空闲折叠）；不按项目时行末的元信息带「空间 › tab」（按状态时还带机器名）；三种分组用同一个顺序（`ChatsView.rank`）：需要你 → 完成未看 → 工作中 → 待唤醒 → 已屏蔽 → 已看，同一状态按最后更新时间排（新的在上）；屏蔽了的工作中 / 完成未看 / 待唤醒的 Agent 算「已屏蔽」（需要你的照旧排第一）。按项目时：原来的会话列表（不含助手对话）：「需要你处理」卡片 → 置顶的 Agent（置顶的 Agent 只在这里出现一次、和别的行一样只靠圆点表达状态，不再出现在空间 / 状态 / 机器分组里；空间内的 Agent 按上面的状态顺序排（空间页 `SpaceView` 仍按 tab 顺序，和 herdr 一致）；手表仍按 `AgentState.priority`） → 置顶的空间 → 进行中 → 刚完成 → 屏蔽但有 Agent 在跑的空间（弱显示）→ 空闲的空间（折叠，屏蔽的空闲空间也在这里）；搜索、按机器筛选、左滑置顶 / 中断、右滑关闭（长按菜单、对话页「…」也有「关闭 Agent…」，herdr 里的任何 Agent 都能关，先从底部弹出确认卡片 `CloseAgentSheet`：哪个 Agent、在哪台机器哪个标签页、关了会怎样，「停止并关闭」/「取消」）；空间标题 ⋯ 置顶空间。置顶存在 hub（`/api/v1/pins`）。`/loop` 驱动的 Agent 带「⟳ 下次 12:20」标记、不折进空闲；轮次结束但还有后台命令 / 子代理在跑的 Agent 带琥珀色「⚙ 后台 N」，同样不折进空闲，它所在的空间也不算空闲空间，长按可停止循环。改名（空间：标题 ⋯ / 空间页菜单「重命名空间」，同步改 herdr workspace；Agent：长按 / 对话页「…」「重命名…」，一次改 herdr tab 名和 Claude 会话名，Mac 上 herdr 和 claude --resume 看到的一致）。屏蔽（Agent：长按或对话页「…」菜单；空间：标题右侧的 ⋯，或空间页右上角菜单——列表分组标题上的长按菜单触发不了）：不再推送通知（空间屏蔽时，其中的 Agent 可以单独「开启通知」，反之亦然——每个 Agent 的开关叠在空间的设置上，`Pins.togglingMute`）；列表里弱化（状态色变灰、🔕、不透明度 0.8——比工作中的弱，不比空闲的空间淡），在跑的照常显示不折叠，屏蔽且没在跑的空间就是普通的空闲空间；Agents tab 角标不计（`/api/v1/mutes`） |
| 收件箱 | 飞书消息和邮件在一个列表里，一行一件事（一个会话的新消息、一个邮件线程），AI 分拣，左滑已处理；筛选来源 / 账号 / 类型（`docs/inbox.md`）。点开飞书是会话页，同飞书手机版：别人的消息在左侧带头像，群聊里连续消息的第一条显示名字；自己的在右侧、不带自己的头像和名字，气泡蓝色（#D1E3FF / 深色 #133063）；点头像或名字看资料卡；点表情回应切换自己的回应；长按菜单最上面一排 6 个常用表情（hub 的 `reactions/quick`），点一下就回应并收起菜单，「☺︎」或长按「表情回复」打开常用 + 全部表情；字节圈分享链接渲染成卡片，点开看帖子全文、图片和评论。打开时停在这件事的第一条新消息，只把上过屏的消息上报为已读。卡片渲染等见下文「飞书消息渲染」；邮件：详情、回复、写信、「让 Claude 处理」、邮箱管理（右上角菜单），添加邮箱（也可以在 Persona 里说「帮我添加邮箱」，它用 `mail_account_add` 加，手机上确认） |
| 待办 | 待办列表与详情（侧边栏「待办」入口，带未完成数量角标；新外壳在侧边栏）：按状态优先级排（等你 > 待查看 > 进行中 > 待跟进 > 未开始），已完成收到底部；支持新建（标题 + 说明）、点圆圈或右滑完成、右滑重新打开、左滑删除。详情页支持编辑标题和说明、展示当前运行与参与过的 Agent 会话，支持移除启动失败项；底部「交给 Agent」可新开或指定已有 Agent 会话派活，附带结构化待办上下文卡片 |
| 设置 | 助手（默认启动器 / 模型；「主动做事和记忆」四页，`AssistantProactiveViews.swift`：定时任务——列表行尾开关直接启停，编辑已有的离开页面即保存，新建（＋，可选会前准备 / 周报 / Agent 巡检 / 下班前盘点模板）是带「取消 / 添加」的浮层，避免试一下模板就建出来；立即运行 / 查看上次结果切到「对话」打开那段对话；一次性跟进、按间隔重复的任务和定时任务在同一页、同一个编辑页（运行方式：模型、权限模式、思考强度，全部放行先确认）；记忆——解析 frontmatter，标题优先取 MEMORY.md 索引里的中文标题，类型标签，详情 Markdown 渲染，「编辑」改整个文件，左滑删除，索引单独一行只读；关于我——编辑 notes，离开即保存）、Claude Code 设置（各机器 `~/.claude/settings.json` 的白名单项：离开回顾 recap、思考强度、总是思考、回复语言等，可一键应用到所有机器）、机器（二级页：在线状态、会话数、版本、启动器、重连）、连接器（2026-11-01：这台 iPhone = 原来的手机数据开关和授权、邮箱 = 原来收件箱 ⋯ 里的管理邮箱、飞书 = hub 的 Open Lark 连接状态和用途，`ConnectorsViews.swift`，hub `GET /api/v1/lark/status`；
hub 有 `connectors` 特性时，按 `GET /api/v1/connectors` 在飞书下面加行（2026-11-02，先有 GitHub：状态、账号、「来自 <机器> 的 gh 登录」、最近一次同步，通用的 `HubConnectorView`，DEBUG `-openConnectorGitHub YES`；要在 App 里登录的连接器（Telegram，`signsInHere`）多出开关、分步登录、退出登录、删除已存的数据，`ConnectorSignInSections`，DEBUG `-openConnectorTelegram YES`））、通知、重新配对 |

对话页：

- 消息：用户气泡（珊瑚色）、助手 markdown（无气泡，阅读优先）、思考（折叠一行）、工具步骤组（>2 步折叠成「N 个步骤 · 运行 5 · 读取 3」，
  永远露出最后一步）、待办清单（TodoWrite 直接渲染）、Edit 的红绿 diff、Bash 命令和输出、图片。
- 展开的工作过程是一张卡片：每一步仍是聊天列表里单独的懒加载行（一轮可能几百步，包成一个视图会卡死），各行自己画卡片的一段
  （`WorkCardSlice`：第一步上圆角、「收起 N 步」那行下圆角，背景伸进行距的一半和邻行接上），步与步之间是从文字列开始的细分隔线；工具行 44pt 高。
  **液态玻璃（默认）不画卡片**（2026-10-31 用户要求：卡片和聊天主页不一致，`StyleSpec.workList = .timeline`）：步骤直接在页面上，左边一条细竖线从第一步
  通到「收起 N 步」，工具的圆形图标坐在线上（图标下垫页面底色把线挡住），工具的动词用中等字重；工作中间 Agent 说的话用小一号的灰字（`AssistantText(quiet:)`），
  读起来是过程而不是回复；思考、折叠的步骤、待办、工具详情、「收起」都从线右边的文字列开始。其他风格仍是卡片（`.card`）。
  各段背景伸进行距的一半（`WorkCardSlice.bridge = Theme.Space.l / 2`）：原来按 14 的行距写死 7，行距改成 16 后每条接缝都有 2pt 白缝。
- diff 只有一个 `DiffView`（Claude 的 Edit / MultiEdit / Write 给新旧文本，Codex 给 unified diff），用 Git 页的行模型（`DiffText.Line` / `parse`）：
  头部是文件名、目录、+N −N（点开文件）；只有 ± 符号和行底色上色，代码是正文色；长行横滑，右侧渐隐提示还有；超过 40 行先显示开头和「展开全部」。
  Git 页整份文件的 diff 仍用 `MonoTextView` 画（大 diff 的性能），行模型和配色一样。工具出错时「出错了」写在输出上方，不再盖住输出的第一行。
- 图片：任何图片点开全屏查看器（`ImageViewer.swift`），左右滑浏览整个会话的所有图片（`chatImages`），顶部「n / m」和关闭，点图片或下拉退出；
  双指 / 双击缩放。底部：保存（仅添加权限）、编辑、分享、拷贝。编辑（`ImageEditor.swift`）：框选 / 画笔、6 种颜色、撤销 / 清除，完成后「加到输入框」，
  作为下一条消息的附件（`AppModel.composerInbox`），补一句话就能发。输入框里待发的图片点一下也能先编辑再发。
- 后台同步（推拉结合，照 IM 的做法；只在 App 前台且连着 hub 时）：hub 推「哪个会话变了」，App 自己按游标拉增量。
  Agents（`AgentSync`）：会话列表 / `revs` 事件里的 `rev` 和本地记下的不同，就按 `after_seq` 拉新内容，内存里有这个对话就合并进去，
  没有就写进磁盘缓存（`ChatCache.folder`，现在是 `chats-v3`），打开时直接就是最新的；范围是活着的 Agent + 24 小时内用过的会话（最多 40 个，最近的先拉，并发 3），
  正在看的对话靠自己的订阅，不重复拉。工作中的 Agent 每个对话最多一分钟拉一次（`AgentSync.workingGap`；每次都要把那个对话的整份磁盘缓存解码、再写回），
  轮次结束、需要你的那一刻立刻拉（这时最可能被打开）；真实 hub 录的 19 分钟回放：每分钟 45 次 → 9 次（2026-11-02，耗电排查）。飞书（`LarkSync`）：hub 转发 Open Lark 的实时事件（`lark`），收件箱里的飞书会话和打开的会话收到就刷新
  （轮询只作兜底：列表 90 秒、会话 60 秒）；收件箱里有变化的会话在后台取最新一页写进 `lark-chat-<id>` 缓存，连上 hub 时把最近 20 个
  补一遍；未读会话的缓存覆盖到第一条未读时也直接用缓存打开。
- 设置 › 存储空间（`StorageView`）：App 在这台手机上占用的空间，按类别（Agent 对话、对话图片、飞书图片和文件、列表和飞书会话、网页、
  网络缓存、其他、App 数据）显示大小和占比条，左滑 / 长按清除一类，或「清除全部缓存」（设置和配对信息保留；网页只清缓存不清登录）。
  清除后内存里的副本一起丢掉，后台同步重新拉。DEBUG：`-tab settings -openStorage YES`。
- 图片按需加载：历史分页和实时推送都不带图片数据（`lazy_images`，一页从几 MB 降到几百 KB），只带尺寸；行滚到屏幕上才按
  `ImagePayload.ref` 取图（`ChatImageLoader`：同一张只下载一次，内存 NSCache + `Caches/chat-images` 磁盘缓存，图片不会变，永久有效），
  取到之前按尺寸占好位置，列表不跳。缩略图、全屏查看器都走它；本地发出的图片仍是内嵌 base64。
- 链接（`Views/Link/LinkSheet.swift`）：会话里的 http(s) 链接在 App 内的底部卡片打开（Telegram 式）：打开即铺满屏幕，下拉到 60% 时对话照常可用、再下拉收起，
  卡片升到 60% 时后面的对话照常可滚动、可输入（`presentationBackgroundInteraction`）。飞书文档 / 知识库走原生阅读器（`FeishuDocReader`），
  其他网页用 `WebViewPool`：每条回复出现时预加载其中前 3 个链接，最多常驻 6 个 WKWebView（LRU），共用默认的磁盘网站数据（缓存、登录态），
  请求用 `returnCacheDataElseLoad`，打开时直接拿已加载好的视图。网页里选中文字，系统菜单多「AI 修改」（填修改要求后立即发给 Agent）和
  「作为上下文」（输入框上方出现引用条，随下一条消息发送）；原生飞书文档用标题栏的「作为上下文」带整篇。上下文在消息里是
  `<jarvis-context kind="context|edit" title="…" url="…">选中文字</jarvis-context>`，原始标签不显示。
- 引用（#986，2026-11-03 用户要求，参考 Telegram 的回复；组件在 `DesignSystem/QuoteViews.swift`）：
  - **输入框上方**：长按消息 › 引用、链接页的「作为上下文」、@ 会话、录音上下文，都以引用条的样子放进输入框里、文字框上面。
    一条引用由这几部分组成：一道强调色竖线；标题，如「引用 Claude」「引用 你的消息」「引用选中的文字 · 页面」「引用会话 …」；摘要；右边的 × 取消。
    一条时摘要两行；有几条就竖着叠起来，每条一行摘要。
  - **发出后**：自己的气泡顶部嵌同样的引用块，气泡和最宽的一块一样宽。点引用块：
    - 引用的是这个对话里的消息（`kind="quote"`，带 `msg="<消息 id>"` 属性），就滚到原消息，并给那一行亮一下（`QuoteFlash`）；
    - 原消息不在已加载的对话里，就展开全文；
    - 网页摘录则打开那一页。
  - **两套样式**：液态玻璃等风格画 Telegram 的竖线加文字（气泡里垫一层淡色）；BeautifulUI 画一张小卡片，竖线贴在卡片左边。
  - **不算引用的**：hub 给飞书 /agent 请求带的说明和文档（kind instructions / doc）还是折成一行（`ContextGroup`）。
  - **飞书聊天页**：回复条也放进输入框里，气泡里的引用块点了跳回原消息。
  - 截图：`-showSampleQuotes YES` 在输入框上方加一段网页摘录和一个会话；端到端的用例是 `QuoteBubbleTests`。
- 文件：消息里出现的路径显示成可点的文件标签，工具卡片里 Read / Edit / Write 的路径也能点；在会话所在机器上读取
  （`GET /api/v1/machines/{mid}/file`，最多 2 MB，拒绝 iCloud 目录），Markdown 渲染 / 代码带行号 / 图片 / PDF / 目录浏览。
- 同空间的其他 Agent（Agents 页）：顶栏第二行是 tab 条（`SiblingTabs`，2026-10-31 用户要求恢复平铺）：每个 tab 一个胶囊，胶囊的底色就是状态色
  （需要你红、工作中橙、未读绿，已看 / 空闲灰；不用会闪的圆点），当前的加粗、带一圈描边，宽度放得下几个就显示当前 tab 和它两边的几个，左右滑能看到全部；最右边「⋯」弹出全部 tab 的列表（状态圆点、名字、状态字，
  当前的打勾，别的 Agent 需要你时「⋯」右上角一个红点），第一项「空间 X 的所有 Agent」进空间页。对话页「…」→「空间里的所有 Agent」同样。
  标签行左滑露出「关闭」（不允许整行滑到底就执行），列表行和顶部胶囊长按也有「停止并关闭 Agent」。工作中、等待交互、状态不明或仍有后台 / 排队 / 循环任务时先确认；空闲、完成的标签直接关闭。
  复用 `session.close`：远端确认关闭后才将本地副本标为未运行（历史、标题与会话内容保留），失败时确认卡片留着并显示错误，可重试或取消；不连接 hub 时不能伪报成功。
  列表直接观察同空间的活动会话，关闭其他标签不退出列表、不切换当前对话；关闭当前标签选它后面的活动标签，没有则选前面的，全部关闭后返回。只剩一个标签也保留操作入口。
  10-29 曾改成只剩一个按钮的菜单（`SiblingMenu`），看不到 tab 和状态，用户不喜欢。
  对话本来就是从这个空间页点进来的，就直接返回，不再叠一层（ChatsView 记着哪一层是哪个空间页：`spaceAt`）。
  空间页顶部的机器按钮（「公司 Mac ›」）进机器页（`MachineSpacesView`）：这台机器的在线状态和各状态数量，进行中的项目（每个带最需要注意的
  那个 Agent 的最新一句）和空闲的项目，点进各自的空间页；不属于任何 herdr 空间的 Agent 直接列出；右上角 ⓘ 是机器详情。
  DEBUG：`-tab dev -openMachinePage <机器 id>`。
- 机器（`docs/machines.md`「App」）：一个页面看全部机器，每台一张卡：在线、系统、Agent 数（需要你 / 工作中 / 空闲）、CPU / 内存 / 网络当前值和
  最近 1 小时迷你曲线、告警、版本不一致时的「重新部署」，需要注意的排前面。点卡片进机器详情：上面是这台的 Agent（点进对话），下面是曲线
  （1 / 6 / 24 小时，按住看某一时刻）、系统信息、启动器。入口：抽屉「机器」、设置 › 机器、Agents 左上角菜单「机器」（原来的「机器监控」并进来了）。
  DEBUG：`-tab dev -openMonitor all|<机器 id> [-openMonitorRange 6h|24h] [-openMonitorScrub 0.55]`。
- 离开回顾（recap）：Claude Code 的 away_summary 显示成「离开期间回顾」卡片，去掉了「(disable recaps in /config)」；关掉它在 设置 › Claude Code 设置。
- 展示逻辑（助手和开发统一，`chatLines` + `WorkLine`）：一轮按「消息」切成若干段，每条消息自成一段对话：
  你的消息 → 一行灰色的工作行「工具 5 · 思考 1 · 回复 1 · 4 分 17 秒 ›」（计数一律「名称 数字」）→ Agent 在下一条消息之前说的最后一段话 → 下一条消息……
  进行中和已完成长得一样，只是进行中的那段工作行带转圈、计时、终端按钮（「正在工作 39 秒 · 工具 2」）。
  已完成的一轮如果有多条消息（排队发的）：收起时多条消息合成一个气泡（浅色短分割线隔开，`MergedUserBubble`），下面一行工作行、一条最终回复；
  点工作行展开后按消息拆开成上面的一来一回，顶部「已按 N 条消息拆开 · 收起」。用户发的图片在消息上方显示成方形缩略图（`SentPhotos`，和发送中的样子一致），
  气泡里去掉 Claude 的「[Image #N]」占位。
- 进入位置：完成未看的会话顶部只露出你最后一条消息的最后一行，下面就是 Agent 这次做了什么和回复（`landUnderInput`：先按 id 跳到消息，再按实测位置修正；顶栏同时收成细条，按细条的高度排）；其他会话回到上次离开时屏幕最上面那一行（`chat.read.<会话>`，
  离开时在最新处就清掉，下次直接到最新）。落点在最后一屏时落下来就是最底部：照常跟随新消息（`ChatView.landed`）。
  这样不管收起还是展开，每条输入对应的输出都紧跟在它后面；不再把一轮的多条消息堆在一起，也不再编号。
  - 工作行折叠的是这段里除最后一段话之外的一切：工具调用、思考（新版 Claude Code 把旁白写成 thinking）、系统提示（后台命令完成等）、
    中间的回复。点一下在原地按顺序列出每一步（左侧一条细线），再点同一行收起；最后一步下面也有「收起 N 步」，几百步时不用滑回顶部。
    展开后每一步是列表里独立的一行（`ChatLine.workStep` / `.workEnd`，几百步也不会变成一整块大视图）。收起 / 展开不动正在看的内容
    （`toggleWork`，不带动画）：从底部「收起」时，倒置列表的最新一端本来就不动，下面的回复留在原处、折好的工作行落在「收起」原来的位置；
    从标题点时标题留在手指下（先按 id 跳过去，布局完成后按实测位置修正偏移）。DEBUG `-showFoldProbe YES` 自动做一遍并把各自移动了多少
    写进 `Documents/fold.txt`（应全是 0）。
  - 后台任务把空闲的 Claude 唤醒（`wake` 通知）：还是同一轮，不切开。唤醒把这一轮分成几段，每段以 Agent 的一段话收尾，
    「真正的回复」取其中最长的那段（「总结 → 构建已上传」取总结；「等它的结果 → 总结」取总结，`Turn.pickAnswerAcrossWakes`）。
    回复之前的一切（含过渡的话、唤醒本身——算一个工具）合成一行工作行；回复后面一个小的「🔔 后台命令完成 · <描述> ›」，不展开，
    点了从下面拉起抽屉（`WakeDrawer`），只看结果：按顺序列出每个后台任务的通知和 Agent 对它的回复，中间的工具、思考、过程中的话收成末尾一条默认折叠的工作行（2026-10-31 用户要求：展开不要同时铺开 n 段过程）。唤醒后还在干活时，小条显示「后台任务完成 · 正在处理」。
    工作中途完成的后台任务（不是唤醒）仍然只是工作行里的一步。
    坑：Claude Code 在空闲会话里会写「离开期间回顾」（recap），它会把这一轮收住；之后来的唤醒要把上一轮重新打开并入，
    回顾卡片留在原位，否则唤醒后的回复又直接露出来（`ChatBlock.build` 的 `lastRaw` / `reopenedAt`）。
  - 离开期间回顾（recap）和后台任务一样：只显示一个小条「↺ 离开期间回顾 · 21 分钟前 ›」，点了从下面拉起抽屉看全文（`RecapCard` / `RecapDrawer`）。中间没有别的东西的几条回顾合成一行「↺ 离开期间回顾 · 3 次 · 3 分钟前 ›」，抽屉里最新的在最前（`ChatLines.foldRecaps`，2026-10-31 用户要求：像合并后台任务一样）；mock 用 `MOCK_RECAPS=1`。
  - 顶部自动收起只认用户的拖动和拖动之后的惯性滑动；打开会话时程序定位产生的 decelerating 不算，否则一打开就收起。
  - 工作行文字不截断：放不下时换成短格式（只留工具数和用时）。
- 「连不上 hub」横幅：连续 5 秒连不上才出现（网络抖动、回到前台的重连都在 5 秒内完成，原来一闪而过），连上立刻消失。
- 布局：列表在上、输入区（交互面板 / 循环 / 后台 / 排队 / 输入框）在下，用 VStack 排、不再叠在列表上；键盘弹起整页变矮，最新消息始终贴着输入框。
  列表上方垫 1pt 空视图，让滚动视图不贴顶部安全区，这样它完全没有安全区（翻转后安全区会落在错的一端），也不必忽略安全区、自己补边距。
- 其他会话发来的消息（`Item.from`）：左侧灰色卡片「来自 名字」。
- 列表是倒置的（`chatScroll`：ScrollView 和每一行各翻转一次）：最新消息在滚动偏移 0，进入、跟随新消息、点 ↓ 都是精确跳到 0，
  不再按懒加载的估算高度去找底部（偶发白屏的根源）；更早的历史加载在另一端，不推动正在看的位置。看历史时（`followsEnd` 关）新来的行先不插进
  列表（`frozenAt`），回到最新再出现，所以不会把正在看的内容挤走。不要用 `defaultScrollAnchor(…, for: .sizeChanges)`：翻转后它锚在远端，
  一变高就把视图带进没渲染的区域（白屏）。倒置后安全区会落错端：滚动视图忽略纵向安全区，用 `contentMargins` 按实际 inset 补留白；
  iOS 26 的边缘模糊会按未翻转的视图算区域、把整页蒙住，所以关掉（`scrollEdgeEffectHidden`）。
- 本地缓存（`StateCache`，Caches/state）：机器 / 会话 / 待处理交互 / 助手设置（`dev`）、收件箱（`inbox-items`，`InboxStore`）、
  邮箱账号（`mail-accounts`）、每个飞书会话最近 80 条（`lark-chat-<id>`）。冷启动、断网、切 tab 都先画缓存，后台静默刷新；有缓存就不显示转圈。
- 历史：按轮次分页，首次进入和每次滑到最上面都取两轮完整的「用户输入 + 回答」（`turns=2`），不按条数切；顶部转圈自动加载，
  没有「加载更早」按钮。每个会话的最后两轮存在本机（`ChatCache`，Caches/chats，超过 6 MB 去掉图片），打开 / 切换会话先画缓存再合并服务器数据，
  不出现空白。轮次开始 / 结束、自己发了消息、切回「对话」选项卡时都回到底部（一轮结束会收起，内容骤短，不跳会停在空白处）。
  「贴底」状态（`followsEnd`）：在最底部时开；手指一拖列表就关（看历史时任何更新都不动位置）；回到底部、点 ↓、自己发消息时再开。
  只在贴底时，新内容到来后才跳到底：先按底部边缘跳、再按底部哨兵的 id 对齐，等新行布局完再跳（`settleAtEnd`），哨兵没真正出现在屏幕上就重试
  （单次按 id 跳进没布局过的区域会落在更早的某条输入上——「动不动跳到之前的输入」就是贴底判断写成「滑过就不重试」造成的）。
  进入页面时的定位只做一次，从全屏终端等返回不再重复。LazyVStack 按估算高度定位，行高差异很大时会停在没渲染的地方（白屏）；`atBottom` 初始为 false，
  万一仍白屏，「回到底部」箭头会出现。滑到顶自动加载更早的一页，只在用户手动拖动过列表之后才生效（进入时 LazyVStack 可能先布局顶部那行，
  曾导致一进页面就连锁加载整段历史）。
- 渲染：每条消息、计时行、叙述、工具计数、答复都是 LazyVStack 里的独立行（`ChatLine`）。进行中的一轮可能有几百步，
  做成一个整块 VStack 时整页卡住、空白好几秒。
- 取消不是错误：离开页面 / 新请求替换旧请求造成的取消（iOS 文案「已取消」）一律不提示（`Error.shown` / `isCancellation`）。
- 输入框：**新外壳里助手对话页和 Agent 对话页是同一个 `ShellComposerBar`**（#1091，任何界面风格）。`ChatView` 的 `Composer` 以前只看
  `shellChat`（只有 `AssistantView` 设），Agents 页推进来的对话走的是另一套（`ComposerRow` / `PromptComposer`），所以两页长得不一样；
  现在条件是 `shellChat || shell != nil`（`usesShellComposer`）。Agent 页的 + 菜单比助手多一组「快捷指令」（含 /clear）；
  BeautifulUI 风格下 Agent 页因此没有了 Prompt Bar 的 @ 和 / 菜单（快捷指令在 + 里）。
- 旧布局（`-ui.oldLayout YES`）和 Mac 不变：Agent 对话和助手新对话共用 `ComposerRow`（+、玻璃胶囊输入框、发送，Agent 工作中且没打字时是红色的中断，
  没有听写），输入框上方是权限 / 思考强度两个胶囊（`SessionModeBar`）。
- **听写和中断按钮只有一份**（#1079）：`DesignSystem/ComposerButtons.swift` 的 `ComposerMicButton`（线条麦克风，听写中变实心、红色、脉动）和
  `ComposerRoundButton.stop`（墨色实心圆里的停止），44pt 点按区域，随外壳放大一档（`shellScaled`）。`ShellComposerBar` 和 iOS 上的 `PromptComposer` 用它们。
- 「BeautifulUI」风格（设置 › 外观 › 界面风格，`AppStyle.beautiful`，2026-10-30）下，输入框换成 `PromptComposer`（助手新对话是 `BeautifulStarterComposer`），
  是 BeautifulUI 的 Prompt Bar（`layout: .stacked`）。其他风格完全是上面的样子（CLAUDE.md：新样子做成新主题）：
  上面一个圆角框里是多行输入，下面一行工具栏：+（照片 / 拍照 / 文件）、@、/、模型、听写，右边发送；Agent 工作中且没打字时发送换成中断。
  底色是当前风格的 `.surface`（库自己不画），按钮 34pt。iOS 上听写和中断是上面共用的按钮：库自带的麦克风关掉（`showsDictation = false`），
  不给 `onStop`，在库画发送的位置叠上共用的按钮；中断出现时用一个偶奇填充的遮罩（`SendCutout`）把库的发送挖掉，遮罩往外伸得很远，
  所以从输入框上方弹出的菜单不会被裁（库代码不改，见 `apple/Packages/BeautifulUI/VENDORED.md`）。待发的图片条是 `ComposerImages`。草稿、发送安全检查、上传都还在各自的 composer 里。
  - 草稿：输入框直接编辑 `model.drafts`（`Options.text`），不要让 bar 和宿主互相回写，否则拼音输入法正在拼的字会被提前上屏。
  - 「@」：本会话的工具读写过的文件（最近 12 个，打 `@相对路径`，Claude Code 和 Codex 都认），再是其他会话（最近活跃的 8 个，选中后作为一段
    `<jarvis-context>` 引用附在消息前，显示成输入框上方的引用胶囊）。只列已载入的步骤里的文件：长会话里收起的工作卡没展开过就没有。
  - 「/」：`SlashCommand.all`，快捷消息用短词（/继续、/提交、/汇报），选中后把要发的话填进输入框，点发送才发出（以前点菜单就直接发）；
    /compact、/context 原样；能清空时有 /clear，点了先弹确认。
  - 模型：Agent 对话里是 Claude Code 的 `/model` 别名（默认 / Opus / Sonnet / Haiku），选中就发 `/model <别名>`；Codex、TRAEX、无头助手没有这个按钮。
    助手首页是启动器列表（原来输入框上方的模型标签挪进来了）。
  - 听写：`Dictation`（`SFSpeechRecognizer` 中文 + `AVAudioEngine`），听到的字实时接在草稿后面，再点一下停；发送时自动停。
  - 输入框上方的权限、思考强度标签（`SessionModeBar` / `NewSessionModePicker`）留在原处，不并进工具栏，理由见 PLAN「PromptBar v2」。
  - DEBUG：`-showPromptMenu mention|command|attach|model` 几秒后打开对应菜单（截图用）。
- 模型 API 报错（`APIErrorCard`）：Claude Code 放弃重试后写的「API Error: 502 …」回复、hub 的「API 错误：…」通知，都画成一张报错卡，
  不再把原文当正文铺开。第一行是一句人话的原因（`APIErrorInfo.explain`，比如「推理服务暂时没有可用的 GPU」「登录过期了，要在电脑上重新 /login」），
  下面是 BeautifulUI 的 chip：状态码（错误样式）、「临时故障」或「要处理」、连续次数。点开看请求 ID、Session、时间和原文，都能复制。
  同一个报错再来一次、中间只有「继续」这类重试时，合成一张卡加次数（`ChatView.foldAPIErrors`）。报错是最后一条、Agent 空闲、而且是临时性的才有「重试」（发「继续」）。
  现在从文字里解析；Claude Code 在这条消息上还带了 `apiErrorStatus`、`error`、`requestId` 等字段，hub 读出来以后以字段为准。DEBUG：`-showErrorDetails YES` 卡片默认展开。
  截图：mock 加 `MOCK_API_ERRORS=1`，看助手主对话和 review 会话。
- Claude 的建议（`SuggestionPill`）：会话有 `suggestion`、Agent 没在工作、输入框为空时，输入框上方一条胶囊「✦ 建议 … 采用」（✦ 是 AI 的紫色，不是主色），占位文字也换成这条建议；
  点一下填进输入框（可以改了再发），长按菜单「直接发送」。一打字就消失。无头助手没有 TUI，没有建议。截图：mock 加 `MOCK_SUGGESTION=1`，打开 review 会话。
- 发送：点发送立即清空输入框、消息以「发送中」气泡上屏（`ChatStore.pending`），请求在后台发；transcript 里出现同样的话
  （或进了排队列表）就换成真消息，失败变红可重发 / 删除。不等网络，任何地方发都不卡。
- 发的图片：hub 把路径用 `<attached_images>` 标签附在消息后面，App 解析出来在文字上方显示方形缩略图（经 file 接口从会话所在机器读，
  内存缓存），点开全屏查看；气泡里不显示这个标签（旧的「相关图片：…」/「（我从手机发来了图片…）」也兼容）。
- 等宽文本（文件、diff、终端，`MonoTextView`）：UIScrollView 里放一个按最长行实测宽度、不滚动的 UITextView，不换行，横竖都能滑，能选字。
- 长按消息（`MessageMenu.swift`）：像微信一样在按下的位置上方弹出深色操作条（复制 / 选择 / 引用 / 分享，自己的消息多一个编辑），
  不再先把消息浮起来；按的位置靠近导航栏时放到下方。点任意处或手指拖动列表关闭（内容流入导致的程序滚动不关）。
  「选择」打开可任意选取的纯文本页；「引用」把消息以 `> ` 引用放到输入框前面；「编辑」把自己的旧消息放回输入框。
  操作条的图标固定 22pt 高（各 SF Symbol 高度不同，不固定文字就上下错开）。
  - 「选择」为什么不在原地选：消息是 MarkdownUI 排的一组 SwiftUI Text（段落、列表、表格各是一块），SwiftUI 的 Text 在 iOS 上
    只能整段拷贝、不能拖手柄选一段，更不能跨块；原地选要换成 UITextView 重排，表格 / 代码块的样式会丢。技术限制，保持弹出纯文本页。
  - 「分享」（`ShareCard.swift`）：把消息排成一张卡片（渐变底 + 白 / 深色卡片：Claude 或「我」、来源「app › leader」、时间、正文、
    Persona 标记），浅色 / 深色可切，「保存图片」进相册（仅添加权限）、「分享图片」走系统分享，右边的按钮分享纯文字。
    `ImageRenderer` 画不出 ScrollView：卡片用单独的 Markdown 主题 `.card`（代码块折行、表格不横滑），否则表格和它后面的内容全是空白；
    渲染要设 `proposedSize` 宽度，不然高度按别的宽度量，卡片底下多出一大块空白。超过 3000 字截断。
- 顶栏（Agents 对话页）：① 返回 / 标题 + 副标题 / …，副标题是「● 状态（工作中带这一轮的用时，按分钟）· 机器 · 空间 › tab」（2026-10-31 起「已看」「未运行」这类平静的状态不写字，只留圆点；点标题从底部弹出「会话信息」浮层：运行 / 用量 / 位置分组、拷贝 id 和恢复命令，下滑或点上方关闭，原来从标题下拉的卡片去掉了），状态字用状态色，
  放不下先省机器、再省位置；② 有同一空间的其他 Agent 或循环 / 后台任务时才有第二行：同伴菜单、循环和后台的小标签（只写下次时间和个数，点开看详情）。
  原来标题、同伴条、tab、活动标签各占一行；文件和 Git 左滑或从 ··· 菜单打开。
- 顶部自动收起（Agents 对话页，像 Safari 的工具栏）：这个顶栏是自绘的
  （`ChromeHeader`，系统导航栏在 Agents 对话页隐藏），浮在列表上方；**跟手**：手指往新消息方向推，顶栏按同样的距离往上滑走、同时淡出，
  细条（返回 +「● app › leader · 对话」）在后半段淡入；往历史方向拉就一点点滑回来。松手后不会停在半截：在最新处收起，
  否则按离哪头近吸附到全开或全收（`.smooth` 0.3 秒）。跟着新内容自动滚动时也收起（用户动过列表之后）；点细条、切 tab 展开。
  停住 3 秒（`ChatView.chromeIdleSeconds`：没滑列表、没碰顶栏、信息卡没开、页面上没有弹出的 sheet 或菜单）也自动收起；碰顶栏（横滑 Agent 条等）、点细条展开、切 tab 都重新计时。
  看不见的那层不在无障碍树上：全开时没有细条，折起后全开那层隐藏（还占位量高度），VoiceOver 和 UI 测试任何时候只找到一个「返回」（`ChatHeaderTests`）。
  - 为什么顺：折叠程度放在单独的 `@Observable`（`ChatChrome`），每帧只重画顶栏；顶栏浮在列表上、列表的 frame 不变（只在最老那头
    留出顶栏高度的 contentMargins），所以收起展开时消息一像素都不动。以前是开关式：系统导航栏和两条标签各自做动画、列表跟着变高，看着突兀。
  - 只认用户的拖动和拖完的惯性（`onScrollPhaseChange` 的 tracking / interacting，及紧跟其后的 decelerating）；键盘弹起改变列表高度时的偏移变化不算。
  - 系统导航栏隐藏后 UIKit 会关掉边缘右滑返回：`SwipeBack.swift` 把 `interactivePopGestureRecognizer` 的 delegate 接过来重新打开。
- 排队消息：Claude 工作中发的消息不进对话记录，显示在输入框上方的「排队中」列表；每条可「撤回编辑」（回到输入框）、拷贝、删除。
  实现照 TUI：↑ 把全部排队消息拉回输入框（transcript 记 popAll），清空输入框后把保留的重新排队（`POST …/queue {"keep":[…]}`）。
- 开发列表：忙碌的空间里只显示需要你 / 工作中 / 完成未看的 agent，空闲的折成一行「还有 N 个空闲」，点开展开。
- 「回到底部」箭头：用列表末尾的哨兵视图判断是否在底部（滚到底就隐藏）。
- 会话页的终端、文件、Git（开发会话，`Views/Session/`）：**没有选项卡**（2026-10-30 用户要求去掉「对话 · 终端 · Git · 文件」那一排）。
  终端在顶栏右上角的 ··· 菜单里（2026-10-31 用户要求去掉顶栏上单独的终端按钮，收起的细栏也不再有）；工作中的那段工作行上仍有终端按钮；文件和 Git 从对话**往左划**进入（对话 → 文件 → Git，往右划回去），
  或者 ··· 菜单里点「文件」「Git（改动数）」；在文件 / Git 里返回键先回到对话。Git 只在仓库里出现，文件在知道目录时出现；助手对话都没有。
  - 终端（`TerminalPanel`，`Views/Session/Terminal/`，方案见 `docs/terminal.md`）：任何状态都能看。点终端按钮**从底部弹出盖住整页**（`TerminalCover`，2026-10-30 用户要求）：没有标题和选项卡，顶上只有一条细栏（左边尺寸、中间把手、右边设置），
    按住细栏往下拖跟手、拖过 140pt 或快速下划就关掉（点把手也关）；终端的尺寸只随键盘变，不随页头变（换尺寸就是给接管的窗格改尺寸，Claude 要重排）。
    底下的键栏照 Moshi：一条矮的深色胶囊装下所有键（30pt 高的扁平小键，Ctrl / Esc / Tab 等宽小字，其余是图标），把高度留给终端。hub 有 `terminal_stream` 时订阅实时流
    （`TerminalFeed`：herdr observe 的帧套到窗格尺寸的网格 `TerminalGrid` 上，丢帧 / 换流就从整帧重来，重连带 epoch / seq 续上）；
    hub / node / herdr 不能推流时每秒读一次带颜色的屏幕（`format=ansi`）。
    默认「手机尺寸」（设置 › 尺寸）：hub 有 `terminal_control` 时手机按自己的列 × 行接管终端，Claude 按手机宽度排版，键直接写进终端；
    表头显示「手机尺寸 45×29」，被别的程序占着先问「接管 / 只看」，被抢走后显示「只看 · 接管」。离开 tab、进后台、断线后窗格回到电脑的尺寸（`docs/terminal.md` 第十一节）。画面由 `TerminalView` 按格子画：每个字符画在自己的格子里
    （宽字符两格），框线和块字符画成线和矩形，所以中文和框线永远对齐；屏幕只画到最后一行有字的地方或光标处。默认按手机宽度折行，
    右上角「换行 / 不换行 · 左右滑」切换（`@AppStorage("terminalWrap")`）；配色跟随浅 / 深色（`TerminalTheme`：Persona、Solarized、深夜），
    字号 `terminalFontSize`。长按选词、拖动扩选，菜单「拷贝 / 全选」；点 OSC 8 链接或行里的网址在 App 内打开。
    往上滑到顶附近自动加载前一段 200 行（带颜色，瀑布式，不一次取全量），
    一直到 herdr 保留的最前面。每段用「当前最上面 20 行 + 已加载行数」去服务端缓冲里定位（`POST …/screen/before`）：Claude 重绘会把同一屏幕反复推进滚动历史，同样的内容可能出现多处，取离「末尾往前已加载行数」最近的那处；终端仍在输出也不会错位；
    看历史时屏幕停住，「回到最新」恢复（上面没有历史——全屏的 Claude——就不停）。herdr 每个窗格只能读出约 1000 行（`pane read` 不管 --lines 多少都封顶，也没有偏移 / 滚动接口），
    到头提示「herdr 只保留最近约 1000 行，更早的过程在「对话」里」——完整历史在 transcript。新版 Claude（Mac）是全屏界面，窗格本身没有滚动历史。
    连不上 hub、流停了、读屏失败或超过 4 秒没拿到新屏幕时，终端顶部出现状态条（`TerminalLinkStatus`）：「上次更新 N 秒前」+「N 秒后重试 · 原因」+「重试」，
    失败后按 1、2、4、8 秒退避，之后每 15 秒一次；恢复后状态条自动消失。旧内容不能看起来像还在实时刷新。
    按键栏（`TerminalKeyBar`）：ctrl / alt / ⇧ 三个修饰键照搬 Moshi——单击粘滞（只作用于下一个键）、快速双击锁定（再点一下解锁，键上填满色并带一道横线）、
    按住期间一直按着（松手时没按别的键就变成粘滞）；修饰键也作用于下面输入框里打的字：按下修饰键时打的下一个字符立刻作为组合键发出
    （ctrl、c → `ctrl+c`；只有 shift 时发大写字符），输入框描边变色、占位文字提示；发送按钮的回车也带上修饰键（shift+enter 在 Claude 里换行）。
    然后是 esc、tab、直达的 ⌃C 和游戏手柄图标（点开浮出方向键 + 回车十字键盘，方向键也带修饰键）。
    操作层：捏合调字号（7–20，存 `terminalFontSize`）；双指左右滑切到同一空间的上 / 下一个 Agent（herdr 的 tab），上下滑切到同一台电脑的相邻空间；
    双击终端粘贴剪贴板（不带回车，多行先确认）；输入框左边的闪电是快捷命令（单击填入、双击直接发送，`terminalShortcuts`）；
    终端右上角的调节按钮打开「终端设置」：编辑快捷命令、键栏显示哪些键（ctrl 一直在）、「不打字时收起键栏」、配色、字号、换行。
    打字时输入框上方出补全：之前在提示符（`$ ` `❯ ` `➜ ` …）后敲过的命令、屏幕上出现过的路径 / 名字，**只用窗格里的内容，不读电脑的 shell 历史**。
    听写用系统键盘的麦克风（App 里没有单独的语音输入）。键名就是 herdr `send-keys` 的写法，
    组合顺序 ctrl+alt+shift+键，herdr 会编码（ctrl+shift+a 发 CSI u），不认识的键名整组拒绝（`invalid_key`）。终端里的按键按按下的顺序串行发送。
    实时状态条上的终端图标打开同一个面板的全屏版。
  - Git（`GitPane`）：分支、上游 ↑↓、暂存数；改动列表（状态字母、+/− 行数、已暂存 / 部分暂存），点开看 diff（新旧行号、红绿底、不换行横滑，
    同时有暂存和未暂存时可切换）；提交历史（分页加载更早），点开看提交说明和每个文件的 diff。
    分支卡片右侧的「拉取 N」可单击拉取上游最新代码，已同步时保留「拉取」用于主动检查远端；操作中禁用重复点击，结束后刷新状态、文件和历史并显示结果。
    只允许干净工作区的 fast-forward，不自动 stash、合并或变基；已有 stash 保持原样，无上游、分离 HEAD、未提交改动或分叉时给出失败原因。其他 Git 视图仍只读。
  - 文件（`FilesPane`）：从会话目录开始逐级进入，面包屑跳回任意一级；目录在前，显示大小和修改时间、Git 改动标记（目录里有改动显示圆点）；
    隐藏文件默认不显示（菜单里切换）；点文件用文件查看器打开。
- 循环（`/loop`）：输入框上方「循环中 · 每 30 分钟 · 下次唤醒 11:56（还有 4 分钟）」，点开看循环的任务，「停止循环」确认后给 Agent 发停止指令；
  每次唤醒在对话里是一行「⟳ 循环唤醒 21:11 …」，不是一条用户气泡。
- 子 Agent：Agent 工具启动的子 Agent 不再算后台任务。对话页选项卡下多一排「主 Agent / 运行中的子 Agent」（转圈；只在有子 Agent 运行时出现，完成的不列，从工作行里的「查看子 Agent」进入），点一个就用同一套
  消息 / 工具界面看它的对话（只读，底部「子 Agent · Explore · 运行中，只读 · 回到主 Agent」）；展开的工作行里每个 Agent 调用下有「查看子 Agent」。
  开发列表里有子 Agent 在跑的 Agent 带「👥 子 Agent N」，不算空闲。会话 id 为「<主会话>@<agent id>」，历史 / 实时 / 分页和普通会话完全一样。
- 后台任务：Claude 用 `run_in_background` 跑的命令 / 子代理还没回报时，输入框上方显示「N 个后台任务」（轮次结束后也在），展开看描述、命令和已运行时间，
  点一条打开它的输出文件。
- 底部 tab 栏常驻，不随滚动收起。
- 实时状态条：claude 工作时显示 spinner 行（「Cogitating… 12s · ↓3.2k」），点开看输出预览；右侧进终端。
- 终端等你处理（hook 没接住的 AskUserQuestion、权限确认等，`ScreenForm`）：从屏幕上读出对话框（`ScreenParser.dialog`：☐ 标题、│ 引用的问题、
  编号选项和下面缩进的说明、「Type something.」「Chat about this」），排成和提问卡片一样的样子，标题「终端在问你」；点选项发编号键，
  「其他回答…」先按「Type something.」的编号再输入并回车（`Resolution.preKeys`），「改在对话里说」发 Chat about this 的编号；原始终端、
  按键栏和输入框收在「查看终端」里。读不出对话框时直接显示终端。DEBUG：`-showSampleScreen YES`。
- 交互面板：贴在输入框上方。提问（`QuestionForm`，iOS 分组列表的样子：题目 + 一个圆角框里的选项，前面是终端那样的编号圆点、选中变勾，「(Recommended)」显示成「推荐」标签但回答仍发原文；「其他回答…」是框里最后一行，点了才变输入框；单题单选点一下就提交，多题顶部「标题 · 1/2」、底部小号「上一题 / 下一题 / 提交」，单选后自动翻到下一题；`-showSampleQuestion YES` 塞一个示例截图用）、计划（markdown 预览 + 全屏、批准并自动执行 /
  批准并自动接受编辑 / 打回写意见）、授权（允许 / 拒绝 / 本会话总是允许）、终端（屏幕快照 + 解析出的编号选项 + 按键面板 + 发文字）。
- Codex / TRAEX 的卡片（带 `agent`，`docs/codex.md`「提问和审批」）：标题「Codex 在问你」「Codex 需要你授权」，提问用同一个 `QuestionForm`；
  授权是 `AgentPermissionForm`：Codex 的理由、命令全文或改动、拒绝 / 同意，「总是同意 · 以后不再问以 … 开头的命令」（`always_label`，没有就不显示），
  「拒绝并说明理由…」点开变输入框（理由会停下这一轮并作为下一条消息发给它）。Claude 的授权卡不变。没能输入时（电脑上有草稿等）卡片留着、
  toast 说原因。BeautifulUI 风格里是它的审批卡（`BUIPermissionForm`）：问「同意 Bash 吗？」，选项同意 / 总是同意（说明放行什么）/ 拒绝，
  Codex 的理由在命令上面，输入框里写字就是拒绝并说明理由。DEBUG：`-showSampleCodexApproval YES`、`-showSampleCodexQuestion YES`；
  UI 测试 `CodexCardsTests`（mock `MOCK_CODEX=1`，含 BeautifulUI）。
- 输入框：见上面「输入框」一条（照片最多 4 张，压缩到 1600px；图库里的视频当文件传到那台电脑、消息里是文件卡片，见 protocol.md「发送视频」；「/」里是快捷消息和指令；工作中发送换成红色中断）。
- 导航副标题：机器 · 模型 · 状态。

## 新外壳（ChatGPT 式，2026-11-01）

用户要求（2026-11-01）：照 ChatGPT 的 iOS App 重排 iPhone 的外壳，「聊天是 Persona（大改），工作是 Agents（改个入口）」，
两页叫「助手」「Agents」（2026-11-01 用户要求，原来叫「聊天」「工作」）；新对话页和旧布局一样是欢迎页（2026-11-02 用户要回来的，原来没有待办时什么都不放，整页空白）；设置 › 外观 › 布局 里留一个「旧布局」开关过渡几天（`AppModel.oldLayout`，`ui.oldLayout`）。
#392：飞书设置打开「首页显示消息」后，顶部增加第三页「消息」，默认仍是两页；旧布局与 iPad 对应增加 Tab。它只浏览会话并复用现有聊天页，边界见 [飞书迁移](open-lark-migration.md)。
只在 iPhone 宽度（compact）生效；iPad、iPhone Duo 打开、Mac、手表不变。代码在 `Persona/Views/Shell/`，组件在
`DesignSystem/ShellComponents.swift`、`ShellComposerBar.swift`，颜色和尺寸是 `Theme.Shell`（各风格都用这一套中性色）。

| 部分 | 做法 |
| --- | --- |
| 底部 | 没有 tab 栏 |
| 顶栏 | 形象的头像 · 助手 \| Agents（工作带等你的 Agent 数）· 右边按钮。助手页的是浮在对话上的 `AssistantTopBar`（壳里换成 `shellBar`）；Agents 页是 `AgentsTopBar`，盖在系统导航栏上（导航栏留着给搜索框用），两页的按钮位置一像素不差。顶栏比系统导航栏高，Agents 根页在自己的导航项上加一行空白 prompt 让位（`ShellNavigationClearance`，不动导航容器，进对话再返回列表不动，#340）；两页顶栏的按钮因此在 xxxLarge 字号封顶（`Theme.Shell.topBarLargestTypeSize`）。点了搜索，系统把搜索框升进导航栏那一行（带「取消」）：这时 `AgentsTopBar` 淡出让位、侧边栏也拉不出来，取消后再回来（从搜索结果打开会话时也不闪回来）；搜不到时写「没有找到「…」」，不再是「开始第一个开发会话」（`ShellSearchTests`）。助手页再点一下「助手」打开原来头像菜单里的东西（知识库、详细信息、启动器、会话信息、中断…） |
| 左上角的头像 | 原来是 ☰。2026-11-01 用户要求：换成顶栏后旧布局正中的形象头像没地方放了，改成左上角的「历史对话」入口，用来展示形象。两页（和拖动时的 `ShellMovingBar`）都是同一个 `ShellPersonaButton`：当前形象的状态头像（`PersonaDot`，和旧布局正中的同一个，五个状态见 `docs/persona.md`「状态」），状态取助手页当前那条对话的（`assistantCurrent`），所以两页、拖动中都一样；点了打开抽屉。和右边的圆按钮一样大（点按区域 `Theme.Size.tapTarget`，随字号变大）。收件箱有「需要你」时右下角一个小淡红点（`InboxDot`，颜色 `Theme.inboxDot`，2026-11-04 用户要求：原来是头像外面一个红底托盘角标，太显眼）：不显示数字和图标，直径 `Theme.Size.dotXL`，叠在圆形的脸上、圆心在右下 45° 处、整个点在脸的圆以内（`dotShift`），一圈页面背景色的细描边把它和脸分开；淡红不是「需要你」的系统红，不抢眼，也避开形象包画在右上角的思考气泡和 z。VoiceOver 读「历史对话」，值是「Persona，空闲」（形象名和状态）加「收件箱有事等你」。头像和角标读的数据（会话、交互、机器、连接、收件箱）都只在按钮自己里面读，顶栏不跟着推送重建（#178；`AgentsTopBar` 是 Equatable）。`ShellAvatarTests`；截图里没有角标用 mock 加 `MOCK_INBOX=empty` |
| 两页 | 一条横条：抽屉 \| 助手 \| Agents（`ShellPager`，2026-11-01 用户要求）。助手页左拖、Agents 页右拖跟手翻到另一页，切换按钮的选中块跟着手指走；松手和抽屉一个规则（快甩就过去，否则过半），同一个弹簧。点切换按钮也是滑过去。助手（`AssistantView`）一直在，Agents（`ChatsView`）第一次切过去或拖过去时建好，之后都留着，切换不丢位置；静止时另一页透明、不接触摸。拖动中两页自己的顶栏藏起来，壳上一条 `ShellMovingBar` 顶替（头像和切换按钮不动，右边按钮从「新对话」渐变成「新建会话」）：各页的顶栏画在自己页里，会被另一页盖住一截 |
| 横向拖动归谁 | 一个 UIKit pan（`DrawerPan`）在手指动了几个点时按实际位移定：45° 以内算横向，更陡是列表自己的滚动。助手页：右拖是抽屉（和以前一样），左拖翻到 Agents。Agents 页：右拖翻回助手；从行的中间起拖仍是行自己的右滑（置顶 / 中断 / 标为已看），从左边缘 32pt 内起拖、或者不在行上（分组标题、筛选条、空白）就翻页；左拖是行的「关闭」。Agents 页不再右拖出抽屉，点左上角的头像。能往那个方向滚的代码块、表格先滚；在正在输入的文字上拖不翻页；推出了页面（系统右滑返回）、在搜索、抽屉开着时都不翻页 |
| 侧边栏 | 从 Persona tab 提到壳上（`ShellState.drawer`），两页都能滑出。助手页在根部时全页右滑打开；两页都可以点左上角的头像（Agents 页右拖是翻回助手）。内容：认识 Persona、收件箱（带数）、定时任务、知识库、机器，下面是对话历史，底部「新对话」药丸 + 设置 |
| 侧边栏的页面 | 都推到助手页的栈上（`ShellState.show` → `AssistantView.show`）。收件箱、机器按值推（`ShellRoute`，`ShellDestinations` 登记它们和它们再推的 InboxItem / 飞书页 / 机器详情 / 会话）：视图式推出的页面上再按值推，新页面会插到下面（docs/lessons/ios.md） |
| 设置 | 全屏浮层（`model.shellSettings`，放在 model 里：换风格会重建整棵树，浮层要回到原来那一页），右上角 × |
| 空对话 | 和旧布局同一个欢迎页（`AssistantWelcome`：问候、开一段新对话 / 主对话的说明、在线的机器和 iPhone、六个可以问的事；液态玻璃是两列卡片，BeautifulUI 是「可以问我」列表卡片）。2026-11-01 第一版只放输入框，没有待办时整页空白，用户 2026-11-02 要回原来的设计。输入框上面是需要你的事：等你的 Agent，然后收件箱的「需要你」，最多 3 行 +「还有 N 件在收件箱」（`ShellNeedsYou`），没有就不显示；这一块和输入框垫着页面底色，欢迎页滚到它们下面，在上沿渐隐（不硬切）。行数按空间定（2026-11-02，#283，iPhone Duo 外屏上 3 行 + 输入框占了半屏、把建议卡片拦腰截断）：这一块不盖住欢迎页第一行可以问的事（`NeedsRoom`：量第一行的下沿、页面高度（键盘不算）、输入框静止时的高度），放不下就少几行，至少 1 行；普通 iPhone 的液态玻璃仍是 3 行，17e 的 BeautifulUI 是 2 行，Duo 外屏和 SE 是 1 行。收起的里面有 Agent 时那一行写「还有 N 件需要你」，只剩 Agent 时点了去 Agents 页（收件箱里没有它们）。`AssistantWelcomeTests` 守着：两种布局、从侧边栏点新对话，问候、说明、第一个建议都在屏幕上、在输入框上面；「需要你」不盖住第一个建议、聚焦输入框后行数不变（在 Duo 外屏上也跑） |
| 输入框 | 一行：[+] 问 Persona [麦克风]；聚焦或有字时长成卡片，字在上，下面一排 [+] … [模型 · 思考强度] [麦克风] [发送]（`ShellComposerBar`，助手和 Agent 对话页同一个，#1091）。输入框始终是同一个视图，变形不丢焦点和拼音的 marked text。「模型 · 思考强度」是 ChatGPT 那样的紧凑文字按钮（「Opus 5.5 · 高」，`SessionModes.composerTitle` / `modelName`），菜单里依次是模型、思考强度、再下一层的权限模式（`SessionModesMenu`；新对话 `StarterModesMenu`，模型就是启动器）；「全部放行」时按钮变红并换成盾牌图标。模型能选的只有 herdr 窗格里的 Claude Code（发 `/model`）和助手新对话（选启动器）；已开的助手对话、Codex 只显示正在用的模型；Codex / TRAEX 没有思考强度和权限模式 |
| 对话 | 用户气泡换成中性灰（`Theme.Shell.userBubble`），只在壳里的 Persona 对话（`\.shellChat`），Agents 的对话不变 |
| 弱网 | 顶栏下面一个小药丸（等待网络 / 连接中…），两页共用；原来的标题位被切换按钮占了 |

路由不变：所有跳转仍然写 `AppModel.selectedTab`（通知、Siri、交给 Persona、收件箱的行…），壳把 `.assistant` / `.chats` 当成两页，
`.mail` 变成「在助手页推收件箱」，`.settings` 变成「打开设置浮层」，然后回到原来那一页。哪一页在前只有一个来源 `ShellState.page`，
写 `selectedTab` 当场转给外壳（不靠 `onChange`），切换段、拖动也都经过它：见 `docs/shell.md`。

UI 测试一律用 `launchPinned()` 固定风格；布局包装在 `PersonaUITests/LaunchLayout.swift` 的 `launchPersona()`（默认带 `-ui.oldLayout YES`），旧 `launchJarvis()` 仍转发到同一实现。
壳自己的在 `ShellTests`、`ShellAvatarTests`（左上角的头像和收件箱角标）、`ShellPagerTests`（翻页）、`ShellSwitchTests`、`ShellSearchTests`（`-ui.oldLayout NO`）。DEBUG：`-openShellPage inbox|machines|routines|knowledge|profile`；`-showShellPagerAt 0.3` 把横条停在三成处截图；`-showHomeState empty|error`（新对话页：什么都不用你处理 / 一条开始失败的提示，截图用）。

## 只在前台做的事（轮询和上报已读）

只有两类后台工作在「视图在窗口里，而且它所在的页在前台」时才做（`Views/TabActivity.swift`）：**轮询**和**上报已读**。
以前靠的是系统 `TabView` 切走时把旧 tab 摘下窗口（`onDisappear` 触发、`.task` 取消）。新外壳的两页（助手、Agents）是一个 ZStack，
藏起来的一页只是透明、不接触摸，**不摘窗**，`onDisappear` 不会触发：不加信号，藏着的那页会一直轮询、替用户标已读。

- 往下给 `tabIsActive`（不在任何页里时为真）：新外壳是 `ShellPageSlide` 按这页是不是在前（`ShellState.page`）设；旧布局、iPad、iPhone Duo 打开的 `TabView` 是每个 tab 内容上的 `TabActivityScope`。
- `.tabActiveTask` / `.tabActiveTask(id:)`：页到后面就取消，回到前面从头再跑。`.onTabVisibility(appear:disappear:)` 代替成对的
  `onAppear` / `onDisappear`，两边各只调一次；系统在切走途中把旧 tab 短暂放回窗口时不算出现。
- 用到的地方：飞书会话的 60 秒兜底轮询和已读上报（回到前面时补报）；「机器」页（`MachinesView`）和机器详情（`MachineDetailView`）的轮询。
- **不用在**：对话的消息订阅、正在生成的回复、Agent 的任务、听写、计时（工作行的秒表、终端的 250ms tick、页头自动收起）。这些不管哪一页在前台都照常跑。
- 系统 `TabView` 下这些和摘窗的时机一致，界面和行为不变。新写的轮询和上报已读用上面这两个，别直接写 `onDisappear` / `.task`。

## Persona 顶栏和侧边栏（2026-10-30）

参考 dot 和 ChatGPT App（用户给的截图）。代码在 `Persona/Views/Assistant/AssistantTopBar.swift`、`AssistantSidebar.swift`。

- **顶栏**浮在对话上方，没有系统导航栏，也没有实心的栏：下面是一层由上往下渐隐的雾（`TopFog`：页面底色 + 材质，延伸到状态栏下），对话从下面滚过去。
  对话列表顶端留出 `AssistantTopBar.height`（70pt），首页用 `contentMargins(.top)` 留出同样的高度。滚动时顶栏不动（不像 Agents 的页头会折叠）。
- 正中是 **Persona 头像 + 名字胶囊**（主对话和新对话页是形象的名字，默认「Persona」；旁支对话是对话标题）。头像是当前形象的**状态圆点**
  （`PersonaDot`）：空闲 / 思考中 / 工作中 / 等你处理 / 离线各有自己的动画，见 `docs/persona.md`「状态」。点它弹出菜单：知识库、详细信息（资料页
  `AssistantProfileView`）、回到主对话（旁支时）；拷贝目录（助手的工作目录）、拷贝信息（对话名、会话 ID、所在机器、工作目录、启动器 / 模型、
  `claude --resume` 命令，方便贴给别的 Agent，`AssistantCopyText`）、拷贝会话 ID；启动器子菜单、会话信息卡片、工作中时的「中断」。
  拷贝后名字胶囊上盖一个「✓ 已拷贝…」3 秒（不用全局 toast：它正好压在头像上）。弱网 / 断网时胶囊里的名字换成「转圈 + 等待网络 / 连接中… / 更新中…」，
  菜单第一项变成「连接详情」。
- 左边圆按钮 **历史对话** 打开侧边栏，右边圆按钮 **新对话**（新对话页上置灰）。两个都是纯图标。
- **侧边栏**在主页面下面，占屏宽 82%（最宽 380pt）。主页面覆盖它，向右滑开后仍是一张等尺寸的圆角卡片（深色模式加一圈细边，否则和侧边栏分不开）；侧边栏横向固定，只在被揭开时轻微上浮 8pt（`Theme.Motion.drawerLift`），不缩放、不淡入。点卡片或往左拖关闭。
  内容（2026-10-31 照豆包的侧边栏改，用户给的截图）：顶部是大字的形象名（「Persona」）和右边一个圆的搜索按钮（点了换成搜索框 + 取消）；
  下面三行要开始的事：新对话、定时任务、知识库（图标 + 字，没有卡片）；一条分隔线；「置顶」（主对话固定在这里，显示成形象的头像 +「主对话」，
  长按别的对话可置顶，存在本机 `assistant.pinned`）和「最近」（其余按时间倒序，先显示 30 个，「查看全部」展开），每段标题右边一个灰色 ⋯
  （置顶：全部取消置顶；最近：新对话、查看全部）。每行只有一个圆形标记（按会话 id 取一种淡色的对话气泡，相邻的不同色）+ 一行标题，
  右边只在需要你 / 未读 / 工作中时有状态点；长按的预览里才有最后一条消息。当前对话是灰底圆角。底部一行：形象头像 + 名字 + 在线 / 离线和所在机器
  （点开资料页），右边设置（只在抽屉里有；分栏时 tab 栏在旁边，不放）。搜索时只列结果（「N 个对话」）。长按对话还能拷贝会话 ID、结束。
- **手势**（2026-10-31 按 ChatGPT App 的手感重做，用户反馈 build 49「不丝滑、不跟手、范围小、划了没反应」）：页面任何位置向右拖都能拉出侧边栏，
  和按钮打开是同一个状态。UIKit 的 pan（`DrawerPan`），手指动了十来个点时判断：按**从按下处算的实际位移**，离水平 45° 以内就归侧边栏
  （`AssistantDrawer.takes`；拇指斜着划一般 30°–40°，竖着滚动更陡），关着时只认向右。以前用 pan 的 translation / velocity 判断：
  问的那一刻 translation 还是 0，velocity 是最后两个采样的猜测，一次 30° 的斜划读成几乎竖直向下，交给了列表，就是「划了没反应」。
  手指下面有能横向滚动、而且没在最左边的东西（宽代码块、表格）时让给它滚；它在最左边时向右拖归侧边栏。页面里所有滚动视图的 pan 都等侧边栏先判断完
  （`shouldBeRequiredToFailBy`；侧边栏在它们本来开始滚的那几个点里就判断完，滚动不会变晚）：否则 40° 的斜划竖直分量先过列表的门槛，
  列表抢走手势、侧边栏根本没被问（对话已经在最底下，看上去就是「划了没反应」），代码块在最左边时也会抢去做回弹。推出了别的页面（资料、知识库、定时任务）时不生效，那里是系统的返回手势。
- **松手**像系统的返回手势：速度超过 300pt/s 按方向走，否则过半（加上 0.2 秒的去势）打开（`settlesOpen`）；吸附用无回弹的弹簧
  （`Theme.Motion.drawer`），把手指的速度接过去，快甩不会先停一下再动。
- **跟手**：拖动时只有页面那张卡片的一个小修饰器（`DrawerPageMotion`）读进度，只改位移和透明度（2026-11-01 照 ChatGPT 去掉了缩小 6%：卡片上下露出空档、顶栏比侧边栏的低一截）；圆角取屏幕本身的圆角（`Theme.Radius.page`）。2026-11-02 按用户要求改成 Codex App 的层叠关系（#341）：主页面在上层向右滑开，侧边栏在下层横向不动，只从低 8pt 的位置缓缓上浮到原位，全程不透明、等尺寸（不再是贴着页面左边一起横移的两块矩形）。圆角、阴影、细边是固定的形状淡入，
  不随进度重画。侧边栏一直建着（放在自己的 `UIHostingController` 里，`DrawerSidebarHost`），由 UIKit 直接改纵向 transform、关着时隐藏，
  每帧不经过 SwiftUI；tab 栏随进度淡出（UIKit 的 alpha），不再用 `.toolbarVisibility` 藏：藏 tab 栏会改页面的安全区，整页对话在拖动第一帧和
  关上最后一帧各重新布局一次。侧边栏伸到屏幕底边（tab 栏淡出后的位置），底下留出 home 条的高度。改前改后的每帧主线程耗时见 `docs/testing.md`「侧边栏拖动」。
- 测试：`AssistantTopBarTests`（头像菜单和拷贝、左右按钮、按钮和手势两条路打开侧边栏、选对话后关闭并切过去、长对话滚动时顶栏位置不变、连接状态；单测还守住各屏宽和拖动进度下侧栏横向固定、等尺寸、不透明，关闭与重新打开沿同一路径往返）。
  `DrawerSwipeTests`（mock 加 `MOCK_DRAWER=1`）：从屏幕中部 ±30° / ±40° 斜划、从气泡上划、列表快甩停下后划都能打开；代码块上左右拖是代码在滚，
  滚回最左边后再向右拖打开侧边栏。
  `-openAssistantSidebar YES` 启动时侧边栏就是开着的（截图）。

## iPhone Duo（2026-10-30）

iPhone Duo 是折叠屏：合上用外屏（约 466×678 点，compact 宽度），打开用内屏（约 669×951 点，regular 宽度），还能半折、横放、立着。
外屏和内屏横放时，**系统把状态栏、导航栏、工具栏、tab 栏竖着放到屏幕侧边**；内屏竖放时仍是水平的栏。官方指南：
`developer.apple.com/iphone-duo`、HIG「Designing for iPhone Duo」。要用 Xcode 27 及以上编译（配置 `xcode`，`docs/config.md`），
旧 Xcode 编出来的 App 在 Duo 上不会延伸到状态栏和摄像头下面。

- **按宽度分两种布局，不看机型**（`Persona/Views/SplitNavigation.swift`）。compact（所有普通 iPhone、Duo 合上）还是原来的单个
  NavigationStack，行为一点不变；regular（Duo 打开）用 `NavigationSplitView`：左栏是列表，右栏是它打开的页面，像 Mail。
  两种布局共用同一个 `path`，开合时正在看的页面不丢；半折时系统自动让两栏避开折痕。Agents、收件箱、设置都用它。
  - 左栏的 `NavigationLink(value:)` 替换右栏（左栏自己有一个永远不推的栈，把要推的值转给右栏）；列表里用代码打开的页面也要替换：
    `path = NavigationPath([值])`（单栏时列表在栈底，和 append 一样；Agents 的 `openFromList`）。详情页里再打开的页面照常 append。
  - 右栏第一页没有返回按钮（旁边就是列表）：目标页加 `.splitDetailPage()`；Agents 对话页自绘的返回键看 `\.splitDetail` 隐藏（保留占位，标题居中）。
  - 分栏时对话页不隐藏 tab 栏（单栏时隐藏，好让对话占满）。
  - 设置页的入口全部改成按值（`SettingsPage`），视图式的 `NavigationLink { 页面 }` 会推进左栏自己的栈，在窄栏里打开。
- **Persona**：regular 下侧边栏是 `NavigationSplitView` 的左栏（没有「设置」齿轮：tab 栏一直在旁边），左上角按钮显示 / 隐藏左栏；
  compact 下仍是抽屉。
- **可读宽度**：对话和 Persona 首页最宽 760pt（`ChatView.readableWidth`），更宽时居中，顶栏仍然铺满。
- **不用屏幕尺寸**：两块屏尺寸、比例都不同，`UIScreen.main` 一律不用。长按消息的操作条夹在对话区域里（`MessageMenu.area`
  坐标空间），交互卡片的表单最高为所在容器的 55%（`containerRelativeFrame`），图片缩放按视图的 `traitCollection.displayScale`。
- **工具栏按钮都要有标题和图标**（`Label("新建会话", systemImage: …)`）：竖排时只显示图标，放不下收进溢出菜单时显示标题；
  只有图标的按钮在溢出菜单里是空白。
- **侧边竖排栏**：系统把栏竖着放到侧边时（外屏，内屏横放；`toolbarVerticalEdge` 不为 nil，iOS 27.1 起），Agents 对话页不再画自己的页头按钮，
  把返回、终端、Git、文件、⋯ 交给系统工具栏，它们排进状态栏下面那一列（`ChatView.sideBarItems`，每个都有标题和图标）；页面顶部只留一条不折叠的标题
  （点开会话信息）和同空间的 Agent、循环 / 后台任务、子 Agent（`sideHeader`）。水平栏时（普通 iPhone、内屏竖放）照旧是自绘的可折叠页头。
  Persona 的顶栏仍是自绘的、在内容顶部，它下面的雾横向铺到侧边状态栏下面（`BarFog`，只铺到内容宽度时深色下有一条竖边）。
- **外屏矮**（约 678pt）：Persona 新对话页输入框上面的「需要你」按剩下的空间收行数（见上面「新外壳」的「空对话」）。
- **在模拟器上验证**：iPhone Duo 只有 iOS 27.1 运行时（这个运行时也只支持它）。开合 / 半折只能在 Xcode 的 Device Hub 里切，
  没有命令行。截图要指定屏幕：`xcrun simctl io <udid> screenshot --display=1`（外屏）/ `--display=3`（内屏，横放时是 2853×2007），
  不指定时可能拍到熄灭的那块（全黑）；先算一下亮度确认拍到的是亮着的屏。启动参数照常用（`-tab`、`-openSession` 等）。

## iPad（2026-10-31）

iPhone 和 iPad 一个 App（`TARGETED_DEVICE_FAMILY` 1,2）。以前只有 1：在 iPad 上是放大按钮的手机兼容窗口。

- 布局和 iPhone Duo 一样按宽度分：常规宽度（iPad 全屏、大一些的分屏）是 `SplitNavigation` 左右两栏，紧凑宽度（窄的分屏 / 侧拉）是一个栈。
- iPad 上左栏用 `Theme.Size.sidebar`（340…480，理想 400；系统默认太窄，Agents 卡片的标题全折行），Persona tab 的对话列表也一样，切 tab 时左栏不跳。
  iPhone Duo 不设宽度（系统按折痕分栏）。
- iPad 支持四个方向（分屏和台前调度要求）；iPhone 仍然只竖屏。
- 欢迎页的内容宽度不超过 `Theme.Size.readable`（560），不在大屏上铺满。
- 左栏顶到屏幕顶：分栏的左栏从状态栏下面开始画、自己画不进状态栏，那一条原来是窗口的白色，看起来列表「没顶到头」（2026-10-31）。
  `SidebarTopFill` 在整个分栏后面按左栏的宽度把那一条涂成左栏的颜色（玻璃风格是系统左栏色 `Theme.systemSidebar`，其他风格是页面底色）；
  左栏收起时不涂（看分栏的 `columnVisibility`，收起后左栏最后的位置还会留着上报）。`IPadLayoutTests.testSidebarReachesTheTop` 按像素查。
- 测试：`IPadLayoutTests`（只在 iPad 模拟器上跑：竖屏 / 横屏都是原生全屏、左栏够宽、对话在右栏打开）；`InboxSplitTests`（分栏时跑：
  收件箱从一个飞书会话点到另一个，右栏是新会话自己的消息和草稿，再点回来草稿还在）。XCUITest 自己在横屏下截的图是转过的，
  看横屏要 `TEST_RUNNER_JARVIS_HOLD=<秒>` 停住、用 `simctl io screenshot` 拍。

## 思考强度和权限模式

对话页输入框上方两个小标签：权限模式（手动确认 / 自动改文件 / 只做计划 / 自动 / 全部放行）和思考强度（低 … 最高），
相当于 Claude Code 终端底栏，点开就能改（`SessionModeBar`，文案和图标在 `SessionModes`）。新外壳里没有这两个标签，收进了输入框右下角的
「模型 · 思考强度」按钮（#1091，见上面「新外壳」的输入框）。新开 Agent 的表单、助手首页的输入框上方
也能选（不选就是「跟随启动器」）。Codex / TRAEX 的会话不显示。

- 显示：transcript 每条 user 行带 `permissionMode`、每条回复带 `effort`；在 App 里改过的值在 transcript 写下更新的值之前优先
  （node/modes.go）。终端里 shift+tab 改的模式要等下一条消息才写进 transcript，开发信息卡片读终端底栏拿实时值。
- 新开：`--permission-mode` / `--effort`。
- 改在跑的会话：助手（无头）往 stdin 发 control request（`set_permission_mode`、`apply_flag_settings {effortLevel}`），下一次请求就生效；
  herdr 里的 Agent 像人一样操作：shift+tab 循环到目标模式（default → acceptEdits → plan → auto），思考强度打开 `/effort` 选择器移到目标档位
  按 `s`（只对本会话生效）。**别发 `/effort <档位>`**：它会顺手存成这个模型以后所有新会话的默认值（写进 settings 的 `modelSettings`）。
- 改思考强度要等这一轮结束、终端输入框是空的（否则 `/effort` 会接在别人没发出的草稿后面）；「全部放行」只能新开时选，循环里没有它。
- 选择器开着时 herdr 把 Agent 报成 blocked，hub 1.5 秒后会把它当成要处理的终端对话框推给手机：node 操作期间不报 blocked。

## 翻译（设置 › 翻译，2026-10-31）

开了「自动翻译」以后，内容不是目标语言（默认简体中文）就自动翻译，随时可以切回原文。

- 范围：**邮件**（默认开）；**飞书会话**默认一个都不翻（消息太多），只翻设置里选中的会话（`TranslationChatPicker`：置顶 + 最近的会话，可搜索），
  而且只翻别人发的。设置存在本机（`@AppStorage` 的 `translate.*`，`TranslationPrefs`）。
- 要不要翻在手机上判断（NaturalLanguage 的 `NLLanguageRecognizer`，取前 1500 字；字母少于 6 个不判；简繁中文算同一种语言，短文本里它分不清）。
  结果按文本记在 `Translator` 里，行的 body 里不跑识别。
- 翻译在 hub（`server/internal/hub/translate.go`），用处理小任务的模型 `inbox.triage_ai`（用户定的：不需要强模型，现在是 gpt-6.1-terra，两句话约 2 秒）。
  邮件按引用翻（`POST /api/v1/translate/mail {account_id, uid, mailbox, target}`，hub 自己读信，HTML 信用 `mail.ReadableText` 转成保留段落的文本，
  正文最多 12000 字，超出的标 `clipped`）；飞书消息批量翻（`POST /api/v1/translate {texts≤30, target}`，App 把 300 ms 内出现的行攒成一批）。
  hub 在内存里按内容缓存，App 在本次运行里缓存。
- **邮件来了就翻，不等打开**（2026-11-01 用户要求）：App 把 设置 › 翻译 随设备偏好发给 hub（`PUT /api/v1/devices/{id}/prefs {"translate":{enabled,target,mail}}`，
  连上时和改设置时，`Translator.syncPrefs`）。hub 每次收完邮件，对没处理的邮件里文字和目标语言不是同一种文字的（`inbox_translate.go` 的 `foreignScript`：
  按文字体系判断，中文目标时汉字少于两成或有假名算外文；拉丁字母的语言之间分不出，英文目标不翻法文），在后台逐封翻译，存在收件箱条目的
  `translations[目标语言]` 里（库里也有，重启不丢）。列表直接显示译后的标题和摘要（标题旁一个翻译小图标），打开邮件时 `translate/mail` 先取这份，立刻出来。
  只有某台设备打开了「翻译 › 邮件」才翻；关掉后不再翻新的。
- 界面：邮件页标题和正文换成译文，正文上方一行「已翻译成简体中文 · 显示原文」；飞书消息气泡下方一行灰色译文（`LarkTranslationLine`）。
- 截图 / 测试：`mock_hub.py` 的 504 号邮件是英文、「设计评审」（f2）会话里有英文消息，`/api/v1/translate` 回「【译】原文」；
  UI 测试 `TranslationTests`；DEBUG `-openTranslationSettings YES` 打开设置页。

## 设计语言

- 代码结构（2026-10-31，方案见 bui-adopt 的 ARCH-PLAN）：
  - `Shared/Design/`：token，手表也编译。`Theme`（字体级别和强调、间距、圆角、行高、动画、颜色角色）、`Icons`（`Theme.Icon` 和 `Theme.Brand`）、
    `Palette`（基础色，小组件 / 实时活动也编译它）、`StyleSpec`（组合后的一个值）、`ColorSpec`（主题色、迁移）和 `Styles/` 下每种风格一个文件。
  - `Persona/DesignSystem/`：只有 iOS 的配方和组件：`Styling`（表面、按钮、页面底色按 `spec.surface` / `spec.buttons` 画）、`Components`
    （Chip、CountBadge、EmptyStateView、Monogram、`Loadable` / `LoadableContent`……）、`TextSize`。
  - **加一种风格**：在 `Shared/Design/Styles/` 写一个 `ComponentSpec`（表面画法、按钮、字体设计、组件套件、底色怎么来、描边、飞书卡片、
    它自己的颜色），`AppStyle` 加一个 case，`component` 里对上。**加一种主题色**：写一个 `ColorSpec`（主色、气泡和字、要不要压暗、
    淡色调可以手调或按主色算），`ThemeColor` 加一个 case。别的代码只读 `StyleSpec.current`，不要 `switch AppStyle` / `ThemeColor`。
    `StyleSpecTests` 会把每种风格和每种主题色（含一个黄色形象）两两组合，查深浅色的对比度。
  - 检查（JarvisTests，扫源码）：`TypeScaleTests`（不写系统字号、不写死字号、强调用 `labelStrong` 这类 token 而不是在级别上 `.weight(`、
    竖向间距在网格上）、`IconVocabularyTests`、`TokenRatchetTests`（每个文件写死的 padding、横向间距、圆角、十六进制颜色、动画、固定尺寸只能减少；
    减少后删掉 `TokenBaseline.json` 重跑一次记下新的基线）、`StyleSpecTests`。Debug 编译对超过 150ms 的类型检查报警告（发版机器会超时）。
- 设置 › 外观（2026-11-01 用户要求，照「连接器」的样子）：设置首页一组「形象」「主题色」「界面风格」「深浅色」「App 图标」「布局」（深浅色和 App 图标只在 iPhone / iPad，布局只在 iPhone），右边是当前值，每行点进去是自己的配置页（`AppearanceSettingsView.swift`）。
- 外观是设置 › 外观里三个互不影响的选择（2026-10-31 用户要求：「形象，主题色和 UI 组件的选择」分开；以前一个界面风格同时管颜色和组件，
  形象又盖掉主色，选了黏土再选奶娃紫色就没了，想要 Claude 的珊瑚橙配 Island 的卡片也做不到）：
  - **形象**（`PersonaPicker`，`docs/persona.md`）：名字、头像、顶栏的状态圆点和动画，不改颜色。
  - **主题色**（`ThemeColorPicker`，`ThemeColor`，存 `ui.color`，默认「跟随界面风格」）：主色（能点的东西、链接、选中态、Tab 的 tint）、
    自己的气泡和上面的字、飞书页面的链接和「我的气泡」、黏土 / Island 底色的淡色调。选项：跟随界面风格（每种风格原来的颜色，看起来和拆开前一模一样）、
    跟随形象（形象带配色时才出现）、系统蓝、珊瑚橙（原来的 Claude 风格）、薰衣草紫、青、飞书蓝。
  - **界面风格**（`StylePicker`，`AppStyle`，存 `ui.style`，默认液态玻璃）：浮层和卡片的画法、按钮、字体、对话里的组件（BeautifulUI）、展开的工作过程画成卡片还是时间线（`workList`），以及底色从哪来。
  - 三个选择组合成一个 `StyleSpec`（`StyleSpec.compose`，`StyleSpec.current`），Theme 和 Styling 只读它；任何一个变了 RootView 都按 `AppModel.look` 整棵重建。
  - **底色和卡片色的归属**：玻璃风格（液态玻璃、BeautifulUI）用系统的页面和卡片，飞书用自己的浅灰 + 白卡片，这三种不随主题色变；
    黏土、Island 的底色本来就是一种颜色的淡色（薰衣草紫、雾青），和组件绑在一起不好看（紫底配蜂蜜色按钮），所以改成**主题色的淡色调**
    （`ComponentSpec.Canvas.wash` / `.islands`，`ColorSpec.Wash`）：黏土的页面、卡片、软块的彩色阴影都用它，Island 的页面用它、卡片仍是白色（深色下用淡色调的卡片）。
    薰衣草紫和青的淡色调是原来手调的值，别的颜色按主色算（浅色页面九成白、卡片再浅一档；深色页面压到比系统分组单元格 #1C1C1E 暗）。
  - **Claude 不再是一种风格**：它和液态玻璃只差颜色，拆开后只是主题色「珊瑚橙」；风格选择里没有重复的两张卡。
  - **迁移**（`AppearanceChoice`，第一次读到没有 `ui.color` 的设置时）：原来的风格 → 同名风格 + 跟随界面风格；原来的 Claude → 液态玻璃 + 珊瑚橙；
    选过形象的（原来会被形象染色）→ 跟随形象。迁移后写回两个键。看起来会变的有三处：黏土 / Island 加形象的老用户，底色从紫 / 青变成形象色的淡色调；飞书加形象的老用户，飞书页面的链接和自己的气泡变成形象色；原来的 Claude 风格展开的工作过程跟着液态玻璃变成时间线（原来是灰卡片）。
  - 主题色页（`ThemeColorSettingsPage`）上面是一块用实时 token 画的小样（自己的气泡、带链接的回复卡片、两个按钮），下面每个颜色一个圆点；
    界面风格页的预览卡按「这个风格 + 现在的主题色」画（跟随界面风格时就是各风格自己的颜色）。

  | 风格 | 表面 / 按钮 | 底色 | 自己的颜色 |
  | --- | --- | --- | --- |
  | 液态玻璃 | Liquid Glass | 系统 | 系统蓝 `#007AFF`，浅蓝气泡 `#DCEAFF` 黑字（深色 `#1D3557`） |
  | 黏土 | 实心软块：左上高光 + 右下彩色阴影、白描边，圆体字，圆角 24，软按钮 | 主题色的淡色调 | 薰衣草紫 `#7A5AF8`（深色 `#8979EB`），紫气泡 `#6759D3` 白字，淡紫底 `#EFEAF7`（深色 `#0A0510`） |
  | Island | 白色悬浮卡片 + 大而柔的阴影，圆角 26，软按钮 | 主题色的淡色调，白卡片 | 青 `#27747F`（深色 `#2A9798`），墨黑气泡白字（深色反过来），雾青底 `#E6F1EF` |
  | 飞书 | 白卡片 + 发丝描边、无阴影，圆角 10，按钮 bordered | 浅灰 `#F5F6F7`（不随主题色） | 飞书蓝 `#3370FF`，浅蓝气泡 `#D1E3FF` 黑字 |
  | BeautifulUI | 同液态玻璃，换 BeautifulUI 的组件 | 系统 | 系统蓝 |

  珊瑚橙（原 Claude）：主色 `#D4683F`（深色 `#CD6E45`），深珊瑚气泡 `#B24C25` 白字。

  可读性底线（2026-10-30 修过一轮，数字见 jarvis-p1 的 themes-fix 报告；拆开后每种风格 × 每种主题色都要过）：实心按钮和选中胶囊的白字 ≥ 3.5:1（所以深色主色不能太亮），
  自己气泡的白字 ≥ 4.5:1，主色当链接对页面 ≥ 3:1（淡色调页面上最紧的是珊瑚橙配黏土，3.2:1）；彩色气泡的渐变只往下压暗（`Theme.deepening`），不能提亮顶部。黏土 / Island 的实心按钮
  （`SoftButtonStyle`）用当前 tint 填色、至少 44pt 高：调用处 `.tint(Theme.danger)` 的中断、关闭 Agent 在每套风格下都是红色。
  自己画背景的滚动页用 `.themedGroupedPage()`，List / Form 用 `.themedPage()`，否则黏土 / Island / 飞书下切页时底色会跳。
  `Theme` 的颜色按当前的组合取值（设置里的预览卡用 `StyleSpec.compose` 算别的组合）；面板用 `.surface(tint:interactive:in:)`、
  按钮用 `.themedButton(prominent:)`、列表页面 `.themedPage()`、plain 列表的行 `.themedRow()`，不要直接写 `glassEffect` / `.glass`。
  切换风格或主题色时 RootView 以 `AppModel.look` 为 id 整棵重建（token 是静态的），当前 tab 和打开的会话本来就会记住。飞书页面的框架色
  （`LarkColor.blue` 链接 / 选中 / 新消息线、自己的气泡）跟着主题色走（主题色「飞书蓝」是 Open Lark 自己的那套），卡片底和描边跟着风格走，卡片内容的飞书具名色板不变。
  调试：`-ui.style glass|clay|island|lark|beautiful`、`-ui.color style|persona|blue|coral|lavender|teal|lark`（UserDefaults 参数域，Release 也认，不算 DEBUG 开关；
  `-ui.style claude` 仍当液态玻璃 + 珊瑚橙）。
- **深浅色**（2026-11-03，#710）：设置 › 外观 › 深浅色，跟随系统（默认，和以前一样）/ 浅色 / 深色（`ColorSchemeChoice`，存 `ui.scheme`，只在 iPhone / iPad）。
  - 生效在窗口上：`overrideUserInterfaceStyle`（`ColorSchemeChoice.apply`，所有场景的所有窗口），换选项时由 `AppModel.colorScheme` 套上，新窗口（启动、
    iPad 另开一个场景）由 RootView 的 `onAppear` 套上。sheet、弹窗、键盘、WebView 里的网页（`prefers-color-scheme`）跟着窗口走。
    不用 `preferredColorScheme`：它设回 nil 时，开着的 sheet 不一定回到系统的样子；而窗口的 `.unspecified` 就是交还给系统。
  - 不整棵重建（`look` 不变）：token 都是按 trait 取值的动态颜色，窗口的 trait 一变就重画；只读 `@Environment(\.colorScheme)` 的视图也跟着变。
    自己强制深浅色的地方不受影响（图片编辑器、消息菜单是深色，分享卡片、终端按自己的设置）。
  - 系统画的东西仍跟随系统：灵动岛和锁屏的实时活动、小组件、手表、通知，以及 App 启动时的启动屏（`LaunchBackground`）。
  - App 图标跟着走（2026-11-03 用户要求：浅色用浅色那张，深色用深色那张）：主屏图标用哪一面由系统按主屏的外观选，App 改不了，
    所以纸色（默认图标）和蜜桃各多两套备用图标集：`AppIcon-PaperLight|PeachLight` 两种外观都是浅色那张、`…Dark` 都是深色那张（着色照旧），
    `make_alt_icons.py` 从 `AppIcon` / `AppIcon-Peach` 的图写出来，不进设置页的格子。选了浅色 / 深色时 `AppIconModel.follow` 换到那一套，
    跟随系统换回两面都有的那套（纸色就是主图标）；选图标时也按当前的深浅色挑（`AppIconChoice.iconName(for:)`）。
    每次换系统都会弹「已更改图标」的提示（换图标的 API 就是这样，绕不过）；p.、气场只有一套，不动。
    `AppIconModel` 记着最新的深浅色：切换还在进行时（系统的提示框还没点）又改了深浅色，这次切完会再核对一遍、接着切到最新的那套，
    不会停在错的上面（geminiwen 对 #714 的评审）；App 每次回到前台也 `follow` 一次（启动参数给的深浅色、被系统打断的切换都能对上），
    已经对上就什么都不做、不弹提示。系统里记着这一版已经删掉的图标（余烬 / 薄荷 / 石墨）时不动它：主屏本来就显示主图标，
    回到前台自己去切会凭空弹提示。
    App 图标页的预览按主屏实际显示的那一面画：纸色、蜜桃在浅色 / 深色下画那一面，其他和跟随系统画系统的那一面（读屏幕的 trait，
    窗口的已经被 App 的深浅色盖住了）。调试命令 `set-appearance` 也走 `AppModel.colorScheme`（会存下来）。
    UI 测试 `ColorSchemeIconTests`（体验模式）用 `probe.scheme` 查页面真的画成了那一面，失败时 tearDown 换回跟随系统；
    iOS 26.0.1 模拟器不支持备用图标（`supportsAlternateIcons` 为 false），主屏图标的切换要真机看。
  - 第一步先在液态玻璃下检查（列表、玻璃表面、玻璃按钮、sheet）；其他风格本来就适配系统深色，机制相同。Mac 和 Android 还没有这个选项：
    Mac 上只设 `NSApp.appearance` 时 List 的行仍是浅色的颜色（`MacSnapshot.colorScheme` 的注释），每个窗口还要 `preferredColorScheme`，另做。
  - 调试：`-ui.scheme light|dark|system`（UserDefaults 参数域，和 `-ui.style` 一样）；`-tab settings -openAppearance scheme` 打开这一页。
- 状态色不随风格变，只有一张表 `Shared/StatusPalette.swift`（App、手表、实时活动都编译它）：需要你红、工作中琥珀、完成未看绿、已看灰、未运行浅灰，和 herdr 侧边栏一致（`docs/agent-states.md`）。每种状态三个值：`dot`（圆点、图标、填充）、`text`（同色相加深，小字对白底 ≥ 4.5:1）、`tint`（浅底）；界面用 `AgentState.tone`。提问 / 计划 / 授权 / 终端对话框都算需要你，一律用红；工作中的转圈用琥珀，旁边的字用次要灰。不是 Agent 状态的东西不借状态色，用 `Theme` 里各自的 token：`Theme.Diff`（diff 和 Git 的 ± 符号、计数、浅底，正文保持黑字）、`caution`（连接中、过期、截断、版本不一致这类提醒，配三角图标，不画成圆点）、`ai`（✦ AI 摘要）、`loop`（循环和待唤醒）、`positive`（成功、已连接、在线、做完的待办）、`Hue`（只用来区分类别，比如记忆类型）。权限模式标签是中性的，只有「全部放行」用红。
- Agents 列表的一行（`SlotRow`）：状态点 + 标题 + 时间；最新一句；元信息一行「需要你 · Claude · 空间 › tab · 机器」，普通字体、次要灰。只有需要你写成字（红），其余状态只看圆点（完成未看另把标题加粗）；以前 tab 名着色胶囊、状态字、描边的 Agent 种类挤在第一行，把状态说了三遍。空间标题的状态计数是彩色圆点 + 次要灰数字。
- Token（`Theme.swift`，页面只引用）：圆角 `Theme.Radius` 五档（badge 6 / control 10 / card 14 / bubble 20 / panel 22，外加胶囊和圆）；
  背景灰阶 `Theme.Fill` 三档（well / chip / pressed，就是系统的 quaternary / tertiary / secondary fill，深色下也看得见，别再写 `Color.primary.opacity(…)`）；
  - 字体 `Theme.Font` 只有这几级（默认字号下）：display 28 粗、title 22、heading 17 粗、body 17、secondary 15、caption 13、sectionHeader 13 粗（配次要色）、
    label 12、code 13 等宽。页面里不直接写 `.subheadline` 这类系统样式，也不写死 `.system(size:)`。
    Mac 上同样这几级，换成 Mac 的一套（#779，2026-11-03 用户选「正文 13」）：display 24 粗、title 18 半粗、heading 13 粗、body 13、secondary 12、caption 11、sectionHeader 11 粗、label 11、code 11 等宽，
    系统字体按这几个字号乘 `Theme.Font.scale` 画（`Theme.Font` 里 `#if os(macOS)`；Mac 的系统文字样式不跟动态字体变，小 / 标准 / 大靠这个比例：正文 12 / 13 / 14，每档一点，#833；不小于 11，「小」时 11 pt 那几级停在 11，`Theme.Font.pointSize`；iPhone 上它恒为 1）；`Theme.Level.size` 跟着两套走，Markdown（回答、档案）的基础字号取 `Theme.Level.body.size`，不写死。
  - 和 BeautifulUI 一样，层次主要靠字重和颜色：行标题是 body 大小加粗，分组头是 caption 大小加粗、次要色，比行标题小；
    Markdown 的一级标题是 title，其余标题是 heading，靠上方的空白分开；代码块是 code。
  - 间距 `Theme.Space` 是 4pt 网格（2 4 6 8 12 16 24 32），竖向的 `VStack(spacing:)` 都用它；横向间距在按钮文字旁边，没有统一改。
    页面的左右边是 `Theme.Space.page`（16）：一页上的搜索框、筛选 chip、分组标题、卡片和胶囊都对齐它，不各用各的内边距。
  - 尺寸 `Theme.Size`（2026-10-31 用户要求）：图标框、圆点、头像、点按区域、缩略图、标签列宽这类挨着文字的尺寸都有名字，默认字号下和原来的点数一样，
    用 `.scaledFrame(width:height:)` / `.scaledFrame(minWidth:…)` 随字号缩放，到辅助功能大字号最多 1.6×（44pt 的按钮不至于占掉三分之一屏幕）。
    4pt 及以下的线、分隔条、进度条不缩，用普通 `frame`；按视图自己的几何算出来的尺寸照旧；手表不跟 App 的字号，保留自己的尺寸。
  - 字号跟随动态字体；设置 › 外观 › 界面风格 › 字号（小 / 标准 / 大，`TextSize`，`ui.textSize`）在系统档位上再挪一档：RootView 设 `.dynamicTypeSize`，
    所以文本样式、`@ScaledMetric`、MarkdownUI 和 BeautifulUI 的字号一起变，比例不变。
  - 飞书消息和卡片保留飞书自己的字号（落在上面的级别上），通过 `LarkTextBase.scale`（`Theme.textScale`）一样跟随。
  - 固定尺寸框里的图标加 `dynamicTypeSize(...)` 上限，免得长出框；AI 回复的 Markdown 基准 17pt（MarkdownUI 自己按动态字体缩放）。
  - 例外：终端网格（用户自己调字号）、灵动岛格子、导出的分享卡片（固定版式的图片）、小圆圈里的序号和角标。
  - 等宽只给要逐字符对照或拷贝的东西：代码、命令、路径、分支、哈希和 ID、版本号、终端和工具输出。中文说明和值用系统字体
    （会话信息页按行选：模型、分支、目录、版本等宽，其余系统字体 + 等宽数字；记忆编辑器、知识库的最近消息是系统字体）。
  - 图标 `Theme.Icon`（`Shared/Design/Icons.swift`）：一个意思一个 SF Symbol，页面写 `Theme.Icon.copy`，不写 `"doc.on.doc"`。
    两个文件都用到的符号必须登记；出错一律是三角（`error` / `errorFilled`），八角只给机器的严重告警（`critical`）；拷贝 `doc.on.doc`、
    粘贴 `doc.on.clipboard`；中断 `stop.fill`；模型 / 启动器 `cube`，`cpu` 只是处理器；代码文件 `curlybraces`，`</>` 只是 Agents。
    `IconVocabularyTests` 扫源码：登记过的符号写了名字、两个文件共用却没登记、退役的出错符号回来，都会失败。
    别家的图标名（飞书卡片的 icon token）照飞书的画，那一行以 `// icon: <原因>` 结尾。
  - 品牌标志 `Theme.Brand`（Assets 的 Brands 文件夹，来源和条款见 `THIRD_PARTY_NOTICES.md`）：Claude、OpenAI（Codex）、飞书、
    Gmail、Google 的 G、各 Linux 发行版。按官方原样用，不改颜色、不重画；发行版是单色模板，染发行版的颜色。用在：分享卡的头像
    （Claude / Codex，TRAEX 没有公开标志，仍是绿底终端）、收件箱的来源角标和手表收件箱（飞书）、邮箱账号（Gmail / 飞书邮箱）、
    「使用 Google 账号登录」按钮（照 Google 的规范：浅色白底灰边、深色 #131314，不用主色）、机器的系统图标（`OSBadge`）。
  - 连接器、邮箱服务商、iPhone 数据来源的标志一律经 `BrandMark`（`apple/Persona/DesignSystem/BrandMark.swift`，#1003）画，
    不直接 `Image(…).resizable()`：固定方框（`scaledFrame`，跟字号缩放），资源不带留白（飞书的 viewBox 裁到鸟本身），
    再按形状做光学补偿（`Theme.Brand.optical`：圆形、横向的标志撑满，满版正方形 0.88），所以同一列里看起来一样大、中心对齐；
    iPhone 应用图标按 App 图标画（`AppIconShape` 圆角 + 发丝边，白底的日历、健康在白卡片上也看得出边）。
    BeautifulUI 行里和符号图块并排的用 `BrandTile`（白底，大小和圆角同 `BUIIconTile`），头像角上的圆形来源角标用 `BrandBadge`
    （圆形标志撑满，其余按 `Theme.Brand.inCircle` 缩到圆里）。各处的方框：设置行 `icon`、详情页头 `wellM`、邮箱账号 `wellXS`、
    数据来源 `wellS`、登录按钮 `iconXS`。加新的标志先量它的留白（`rsvg-convert` 后看不透明像素的范围），有留白就裁 viewBox。
  锁屏实时活动限到 `.large`（高度约 160pt，超出会被裁掉）。
- 动效（`Theme.Motion`：状态切换 `.snappy` 0.25、布局 `.smooth` 0.3）：一直在动的只有「需要你」圆点的呼吸和工作中的系统转圈，
  打开「减少动态效果」时圆点也停（`accessibilityReduceMotion`，加载占位和「正在准备」同样停）；工作中的圆点是一圈静止的外环。
  不再有图标摆动、齿轮旋转、头像脉冲、待办转圈。计数用 `.numericText` 过渡。`.surface` 外面不再加 `.shadow`（玻璃自己有，
  黏土 / Island 风格的实心面也有，叠上去成了双层阴影）；相邻的玻璃（终端键栏的每个键、顶栏的返回和 ⋯）放进一个 `GlassEffectContainer`。
- 标签和计数各只有一种画法（`Components.swift`）：`Chip` 是不能点的小标签，三种样子——中性（次要灰字 + 浅灰底：模型、版本、tab 名、私聊）、
  着色（某个含义的字 + 它的浅底：状态用 `.tone`、@我 红、「推荐」用 AI 的紫色）、描边（Claude / Codex 这类种类）；`CountBadge` 是计数（白字压在
  `Theme.countBadge` 灰或主色上，或者状态的字压在状态浅底上，过 99 写 99+）。能点的东西（筛选、选项卡、模式选择、子 Agent 条）是控件，不用它们。
- BeautifulUI（`apple/Packages/BeautifulUI`，BeautifulUI 仓库拷入的副本，来源和更新方法见包里的 `VENDORED.md`，不在这里改库代码）：
  **只在「BeautifulUI」风格下用**（`AppStyle.usesBeautifulUI`，表面同液态玻璃，颜色按主题色），其他风格的思考过程、工具行、工作卡、输入框都是 Persona 原来的。
  2026-10-30 它曾直接替换原来的界面（#93、#94），用户觉得太丑，整体 revert 后改成这个主题。这个风格下：
  - 对话页的思考过程是它的 `ThinkingState`（✦ + 首行，展开后正文在一条引导线右边）。
  - 展开的工作卡里，连续两个以上的工具调用合成一行 chip（`ChatLine.toolRun`、`ChatView.runLines`、`ToolRunRow`）。
    每种工具一个 chip：一个时写主语（「读取 WeatherStore.swift」），多个时写数量（「运行 6 条命令」）；编辑带 +N −N（和 diff 同一份 `ToolDiffMemo`）；出错的 chip 红底。
    点一下展开成逐条工具行（`ToolChipRow`），再点一条才看参数和输出。只有一个调用的段直接是一行工具行。
    转到后台的调用不进组，单独一行，好让它的「后台 · 已完成 / 失败」一直看得见（`ChatView.foldsIntoRun`）。
    从后台任务通知跳到某个调用时，先展开它所在的组。
  - diff、命令和输出、Markdown 代码块仍是 Persona 自己的（`DiffView`、`CodeBlock`）。
  - 颜色、圆角、字号由 `BUITheme.jarvis(spec)`（`BeautifulUIBridge.swift`）从当前的 `StyleSpec` 生成，在 RootView 注入：
    - 库的第三级文字也用 secondaryLabel（tertiaryLabel 在卡片上只有 1.7:1）；
    - 代码关键字用 `Theme.Hue.blue`；
    - 字号 ×1.2（库是桌面字号），代码保持 ×1；
    - 入场动画关掉。
- 触感：发出 / 回答成功 success，新交互 warning，出错 error。
- 图标：「纸色」（#709，2026-11-03 用户在几轮方案里选定，换掉了原来的夜色背景 + 珊瑚光环 + 四角星）：一个手绘的白色小家伙在挥手，
  粗黑描边、珊瑚色腮红，像 Manus 那种手绘图标，暖米白底（比官网的纸色深一点，浅色主屏上图标的边更清楚）；深色是同一个小家伙放在暖炭黑底上，
  着色是黑底灰度。iPhone、手表、Mac 同一张。图是生成后挑定的，不是脚本画的：`AppIcon.appiconset` 的 `icon.png`（浅色）、`icon-dark.png`（深色）
  就是素材，`scripts/assets/make_icon.py` 从它们算出 `icon-tinted.png`（灰度、四周的底拉到纯黑）、手表的图标（浅色那张，系统裁成圆）、
  Mac 的各个尺寸和 `docs/icon-preview.png`；换图标就覆盖这两张再跑它和 `make_alt_icons.py`（设置页的预览）。
- **App 图标可以换**（设置 › 外观 › App 图标，iPhone / iPad；手表和 Mac 只有一个图标）：
  - 选项：纸色（默认，上面这个）、「蜜桃」（同一个小家伙放在蜜桃底上，深色是深棕红底）、「p.」（Didot 小写 p 加红色句号，米白纸底，
    深色是墨底米白字）、「气场」（珊瑚、紫、青绿的光晕加颗粒，不画物体）。后两个是按新名字 Persona 设计的第二轮方案里挑的。
  - 2026-11-03 去掉了「余烬」「薄荷」「石墨」（原默认图标的换色变体）和原默认图标本身（用户：太丑）。选过它们的人，系统找不到那个图标集，
    主屏回到默认图标；`AppIconChoice(iconName:)` 把认不出的名字读成默认，设置页里也显示纸色，再选一次别的就好。
  - 蜜桃和纸色一样是挑定的 PNG：`AppIcon-Peach.appiconset` 的 `icon.png`、`icon-dark.png` 是素材，`make_alt_icons.py` 派生着色那张和预览。
    纸色和蜜桃还跟着 设置 › 外观 › 深浅色（只有浅色 / 只有深色的 `…Light` / `…Dark` 四套，见上面「深浅色」）。
  - 资源：`scripts/assets/make_alt_icons.py` 画出 `AppIcon-Didot`、`AppIcon-Aura` 两个图标集（any / dark / tinted），给蜜桃派生着色那张，
    再从每个图标集（含默认的）缩出设置页用的预览 `AppIcons/app-icon-*`（any / dark），改了画法重跑脚本。
    这个脚本每次重画 Didot，深色那张的字节会变（图一样）：只为刷新预览跑的话，只提交自己改的文件。
  - 工程：iOS 目标的 `ASSETCATALOG_COMPILER_ALTERNATE_APPICON_NAMES` 列出备用图标集，构建时写进 Info.plist 的 `CFBundleAlternateIcons`；
    不在列表里的图标集不会打进包，加一个图标要同时改 `AppIconChoice`、这一行和脚本（`AppIconChoiceTests` 查三者一致、资源都在）。
  - 选择由系统记住，App 不存：当前是哪个读 `alternateIconName`（`AppIconModel`），换的时候系统弹自己的提示框。
  - 截图：`-tab settings -openAppearance icon`；`AppIconTests`（UI 测试，体验模式）点「气场」、接受系统提示、回主屏截图，再换回默认。
- 设置页顶部和欢迎页名字旁边的标志就是 App 图标本身（`AppGlyph` 显示默认图标的预览 `app-icon-default`，浅色 / 深色跟着屏幕），换图标它跟着变（#709；以前是代码画的夜色底珊瑚星）。
- 品牌色：珊瑚色（`Theme.brand`）只给 Persona 自己的标志：对话首页的图标、实时活动锁屏的四角星。能点的东西一律用当前风格的主色 `Theme.accent`。
  两份 AccentColor 资源（手表的标题和 tint、系统弹窗这类读资源的地方）是系统蓝；实时活动读不到风格，描边和按钮固定用系统蓝（按钮是压深的 `#0071E3`，白字 4.7:1）。

## 数据流

- 逻辑层的选型（2026-10-31）：「加载 → 显示 → 编辑 → 保存」的页面用 MVVM：一个 `@Observable` 的 `XxxModel` 放在页面旁边，
  hub、报错、toast、跳转从 `Deps` 传进来（`live` 接 `AppModel`），视图只留自己的状态（正在编辑哪个、弹出了什么）。第一个是
  `AssistantRoutinesModel`。事件多、顺序出过问题的地方（对话页、飞书会话的分页）先把纯计算抽出来：`ChatLines`（消息 → 行）、
  `AgentListOrder`（Agents 列表的排序和分组），再改成 reducer。
- 单元测试不连 hub：`APIClient.transport` 换成 `FakeHub`（JarvisTests）按「方法 路径」回固定的 JSON，记下发了什么，view model 走真实的请求和解码。
  体验模式仍用全局的 `APIClient.local`。
- `AppModel`（`Persona/App`）：配对信息存 Keychain；`LiveConnection`（WebSocket，指数退避重连，重连后按 `since_seq` 重新订阅）；
  每个会话一个 `ChatStore`（按 id 去重、按 seq 排序、`buildRows` 生成展示行）。
- 进入对话页 `subscribe`，离开 `unsubscribe`；hub 推 `items` / `screen` / `sessions` / `interaction`。
- 手机工具：hub 推 `tool_call` → `PhoneToolRegistry.call`（写操作先弹确认）→ `tool_result`。连上就 `register_phone` 声明工具（`docs/phone-tools.md`）。
- 推送：配对后申请通知权限并注册 APNs，`POST /api/v1/devices`；hub 有 `apns.json` 时对新交互和 agent 完成推送（完成推送等 1 分钟、在电脑或 App 里看过就不推、后台任务结束才推，`docs/server.md` 推送策略）「✅ 标题」，
  副标题「机器 · 空间 › 标签」，正文是最后一条回复。前台且正在看该会话时不弹。模拟器自动化（`-pairURL`）不申请通知权限、不注册成手机。
  交互推送带按钮（`NotificationActions`，类别名就是 hub 发的 `INTERACTION_<KIND>`）：授权「允许 / 拒绝」，计划「批准 / 打回修改」（打回可以直接输入意见）。
  说「是」的按钮要先解锁（`.authenticationRequired`），「拒绝」不用；计划从通知批准用 `acceptEdits`（没看全计划，命令仍要逐个授权），
  「批准并自动执行」只在 App 里。按钮在后台直接调 resolve，不打开 App；失败（已被处理、连不上 hub）发一条本地通知说明原因。提问、终端没有按钮，点开处理。
  设置 › 通知（`NotificationSettingsView`）：「需要你处理时」开关、「Agent 做完时」不推送 / 只推长任务 / 每次都推、实时活动（锁屏和灵动岛 / 锁屏显示详情 / 灵动岛两侧显示什么 `IslandSettingsView`，`docs/live-activity.md`），存在 hub 上按设备分开（`PushRegistrar.deviceID`）。
  点通知打开对应会话：`UNUserNotificationCenterDelegate` 用 completion handler 版本，切回主队列处理再回调（async 版本在后台执行器上返回，
  UIKit 在非主线程收到完成回调，点通知冷启动会崩）。
- 手表配对：iPhone 在 WCSession 激活后再推一次配对（激活前推会被丢掉），同时 transferUserInfo 保证送达；手表未配对页有「从 iPhone 同步」
  （sendMessage 请求，iPhone 回复配对）；iPhone 设置里有「同步到 Apple Watch」。
- 手表：iPhone 经 WatchConnectivity 把配对信息和摘要（运行中会话、待处理交互、收件箱里需要你的事）同步给手表；手表打开时每 8 秒直接请求 hub 刷新，
  回答 / 发消息 / 中断也直接调 hub。
  界面层级：每行的主体（问什么、会话名、收件箱标题）用 headline，类型和位置用 footnote；消息和计划去掉 Markdown 标记再显示（`WatchText.shown`），
  气泡跟着字宽、自己的靠右；没拿到过数据时显示「加载中」，连不上 hub 时最上面一行「连不上 hub」+「重试」（有旧数据就写明是多久前的）。

## 体验模式（没有 hub 也能看全部功能，2026-10-30）

TestFlight 开了公开链接、要过 Beta App Review：没配对时原来只有配对页，审核员和还没搭 hub 的朋友什么都看不到（可能被以 2.1 拒）。
配对页第二个按钮「没有 hub？先体验一下」进入体验模式：App 用内置的假数据跑，不连任何服务器（Release 里可用，不是 DEBUG 开关）。

- **挂在数据层下面，页面不分叉**：体验模式的配对信息是 `ServerConfig.demo`（`https://demo.invalid`，永远解析不了，漏网的请求也到不了网络）。
  `APIClient.request`（以及 `image` / `fullItem`）对它不走 URLSession，交给 `APIClient.local`；`LiveConnection` 对它不开 WebSocket，
  用 `LiveConnection.makeLocal` 做的本地 socket。两者都由 `DemoHub`（`Persona/App/DemoHub.swift`）注册和回答，回的是和 hub 一样的 JSON，
  所以页面、`ChatStore`、`AppModel.handle` 都不知道自己在体验模式里。没有的接口回 404「体验模式里没有这项数据」，DEBUG 下记一行 `DemoHub miss`。
- **数据**：`scripts/mock/make_demo_data.py` 从 `scripts/mock/mock_hub.py`（UI 测试用的假 hub）导出 `apple/Persona/Resources/Demo.json`，再加几个 Agent
  （每种状态、几个空间都有）、飞书会话的消息、邮件正文、知识库条目，终端是按手机宽度排好的 Claude 屏幕（`phone_screen`，96 列的帧在手机上每行都折）。
  全是编造的；时间存成相对值（`@rel:<秒>`、`@unix:<秒>`），载入时换成「现在」附近，演示永远是新的。机器页的曲线由 `DemoHub` 现算（`mock_hub.metric_at` 的移植）。
  改了 mock 的数据就重跑脚本、提交 JSON；`DemoHubTests` 让每个接口都经 `APIClient` 解码成 App 的模型，模型改了形状会在这里挂。
- **副作用**：给 Agent / Persona 发消息在本地回显，1.5 秒后「Agent」回一段「这是体验模式……」；回答提问 / 批准计划时卡片消失、Agent 接着「做」再回同一段话，
  另弹「体验模式下不会真的发送」；Persona 新对话本地新建。其余会碰到电脑、飞书、邮件的操作（新建会话、中断、关闭、终端按键、发邮件、立即运行……）
  以 `APIError(code: "demo")` 失败，`AppModel.show` 把它显示成蓝色提示「体验模式下不会真的发送」而不是红色报错，页面也不会显示「已关闭会话」这类成功提示。
  只改本地状态的（已读、置顶、免打扰、定时任务开关、记忆、收件箱已处理）照常生效，退出后丢掉。
- **标识和退出**：设置 tab 带「体验」角标；设置顶部写「体验模式 · 数据都是编造的」，下面一节「连接我的 hub」/「退出体验模式」，隐藏服务器和手表那两节。
  退出回到配对页；配对成功（扫码、手动、`jarvis://pair` 链接）自动离开体验模式。体验模式记在 `demo.on`，重启 App 仍在体验模式里，进入时总从发货时的数据重新开始。
  进入 / 离开时清掉演示会话的草稿和对话缓存（演示的会话 id 就是 mock 的 id，UI 测试的模拟器上会撞到别的测试留下的草稿）、收件箱，Persona tab 打开演示的主对话。
- 体验模式下不申请通知权限、不注册 APNs、不 `register_phone`、不推配对信息给手表、不换设备凭据。
- 审核备注（`app_store.external.review.notes`）写了从配对页进体验模式。

## Mac 已登录（2026-11-01）

照微信「Mac 微信已登录」：Mac 上的 Persona 连着 hub 时，Agents 列表最上面一行「Mac 上的 Persona 已登录」（几台就写几台），开了手机静音时右边带「手机静音」；
搜索时不显示。点开是一张卡片（`Views/Settings/DesktopPresence.swift`）：

- 手机静音：Mac 在线时这台 iPhone 不再收到「需要你处理」「Agent 做完」的推送，由 Mac 提醒；助手按你的要求发的提醒照推。存在这台设备的推送设置里（`mute_while_desktop`），默认关。
- 每台 Mac 的名字和登录时间，「退出这台 Mac 上的 Persona」：吊销它的设备凭据，hub 立刻断开它，要重新配对才能再用。用配对凭据直接连的 Mac 不能单独退出。

放在 Agents 列表顶上而不是顶栏：顶栏是两页共用的，常驻一条会盖住内容；列表顶上这一行跟着滚走，和微信一样。Mac 自己登记成桌面端，不当手机（`docs/mac.md`「Mac 是桌面端，不是手机」）。
截图：`-showDesktopSample YES`（假装有一台 Mac、手机静音开着），`-openDesktopSheet YES` 打开卡片。

## 连接状态（弱网 / 断网）

参考 Telegram：网络有问题时不弹横幅，**页面标题位直接换成「小转圈 + 状态」**，好了以后无声换回（2026-10-29 用户要求，原来列表顶上的
`ConnectionBanner` 横幅已删掉）。

- 三种状态（`Persona/App/ConnectionStatus.swift`）：**等待网络**（`NWPathMonitor` 说手机没网）、**连接中…**（有网但 WebSocket 没连上、
  正在重连，或者连着但 ping 5 秒没回 / 回得比 5 秒还慢 = 弱网）、**更新中…**（刚连上，正在补拉：待处理交互和打开着的对话的 backlog 都到了才算完，
  最多 8 秒）。没配对、App 在后台（socket 是主动断开的）不算问题。
- 去抖：从正常变成有问题后要持续 1.5 秒才显示，回到前台、切网络这种一秒内完成的重连什么都不显示；恢复时立刻换回标题。
- 弱网：只有及时回来的 pong 能解除「连接中…」（晚到的 pong 也算慢），慢的时候每 5 秒 ping 一次，好了很快就能看出来；
  否则标题会每 20 秒闪一下（实测过）。socket 照旧 45 秒没任何消息才判死重连。
- 网络恢复（path 从没网变成有网）立刻重连，不等退避（最长 20 秒）；切换网络（Wi-Fi ↔ 蜂窝）时马上 ping 一次，旧接口上的死连接几秒内就会显示出来。
- hub 在自己更新（`hub_update` 的 `restarting` / `confirming`，`docs/hub-update.md`）时断开是预期的：「连接中…」换成「hub 正在更新…」，点开的说明讲是在重启。
- 显示位置（`ConnectionTitle` / `ConnectionLabel`）：Agents 列表（平时没有标题，标题位留空）、收件箱、设置 › 机器
  的导航栏中间（`.principal`）；「Persona」tab 是头像下的名字胶囊换成状态（菜单里多一项「连接详情」）；对话页展开的页头保留会话名、把副标题换成状态（Telegram 的做法），折叠后的小胶囊整个换成状态。
  点状态弹出说明（`ConnectionDetails`：原因、上次失败、几秒后重试、上次连上、几条消息在等、「立即重试」）。
- 断网时的操作：
  - **发消息**：连不上时不发请求，气泡带时钟和「连上后自动发送」（点时钟可「现在重试 / 不发了」）；请求因为没网 / 超时失败也一样转成等待，
    不弹错。重连且「更新中…」结束后按写的顺序自动发出（没打开的对话先拉一页最新消息，已经送到的会在 transcript 里出现、自动去掉）。
    同一条消息重发带同一个 `client_msg_id`，不会打两遍。等待中的消息存盘（`Outbox.swift`），App 被杀掉也不丢。
  - **批准 / 回答 / 其他一次性操作**：不排队（电脑上的状态可能已经变了）。没网时卡片原样不动；失败时卡片放回去，
    弹一条蓝色提示「连不上 hub / 没有网络，刚才的操作没有生效」（4 秒内最多一条），不用红色报错。
  - 没网 / 连不上 hub 的错误（`Error.isOffline`）和超时一样不显示在页面里（`Error.shown` 为 nil）；后台刷新、往上翻历史失败什么都不弹，标题已经在说了。
    手表没有这个标题，手表上照旧显示。
- 调试：`-showConnection waiting|connecting|updating` 固定显示某个状态，再加 `-openConnectionDetails YES` 打开说明；
  `-simulateOffline YES` 让 NWPathMonitor 视为没网（模拟器总是有 Mac 的网）。mock 的断网 / 弱网开关见 `docs/testing.md`。

## SSH 隧道（直连不通时的后备，#891）

设备访问不到 hub 的地址时，经一台 SSH 服务器连过去。原理、服务器上怎么配、安全说明见 [network.md「经 SSH 隧道连 hub」](network.md#经-ssh-隧道连-hub直连不通时的后备)，这里是 App 这一侧。

- **代码**：隧道本身在共享 package `apple/Packages/PersonaSSH`（swift-nio-ssh + Network.framework，iOS 和 Mac 共用，手表不链接）；
  App 侧 `Persona/App/SSHTunnels.swift`（每台 hub 一个隧道、密钥 `SSHKeys`、选路 `AppModel.sshRoute`）、
  `Shared/HubTransport.swift`（hub 地址 → 隧道回环地址的映射，`SSHRoute` 配置）、`Persona/Views/Settings/SSHTunnelView.swift`。
- **只换发出去的 URL**：`APIClient.url`、对话条目的 URL、`LiveConnection` 的 socket、端口转发拼地址时过一遍 `HubTransport.resolve`；
  `ServerConfig`、配对注册表、`currentConfig` 和所有比较都还是 hub 自己的地址，所以多 hub 的分组、选路、凭据升级都不用知道隧道。
  `HubRoute.healthProbe` 用 `direct: true`，问的永远是直连。
- **选路**：组里有可用的 SSH 设置（主机、用户、已确认的指纹都有）时，`routePicker` 总是有值：每次连接前先 `HubRoute.answering` 问直连（单个地址也问），
  都不应答才 `SSHTunnels.open`；「总是走 SSH」先开隧道。走隧道期间 `watchDirect` 每 2 分钟问一次直连，通了 `reroute()` 换回来。
- **配置**存在 `PairedHub.ssh`（钥匙串里的配对注册表，按 hub）；私钥单独存钥匙串（`ssh.identity`，`AfterFirstUnlockThisDeviceOnly`）。
  配对页设的 SSH 设置随新配对的 hub 保存，配对时开的隧道直接交给这台 hub（`SSHTunnels.adopt`），设备凭据升级接着走它。
- **状态显示**（和现有口径一致）：连接详情多一行「线路：直连 / 经 SSH 隧道（user@host）」，隧道起不来时「SSH 隧道：<原因>」；
  设置顶部「已连接 hub · 经 SSH 隧道」；设置 › hub 的在用 hub 带「SSH」小标签、页脚「已连接（经 SSH 隧道）」，「SSH 隧道」一行写 未设置 / 后备 / 总是 / 使用中。
- **后台**：`suspendLinks` 关掉所有隧道（`SSHTunnels.closeAll`），回前台各组重新选路、重建（模拟器实测约 1 秒）。
- **调试**：`-seedSSHTunnel <SSHRoute JSON 的 base64>` 给第一台 hub 预置 SSH 设置，`-seedSSHKey <32 字节种子的 base64>` 用给定的测试密钥（只在 DEBUG），
  `-tab settings -openSSHTunnel YES` 打开第一台 hub 的 SSH 隧道页。端到端测试的搭法见 `docs/testing.md`「SSH 隧道」。

## 文件查看器（2026-10-31）

会话里提到的文件、工具行里的文件、会话页「文件」里点开的文件，都在 `FileViewer` 里看（`Views/Chat/FileViewer.swift`，`Persona/Code/`）。

**只链接真的打得开的路径。**
- **以前的问题**：消息里识别出的路径（`FilePaths`）一律做成文件块，点开时按会话所在的机器去读。路径要是别的机器的（比如 hub 上的 `~/.persona/…`），或者文件早删了，点开只会看到「打不开这个文件」。
- **现在的做法**：
  1. 消息行出现时，把它的路径交给 `FilePresence`；
  2. 一瞬间之后，按「机器 + 会话目录」批量问一次 `GET /api/v1/machines/{mid}/stat`，相对路径在会话的 cwd 里解析；
  3. 只给 file / dir / denied 的路径做文件块。
- **缓存**：结果按（机器, 目录, 路径）记住，在的记 30 分钟，不在的记 2 分钟（Agent 可能马上就写出来），问不到的 1 分钟后再问。
- **问不到时**：答案没回来、旧 node 不认这个接口、没网时，路径都是普通文字，不确定就不链接。
- **数量**：每条消息最多认 12 个候选路径，显示其中在的前 6 个。
- **工具行**（Read / Edit 的文件）不查：工具刚用过它。

**预览内的链接**

文件查看器在自己的展示层里打开 http(s) 链接：iPhone 的链接卡片叠在文件预览上方，Mac 的链接面板位于文件预览窗口内部。关闭链接返回原文件、保留阅读位置，不能让会话底层的链接抽屉等文件关闭后再出现。会话文件块和「文件」页均把原 `SessionKey` 交给预览，链接内的 AI 修改 / 作为上下文仍归原会话；没有会话的独立预览也能浏览网页。localhost / 机器地址的开发服务按文件所在机器经 hub 转发，其他 URL scheme 保留平台已有策略。

**怎么显示**

| 文件 | 显示 |
| --- | --- |
| 代码、配置、日志 | 按语言上色，带行号，等宽不换行，可以横滑。行号固定在左边，长按一行可以「拷贝这一行 / 拷贝全部」 |
| JSON | 先显示源码；整个文件读完（最多 24 MB）并解析后，换成可折叠的层级视图（键的顺序不变），见下 |
| Markdown | 默认渲染，用的是对话里的那套（`.jarvis` 主题、`FittedTable`、`Links`），代码块按语言上色。菜单里能「查看源文件」 |
| 图片、PDF、目录 | 和以前一样 |
| 视频 | `video/*` 或常见视频扩展名进入原生播放器；完整下载到本次预览的临时文件后播放，可以暂停和拖动进度。下载中显示进度，失败或编码不受系统支持时说明原因；关闭预览暂停播放器并清理临时文件 |

视频不使用旧接口返回的前 2 MiB 二进制片段。`VideoFileModel` 通过 `GET …/file/download` 下载到磁盘，鉴权放在请求头；不把完整视频塞进 JSON 或 App 的内存，也不把 hub 凭据交给播放 URL。客户端关闭页面时取消下载，完成后仍检查任务和预览代次，避免迟到的结果重新挂上播放器。支持的实际编码由系统决定，推荐 H.264 / HEVC 的 MP4；不会自动改写或转码电脑上的源文件。hub 和视频所在机器的 node 都需支持 `file_download`。

**JSON 层级视图**
- 格式化后显示，键是绿色，字符串、数字、常量各有颜色。
- 点容器那一行展开或折叠，左边的三角表示状态。
- 默认只展开前几层，展开到总行数约 400 行为止；6000 项的数组进来是折叠的。
- 长按一行可以「拷贝这个值 / 拷贝路径（`.forecasts[3].rain`）」。
- 菜单里有「全部折叠」；节点不多时（5 万以内）还有「全部展开」。
- 不是有效 JSON（JSONL、写了一半的）就按文本显示，并说明原因。

**语言**（`SyntaxLanguage`）
- Swift、Go、Python、JS / TS（含 JSX / TSX）、Rust、Shell（bash / zsh）；
- YAML、TOML、INI / .env、JSON、SQL；
- C / C++ / Objective-C、Kotlin、Java / Gradle / Groovy / Scala、C#、Ruby、PHP、Lua、Dart、Protobuf、GraphQL、Terraform / HCL、CMake；
- HTML / XML（plist、SVG、storyboard）、CSS / SCSS / Less、Dockerfile、Makefile、Markdown 源码、diff。

识别顺序：
1. 扩展名；
2. 文件名（Dockerfile、Makefile、Podfile、.zshrc、.env…）；
3. 第一行（`#!/usr/bin/env python3`、`<?xml`）。

**高亮器是自己写的词法器（`SyntaxLexer`），没有新依赖。**
- 为什么不用 tree-sitter：每种语言一个 C 语法库，二十多种加起来包很大。
- 为什么不用 highlight.js：要 JavaScriptCore 或 WebView，又慢又重。
- 怎么做的：一个通用循环在 UTF-8 字节上跑，各语言只是表格（关键字、类型、常量、注释、字符串的样子）。YAML、TOML、HTML、CSS、Dockerfile、Makefile、Markdown、diff 各有一小段专门处理。
  - 关键字按字节的哈希查表，不为每个词建 String。
  - 块注释、多行字符串、HTML 注释和标签、Markdown 代码块、Dockerfile 的续行，都通过 `SyntaxState` 带到下一行。
- **颜色**：用设计系统的 `Theme.Syntax`（GitHub 的配色）。代码背景在所有界面风格和主题色下都一样，所以语法色也不跟着变；每个颜色在浅色、深色下对代码背景都 ≥ 4.5:1（`SyntaxPaletteTests`）。
- **踩过的坑**：`emit(s, i, word(…, &i, …))` 里 Swift 先按位置读出参数 `i`，再调用 `word`，宏的 `!` 就没算进 token；先把 `word` 的结果存成变量再用。

**性能**
- **取文件**：node 读文本文件每页最多 2 MB，停在行尾，再往下滑接着读下一页（`offset` / `next`）。JSON 会一次读完，因为要解析成层级。
- **切行**：先在后台把字节切成行（`CodeDocument`），立刻显示纯文本。
- **上色**：在后台从头往下每 2000 行一块，每块做完就刷新屏幕上的那几行。最多上色 10 万行或 8 MB，超过的部分是纯文本，并说明「只给前 N 行上了色」。
- **超长的行**：超过 4000 字节截断显示（压缩过的 JS / JSON 就是一行）。
- **代码视图**（`CodeLinesView`）：只把屏幕上的行做成 label，滚动时复用，几万行和十行一样轻。不用以前「整篇放进一个 UITextView」的做法，因为那样的排版跟着文件大小线性变慢。
- **Markdown**：在顶层块之间切成每段约 12 行（`MarkdownChunks`，不切进代码块、缩进行），放进 LazyVStack，只排屏幕上的段。代码块的上色结果按内容缓存。
- **不开文本选择**：渲染出来的 Markdown 不开文本选择。实测开了以后，打开慢约 40%（607 ms 对 435 ms），每段进屏的长帧从约 40 ms 变成约 60 ms。要拷贝就切到源码视图，或者用菜单里的「拷贝内容」。

**实测**（2026-10-31）
- **环境**：iPhone 18 Pro 模拟器（iOS 27，Mac M1 Ultra），`-O` 优化的 Debug 构建，`MOCK_FILES=1` 的 mock hub 经本机回环。
- **怎么测**：`FileViewerPerfTests` 加 `-showFilePerf YES -showFileAutoScroll YES`，从打开文件开始计时；滚动是 App 内匀速滚动，先往下 4 秒再往上 2 秒。
- **为什么不用 XCUITest 拖动**：XCUITest 每次手势前都要在 App 主线程上抓一次无障碍快照，自己就会造成 40–100 ms 的长帧。
- 下表「滚动」一列是滚动那几秒里每秒的帧数和最长的一帧，模拟器是 60 Hz。

| 文件 | 大小 | 取到第一页 | 出现在屏幕上 | 上色完 | 滚动 4000 pt/s |
| --- | --- | --- | --- | --- | --- |
| Go，2 万行 | 795 KB | 178 ms | 273 ms | 257 ms | 60 fps，最长 16 ms |
| JSON，6000 条（读两页） | 2.3 MB | 312 ms | 源码 439 ms，层级 494 ms | 460 ms | 层级展开 6000 项：60 fps，最长 22 ms |
| 日志（第一页 2 MB，共 5 MB） | 5 MB | 306 ms | 432 ms | 不上色 | 60 fps，最长 16 ms |
| Markdown，4176 行（含表格和代码块） | 169 KB | 258 ms | 566 ms（渲染） | 365 ms（源码） | 52–58 fps，最长 38–54 ms |

Markdown 的情况再说两点：
- 按阅读速度 1500 pt/s 滚是 52–58 fps，最长 38–50 ms，慢帧都出在新的一段进屏时（MarkdownUI 排版表格和代码块）。
- 两种速度下，开始滚的那一秒都有一帧约 0.24 秒。

源码视图、代码、JSON、日志都稳定在 60 fps。

**测试**
- **单元测试**：
  - `SyntaxTests`：各语言的词、跨行状态、识别、宽字符的偏移；
  - `SyntaxPaletteTests`：语法色的对比度；
  - `FileViewerTests`：切行、分页接上颜色、分块上色和上限、JSON 解析、默认折叠、行文字、Markdown 分块、路径批量查询和缓存。
- **界面测试** `FileViewerUITests`（要 `MOCK_FILES=1`）：
  - 只给在的路径做文件块；
  - Go 打开有行号；
  - JSON 是层级、点开数组；
  - README 是渲染的。

## DEBUG 启动参数（仅 Debug，Release 检查不含这些字符串）

`-pairURL jarvis://pair?...`（免扫码配对、不弹通知授权）、`-openSession <machine>/<session>`、
`-showNewChat YES`、`-tab dev|mail|settings`、`-openAssistant <machine>/<session>`、`-newAssistant YES`、`-openAssistantSidebar YES`（Persona tab 的侧边栏开着）、`-openFirstImage YES`（打开会话里第一张图的查看器）、`-showScrollState YES|visible`（对话列表在哪、跟不跟随，给 UI 测试读，`visible` 画出来）、`-openTerminal YES`、`-showPad YES`、`-showKeyMods locked,once,held`（终端键栏的 ctrl / alt / shift 置成这些状态）、`-terminalWrap NO`、`-terminalTheme ink|midnight|jarvis|solarized`、`-terminalInputMode direct|field`（终端直接打字 / 输入框）、`-terminalTipsSeen YES`（不出「终端小技巧」）、`-openTerminalTips YES`（再出一次）、`-focusTerminalInput YES`（直接打字模式下是弹出键盘）、`-openShortcutsPanel YES`、`-openTerminalSettings YES`、`-openLark <feedId>`（直接打开飞书会话，`-openLarkName` 标题，`-openLarkTopic YES` 话题群，`-openLarkAt <position>` 打开到某条消息）、`-larkFocus <messageId>`（滚到该条消息）、`-larkProfile <userId>`（会话里弹出此人资料卡）、`-larkPicker YES`（对最后一条消息弹表情回复）、`-larkMoments <postId>`（打开字节圈帖子）、`-openInboxFirst YES`（收件箱打开第一件未处理的）、`-larkTop YES`（飞书会话从最早一条开始显示，截长卡片用）、`-addMail YES`（打开管理邮箱 › 添加邮箱）、`-tab settings -openHubUpdate YES`（设置 › hub，`docs/hub-update.md`）、`-tab settings -openSkills YES`（设置 › 助手 › Skills）、`-tab settings -openAssistantPage assistant|routines|routine|intervalTask|followup|bypassTask|newRoutine|memory|memoryFile|memoryEdit|about`（设置 › 助手的各页；`routine` 打开第一个定时任务，`intervalTask` / `followup` 第一个按间隔的 / 一次性的，`bypassTask` 在编辑页弹出「全部放行？」确认，`newRoutine` 弹出「下班前盘点」模板的新建浮层，`memoryFile` / `memoryEdit` 打开第一条记忆 / 它的编辑器）。`scripts/app/sim.sh` 封装了编译、安装、配对、启动（`SIM=<udid>` 换模拟器；多个 agent 同时开发时各用各的模拟器，否则会互相覆盖安装）。
检查历史渲染：`-loadAll YES`（加载全部历史并滚到顶）、`-fromSeq <seq>`（从包含这条用户消息的那一轮开始显示，长历史里滚动定位会漂）、
`-dropUsers YES`（隐藏那一轮的用户气泡，一屏看全过程行和答复）。`-openPane terminal|git|files` 打开会话页的终端（从底部弹出）/ Git / 文件；
`-simulateTap <machine>/<session>` 启动 4 秒后走一遍「点通知」的处理；`-tab settings -openNotificationSettings YES`（设置 › 通知，再加 `-openIslandSettings YES` 进灵动岛）；`-showFleetSample needsYou|working|done`（`-fleetDetails YES`、`-fleetIsland b|c|custom:<左>,<右>`）用编造的数据开实时活动；`-showTestNotification permission|plan` 进后台 3 秒后弹一条和交互推送一样的本地通知（UI 测试用它试按钮）；`-openFile <路径>`（打开会话后打开这个文件）、`-showFilePerf YES`（把打开文件的耗时和每秒帧数写进 Caches/file-perf.log，`-showFileAutoScroll YES` 让文件自己匀速滚，`-showFileAutoScrollSpeed 1500` 换速度）；`-showMenu YES` 在最后一条回复（配合 `-fromSeq` 是那一轮的回复）上打开长按操作条；`-openWelcome YES` 启动时忘掉配对、退出体验模式，停在配对页（`DemoModeTests`）。

实时更新不打断操作的测试（`LiveUpdateTests`）用到两个：`-openChatsFresh YES` 启动时清掉磁盘上的对话缓存（上一次运行推进去的步骤不留下）；
`-perfCounts YES` 计数：各视图 body 被算了几次、每次 hub 推送到主线程空闲用了多久，写在隐藏文字 `perf.counts` 里（JSON）给 UI 测试读
（`PerfSignpost.swift`；同一处也发 os_signpost，Instruments 的 Points of Interest 能看到每个 body 和每次推送）。

## 飞书消息渲染（`Persona/Views/Inbox/Lark/`）

照搬 Open Lark（github.com/Eric-2369/open-lark，`src/ui/message-renderers/`）的消息渲染，数据是 hub 原样转发的 `parts`：

发消息不等飞书（`LarkOutbox.swift`）：点发送就清空输入框、把消息画在会话最下面（气泡旁一个小转圈，和飞书一样），后台按写的顺序一条条发；
发出去后等飞书自己的那条（同样文字、我发的、不早于发送时间）出现就换掉，最多等 20 秒。没发出去的留在原处，气泡旁是红色的失败图标（`Theme.Icon.errorFilled`），点它可以重发、放回输入框或删除。
已读回执（`LarkReadReceipts.swift`）：我的消息旁边，私聊写「已读 / 未读」，群里是进度圆环（全部已读换成勾）；没有回执（还没取到、Open Lark 没给、旧 hub 没有这个路由）时什么都不画。
只查屏幕上我的消息（`POST …/conversations/{id}/read-states`，一次最多 100 条），同一会话至少隔 3 秒查一次；全部已读的不再查；这个会话有实时更新（或前台时每分钟的兜底轮询）时，屏幕上还没全部已读的重查；旧 hub 回 404 后这次打开就不再查。
收件箱里回复 AI 分身的草稿也一样：点发送就关掉、标为已处理，失败了放回未处理，再打开回复页时是刚才那段文字（`InboxStore.unsentReplies`）。

| 文件 | 对应 Open Lark | 内容 |
| --- | --- | --- |
| `LarkModels.swift` | contracts `MessageView` / `MessagePart` | 线上类型、API |
| `LarkMedia.swift` | `olk-image` / `image-viewer` / `message-video` / `chat-file-preview` | 带鉴权的媒体加载（内存 + 磁盘缓存、ImageIO 降采样）、表情目录、全屏图集、播放器、Quick Look |
| `LarkInline.swift` | `card-style.ts` / `card-markdown-text.ts` | 飞书色板、行内 run（加粗 / 斜体 / 删除线 / 行内代码 / 链接 / 术语虚线 / 内嵌表情图）、流式布局 |
| `LarkMessageContent.swift` | `index.tsx` `renderPart` / `rich-blocks.ts` | 富文本块树（段落、有序 / 无序列表、引用、标题）、图片、贴纸、文件卡、视频、语音、代码块（轻量高亮）、系统消息 |
| `LarkCard.swift` | `card-renderer.tsx` | 卡片元素：header 主题色、markdown、column_set（权重 / 固定 / auto 列宽 + bisect / trisect / stretch 窄屏重排）、table、list、collapsible_panel、note、text_tag、icon、按钮（链接 / 回调）、select / input / picker（只读）、overflow、img、chart（Swift Charts）…… |
| `LarkSummaryCards.swift` | `SummaryCardView` | 合并转发（点开看全部消息）、群 / 个人名片、视频会议、日程、投票等摘要卡 |
| `LarkChatView.swift` | messenger 气泡 | 头像、发送者 + 机器人标、同一发送者（按 id）连发合并、时间只在居中的分隔里（换天或隔 5 分钟以上，`LarkChatLayout`）、回复引用、表情回应、已编辑；卡片 / 图片 / 文件无气泡；话题群显示话题列表（`is_topic`），「N 条回复」点开看话题里的全部回复 |

要点：
- 行内内容拼成一个 `Text`（`Text("\(a)\(b)")` 插值拼接），表情图用 `Text(Image(uiImage:))` 嵌进行内，未加载时先显示 `[标签]`，
  加载完 `LarkMedia.emojiVersion` 变化触发重绘。
- 卡片里 `plain_text` 在 markdown 上下文要解 `&nbsp;` 等实体和 `<br>` / `<a href>` / `<font color>`（飞书网关留下的标记）。
- 卡片回调按钮只在 `actionMethod == 2` 时可按（走 Open Lark 的 card-actions 接口）；select / input 等表单控件只显示当前值。
- 自定义 `Layout` 拿到的 `proposal.width` 可能是 `.infinity`（ScrollView / 测量 ideal size 时），换算整数前必须判 `isFinite`，否则直接崩。

## 引擎选择

每台机器只用一个终端引擎：herdr（终端里的 herdr）、Herdr App（桌面 App 里开的终端）或 Orca，默认 herdr。只显示所选引擎里的会话。选项按 hub 回报的 `engines` 显示（名字、说明原样），不写死。给用户的说明见 `docs/engines.md`。

扫码或手动配对成功后，先为 hub 所在的机器选择引擎；没有本地机器时用列表中的第一台。必须选一个才能继续，没有「跳过」：预选这台机器当前的引擎（没选过就是 herdr），确认调用 `PUT /api/v1/machines/{id}/engine`；保存失败停在这一页、提示重试（2026-11-01 用户要求）。hub 没报引擎检测信息（旧 hub）时不进这一步，免得存不了又出不去。设置 › 机器 › 机器详情 › 引擎可随时修改，离线保存后在连接时生效。检测信息缺失时显示「暂无检测信息」，不把未知状态说成未安装。

mock hub 和体验模式都支持选择与机器推送。截图可先用 `-openWelcome YES` 打开配对页，再打开指向 mock hub 的 `jarvis://pair` 链接进入真实的配对后步骤；设置详情沿用 `-tab settings -openMachines YES -openMachineDetail server`。不增加新的 DEBUG 参数。

待办页（iOS / Mac）和助手的任务共用 `apple/Shared/Tasks.swift` 中的 `TodoItem` / `TaskState`。待办页使用 `docs/todos.md` 规定的状态文案、排序和颜色。
