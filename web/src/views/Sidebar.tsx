// Beautiful UI's Sidebar Nav: workspace row, quick search, sections, one gliding highlight. Persona's main conversation
// is the first entry (the app opens on 助手); a new conversation and a new agent are the「+」of their sections (#1239).
import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { AGENT_FILTERS, agentFilter, applyFilter, arrangeSpaces, filterCounts, isSpaceMuted, matchingKeys, shownFilters, unreadOf, type AgentFilter, type FilterCounts } from "../lib/agent-filter";
import { agentGrouping, AGENT_GROUPINGS, buildAgentGroups, buildSpaces, isQuiet, splitAgentSessions, type AgentGroup, type Space } from "../lib/agent-groups";
import { buildRepoTree, type RepoTree, type RepoWorktree } from "../lib/agent-repos";
import { addSection, arrangeSessions, assignSection, GROUP_LABEL, isDefaultView, providerLabel, removeSection, resetView, setView, SHOW_LABEL, SORT_LABEL, toggleProvider, togglePin, totalUnread, updateAgentPrefs, useAgentList, useAgentPrefs, viewOf, type AgentPrefs, type AgentSession, type GroupBy, type ShowMode, type SortBy } from "../lib/agents";
import { api, errorText, setToken } from "../lib/api";
import { useInboxBadge } from "../lib/inbox";
import { useLarkHome } from "../lib/lark-chats";
import { machineWithHub } from "../lib/mesh";
import { ago, baseName, sessionDeletable, sessionPreview, sourceSubtitle, sessionTitle, stateOf, tabLabel } from "../lib/format";
import { agentKey, isSpacePinned, pinnedSessions } from "../lib/pins";
import { NAV_PAGES, otherConversations, pluginNavKey, sidebarActiveKey } from "../lib/persona-nav";
import { usePluginSlot } from "../lib/plugin-slots";
import { toneOf } from "../lib/plugin-ui";
import { BADGE_TONE, navIcon, pageRoute } from "./plugins/PluginSlots";
import { href, navigate, type Route } from "../lib/router";
import { useAgentSessions, useCounts } from "../lib/sessions";
import { reset, refresh, refreshTodos, useLarkOn, useStore } from "../lib/store";
import { buildTodoAgentGroups, findTodoForSpace, openTodoFromTag, TODO_STATUS_INFO, unlinkAgentFromTodo, type TodoStatus } from "../lib/todos";
import type { Machine, Session } from "../lib/types";
import { Collapse, cx, EASE, Kbd, Menu, StatusDot, toast, useMenu, type MenuItem } from "../ui/atoms";
import { AppMark } from "../ui/AppMark";
import { Icon, type IconName } from "../ui/icons";
import { DeleteSessionDialog, RenameDialog, RenameSpaceDialog } from "./chat/SessionDialogs";
import { AgentRowMenu, MarkSeenDialog, SpaceMenu } from "./AgentMenus";
import { setTheme, useTheme, type Theme } from "./theme";
import { AgentAvatar } from "./agents/AgentAvatar";
import { LinkTodoDialog, type LinkTargetSpace } from "./LinkTodoDialog";
import { hubMenuItems, useHubs } from "./Hubs";
import { PersonaAvatar } from "./assistant/Persona";

function useFolded(key: string, initial = false): [boolean, () => void] {
  const [v, setV] = useState(() => {
    const s = localStorage.getItem(`fold:${key}`);
    return s === null ? initial : s === "1";
  });
  return [
    v,
    () =>
      setV((x) => {
        localStorage.setItem(`fold:${key}`, x ? "0" : "1");
        return !x;
      }),
  ];
}

