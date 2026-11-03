// 个人 Agent: one Open Lark personal agent session — its messages (older pages on demand), a send box with an
// idempotent clientId, marked read on open; re-pulled when the hub broadcasts {"type":"agents"}.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { AgentAvatar, type AvatarSession } from "./AgentAvatar";
import {
  blockView,
  fetchMessages,
  arrangeSessions,
  togglePin,
  updateAgentPrefs,
  useAgentPrefs,
  markRead,
  mergeMessages,
  onAgentsChanged,
  pendingOutgoing,
  providerLabel,
  refreshAgentSessions,
  sendMessage,
  setLocalRead,
  useAgentList,
  type AgentMessage,
  type Outgoing,
} from "../../lib/agents";
import { errorText } from "../../lib/api";
import { ago, clock, uuid } from "../../lib/format";
import { href, onLinkClick } from "../../lib/router";
import { Button, cx, EASE, IconButton, Loading, Spinner } from "../../ui/atoms";
import { Icon } from "../../ui/icons";
import { Markdown } from "../../ui/Markdown";

export function AgentsView({ id, onToggleSidebar }: { id?: string; onToggleSidebar: () => void }) {
  return id ? <AgentSessionView id={id} onToggleSidebar={onToggleSidebar} /> : <AgentList onToggleSidebar={onToggleSidebar} />;
}

function Header({ title, sub, avatar, onToggleSidebar }: { title: string; sub?: string; avatar?: AvatarSession; onToggleSidebar: () => void }) {
  return (
    <header className="flex h-14 shrink-0 items-center gap-2 border-b border-line px-3 sm:px-4">
      <IconButton icon="sidebar" label="侧边栏" onClick={onToggleSidebar} className="lg:hidden" />
      {avatar && <AgentAvatar s={avatar} size={28} />}
      <div className="min-w-0 flex-1">
        <h1 className="truncate text-[14px] font-semibold text-ink">{title}</h1>
        {sub && <p className="truncate text-[11.5px] text-ink-3">{sub}</p>}
      </div>
    </header>
  );
}

function AgentList({ onToggleSidebar }: { onToggleSidebar: () => void }) {
  const { sessions, loaded, error, hints } = useAgentList();
  const [q, setQ] = useState("");
  useEffect(() => void refreshAgentSessions(), []);
  const prefs = useAgentPrefs();
  const groups = arrangeSessions(sessions, prefs, q);
  return (
    <div className="flex h-full flex-col">
      <Header title="个人 Agent" sub="Open Lark 里配对的个人 Agent" onToggleSidebar={onToggleSidebar} />
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[760px] px-5 py-6 sm:px-8">
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="搜索会话" className="mb-4 h-9 w-full rounded-control bg-inset px-3 text-[13px] text-ink shadow-hairline outline-none placeholder:text-ink-3" />
          {!loaded && <Loading />}
          {error && <p className="text-[13px] text-red">{error}</p>}
          {loaded && !error && !groups.length && (q || !hints.length) && <p className="text-[13px] text-ink-3">{q ? "没有匹配的会话" : "还没有个人 Agent 会话"}</p>}
          {loaded && !error && !sessions.length && !q && hints.map((h) => <p key={h} className="mb-1 text-[13px] text-ink-3">{h}</p>)}
          {groups.map((g, i) => (
            <section key={g.key} className="mb-4 overflow-hidden rounded-card bg-surface shadow-card" style={{ animation: `fade-up 420ms ${EASE} ${i * 60}ms both` }}>
              <h2 className="flex items-center gap-2 px-4 pt-3 pb-1 text-[12px] font-medium text-ink-3">
                <span className="flex-1">{g.label || "全部"}</span>
                <span className="tabular-nums">{g.sessions.length}</span>
              </h2>
              {g.sessions.map((s) => (
                <a key={s.id} href={href({ name: "agents", id: s.id })} onClick={(e) => onLinkClick(e, { name: "agents", id: s.id })} className="flex items-center gap-2 px-4 py-2 hover:bg-hover">
                  <AgentAvatar s={s} size={22} />
                  <span className={cx("min-w-0 flex-1 truncate text-[13px]", s.unreadCount ? "font-medium text-ink" : "text-ink-2")}>{s.title || "未命名会话"}</span>
                  {s.unreadCount > 0 && <span className="rounded-full bg-accent px-1.5 text-[10.5px] font-semibold text-white tabular-nums">{s.unreadCount}</span>}
                  <span className="shrink-0 text-[11px] text-ink-3">{s.rankTimeMs ? ago(new Date(s.rankTimeMs).toISOString()) : ""}</span>
                  <button
                    type="button"
                    title={prefs.pins.includes(s.id) ? "取消置顶" : "置顶"}
                    aria-label={prefs.pins.includes(s.id) ? "取消置顶" : "置顶"}
                    onClick={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                      updateAgentPrefs((x) => togglePin(x, s.id));
                    }}
                    className={cx("flex size-6 shrink-0 items-center justify-center rounded-[6px] hover:bg-hover", prefs.pins.includes(s.id) ? "text-accent" : "text-ink-3")}
                  >
                    <Icon name="pin" size={12} />
                  </button>
                </a>
              ))}
            </section>
          ))}
        </div>
      </div>
    </div>
  );
}