export function Sidebar({ route, onSearch, onNewAgent, onNavigate }: { route: Route; onSearch: () => void; onNewAgent: () => void; onNavigate?: () => void }) {
  const conn = useStore((s) => s.conn);
  const machines = useStore((s) => s.machines);
  const assistant = useStore((s) => s.assistant);
  const all = useAgentSessions();
  const mutes = useStore((s) => s.mutes);
  const pins = useStore((s) => s.pins);
  const loaded = useStore((s) => s.loaded);
  const todos = useStore((s) => s.todos);
  const todosSupported = useStore((s) => s.todosSupported);
  // Quiet tasks (#1731) are told about in the main conversation, not counted here.
  const uncompletedTodosCount = useMemo(() => todos.filter((t) => !t.done_at && !t.quiet).length, [todos]);
  const launches = useStore((s) => Object.values(s.launches).filter((launch) => launch.phase !== "ready"));
  const [grouping, setGrouping] = useState(() => agentGrouping(localStorage.getItem("jarvis.agentGrouping")));
  const groupingMenu = useMenu();
  const availableGroupings = useMemo(() => {
    if (todosSupported === false) return AGENT_GROUPINGS.filter((g) => g.key !== "todo");
    return AGENT_GROUPINGS;
  }, [todosSupported]);
  const groupingLabel = (availableGroupings.find((g) => g.key === grouping) ?? availableGroupings[0]).label;
  // the quick filter (全部 / 需要你 / 未读 / 工作中), stacked on any grouping; what it showed when chosen stays (`kept`)
  const [filter, setFilter] = useState(() => agentFilter(localStorage.getItem("jarvis.agentFilter")));
  const [kept, setKept] = useState<ReadonlySet<string>>(() => new Set());
  const { live, recent: offline } = useMemo(() => splitAgentSessions(all, machines), [all, machines]);
  const seeded = useRef(false);
  useEffect(() => {
    // a filter saved in this browser starts from what it matches once the list has loaded
    if (!loaded || seeded.current) return;
    seeded.current = true;
    setKept(matchingKeys(live, filter, mutes));
  }, [loaded, live, filter, mutes]);
  const filtered = filter !== "all";
  const filterTotals = useMemo(() => filterCounts(live, mutes), [live, mutes]);
  const shown = useMemo(() => applyFilter(live, filter, mutes, kept), [live, filter, mutes, kept]);
  // a pinned agent shows once, under 置顶 (an offline one too, unless a filter is on); the groups below are the rest
  const pinnedAgents = useMemo(() => pinnedSessions(filtered ? shown : [...shown, ...offline], pins), [filtered, shown, offline, pins]);
  const unpinned = useMemo(() => {
    const keys = new Set(pinnedAgents.map(agentKey));
    return keys.size ? shown.filter((s) => !keys.has(agentKey(s))) : shown;
  }, [shown, pinnedAgents]);
  const recent = useMemo(() => (filtered ? [] : offline.filter((s) => !pinnedAgents.some((p) => agentKey(p) === agentKey(s)))), [filtered, offline, pinnedAgents]);
  const { spaces, loose } = useMemo(() => buildSpaces(unpinned, machines), [unpinned, machines]);
  const groups = useMemo(() => {
    if (grouping === "space" || grouping === "repo") return [];
    if (grouping === "todo") return buildTodoAgentGroups(unpinned, machines, todos, mutes);
    return buildAgentGroups(unpinned, machines, grouping, mutes);
  }, [unpinned, machines, grouping, mutes, todos]);
  const repoTree = useMemo(() => (grouping === "repo" ? buildRepoTree(unpinned, machines) : []), [unpinned, machines, grouping]);
  const unreadShown = filter === "unread" ? unreadOf(shown) : [];
  const choose = (f: AgentFilter) => {
    localStorage.setItem("jarvis.agentFilter", f);
    setFilter(f);
    setKept(matchingKeys(live, f, mutes));
    setHovered(null);
  };
  const [rowMenu, setRowMenu] = useState<{ s: Session; anchor: HTMLElement } | null>(null);
  const [spaceMenu, setSpaceMenu] = useState<{ sp: Space; anchor: HTMLElement } | null>(null);
  const [renaming, setRenaming] = useState<Session | null>(null);
  const [renamingSpace, setRenamingSpace] = useState<Session | null>(null);
  const [deleting, setDeleting] = useState<Session | null>(null);
  const [confirmSeen, setConfirmSeen] = useState<Session[] | null>(null);
  const onRowMenu = (s: Session, anchor: HTMLElement) => setRowMenu((m) => (m?.anchor === anchor ? null : { s, anchor }));
  const onSpaceMenu = (sp: Space, anchor: HTMLElement) => setSpaceMenu((m) => (m?.anchor === anchor ? null : { sp, anchor }));
  const counts = useCounts();
  const inbox = useInboxBadge();
  const larkSwitch = useLarkHome();
  const lark = useLarkOn();
  // 消息 needs the hub to read Feishu (feature `lark`) as well as this browser's switch
  const larkHome = larkSwitch && lark;
  const pluginPages = usePluginSlot("nav_page");
  const nav = useRef<HTMLDivElement>(null);
  const rows = useRef(new Map<string, HTMLElement>());
  const [hovered, setHovered] = useState<string | null>(null);
  const [box, setBox] = useState<{ top: number; height: number } | null>(null);
  const [showAllRecent, setShowAllRecent] = useState(false);
  const [recentFolded, toggleRecent] = useFolded("recent", true);
  const [jarvisFolded, toggleJarvis] = useFolded("jarvis");
  const [idleFolded, toggleIdle] = useFolded("idle-spaces", true);
  const [pinnedFolded, togglePinned] = useFolded("agents-pinned");
  const [launchesFolded, toggleLaunches] = useFolded("agents-launching");
  const [sessionContextMenu, setSessionContextMenu] = useState<{ s: Session; el: HTMLElement } | null>(null);
  const [linkTargetSession, setLinkTargetSession] = useState<Session | undefined>();
  const [linkTargetSpace, setLinkTargetSpace] = useState<LinkTargetSpace | undefined>();

  const activeKey = sidebarActiveKey(route, assistant?.main);
  // a space with nothing to look at (every agent seen and waiting) goes to「空闲的空间」, like the app; the open
  // conversation's space stays where it is so the row under the pointer doesn't move away
  const busy = (sp: Space) => sp.sessions.some((s) => !isQuiet(s) || activeKey === `s:${s.machine_id}/${s.session_id}`);
  // pinned spaces lead; under a quick filter nothing folds into 「空闲的空间」
  const { active, idle } = arrangeSpaces(spaces, { pins, mutes, filtered, busy });

  useLayoutEffect(() => {
    const el = rows.current.get(hovered ?? activeKey);
    let next: { top: number; height: number } | null = null;
    if (el && nav.current) {
      const n = nav.current.getBoundingClientRect(),
        r = el.getBoundingClientRect();
      if (r.height) next = { top: r.top - n.top + nav.current.scrollTop, height: r.height };
    }
    // runs after every render (rows fold, lists change): only a real move updates
    setBox((b) => (b?.top === next?.top && b?.height === next?.height ? b : next));
  });

  const reg = (k: string) => (el: HTMLElement | null) => {
    if (el) rows.current.set(k, el);
    else rows.current.delete(k);
  };

  const go = (to: Route) => (e: React.MouseEvent) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    navigate(to);
    onNavigate?.();
  };

  const online = machines.filter((m) => m.online).length;
  const convs = otherConversations(assistant?.conversations ?? [], assistant?.main);
  const mainConversation = assistant?.main ? assistant.conversations.find((c) => c.session_id === assistant.main) : undefined;
  const pages: Record<(typeof NAV_PAGES)[number], React.ReactNode> = {
    home: <NavRow k="home" reg={reg} hover={setHovered} active={activeKey === "home"} to={{ name: "home" }} go={go} icon="home" label="总览" badge={counts.badge || undefined} badgeTone="red" />,
    inbox: <NavRow k="inbox" reg={reg} hover={setHovered} active={activeKey === "inbox"} to={{ name: "inbox" }} go={go} icon="inbox" label="收件箱" badge={inbox || undefined} badgeTone="red" />,
    messages: larkHome && <NavRow k="messages" reg={reg} hover={setHovered} active={activeKey === "messages"} to={{ name: "messages" }} go={go} icon="chat" label="消息" />,
    "workspace-board": <NavRow k="workspace-board" reg={reg} hover={setHovered} active={activeKey === "workspace-board"} to={{ name: "workspace-board" }} go={go} icon="layers" label="工作流看板" />,
    todos: todosSupported !== false && <NavRow k="todos" reg={reg} hover={setHovered} active={activeKey === "todos"} to={{ name: "todos" }} go={go} icon="todo" label="待办" badge={uncompletedTodosCount || undefined} />,
    routines: <NavRow k="routines" reg={reg} hover={setHovered} active={activeKey === "routines"} to={{ name: "routines" }} go={go} icon="clock" label="定时任务" />,
    kb: <NavRow k="kb" reg={reg} hover={setHovered} active={activeKey === "kb"} to={{ name: "kb" }} go={go} icon="book" label="知识库" />,
    machines: <NavRow k="machines" reg={reg} hover={setHovered} active={activeKey === "machines"} to={{ name: "machines" }} go={go} icon="machine" label="机器" hint={machines.length ? `${online}/${machines.length}` : undefined} />,
    settings: <NavRow k="settings" reg={reg} hover={setHovered} active={activeKey === "settings"} to={{ name: "settings" }} go={go} icon="gear" label="设置" />,
  };

  return (
    <aside className="flex h-full w-full flex-col bg-canvas">
      <div className="px-2.5 pt-2.5">
        <AccountRow conn={conn} online={online} total={machines.length} />
        <button type="button" onClick={onSearch} className="mb-1 flex h-8 w-full items-center gap-2 rounded-control bg-inset px-2.5 text-left shadow-hairline transition-colors hover:bg-hover">
          <Icon name="search" size={12} stroke={2} className="text-ink-3" />
          <span className="min-w-0 flex-1 truncate text-[12.5px] text-ink-3">搜索会话</span>
          <span className="hidden sm:inline-flex"><Kbd>⌘K</Kbd></span>
        </button>
      </div>

      <div ref={nav} onMouseLeave={() => setHovered(null)} className="relative min-h-0 flex-1 overflow-y-auto px-2.5 pb-3">
        <span
          aria-hidden
          className="pointer-events-none absolute inset-x-2.5 rounded-[7px] bg-hover"
          style={{ top: box?.top ?? 0, height: box?.height ?? 0, opacity: box ? 1 : 0, transition: `top 220ms ${EASE}, height 220ms ${EASE}, opacity 150ms ease` }}
        />
        <div className="flex flex-col gap-px pt-1">
          <PersonaRow reg={reg} hover={setHovered} active={activeKey === "persona"} go={go} main={mainConversation} />
          {NAV_PAGES.map((k) => (
            <Fragment key={k}>
              {/* the plugins' pages (docs/plugins.md「UI 插槽」 nav_page): one row each, right before 设置 */}
              {k === "settings" &&
                pluginPages.map((u) => {
                  const key = pluginNavKey(u.plugin, u.id);
                  return <NavRow key={key} k={key} reg={reg} hover={setHovered} active={activeKey === key} to={pageRoute(u.plugin, u.id)} go={go} icon={navIcon(u.icon)} label={u.title} badge={u.badge?.text || undefined} badgeTone={BADGE_TONE[toneOf(u.badge?.tone)]} title={u.plugin_name ? `${u.title} · ${u.plugin_name}` : u.title} />;
                })}
              {pages[k]}
            </Fragment>
          ))}
        </div>

        {assistant && (
          <Section title="Persona 对话" folded={jarvisFolded} onToggle={toggleJarvis} right={<SectionAdd label="新对话" to={{ name: "persona-new" }} go={go} />}>
            {convs.map((c) => (
              <SessionRow key={c.session_id} s={c} k={`j:${c.session_id}`} reg={reg} hover={setHovered} active={activeKey === `j:${c.session_id}`} to={{ name: "jarvis", sid: c.session_id }} go={go} showState={false} />
            ))}
            <NavRow k="history" reg={reg} hover={setHovered} active={activeKey === "history"} to={{ name: "history" }} go={go} icon="list" label="全部对话" hint={assistant.conversations.length > convs.length ? String(assistant.conversations.length) : undefined} />
          </Section>
        )}

        <PersonalAgents reg={reg} hover={setHovered} activeKey={activeKey} go={go} />

        <div className="mt-3 flex items-center gap-1 px-2">
          <span className="min-w-0 flex-1 text-[10.5px] font-medium tracking-[0.06em] text-ink-3 uppercase">Agents</span>
          <button type="button" aria-label={`Agent 分组：${groupingLabel}`} aria-haspopup="menu" aria-expanded={Boolean(groupingMenu.anchor)} onClick={groupingMenu.open} className="relative z-10 flex items-center gap-1 whitespace-nowrap rounded-control px-2 py-1 text-[11px] text-ink-3 hover:bg-hover hover:text-ink-2">
            {groupingLabel}
            <Icon name="chevron" size={10} stroke={2} />
          </button>
          <SectionAdd label="新建 Agent" onClick={onNewAgent} />
        </div>
        {groupingMenu.anchor && (
          <Menu anchor={groupingMenu.anchor} onClose={groupingMenu.close} align="right" header="Agent 分组" items={availableGroupings.map((g) => ({
            key: g.key, label: g.label, icon: g.key === "space" ? "folder" : g.key === "machine" ? "machine" : g.key === "todo" ? "todo" : "layers", checked: grouping === g.key,
            onSelect: () => { localStorage.setItem("jarvis.agentGrouping", g.key); setGrouping(g.key); setHovered(null); },
          }))} />
        )}
        <FilterBar selection={filter} counts={filterTotals} onChoose={choose} />

        {unreadShown.length > 0 && (
          <button type="button" onClick={() => setConfirmSeen(unreadShown)} className="relative z-10 mt-1 flex w-full items-center gap-2 rounded-[7px] px-2 py-1.5 text-left transition-[background-color,transform] duration-100 hover:bg-hover active:scale-[0.98]">
            <span className="flex size-3.5 shrink-0 items-center justify-center text-green"><Icon name="check" size={13} stroke={2.4} /></span>
            <span className="min-w-0 flex-1 truncate text-[13px] text-ink">全部标为已读</span>
            <span className="shrink-0 text-[11px] whitespace-nowrap text-ink-3 tabular-nums">{unreadShown.length} 个完成未看</span>
          </button>
        )}

        {filtered && shown.length === 0 && (
          <div className="mt-2 flex items-center gap-2 px-2 py-1.5 text-[12px] text-ink-3">
            <span className="min-w-0 flex-1 truncate">没有{AGENT_FILTERS.find((f) => f.key === filter)!.label}的 Agent</span>
            <button type="button" onClick={() => choose("all")} className="relative z-10 shrink-0 whitespace-nowrap rounded-control px-1.5 py-0.5 text-[12px] font-medium text-accent-ink hover:bg-hover">看全部</button>
          </div>
        )}

        {pinnedAgents.length > 0 && (
          <Section title={<span className="flex items-center gap-1"><Icon name="pin" size={10} stroke={2.2} />置顶</span>} folded={pinnedFolded} onToggle={togglePinned} right={<SessionTally sessions={pinnedAgents} folded={pinnedFolded} />}>
            {pinnedAgents.map((s) => {
              const key = `s:${s.machine_id}/${s.session_id}`;
              const context = [s.space_name || baseName(s.cwd), machines.length > 1 ? machineWithHub(s.machine_id, machines) : ""].filter(Boolean).join(" · ");
              return <SessionRow key={key} s={s} k={key} reg={reg} hover={setHovered} active={activeKey === key} to={{ name: "session", mid: s.machine_id, sid: s.session_id }} go={go} hint={context} onMenu={onRowMenu} />;
            })}
          </Section>
        )}

        {launches.length > 0 && <Section title="正在启动" folded={launchesFolded} onToggle={toggleLaunches} right={<span className="text-[10.5px] text-ink-3 tabular-nums">{launches.length}</span>}>
          {launches.map((launch) => <NavRow key={launch.id} k={`s:${launch.machineId}/${launch.id}`} reg={reg} hover={setHovered} active={activeKey === `s:${launch.machineId}/${launch.id}`} to={{ name: "session", mid: launch.machineId, sid: launch.id }} go={go} icon={launch.phase === "failed" ? "retry" : "agent"} label={launch.text || baseName(launch.cwd) || "新 Agent"} hint={launch.phase === "failed" ? "启动失败" : "后台启动中"} />)}
        </Section>}

        {grouping === "space" ? <>
        {active.map((sp) => (
          <SpaceSection key={sp.key} sp={sp} machineName={machines.length > 1 ? machineWithHub(sp.machineId, machines) : undefined} reg={reg} hover={setHovered} activeKey={activeKey} go={go} pinned={isSpacePinned(sp.machineId, sp.name, pins)} muted={isSpaceMuted(sp, mutes)} onMenu={onSpaceMenu} onRowMenu={onRowMenu} onSessionMenu={(s, el) => setSessionContextMenu({ s, el })} onNavigate={onNavigate} />
        ))}

        {idle.length > 0 && (
          <Section title={`空闲的空间 ${idle.length}`} folded={idleFolded} onToggle={toggleIdle}>
            {idle.flatMap((sp) =>
              sp.sessions.map((s) => (
                <SessionRow key={s.session_id} s={s} k={`s:${s.machine_id}/${s.session_id}`} reg={reg} hover={setHovered} active={activeKey === `s:${s.machine_id}/${s.session_id}`} to={{ name: "session", mid: s.machine_id, sid: s.session_id }} go={go} hint={sp.sessions.length > 1 ? `${sp.name} › ${tabLabel(s)}` : sp.name} onMenu={onRowMenu} onContextMenu={(el) => setSessionContextMenu({ s, el })} />
              )),
            )}
          </Section>
        )}

        {loose.length > 0 && <LooseSection sessions={loose} reg={reg} hover={setHovered} activeKey={activeKey} go={go} onRowMenu={onRowMenu} onSessionMenu={(s, el) => setSessionContextMenu({ s, el })} />}

        </> : grouping === "repo" ? repoTree.map((tree) => (
          <RepoSection key={tree.key} tree={tree} machines={machines} reg={reg} hover={setHovered} activeKey={activeKey} go={go} onRowMenu={onRowMenu} onSessionMenu={(s, el) => setSessionContextMenu({ s, el })} />
        )) : groups.map((group) => (
          <AgentSection key={group.key} group={group} machines={machines} byMachine={grouping === "machine"} byTodo={grouping === "todo"} reg={reg} hover={setHovered} activeKey={activeKey} go={go} onRowMenu={onRowMenu} onSessionMenu={(s, el) => setSessionContextMenu({ s, el })} onNavigate={onNavigate} />
        ))}

        {recent.length > 0 && (
          <Section title="最近（未运行）" folded={recentFolded} onToggle={toggleRecent} right={<span className="text-[10.5px] text-ink-3 tabular-nums">{recent.length}</span>}>
            {(showAllRecent ? recent : recent.slice(0, 8)).map((s) => (
              <SessionRow key={s.session_id} s={s} k={`s:${s.machine_id}/${s.session_id}`} reg={reg} hover={setHovered} active={activeKey === `s:${s.machine_id}/${s.session_id}`} to={{ name: "session", mid: s.machine_id, sid: s.session_id }} go={go} onMenu={onRowMenu} onContextMenu={(el) => setSessionContextMenu({ s, el })} />
            ))}
            {recent.length > 8 && (
              <button type="button" onClick={() => setShowAllRecent((x) => !x)} className="relative z-10 w-full rounded-[7px] px-2 py-1 text-left text-[12px] text-ink-3 hover:text-ink-2">
                {showAllRecent ? "收起" : `再显示 ${recent.length - 8} 个`}
              </button>
            )}
          </Section>
        )}
      </div>
      {rowMenu && <AgentRowMenu s={rowMenu.s} anchor={rowMenu.anchor} onClose={() => setRowMenu(null)} onRename={setRenaming} onDelete={setDeleting} />}
      {spaceMenu && (
        <SpaceMenu
          sp={spaceMenu.sp}
          anchor={spaceMenu.anchor}
          onClose={() => setSpaceMenu(null)}
          onRename={setRenamingSpace}
          onMarkSeen={setConfirmSeen}
          onLinkTodo={(sp) => setLinkTargetSpace({ machineId: sp.machineId, space: sp.name })}
        />
      )}
      {renaming && <RenameDialog open session={renaming} onClose={() => setRenaming(null)} />}
      {renamingSpace && <RenameSpaceDialog open session={renamingSpace} onClose={() => setRenamingSpace(null)} />}
      {deleting && <DeleteSessionDialog open session={deleting} machineName={machineWithHub(deleting.machine_id, machines)} onClose={() => setDeleting(null)} />}
      <MarkSeenDialog list={confirmSeen} onClose={() => setConfirmSeen(null)} onDone={() => setKept(new Set())} />

      {sessionContextMenu && (
        <Menu
          anchor={sessionContextMenu.el}
          onClose={() => setSessionContextMenu(null)}
          align="left"
          items={[
            ...(sessionContextMenu.s.todo
              ? [
                  {
                    key: "unlink-todo",
                    label: "解除关联",
                    icon: "x" as const,
                    onSelect: async () => {
                      try {
                        await unlinkAgentFromTodo(sessionContextMenu.s.todo!.id, sessionContextMenu.s.machine_id, sessionContextMenu.s.session_id);
                        await refreshTodos();
                        await refresh();
                        toast("已解除待办关联", "ok");
                      } catch (e) {
                        toast(`解除关联失败：${errorText(e)}`, "error");
                      }
                    },
                  },
                  {
                    key: "relink-todo",
                    label: "关联到待办…",
                    icon: "todo" as const,
                    onSelect: () => setLinkTargetSession(sessionContextMenu.s),
                  },
                ]
              : [
                  {
                    key: "link-todo",
                    label: "关联到待办…",
                    icon: "todo" as const,
                    onSelect: () => setLinkTargetSession(sessionContextMenu.s),
                  },
                ]),
            ...(sessionDeletable(sessionContextMenu.s) ? [{ key: "delete", label: "删除对话…", icon: "trash" as const, danger: true, onSelect: () => setDeleting(sessionContextMenu.s) }] : []),
          ]}
        />
      )}

      <LinkTodoDialog
        open={Boolean(linkTargetSession)}
        session={linkTargetSession}
        onClose={() => setLinkTargetSession(undefined)}
      />

      <LinkTodoDialog
        open={Boolean(linkTargetSpace)}
        space={linkTargetSpace}
        onClose={() => setLinkTargetSpace(undefined)}
      />
    </aside>
  );
}

/** 全部 / 需要你 / 未读 / 工作中 with their counts (iOS QuickFilterBar): 全部 and the states that have agents now; the
 * chosen one stays while it empties, so it can be left. Hidden when there is nothing to pick. */
function FilterBar({ selection, counts, onChoose }: { selection: AgentFilter; counts: FilterCounts; onChoose: (f: AgentFilter) => void }) {
  const keys = shownFilters(selection, counts);
  if (keys.length < 2) return null;
  return (
    <div role="radiogroup" aria-label="快速筛选" className="mt-1.5 flex flex-wrap gap-0.5 px-1">
      {keys.map((k) => {
        const f = AGENT_FILTERS.find((x) => x.key === k)!;
        const on = k === selection;
        const n = k === "all" ? undefined : counts[k];
        return (
          <button
            key={k}
            type="button"
            role="radio"
            aria-checked={on}
            aria-label={n === undefined ? f.label : `${f.label} ${n}`}
            onClick={() => onChoose(k)}
            className={cx(
              "relative z-10 flex h-6 items-center gap-1 whitespace-nowrap rounded-full px-[7px] text-[11.5px] transition-[background-color,color,box-shadow] duration-150",
              on ? "bg-surface font-medium text-ink shadow-btn" : "text-ink-2 hover:bg-hover hover:text-ink",
            )}
          >
            {f.state && <StatusDot state={f.state} size={6} />}
            {f.label}
            {n !== undefined && <span className={cx("tabular-nums", on ? "text-ink-2" : "text-ink-3")}>{n}</span>}
          </button>
        );
      })}
    </div>
  );
}