function AgentSessionView({ id, onToggleSidebar }: { id: string; onToggleSidebar: () => void }) {
  const { sessions } = useAgentList();
  const fromList = sessions.find((s) => s.id === id);
  const [pageSession, setPageSession] = useState(fromList);
  const session = fromList ?? pageSession;
  const [messages, setMessages] = useState<AgentMessage[] | null>(null);
  const [cursor, setCursor] = useState<string | undefined>();
  const [hasMore, setHasMore] = useState(false);
  const [older, setOlder] = useState(false);
  const [error, setError] = useState("");
  const [out, setOut] = useState<Outgoing[]>([]);
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const keepFromBottom = useRef<number | null>(null);
  // the newest message id at the last /read: a read's own change event reloads with the same tail and must not read again
  const readTail = useRef<string | null>(null);

  const loadLatest = useCallback(
    async (first: boolean) => {
      try {
        const p = await fetchMessages(id);
        if (p.session) setPageSession(p.session);
        setMessages((cur) => (cur && !first ? mergeMessages(cur, p.messages) : p.messages));
        if (first) {
          setCursor(p.nextCursor);
          setHasMore(p.hasMore);
        }
        setError("");
        const tail = p.messages.at(-1)?.externalId ?? "";
        if (first || tail !== readTail.current) {
          readTail.current = tail;
          void markRead(id).then(() => setLocalRead(id)).catch(() => {});
        }
      } catch (e) {
        setError(errorText(e));
      }
    },
    [id],
  );

  useEffect(() => {
    void loadLatest(true);
    return onAgentsChanged((ids) => {
      if (!ids.length || ids.includes(id)) void loadLatest(false);
    });
  }, [id, loadLatest]);

  const loadOlder = async () => {
    if (!cursor || older) return;
    setOlder(true);
    try {
      const p = await fetchMessages(id, cursor);
      const el = scroller.current;
      keepFromBottom.current = el ? el.scrollHeight - el.scrollTop : null;
      setMessages((cur) => mergeMessages(p.messages, cur ?? []));
      setCursor(p.nextCursor);
      setHasMore(p.hasMore && Boolean(p.nextCursor));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setOlder(false);
    }
  };

  const shown = pendingOutgoing(out, messages ?? []);
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    if (keepFromBottom.current !== null) {
      el.scrollTop = el.scrollHeight - keepFromBottom.current;
      keepFromBottom.current = null;
    } else if (stick.current) el.scrollTop = el.scrollHeight;
  }, [messages, shown.length]);

  const deliver = async (o: Outgoing) => {
    setOut((xs) => [...xs.filter((x) => x.clientId !== o.clientId), { ...o, status: "sending", error: undefined }]);
    stick.current = true;
    try {
      const r = await sendMessage(id, o.clientId, o.text);
      const failed = r.outbox?.status === "failed";
      setOut((xs) => xs.map((x) => (x.clientId === o.clientId ? { ...x, status: failed ? "failed" : "sent", error: failed ? r.outbox.error || "发送失败" : undefined } : x)));
      void loadLatest(false);
    } catch (e) {
      setOut((xs) => xs.map((x) => (x.clientId === o.clientId ? { ...x, status: "failed", error: errorText(e) } : x)));
    }
  };

  const canSend = session?.canSend ?? false;
  return (
    <div className="flex h-full flex-col">
      <Header title={session?.title || "未命名会话"} sub={session ? providerLabel(session.provider) : undefined} avatar={session ?? undefined} onToggleSidebar={onToggleSidebar} />
      <div
        ref={scroller}
        onScroll={(e) => {
          const el = e.currentTarget;
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
        }}
        className="min-h-0 flex-1 overflow-y-auto"
      >
        <div className="mx-auto flex max-w-[760px] flex-col gap-3 px-5 py-6 sm:px-8">
          {hasMore && (
            <div className="flex justify-center">
              <Button tone="quiet" busy={older} onClick={() => void loadOlder()}>加载更早的消息</Button>
            </div>
          )}
          {!messages && !error && <Loading />}
          {error && <p className="text-[13px] text-red">{error}</p>}
          {messages && !messages.length && !shown.length && <p className="text-center text-[13px] text-ink-3">还没有消息</p>}
          {messages?.map((m) => <MessageRow key={m.externalId} m={m} />)}
          {shown.map((o) => (
            <div key={o.clientId} className="flex flex-col items-end gap-1">
              <div className={cx("max-w-[85%] rounded-[14px] bg-accent-tint px-3 py-2 text-[13.5px] whitespace-pre-wrap text-ink", o.status === "failed" && "ring-1 ring-red")}>{o.text}</div>
              <div className="flex items-center gap-2 text-[11px] text-ink-3">
                {o.status === "sending" && <><Spinner size={10} /> 发送中</>}
                {o.status === "sent" && "已发送"}
                {o.status === "failed" && (
                  <>
                    <span className="text-red">{o.error || "发送失败"}</span>
                    <button type="button" onClick={() => void deliver(o)} className="flex items-center gap-1 text-accent hover:underline">
                      <Icon name="retry" size={11} /> 重试
                    </button>
                    <button type="button" onClick={() => setOut((xs) => xs.filter((x) => x.clientId !== o.clientId))} className="hover:text-ink-2">丢弃</button>
                  </>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>
      <AgentComposer disabled={!canSend} reason={session ? "这个会话不能从 Persona 发消息" : "加载中…"} onSend={(text) => void deliver({ clientId: uuid(), text, at: Date.now(), status: "sending" })} />
    </div>
  );
}

function MessageRow({ m }: { m: AgentMessage }) {
  const mine = m.role === "user";
  return (
    <div className={cx("flex flex-col gap-1", mine ? "items-end" : "items-start")}>
      {m.blocks.map((b, i) => {
        const v = blockView(b);
        if (v.kind === "text")
          return mine ? (
            <div key={i} className="max-w-[85%] rounded-[14px] bg-accent-tint px-3 py-2 text-[13.5px] whitespace-pre-wrap text-ink">{v.text}</div>
          ) : (
            <div key={i} className="max-w-full min-w-0 text-[13.5px] text-ink"><Markdown text={v.text} /></div>
          );
        if (v.kind === "reaction")
          return (
            <span key={i} className="inline-flex items-center gap-1 rounded-full bg-inset px-2 py-0.5 text-[12px] text-ink-2 shadow-hairline" title="回应了你的消息">
              <span className="text-[15px] leading-none">{v.emoji}</span> 回应了
            </span>
          );
        if (v.kind === "tool")
          return (
            <details key={i} className="max-w-full rounded-control bg-inset px-2.5 py-1 text-[12px] text-ink-2 shadow-hairline">
              <summary className="flex cursor-pointer items-center gap-1.5 select-none"><Icon name="tool" size={11} /> {v.name}</summary>
              {v.detail ? <pre className="mt-1 max-h-60 overflow-auto text-[11px] whitespace-pre-wrap text-ink-3">{v.detail}</pre> : <p className="mt-1 text-[11px] text-ink-3">没有更多细节</p>}
            </details>
          );
        return (
          <pre key={i} className="max-w-full overflow-auto rounded-control bg-inset px-2.5 py-1.5 text-[11px] whitespace-pre-wrap text-ink-3 shadow-hairline">{v.json}</pre>
        );
      })}
      <span className="text-[10.5px] text-ink-3" title={new Date(m.createTimeMs).toLocaleString()}>
        {m.role !== "user" && m.role !== "assistant" ? `${m.role} · ` : ""}
        {clock(new Date(m.createTimeMs).toISOString())}
      </span>
    </div>
  );
}

function AgentComposer({ disabled, reason, onSend }: { disabled: boolean; reason: string; onSend: (text: string) => void }) {
  const [text, setText] = useState("");
  const submit = () => {
    const t = text.trim();
    if (!t || disabled) return;
    onSend(t);
    setText("");
  };
  return (
    <div className="shrink-0 border-t border-line px-3 py-3 sm:px-4">
      <div className="mx-auto flex max-w-[760px] items-end gap-2 rounded-card bg-surface p-2 shadow-card">
        <textarea
          value={text}
          disabled={disabled}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            }
          }}
          rows={Math.min(8, Math.max(1, text.split("\n").length))}
          placeholder={disabled ? reason : "发消息给这个 Agent（Enter 发送，Shift+Enter 换行）"}
          className="min-h-8 flex-1 resize-none bg-transparent px-1.5 py-1 text-[13.5px] text-ink outline-none placeholder:text-ink-3 disabled:cursor-not-allowed"
        />
        <IconButton icon="up" label="发送" disabled={disabled || !text.trim()} onClick={submit} />
      </div>
    </div>
  );
}