function AccountRow({ conn, online, total }: { conn: string; online: number; total: number }) {
  const menu = useMenu();
  const theme = useTheme();
  const otherHubs = hubMenuItems(useHubs());
  const themes: { k: Theme; label: string; icon: IconName }[] = [
    { k: "system", label: "跟随系统", icon: "monitor" },
    { k: "light", label: "浅色", icon: "sun" },
    { k: "dark", label: "深色", icon: "moon" },
  ];
  const logout = async () => {
    const id = localStorage.getItem("jarvis.tokenId");
    if (id) await api(`/auth/tokens/${encodeURIComponent(id)}`, { method: "DELETE" }).catch(() => {});
    localStorage.removeItem("jarvis.tokenId");
    setToken("");
    reset();
    location.href = "/";
  };
  return (
    <>
      <button type="button" onClick={menu.open} className="mb-2 flex w-full items-center gap-2.5 rounded-control p-1.5 text-left transition-[background-color,transform] duration-100 hover:bg-hover active:scale-[0.98]">
        <AppMark size={32} radius={8} className="shadow-hairline" />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[13px] leading-tight font-medium text-ink">Persona</span>
          <span className="flex items-center gap-1.5 truncate text-[11px] leading-tight text-ink-3">
            <span className={cx("size-1.5 rounded-full", conn === "online" ? "bg-green" : conn === "connecting" ? "bg-orange" : "bg-red")} style={conn === "connecting" ? { animation: "breathe 1.4s ease-in-out infinite" } : undefined} />
            {conn === "online" ? `${online} / ${total} 台电脑在线` : conn === "connecting" ? "连接中…" : "连不上 hub"}
          </span>
        </span>
        <Icon name="chevron" size={12} stroke={2} className="text-ink-3" />
      </button>
      {menu.anchor && (
        <Menu
          anchor={menu.anchor}
          onClose={menu.close}
          width={220}
          header="外观"
          items={[
            ...themes.map((t) => ({ key: t.k, label: t.label, icon: t.icon, checked: theme === t.k, onSelect: () => setTheme(t.k) })),
            // the other hubs in this browser's list (#1014); none, and the menu is as before
            ...otherHubs,
            { key: "settings", label: "设置", icon: "gear", divider: otherHubs.length > 0, onSelect: () => navigate({ name: "settings" }) },
            { key: "logout", label: "断开这个浏览器", icon: "logout", danger: true, onSelect: () => void logout() },
          ]}
        />
      )}
    </>
  );
}

// Every group in the sidebar is one of these: its title folds it, and the fold is kept in this browser (useFolded).
function Section({ title, children, folded, onToggle, right }: { title: React.ReactNode; children: React.ReactNode; folded: boolean; onToggle: () => void; right?: React.ReactNode }) {
  return (
    <div className="mt-3">
      <div className="group/sec flex items-center gap-1 px-2 pb-1">
        <button type="button" aria-expanded={!folded} onClick={onToggle} className="relative z-10 flex min-w-0 flex-1 items-center gap-1 whitespace-nowrap text-left text-[10.5px] font-medium tracking-[0.06em] text-ink-3 uppercase hover:text-ink-2">
          <span className="min-w-0 truncate">{title}</span>
          <Icon name="chevron" size={10} stroke={2.4} className="shrink-0 opacity-0 transition-[opacity,transform] duration-200 group-hover/sec:opacity-100 [@media(hover:none)]:opacity-100" style={{ transform: folded ? "rotate(-90deg)" : "none" }} />
        </button>
        {right}
      </div>
      <Collapse open={!folded}>
        <div className="flex flex-col gap-px" inert={folded || undefined}>{children}</div>
      </Collapse>
    </div>
  );
}

function AgentSection({ group, machines, byMachine, byTodo, reg, hover, activeKey, go, onRowMenu, onSessionMenu, onNavigate }: { group: AgentGroup; machines: Machine[]; byMachine: boolean; byTodo?: boolean; reg: RegFn; hover: (k: string | null) => void; activeKey: string; go: GoFn; onRowMenu: RowMenuFn; onSessionMenu?: (s: Session, el: HTMLElement) => void; onNavigate?: () => void }) {
  const [folded, toggle] = useFolded(group.key, group.folded);
  const [showIdle, setShowIdle] = useState(false);
  const idle = byMachine ? group.sessions.filter((s) => isQuiet(s) && activeKey !== `s:${s.machine_id}/${s.session_id}`) : [];
  const idleKeys = new Set(idle.map((s) => `${s.machine_id}/${s.session_id}`));
  const visible = group.sessions.filter((s) => !idleKeys.has(`${s.machine_id}/${s.session_id}`));
  const row = (s: Session) => {
    const key = `s:${s.machine_id}/${s.session_id}`;
    const context = [s.space_name || baseName(s.cwd), !byMachine && machines.length > 1 ? machineWithHub(s.machine_id, machines) : ""].filter(Boolean).join(" · ");
    return <SessionRow key={key} s={s} k={key} reg={reg} hover={hover} active={activeKey === key} to={{ name: "session", mid: s.machine_id, sid: s.session_id }} go={go} hint={context} showTodoTag={!byTodo} onMenu={onRowMenu} onContextMenu={(el) => onSessionMenu?.(s, el)} />;
  };

  const statusInfo = group.todoStatus ? TODO_STATUS_INFO[group.todoStatus as TodoStatus] : undefined;
  const statusTone = statusInfo?.tone === "red" ? "text-red" : statusInfo?.tone === "green" ? "text-green" : statusInfo?.tone === "amber" ? "text-orange" : "text-ink-3";

  const titleNode = group.todoId ? (
    <span className="flex min-w-0 items-center gap-1.5">
      <Icon name="todo" size={12} stroke={2} className="shrink-0 text-ink-3" />
      <span
        onClick={(e) => {
          e.stopPropagation();
          openTodoFromTag(group.todoId!, navigate, onNavigate);
        }}
        className="truncate normal-case tracking-normal hover:underline hover:text-ink cursor-pointer"
      >
        {group.name}
      </span>
    </span>
  ) : (
    <span className="flex min-w-0 items-center gap-1.5">
      {group.state && <span aria-hidden><StatusDot state={group.state} size={6} /></span>}
      <span className="truncate">{group.name}</span>
      {group.hub && <span className="shrink-0 truncate normal-case tracking-normal font-normal">{group.hub}</span>}
    </span>
  );

  const rightNode = group.todoStatus ? (
    <span className={cx("text-[11px] font-semibold tracking-normal normal-case", statusTone)}>
      {statusInfo?.label}
    </span>
  ) : (
    <span className="text-[10.5px] text-ink-3 tabular-nums">{group.sessions.length}</span>
  );

  return (
    <Section title={titleNode} folded={folded} onToggle={toggle} right={rightNode}>
      {visible.map(row)}
      {idle.length > 0 && <>
        <button type="button" aria-expanded={showIdle} onClick={() => setShowIdle((v) => !v)} className="relative z-10 flex w-full items-center gap-1.5 whitespace-nowrap rounded-control px-2 py-1.5 text-left text-[11px] text-ink-3 hover:bg-hover hover:text-ink-2">
          <Icon name="chevron" size={10} style={{ transform: showIdle ? "none" : "rotate(-90deg)" }} />
          <span>空闲 {idle.length}</span>
        </button>
        <Collapse open={showIdle}><div inert={!showIdle || undefined}>{idle.map(row)}</div></Collapse>
      </>}
    </Section>
  );
}

/** One repository on one machine (按仓库): its working trees under it, the main checkout marked and first. */
function RepoSection({ tree, machines, reg, hover, activeKey, go, onRowMenu, onSessionMenu }: { tree: RepoTree; machines: Machine[]; reg: RegFn; hover: (k: string | null) => void; activeKey: string; go: GoFn; onRowMenu: RowMenuFn; onSessionMenu?: (s: Session, el: HTMLElement) => void }) {
  const [folded, toggle] = useFolded(tree.key, false);
  const row = (s: Session, hint: string) => {
    const key = `s:${s.machine_id}/${s.session_id}`;
    return <SessionRow key={key} s={s} k={key} reg={reg} hover={hover} active={activeKey === key} to={{ name: "session", mid: s.machine_id, sid: s.session_id }} go={go} hint={hint} onMenu={onRowMenu} onContextMenu={(el) => onSessionMenu?.(s, el)} />;
  };
  const machine = machines.length > 1 ? machineWithHub(tree.machineId, machines) : "";
  // A repository with only its main checkout needs no working-tree level: its agents sit right under the repository.
  const flat = tree.worktrees.length === 1 && tree.worktrees[0]!.main;
  return (
    <Section
      title={<span className="flex min-w-0 items-center gap-1.5"><Icon name="folder" size={12} stroke={2} className="shrink-0 text-ink-3" /><span className="truncate">{tree.name}</span>{machine && <span className="shrink-0 truncate font-normal normal-case tracking-normal">{machine}</span>}</span>}
      folded={folded}
      onToggle={toggle}
      right={<span className="text-[10.5px] text-ink-3 tabular-nums">{tree.count}</span>}
    >
      {flat ? tree.worktrees[0]!.sessions.map((s) => row(s, tree.name)) : tree.worktrees.map((w) => <RepoWorktreeRows key={w.key} w={w} repo={tree.name} row={row} />)}
    </Section>
  );
}

/** One working tree's agents under its own folding row: the main checkout wears a home mark, and a tree with nothing
 * running says so. */
function RepoWorktreeRows({ w, repo, row }: { w: RepoWorktree; repo: string; row: (s: Session, hint: string) => React.ReactNode }) {
  const [folded, toggle] = useFolded(w.key, w.sessions.length === 0);
  const running = w.sessions.filter((s) => !isQuiet(s)).length;
  return (
    <div className="mt-px">
      <button type="button" aria-expanded={!folded} onClick={toggle} className="relative z-10 flex w-full min-w-0 items-center gap-1.5 whitespace-nowrap rounded-control py-1 pl-3 pr-2 text-left text-[11.5px] text-ink-2 hover:bg-hover">
        <Icon name="chevron" size={9} stroke={2.4} className="shrink-0 opacity-60 transition-transform" style={{ transform: folded ? "rotate(-90deg)" : "none" }} />
        {w.main && <Icon name="home" size={11} stroke={2} className="shrink-0 text-ink-3" />}
        <span className="min-w-0 truncate">{w.name}</span>
        <span className="ml-auto shrink-0 text-[10.5px] text-ink-3 tabular-nums">{running > 0 ? `${w.sessions.length} 个智能体` : "空闲"}</span>
      </button>
      <Collapse open={!folded}>
        <div className="flex flex-col gap-px pl-2" inert={folded || undefined}>{w.sessions.map((s) => row(s, `${repo} › ${w.name}`))}</div>
      </Collapse>
    </div>
  );
}

function SpaceSection({ sp, machineName, reg, hover, activeKey, go, pinned, muted, onMenu, onRowMenu, onSessionMenu, onNavigate }: { sp: Space; machineName?: string; reg: RegFn; hover: (k: string | null) => void; activeKey: string; go: GoFn; pinned: boolean; muted: boolean; onMenu: (sp: Space, anchor: HTMLElement) => void; onRowMenu: RowMenuFn; onSessionMenu?: (s: Session, el: HTMLElement) => void; onNavigate?: () => void }) {
  const allIdle = sp.sessions.every(isQuiet);
  const [folded, toggle] = useFolded(`space:${sp.key}`, allIdle && sp.sessions.length > 3);

  const todos = useStore((st) => st.todos);
  const todosSupported = useStore((st) => st.todosSupported);
  const todosLoaded = useStore((st) => st.todosLoaded);
  const spacesSupported = useStore((st) => st.spacesSupported);
  const supportSpaces = todosLoaded && todosSupported !== false && spacesSupported !== false;
  const linkedTodo = supportSpaces ? findTodoForSpace(todos, sp.machineId, sp.name) : undefined;

  return (
    <Section
      folded={folded}
      onToggle={toggle}
      title={
        <span className="flex items-center gap-1.5">
          <span className="truncate normal-case tracking-normal text-[11.5px] text-ink-2">{sp.name}</span>
          {pinned && <span title="已置顶" className="shrink-0 text-accent"><Icon name="pin" size={10} stroke={2.2} /><span className="sr-only">已置顶</span></span>}
          {muted && <span title="已屏蔽通知" className="shrink-0"><Icon name="bellOff" size={10} stroke={2.2} /><span className="sr-only">已屏蔽通知</span></span>}
          {machineName && <span className="truncate normal-case tracking-normal text-[11px] font-normal text-ink-3">{machineName}</span>}
        </span>
      }
      right={
        <span className="flex items-center gap-1">
          {linkedTodo && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                openTodoFromTag(linkedTodo.id, navigate, onNavigate);
              }}
              className="relative z-10 flex shrink-0 items-center justify-center rounded bg-hover px-1 py-0.5 text-ink-3 hover:bg-hover-2 hover:text-ink transition-colors cursor-pointer"
              title={`待办：${linkedTodo.title}`}
              aria-label={`待办：${linkedTodo.title}`}
            >
              <Icon name="todo" size={10} stroke={2} />
            </button>
          )}
          <SessionTally sessions={sp.sessions} folded={folded} />
          <button
            type="button"
            aria-label={`空间 ${sp.name} 的操作`}
            aria-haspopup="menu"
            title="空间的操作"
            onClick={(e) => onMenu(sp, e.currentTarget)}
            className="relative z-10 -my-1 flex size-5 items-center justify-center rounded-[5px] text-ink-3 opacity-0 transition-opacity duration-150 group-hover/sec:opacity-100 hover:bg-hover-2 hover:text-ink focus-visible:opacity-100 [@media(hover:none)]:opacity-100"
          >
            <Icon name="more" size={12} />
          </button>
        </span>
      }
    >
      {sp.sessions.map((s) => (
        <SessionRow key={s.session_id} s={s} k={`s:${s.machine_id}/${s.session_id}`} reg={reg} hover={hover} active={activeKey === `s:${s.machine_id}/${s.session_id}`} to={{ name: "session", mid: s.machine_id, sid: s.session_id }} go={go} tab showTodoTag onMenu={onRowMenu} onContextMenu={(el) => onSessionMenu?.(s, el)} />
      ))}
    </Section>
  );
}

// Agents outside any space (Codex sessions and the like): folds like a space, folded at first when it is long and
// nothing in it wants a look. The app lists them as a space of their machine.
function LooseSection({ sessions, reg, hover, activeKey, go, onRowMenu, onSessionMenu }: { sessions: Session[]; reg: RegFn; hover: (k: string | null) => void; activeKey: string; go: GoFn; onRowMenu: RowMenuFn; onSessionMenu: (s: Session, el: HTMLElement) => void }) {
  const [folded, toggle] = useFolded("loose", sessions.every(isQuiet) && sessions.length > 3);
  return (
    <Section title="其他 Agent" folded={folded} onToggle={toggle} right={<SessionTally sessions={sessions} folded={folded} />}>
      {sessions.map((s) => (
        <SessionRow key={s.session_id} s={s} k={`s:${s.machine_id}/${s.session_id}`} reg={reg} hover={hover} active={activeKey === `s:${s.machine_id}/${s.session_id}`} to={{ name: "session", mid: s.machine_id, sid: s.session_id }} go={go} onMenu={onRowMenu} onContextMenu={(el) => onSessionMenu(s, el)} />
      ))}
    </Section>
  );
}

// A group's count; folded, the states that want a look instead, so a folded group doesn't hide them.
function SessionTally({ sessions, folded }: { sessions: Session[]; folded: boolean }) {
  const states = sessions.map(stateOf);
  const dots = (["needs_you", "unread", "working"] as const).filter((s) => states.includes(s));
  if (folded && dots.length)
    return (
      <span className="flex items-center gap-1">
        {dots.map((d) => (
          <StatusDot key={d} state={d} size={6} />
        ))}
      </span>
    );
  return <span className="text-[10.5px] text-ink-3 tabular-nums">{sessions.length}</span>;
}

type RegFn = (k: string) => (el: HTMLElement | null) => void;
type GoFn = (to: Route) => (e: React.MouseEvent) => void;
type RowMenuFn = (s: Session, anchor: HTMLElement) => void;

// Persona's main conversation: the first and strongest entry (its face, always in ink), with the conversation's state
// when it is working or wants you.
function PersonaRow({ reg, hover, active, go, main }: { reg: RegFn; hover: (k: string | null) => void; active: boolean; go: GoFn; main?: Session }) {
  const to: Route = { name: "jarvis" };
  const st = main ? stateOf(main) : undefined;
  const pending = main?.pending_interactions ?? 0;
  return (
    <a
      ref={reg("persona")}
      href={href(to)}
      onClick={go(to)}
      onMouseEnter={() => hover("persona")}
      onFocus={() => hover("persona")}
      onBlur={() => hover(null)}
      aria-current={active ? "page" : undefined}
      title="Persona 的主对话"
      className="relative z-10 mb-1 flex w-full items-center gap-2 rounded-[7px] px-2 py-1.5 transition-transform duration-150 active:scale-[0.98]"
    >
      <PersonaAvatar
        size={18}
        fallback={
          <span className="flex size-[18px] shrink-0 items-center justify-center rounded-[5px] bg-ink text-surface">
            <Icon name="spark" size={11} stroke={2} />
          </span>
        }
      />
      <span className="min-w-0 flex-1 truncate text-[13.5px] font-semibold text-ink">Persona</span>
      {pending > 0 ? (
        <span className="flex h-4.5 min-w-4.5 items-center justify-center rounded-full bg-red-tint px-1 text-[10.5px] font-semibold text-red tabular-nums">{pending}</span>
      ) : st === "working" || st === "needs_you" || st === "unread" ? (
        <StatusDot state={st} size={7} />
      ) : null}
    </a>
  );
}

// A section's「+」(a new conversation, a new agent): quiet, next to the section's title.
function SectionAdd({ label, to, go, onClick }: { label: string; to?: Route; go?: GoFn; onClick?: () => void }) {
  const cls = "relative z-10 flex size-5 shrink-0 items-center justify-center rounded-[5px] text-ink-3 hover:bg-hover hover:text-ink-2";
  const icon = <Icon name="plus" size={12} stroke={2} />;
  if (to && go) return <a href={href(to)} onClick={go(to)} title={label} aria-label={label} className={cls}>{icon}</a>;
  return <button type="button" onClick={onClick} title={label} aria-label={label} className={cls}>{icon}</button>;
}

const BADGE_CLASS = { red: "bg-red-tint text-red", orange: "bg-orange-tint text-orange", green: "bg-green-tint text-green", accent: "bg-accent-tint text-accent-ink" } as const;

function NavRow({ k, reg, hover, active, to, go, icon, label, badge, badgeTone, hint, title }: { k: string; reg: RegFn; hover: (k: string | null) => void; active: boolean; to: Route; go: GoFn; icon: IconName; label: string; badge?: number | string; badgeTone?: keyof typeof BADGE_CLASS; hint?: string; title?: string }) {
  return (
    <a
      ref={reg(k)}
      href={href(to)}
      title={title}
      onClick={go(to)}
      onMouseEnter={() => hover(k)}
      onFocus={() => hover(k)}
      onBlur={() => hover(null)}
      aria-current={active ? "page" : undefined}
      className="relative z-10 flex w-full items-center gap-2 rounded-[7px] px-2 py-1.5 transition-transform duration-150 active:scale-[0.98]"
    >
      <span className={active ? "text-ink" : "text-ink-3"}>
        <Icon name={icon} size={14} stroke={1.8} />
      </span>
      <span className={cx("min-w-0 flex-1 truncate text-[13px]", active ? "font-medium text-ink" : "text-ink-2")}>{label}</span>
      {hint && <span className="text-[11px] text-ink-3 tabular-nums">{hint}</span>}
      {badge !== undefined && (
        <span className={cx("flex h-4.5 min-w-4.5 shrink-0 items-center justify-center whitespace-nowrap rounded-full px-1 text-[10.5px] font-semibold tabular-nums", BADGE_CLASS[badgeTone ?? "accent"])} style={{ animation: `pop-in 250ms ${EASE} both` }} key={badge}>
          {badge}
        </span>
      )}
    </a>
  );
}

function SessionRow({ s, k, reg, hover, active, to, go, tab, label, hint, showState = true, showTodoTag, onMenu, onContextMenu }: { s: Session; k: string; reg: RegFn; hover: (k: string | null) => void; active: boolean; to: Route; go: GoFn; tab?: boolean; label?: string; hint?: string; showState?: boolean; showTodoTag?: boolean; onMenu?: RowMenuFn; onContextMenu?: (el: HTMLElement) => void }) {
  const st = stateOf(s);
  const t = [sourceSubtitle(s), hint ?? (tab ? tabLabel(s) : "")].filter(Boolean).join(" · ");
  const preview = sessionPreview(s);
  const row = useRef<HTMLAnchorElement | null>(null);
  const link = (
    <a
      ref={(el) => {
        row.current = el;
        reg(k)(el);
      }}
      href={href(to)}
      onClick={go(to)}
      onContextMenu={(e) => {
        // right click (or the menu key): the todo menu when the list gives one, else the row's menu
        if (onContextMenu) {
          e.preventDefault();
          onContextMenu(e.currentTarget);
        } else if (onMenu) {
          e.preventDefault();
          onMenu(s, e.currentTarget);
        }
      }}
      onMouseEnter={() => hover(k)}
      onFocus={() => hover(k)}
      onBlur={() => hover(null)}
      aria-current={active ? "page" : undefined}
      title={`${sessionTitle(s)}${sourceSubtitle(s) ? `\n${sourceSubtitle(s)}` : ""}${hint ? `\n${hint}` : ""}${s.todo ? `\n待办：${s.todo.title}` : ""}${preview ? `\n${preview}` : ""}`}
      className="relative z-10 flex w-full items-center gap-2 rounded-[7px] px-2 py-[5px] transition-transform duration-150 active:scale-[0.98]"
    >
      <span className="flex size-3.5 shrink-0 items-center justify-center">{showState ? <StatusDot state={st} size={7} /> : <Icon name="chat" size={12} className="text-ink-3" />}</span>
      <span className={cx("min-w-0 flex-1 truncate text-[13px]", active ? "font-medium text-ink" : st === "offline" ? "text-ink-3" : "text-ink-2", st === "unread" && !active && "font-medium text-ink")}>
        {label ?? sessionTitle(s)}
      </span>
      {showTodoTag && s.todo && (
        <span
          className="flex shrink-0 items-center justify-center rounded bg-hover px-1 py-0.5 text-ink-3 group-hover/row:invisible"
          title={`待办：${s.todo.title}`}
          aria-label={`待办：${s.todo.title}`}
        >
          <Icon name="todo" size={10} stroke={2} />
        </span>
      )}
      {/* the row's ⋯ takes the end on hover: what is there steps aside instead of showing half under it */}
      {t && <span className="max-w-[72px] shrink-0 truncate text-[11px] text-ink-3 group-hover/row:invisible">{t}</span>}
      {!t && (st === "offline" || !showState) && <span className="shrink-0 text-[11px] text-ink-3 group-hover/row:invisible">{ago(s.updated_at)}</span>}
      {(s.pending_interactions ?? 0) > 0 && <span className="flex h-4 min-w-4 shrink-0 items-center justify-center rounded-full bg-red px-1 text-[10px] font-semibold text-white tabular-nums group-hover/row:invisible">{s.pending_interactions}</span>}
    </a>
  );
  if (!onMenu) return link;
  // the ⋯ shows over the row's end on hover (a pointer); touch has the chat's ⋯ menu and the long press
  return (
    <div className="group/row relative">
      {link}
      <button
        type="button"
        aria-label="Agent 的操作"
        aria-haspopup="menu"
        title="更多"
        tabIndex={-1}
        onClick={() => row.current && onMenu(s, row.current)}
        className="absolute top-1/2 right-1 z-20 hidden size-6 -translate-y-1/2 items-center justify-center rounded-[6px] bg-hover text-ink-3 hover:bg-hover-2 hover:text-ink group-hover/row:flex"
      >
        <Icon name="more" size={14} />
      </button>
    </div>
  );
}

// 个人 Agent: Open Lark's personal agents with a view menu (分组 / 排序 / 显示), a search field, pins and custom
// sections — the prefs live on the hub so iOS sees the same pins.
type MenuPage = "root" | "group" | "sort" | "show";
function agentViewItems(page: MenuPage, setPage: (p: MenuPage) => void, p: AgentPrefs, providers: string[]): MenuItem[] {
  const v = viewOf(p);
  const back: MenuItem = { key: "back", label: "‹ 返回", keepOpen: true, onSelect: () => setPage("root") };
  if (page === "group")
    return [back, ...(Object.keys(GROUP_LABEL) as GroupBy[]).map((g, i) => ({ key: g, label: GROUP_LABEL[g], divider: i === 0, checked: v.group === g, onSelect: () => updateAgentPrefs((x) => setView(x, { group: g })) }))];
  if (page === "sort")
    return [back, ...(Object.keys(SORT_LABEL) as SortBy[]).map((s, i) => ({ key: s, label: SORT_LABEL[s], divider: i === 0, checked: v.sort === s, onSelect: () => updateAgentPrefs((x) => setView(x, { sort: s })) }))];
  if (page === "show")
    return [
      back,
      ...(Object.keys(SHOW_LABEL) as ShowMode[]).map((s, i) => ({ key: s, label: SHOW_LABEL[s], divider: i === 0, checked: v.show === s, keepOpen: true, onSelect: () => updateAgentPrefs((x) => setView(x, { show: s })) })),
      ...providers.map((pr, i) => ({ key: `p:${pr}`, label: providerLabel(pr), hint: i === 0 ? "来源" : undefined, divider: i === 0, checked: !v.providers.length || v.providers.includes(pr), keepOpen: true, onSelect: () => updateAgentPrefs((x) => (viewOf(x).providers.length ? toggleProvider(x, pr) : setView(x, { providers: providers.filter((y) => y !== pr) }))) })),
    ];
  const showHint = v.show !== "all" ? SHOW_LABEL[v.show] : v.providers.length ? `${v.providers.length} 个来源` : SHOW_LABEL.all;
  return [
    { key: "group", label: "分组方式", hint: GROUP_LABEL[v.group], submenu: true, onSelect: () => setPage("group") },
    { key: "sort", label: "排序方式", hint: SORT_LABEL[v.sort], submenu: true, onSelect: () => setPage("sort") },
    { key: "show", label: "显示", hint: showHint, submenu: true, onSelect: () => setPage("show") },
    {
      key: "section",
      label: "新建分组",
      icon: "plus",
      divider: true,
      onSelect: () => {
        const name = prompt("分组名称")?.trim();
        if (name) updateAgentPrefs((x) => addSection(x, name));
      },
    },
    { key: "reset", label: "重置为默认", divider: true, disabled: isDefaultView(p), onSelect: () => updateAgentPrefs(resetView) },
    { key: "all", label: "查看全部", onSelect: () => navigate({ name: "agents" }) },
  ];
}

// Row actions (context menu on web): pin, move to a custom section, remove a section.
function agentRowItems(s: AgentSession, p: AgentPrefs): MenuItem[] {
  const pinned = p.pins.includes(s.id);
  const cur = p.assign[s.id];
  return [
    { key: "pin", label: pinned ? "取消置顶" : "置顶", icon: "pin", onSelect: () => updateAgentPrefs((x) => togglePin(x, s.id)) },
    ...p.sections.map((sec, i) => ({ key: `sec:${sec.id}`, label: `移到「${sec.name}」`, divider: i === 0, checked: cur === sec.id, onSelect: () => updateAgentPrefs((x) => assignSection(x, s.id, cur === sec.id ? null : sec.id)) })),
    ...(cur ? [{ key: "unsec", label: "移出分组", onSelect: () => updateAgentPrefs((x) => assignSection(x, s.id, null)) }] : []),
  ];
}

function PersonalAgents({ reg, hover, activeKey, go }: { reg: RegFn; hover: (k: string | null) => void; activeKey: string; go: GoFn }) {
  const { sessions, loaded, error } = useAgentList();
  const prefs = useAgentPrefs();
  const [folded, toggle] = useFolded("personal-agents");
  const [q, setQ] = useState("");
  const [searching, setSearching] = useState(false);
  const [all, setAll] = useState<Record<string, boolean>>({});
  const menu = useMenu();
  const [page, setPage] = useState<MenuPage>("root");
  const [rowMenu, setRowMenu] = useState<{ s: AgentSession; el: HTMLElement } | null>(null);
  if (loaded && !sessions.length && !error) return null;
  const groups = arrangeSessions(sessions, prefs, q);
  const unread = totalUnread(sessions);
  const providers = [...new Set(sessions.map((s) => s.provider))];
  const filtered = !isDefaultView(prefs) || !!q;
  const sectionOf = (key: string) => (key.startsWith("sec:") ? key.slice(4) : "");
  return (
    <Section
      title="个人 Agent"
      folded={folded}
      onToggle={toggle}
      right={
        <>
          {unread ? <span className="flex h-4 min-w-4 items-center justify-center rounded-full bg-accent-tint px-1 text-[10px] font-semibold text-accent-ink tabular-nums">{unread}</span> : <span className="text-[10.5px] text-ink-3 tabular-nums">{sessions.length || ""}</span>}
          <button type="button" title="搜索个人 Agent" aria-label="搜索个人 Agent" onClick={() => setSearching((x) => !x || !!q)} className={cx("relative z-10 flex size-5 items-center justify-center rounded-[5px] text-ink-3 hover:bg-hover hover:text-ink-2", (searching || q) && "text-ink-2")}>
            <Icon name="search" size={12} />
          </button>
          <button
            type="button"
            title="筛选与排序"
            aria-label="筛选与排序"
            aria-haspopup="menu"
            onClick={(e) => {
              setPage("root");
              menu.open(e);
            }}
            className={cx("relative z-10 flex size-5 items-center justify-center rounded-[5px] hover:bg-hover hover:text-ink-2", filtered ? "text-accent" : "text-ink-3", menu.anchor && "bg-hover")}
          >
            <Icon name="filter" size={12} />
          </button>
          {menu.anchor && <Menu anchor={menu.anchor} onClose={menu.close} align="right" width={220} items={agentViewItems(page, setPage, prefs, providers)} />}
        </>
      }
    >
      {!loaded && <p className="px-2 py-1 text-[12px] text-ink-3">加载中…</p>}
      {error && <p className="px-2 py-1 text-[12px] text-red" title={error}>个人 Agent 加载失败</p>}
      {(searching || q) && (
        <input
          autoFocus
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              setQ("");
              setSearching(false);
            }
          }}
          placeholder="搜索个人 Agent"
          className="relative z-10 mx-1 mb-1 h-7 rounded-control bg-inset px-2 text-[12px] text-ink shadow-hairline outline-none placeholder:text-ink-3"
        />
      )}
      {loaded && !error && !groups.length && <p className="px-2 py-1 text-[12px] text-ink-3">没有匹配的会话</p>}
      {groups.map((g) => {
        const more = !q && !all[g.key] && g.key !== "pinned" && g.sessions.length > 5;
        const sec = sectionOf(g.key);
        return (
          <div key={g.key} className="flex flex-col gap-px">
            {g.label && (groups.length > 1 || g.key === "pinned" || sec) && (
              <div className="group/g flex items-center gap-1.5 px-2 pt-1.5 pb-0.5 text-[11px] text-ink-3">
                {g.key === "pinned" && <Icon name="pin" size={10} />}
                <span className="min-w-0 flex-1 truncate">{g.label}</span>
                {g.unread > 0 && <span className="tabular-nums text-accent-ink">{g.unread}</span>}
                {sec && (
                  <button type="button" title="删除分组" aria-label={`删除分组 ${g.label}`} onClick={() => confirm(`删除分组「${g.label}」？会话会回到原来的位置。`) && updateAgentPrefs((x) => removeSection(x, sec))} className="relative z-10 opacity-0 group-hover/g:opacity-100 hover:text-ink-2">
                    <Icon name="x" size={10} />
                  </button>
                )}
              </div>
            )}
            {(more ? g.sessions.slice(0, 5) : g.sessions).map((s) => (
              <AgentRow key={s.id} s={s} reg={reg} hover={hover} active={activeKey === `a:${s.id}`} go={go} pinned={prefs.pins.includes(s.id)} onMenu={(el) => setRowMenu({ s, el })} />
            ))}
            {g.sessions.length > 5 && !q && g.key !== "pinned" && (
              <button type="button" onClick={() => setAll((x) => ({ ...x, [g.key]: !x[g.key] }))} className="relative z-10 w-full rounded-[7px] px-2 py-1 text-left text-[12px] text-ink-3 hover:text-ink-2">
                {more ? `再显示 ${g.sessions.length - 5} 个` : "收起"}
              </button>
            )}
          </div>
        );
      })}
      {rowMenu && <Menu anchor={rowMenu.el} onClose={() => setRowMenu(null)} align="right" width={200} items={agentRowItems(rowMenu.s, prefs)} />}
    </Section>
  );
}

function AgentRow({ s, reg, hover, active, go, pinned, onMenu }: { s: AgentSession; reg: RegFn; hover: (k: string | null) => void; active: boolean; go: GoFn; pinned: boolean; onMenu: (el: HTMLElement) => void }) {
  const k = `a:${s.id}`;
  const to: Route = { name: "agents", id: s.id };
  const unread = s.unreadCount > 0;
  return (
    <div className="group/row relative" onContextMenu={(e) => {
      e.preventDefault();
      onMenu(e.currentTarget);
    }}>
      <a
        ref={reg(k)}
        href={href(to)}
        onClick={go(to)}
        onMouseEnter={() => hover(k)}
        onFocus={() => hover(k)}
        onBlur={() => hover(null)}
        aria-current={active ? "page" : undefined}
        title={`${s.title || "未命名会话"} · ${providerLabel(s.provider)}`}
        className="relative z-10 flex w-full items-center gap-2 rounded-[7px] px-2 py-[5px] transition-transform duration-150 active:scale-[0.98]"
      >
        <AgentAvatar s={s} size={16} />
        <span className={cx("min-w-0 flex-1 truncate text-[13px]", active || unread ? "font-medium text-ink" : "text-ink-2")}>{s.title || "未命名会话"}</span>
        <span className="flex shrink-0 items-center group-hover/row:invisible">
          {unread ? (
            <span className="flex h-4 min-w-4 items-center justify-center rounded-full bg-accent px-1 text-[10px] font-semibold text-white tabular-nums">{s.unreadCount}</span>
          ) : (
            s.rankTimeMs > 0 && <span className="text-[11px] text-ink-3">{ago(new Date(s.rankTimeMs).toISOString())}</span>
          )}
        </span>
      </a>
      <button
        type="button"
        title={pinned ? "取消置顶" : "置顶"}
        aria-label={pinned ? "取消置顶" : "置顶"}
        onClick={() => updateAgentPrefs((x) => togglePin(x, s.id))}
        className={cx("absolute top-1/2 right-1 z-20 flex size-5 -translate-y-1/2 items-center justify-center rounded-[5px] opacity-0 hover:bg-hover group-hover/row:opacity-100 focus-visible:opacity-100", pinned ? "text-accent" : "text-ink-3")}
      >
        <Icon name="pin" size={11} />
      </button>
    </div>
  );
}
