#!/usr/bin/env python3
"""A fake Jarvis hub serving made-up data, for README / App Store screenshots. Nothing here is real.

    python3 scripts/mock/mock_hub.py            # listens on 127.0.0.1:18760 (PORT=… to change)

Pair the app with it: -pairURL "jarvis://pair?url=http%3A%2F%2F127.0.0.1%3A18760&token=mock" (any token works).
It serves machines, agents, conversations, interactions and the inbox, enough for the main screens; requests it
does not know are logged to stderr as MISSING. Timestamps are relative to when it starts. See docs/testing.md.
"""
import base64, unicodedata
import argparse, copy, hashlib, json, os, re, shutil, signal, socket, ssl, struct, subprocess, sys, tempfile, threading, time, uuid, zlib
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

PORT = int(os.environ.get("PORT", "18760"))
NOW = datetime.now(timezone.utc)
LOG = sys.stderr
# MOCK_HUB_ID keeps the identity across restarts, so a paired App stays paired when the switches change.
HUB_ID = os.environ.get("MOCK_HUB_ID") or str(uuid.uuid4())
TLS = {"port": 0, "fp": "", "server": None}
ENDPOINTS = []
CLIENTS = {}
FAULT_LOCK = threading.Lock()
LOST_RECEIPT = False


def features():
    # Match proto.Features, retaining the existing terminal fixture switches.
    return ["error_codes", "client_hello", "heartbeat", "app_ping", "client_msg_id", "send_refusals",
            "screen_dialog", "resumable_interactions", "secret_prompts", "request_id", "file_upload",
            "tls", "endpoints", "connectors", "lark_attachments", "file_stream", "file_thumb", "git_blob"] + (["terminal_stream"] if TERMINAL_STREAM else []) + (
                ["terminal_control", "terminal_scroll", "terminal_click"] if TERMINAL_CONTROL else []) + (
                ["assistant_compact", "assistant_main_new"] if os.environ.get("MOCK_MAIN_ACTIONS") == "1" else [])


def identity():
    return {"hub_id": HUB_ID, "tls_port": TLS["port"], "fp": TLS["fp"]}


# ---------- hub mesh (docs/plan-hub-mesh.md 2.6) ----------
# Optional: this mock as one hub of a mesh group, so a client can be tried against several fake hubs (two groups, one
# of them two hubs). With none of these set every answer is exactly what it was before.
#   MOCK_HUB_ID=hub-b                    a fixed hub_id (otherwise a random uuid each run)
#   MOCK_HUB_NAME=公司                    the mesh fields: hub_name in health / endpoints / hello, mesh in hello, and
#                                        hub_id / hub_name / machine_uid / route on every machine
#   MOCK_MESH_PEERS='[{"hub_id":"hub-c","name":"公司 2","endpoints":["http://127.0.0.1:18762"]}]'
#                                        the group's other hubs, after this one in mesh.hubs (missing fields: defaults)
#   MOCK_MACHINE_OWNER='{"macbook":"hub-c"}'   machines another hub of the group owns: its hub_id / hub_name,
#                                        route via peer, 1 hop (the hub_id must be one of the peers)
#   MOCK_MACHINE_NAMES='{"server":"工作服务器"}'   machines' display names (works without MOCK_HUB_NAME too)
#   MOCK_MACHINES_KEEP=server,macbook     only these machines, and only their sessions and interactions (works alone too)
# GET /mock/mesh: {hub_id, hub_name, peers, owners}; GET /mock/mesh?peers=<url-encoded JSON array> replaces the peers
# (the next WebSocket's hello carries them; machines owned by a hub no longer among them drop out).
def mesh_peers(raw, self_id):
    """The group's other hubs from a JSON array, each with every field of a mesh.hubs entry. ValueError otherwise."""
    peers = json.loads(raw)
    if not isinstance(peers, list):
        raise ValueError("peers 必须是 JSON 数组")
    out, seen = [], {self_id}
    for p in peers:
        hid = p.get("hub_id") if isinstance(p, dict) else None
        if not isinstance(hid, str) or not hid:
            raise ValueError("peers 的每一项都必须是带 hub_id 字符串的对象")
        if hid in seen:
            raise ValueError("peers 里的 hub_id 重复，或者和本 hub 相同：%s" % hid)
        seen.add(hid)
        entry = {"hub_id": hid, "name": hid, "online": True, "self": False, "endpoints": [], "tls_port": 0, "fp": ""}
        entry.update({k: v for k, v in p.items() if k != "self"})
        if not isinstance(entry["name"], str) or not isinstance(entry["online"], bool) or \
                not isinstance(entry["endpoints"], list) or not all(isinstance(e, str) for e in entry["endpoints"]):
            raise ValueError("peer %s 的字段类型不对：name 字符串、online 布尔、endpoints 字符串数组" % hid)
        out.append(entry)
    return out


def json_strings(raw, what):
    """A JSON object of strings to strings (MOCK_MACHINE_OWNER, MOCK_MACHINE_NAMES). ValueError otherwise."""
    obj = json.loads(raw)
    if not isinstance(obj, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in obj.items()):
        raise ValueError("%s 必须是字符串到字符串的 JSON 对象" % what)
    return obj


try:
    MESH = {"name": os.environ.get("MOCK_HUB_NAME", ""), "peers": mesh_peers(os.environ.get("MOCK_MESH_PEERS") or "[]", HUB_ID)}
    MESH["owners"] = json_strings(os.environ.get("MOCK_MACHINE_OWNER") or "{}", "MOCK_MACHINE_OWNER")
    _strays = sorted(set(MESH["owners"].values()) - {p["hub_id"] for p in MESH["peers"]})
    if _strays:
        raise ValueError("MOCK_MACHINE_OWNER 里的 hub_id 不在 MOCK_MESH_PEERS 里：%s" % ", ".join(_strays))
    MACHINE_NAMES = json_strings(os.environ.get("MOCK_MACHINE_NAMES") or "{}", "MOCK_MACHINE_NAMES")
except ValueError as _e:
    sys.exit("mock hub 配置错误：%s" % _e)
MACHINES_KEEP = {x.strip() for x in os.environ.get("MOCK_MACHINES_KEEP", "").split(",") if x.strip()} or None


def mesh_on():
    return bool(MESH["name"])


def hub_name_field():
    """hub_name for health, endpoints and the hello, in mesh mode only."""
    return {"hub_name": MESH["name"]} if mesh_on() else {}


def mesh_hello():
    """The hello's extra fields in mesh mode: hub_name, and the group's hubs with this one first."""
    if not mesh_on():
        return {}
    me = {"hub_id": HUB_ID, "name": MESH["name"], "online": True, "self": True,
          "endpoints": ["http://127.0.0.1:%d" % PORT], "tls_port": TLS["port"], "fp": TLS["fp"]}
    return {"hub_name": MESH["name"], "mesh": {"hubs": [me] + [dict(p) for p in MESH["peers"]]}}


def mesh_state():
    """GET /mock/mesh."""
    return {"hub_id": HUB_ID, "hub_name": MESH["name"] or None, "peers": MESH["peers"], "owners": MESH["owners"]}


def reshaped():
    """Whether any of the variables above changes what machines, sessions or interactions are served."""
    return mesh_on() or bool(MACHINE_NAMES) or MACHINES_KEEP is not None or bool(MESH["owners"])


def kept(mid):
    """Whether a machine (and its sessions and interactions) is served: MOCK_MACHINES_KEEP, and its owner still a peer."""
    owner = MESH["owners"].get(mid)
    return (MACHINES_KEEP is None or mid in MACHINES_KEEP) and (owner is None or any(p["hub_id"] == owner for p in MESH["peers"]))


def machine_uid(mid):
    # Derived from the machine id alone: two fake hubs that list the same machine id list the same computer.
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "jarvis-mock-machine:" + mid))


def mesh_machine(m):
    """The four mesh fields of a machine: who owns it, its stable uid and the route to it (rtt_ms only when online)."""
    uid = machine_uid(m["id"])
    owner = MESH["owners"].get(m["id"])
    if owner:
        peer = next((p for p in MESH["peers"] if p["hub_id"] == owner), {"name": owner})  # gone: /mock/mesh?peers=
        hub_id, name, route, rtt = owner, peer["name"], {"via": "peer", "hops": 1}, 20 + uuid.UUID(uid).int % 30
    else:
        via = m.get("kind") if m.get("kind") in ("local", "ssh", "tailcat", "link") else "ssh"
        rtt = 1 + uuid.UUID(uid).int % 3 if via == "local" else 6 + uuid.UUID(uid).int % 20
        hub_id, name, route = HUB_ID, MESH["name"], {"via": via, "hops": 0}
    if m.get("online"):
        route["rtt_ms"] = rtt
    return {"hub_id": hub_id, "hub_name": name, "machine_uid": uid, "route": route}


def out_machine(m):
    """One machine as the hub serves it (the fixture itself when nothing reshapes it)."""
    name = MACHINE_NAMES.get(m["id"])
    if name is None and not mesh_on():
        return m
    m = dict(m)
    if name is not None:
        m["name"] = name
    if mesh_on():
        m.update(mesh_machine(m))
    return m


def out_machines():
    """MACHINES as GET /api/v1/machines and the machines push serve them."""
    if not reshaped():
        return MACHINES
    return [out_machine(m) for m in MACHINES if kept(m["id"])]


def out_by_machine(rows):
    """Sessions or interactions of the machines served only (each row has machine_id)."""
    if not reshaped():
        return rows
    return [x for x in rows if kept(x.get("machine_id"))]


def endpoint(host, port, scheme, kind):
    return {"url": "%s://%s:%d" % (scheme, host, port), "kind": kind, "port": port,
            "scheme": scheme, "seen_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}


def tls_context(context=None):
    openssl = shutil.which("openssl")
    if not openssl:
        raise RuntimeError("启用 TLS 需要 openssl，未找到该命令")
    with tempfile.TemporaryDirectory(prefix="mock-hub-tls-") as directory:
        key, cert = os.path.join(directory, "key.pem"), os.path.join(directory, "cert.pem")
        subprocess.run([openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                        "-nodes", "-keyout", key, "-out", cert, "-days", "1", "-subj", "/CN=example.com"],
                       check=True, capture_output=True, timeout=15)
        os.chmod(key, 0o600)
        public = subprocess.run([openssl, "x509", "-in", cert, "-pubkey", "-noout"],
                                check=True, capture_output=True, timeout=15).stdout
        spki = subprocess.run([openssl, "pkey", "-pubin", "-outform", "DER"], input=public,
                              check=True, capture_output=True, timeout=15).stdout
        fp = base64.urlsafe_b64encode(hashlib.sha256(spki).digest()).decode().rstrip("=")
        context = context or ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
    return context, fp


def fault(name, enabled=True):
    """POST /mock/fault {"fault":"lost_receipt|endpoint_change|cert_mismatch","enabled":true}.

    Lost receipts affect the next successful API mutation. Other faults fire once per request.
    Certificate mismatch deliberately retains the advertised pin while changing the served key.
    """
    global LOST_RECEIPT
    with FAULT_LOCK:
        if name == "lost_receipt":
            LOST_RECEIPT = enabled
        elif name == "endpoint_change":
            if enabled:
                port = TLS["port"] or PORT
                scheme = "https" if TLS["port"] else "http"
                ENDPOINTS[:] = [endpoint("[2001:db8::%x]" % (uuid.uuid4().int & 0xffff or 1),
                                        port, scheme, "ipv6")] + [e for e in ENDPOINTS if e["kind"] != "ipv6"]
                event = {"type": "endpoints", "endpoints": list(ENDPOINTS)}
                clients = list(CLIENTS.values())
        elif name == "cert_mismatch":
            if enabled:
                if TLS["server"] is None:
                    raise ValueError("cert_mismatch 需要先启用 --tls-port")
                _, fp = tls_context(TLS["server"].socket.context)
                print("TLS 已更换证书，当前 fp=%s（保留原公告指纹）" % fp, flush=True)
        else:
            raise ValueError("未知故障：%s" % name)
    if name == "endpoint_change" and enabled:
        for client in clients:
            if "endpoints" in client["features"]:
                try: client["send"](event)
                except OSError: pass


def ago(minutes=0, hours=0, days=0):
    return (NOW - timedelta(minutes=minutes, hours=hours, days=days)).isoformat().replace("+00:00", "Z")


def later(minutes=0, hours=0):
    return (NOW + timedelta(minutes=minutes, hours=hours)).isoformat().replace("+00:00", "Z")


# ---------- machines ----------
MACHINES = [
    {"id": "server", "name": "服务器", "kind": "local", "icon": "server", "online": True, "hostname": "server",
     "os": "linux", "arch": "amd64", "home": "/home/me", "herdr_version": "0.9.5", "claude_version": "2.1.320", "last_seen": ago()},
    {"id": "macbook", "name": "MacBook", "kind": "ssh", "icon": "laptop", "ssh_host": "macbook", "online": True,
     "hostname": "MacBook", "os": "darwin", "arch": "arm64", "home": "/Users/me", "herdr_version": "0.9.5",
     "claude_version": "2.1.320", "last_seen": ago()},
    {"id": "studio", "name": "Mac Studio", "kind": "ssh", "icon": "desktop", "ssh_host": "studio", "online": True,
     "hostname": "Studio", "os": "darwin", "arch": "arm64", "home": "/Users/me", "herdr_version": "0.9.5",
     "claude_version": "2.1.320", "last_seen": ago()},
]
if os.environ.get("MOCK_NODE_MISMATCH"):  # a machine whose jarvisd is another build than the hub's
    MACHINES[2]["node_mismatch"] = True

# ---------- machine monitoring (docs/machines.md) ----------
# What each machine runs, and made-up but smooth 24-hour curves: the server is busy right now (CPU and memory
# high), the Mac Studio was away for two hours this morning (a gap), the NAS has been offline for three hours.
GB = 1 << 30
SYSTEMS = {
    "server": {"os": "linux", "distro": "ubuntu", "like": "debian", "name": "Ubuntu 24.04.1 LTS", "version": "24.04",
               "kernel": "6.8.0-48-generic", "arch": "amd64", "model": "Standard PC (Q35 + ICH9, 2009)",
               "cpu": "AMD EPYC 9354 32-Core Processor", "cores": 16, "memory": 64 * GB},
    "macbook": {"os": "darwin", "distro": "macos", "name": "macOS 26.1", "version": "26.1", "build": "25B78",
                "kernel": "Darwin 25.1.0", "arch": "arm64", "model": "MacBook Pro", "cpu": "Apple M4 Pro", "cores": 14,
                "memory": 48 * GB},
    "studio": {"os": "darwin", "distro": "macos", "name": "macOS 26.0.1", "version": "26.0.1", "build": "25A362",
               "kernel": "Darwin 25.0.0", "arch": "arm64", "model": "Mac Studio", "cpu": "Apple M2 Ultra", "cores": 24,
               "memory": 192 * GB},
    "nas": {"os": "linux", "distro": "debian", "name": "Debian GNU/Linux 12 (bookworm)", "version": "12",
            "kernel": "6.1.0-26-arm64", "arch": "arm64", "model": "Raspberry Pi 5 Model B Rev 1.0", "cpu": "", "cores": 4,
            "memory": 8 * GB},
}
if not os.environ.get("MOCK_MACHINES"):  # that mode has its own offline machine (MachinePagesTests counts them)
    MACHINES.append({"id": "nas", "name": "NAS", "kind": "ssh", "icon": "server", "ssh_host": "nas", "online": False,
                     "error": "ssh: connect to host nas port 22: Operation timed out", "hostname": "nas", "os": "linux",
                     "arch": "arm64", "home": "/home/me", "last_seen": ago(hours=3)})
# MOCK_LONG_OS=1: the server's OS has a long name, so its card's chips (OS, herdr, claude) do not fit on one line.
if os.environ.get("MOCK_LONG_OS"):
    SYSTEMS["server"]["name"] = "Example GNU/Linux 2 (codename)"
    MACHINES[0]["node_mismatch"] = True
for _m in MACHINES:
    _m["system"] = dict(SYSTEMS[_m["id"]], boot_time=int((NOW - timedelta(days=3, hours=4)).timestamp()))
# Machines added later (MOCK_MACHINES) have no system and never sent a sample.
T0 = int(NOW.timestamp())


def metrics_present(mid, t):
    """Whether the machine was sending at Unix time t."""
    if mid not in SYSTEMS:
        return False
    if mid == "studio" and T0 - 7 * 3600 <= t < T0 - 5 * 3600:
        return False
    if mid == "nas" and t >= T0 - 3 * 3600:
        return False
    return True


def metric_at(mid, t):
    """A smooth made-up reading: a daily rhythm, a few slower waves and a little jitter, by machine."""
    import math
    sys_ = SYSTEMS[mid]
    h = int(hashlib.md5(f"{mid}{t // 10}".encode()).hexdigest()[:6], 16) / 0xFFFFFF  # jitter 0…1
    day = math.sin(2 * math.pi * (t % 86400) / 86400)
    wave = math.sin(t / 1900) * 0.5 + math.sin(t / 530 + len(mid)) * 0.3
    base = {"server": 38, "macbook": 18, "studio": 27, "nas": 6}[mid]
    cpu = base + 10 * day + 12 * wave + 8 * h
    if mid == "server" and t > T0 - 25 * 60:  # a build running since 25 minutes before the mock started
        cpu = 92 + 6 * h  # always over the 90 % "critical" line
    cpu = max(0.5, min(99.5, cpu))
    mem_frac = {"server": 0.62, "macbook": 0.55, "studio": 0.31, "nas": 0.42}[mid] + 0.05 * day + 0.04 * wave
    if mid == "server" and t > T0 - 25 * 60:
        mem_frac = 0.88 + 0.02 * h
    rx = max(0.0, {"server": 2.4e6, "macbook": 4.5e5, "studio": 1.2e6, "nas": 3e5}[mid] * (1 + 0.6 * wave + 0.5 * h))
    tx = rx * {"server": 0.35, "macbook": 0.2, "studio": 0.6, "nas": 1.4}[mid] * (0.7 + 0.6 * h)
    load = sys_["cores"] * cpu / 100 * (0.9 + 0.3 * h)
    disk_frac = {"server": 0.64, "macbook": 0.71, "studio": 0.38, "nas": 0.93}[mid]
    return {"cpu": round(cpu, 1), "load": round(load, 2), "mem": round(mem_frac * sys_["memory"]),
            "swap": round({"server": 0.0, "macbook": 1.2, "studio": 0.0, "nas": 0.4}[mid] * GB),
            "rx": round(rx, 1), "tx": round(tx, 1), "disk": round(disk_frac * {"nas": 4000, "studio": 2000}.get(mid, 1000) * GB)}


def metric_series(mid, span, step):
    """Like the hub: one point a step from span ago, a gap marker where the machine sent nothing for > 3 steps."""
    out, missing = [], 0
    now = int(time.time())  # live, like the hub: the charts end at now
    start = (now - span) // step * step
    for t in range(start, now + 1, step):
        if not metrics_present(mid, t):
            missing += 1
            if missing * step > 3 * step and (not out or not out[-1].get("gap")):
                out.append({"t": t - (missing - 1) * step, "gap": True})
            continue
        missing = 0
        out.append({"t": t, **metric_at(mid, t)})
    return out


def metric_latest(mid):
    now = int(time.time()) // 10 * 10
    if not metrics_present(mid, now):
        return None
    v, sys_ = metric_at(mid, now), SYSTEMS[mid]
    out = {"t": now, "cpu": v["cpu"], "load": v["load"], "mem_used": v["mem"], "mem_total": sys_["memory"],
           "swap_used": v["swap"], "swap_total": 4 * GB if v["swap"] else 0, "net_rx": v["rx"], "net_tx": v["tx"],
           "disk_used": v["disk"], "disk_total": {"nas": 4000, "studio": 2000}.get(mid, 1000) * GB}
    if mid == "server":
        out["cores"] = [round(min(100, max(1, v["cpu"] + 9 * ((i * 37) % 7 - 3))), 1) for i in range(sys_["cores"])]
    return out


def machine_metrics(mid, span, step):
    m = next(x for x in MACHINES if x["id"] == mid)
    return {"machine_id": mid, "online": m["online"], "system": m.get("system"), "latest": metric_latest(mid),
            "points": metric_series(mid, span, step)}


def sess(mid, sid, title, cwd, status, state, space, sidx, slot, slidx, minutes, last, agent="claude", pending=0, **kw):
    s = {"machine_id": mid, "session_id": sid, "title": title, "cwd": cwd, "status": status, "state": state,
         "agent": agent, "launcher": "claude", "model": "opus" if agent == "claude" else "gpt-5.5", "started_by_jarvis": True,
         "assistant": False, "space_kind": "herdr", "space_id": f"w{sidx}", "space_name": space, "space_index": sidx,
         "slot_id": f"w{sidx}:t{slidx}", "slot_name": slot, "slot_index": slidx, "pane_id": f"w{sidx}:p{slidx}",
         "tab_id": f"w{sidx}:t{slidx}", "workspace_id": f"w{sidx}", "updated_at": ago(minutes=minutes),
         "last_text": last, "pending_interactions": pending, "rev": 1000}
    if agent == "claude":
        s.update(permission_mode="default", effort="high")
    s.update(kw)
    return s


WIDGET = "a1f3c2d4-0000-4000-8000-000000000001"
TESTS = "a1f3c2d4-0000-4000-8000-000000000002"
BLOG = "a1f3c2d4-0000-4000-8000-000000000003"
ORDERS = "a1f3c2d4-0000-4000-8000-000000000004"
PHOTOS = "a1f3c2d4-0000-4000-8000-000000000005"
REVIEW = "a1f3c2d4-0000-4000-8000-000000000006"
RECIPE = "a1f3c2d4-0000-4000-8000-000000000007"
RELEASE = "a1f3c2d4-0000-4000-8000-000000000008"
ASK1 = "b2e4d6f8-0000-4000-8000-000000000001"
ASK2 = "b2e4d6f8-0000-4000-8000-000000000002"
ASK3 = "b2e4d6f8-0000-4000-8000-000000000003"
ASK4 = "b2e4d6f8-0000-4000-8000-000000000004"  # a long one (the top bar must not move as it scrolls)

SESSIONS = [
    sess("macbook", WIDGET, "给天气 App 加主屏幕小组件", "/Users/me/code/weather", "working", "working", "weather", 1, "widget", 1, 0,
         "小组件的时间线已经能按小时刷新了，正在跑测试确认降雨概率的格式化没问题。", permission_mode="acceptEdits",
         # Only tool calls since that line (#1108): the task card shows this step and how long it has gone on.
         activity="在跑测试", activity_at=ago(minutes=4),
         # MOCK_TASKS_SUBAGENTS=1: two subagents running (#1583): a line under the task card's own progress.
         **({"subagents": [
             {"id": "a1", "session_id": f"{WIDGET}@a1", "type": "Explore", "description": "查小组件的刷新预算", "running": True,
              "background": True, "started_at": ago(minutes=3)},
             {"id": "a2", "session_id": f"{WIDGET}@a2", "type": "Explore", "description": "核对降雨概率的格式", "running": True,
              "background": True, "started_at": ago(minutes=2)}]} if os.environ.get("MOCK_TASKS_SUBAGENTS") == "1" else {}),
         loop={"kind": "wakeup", "prompt": "/loop 每 30 分钟检查 CI，红了就修", "interval_seconds": 1800,
               "next_at": (datetime.now(timezone.utc) + timedelta(minutes=17)).isoformat().replace("+00:00", "Z"), "ticks": 3},
         background=[{"id": "b1", "kind": "shell", "description": "跑小组件快照测试",
                      "command": "xcodebuild test -scheme WeatherWidget -only-testing:SnapshotTests",
                      "output_file": "/tmp/claude/b1.output", "started_at": ago(minutes=4)}],
         # MOCK_QUEUE=1: input typed while it works and not taken yet (POST …/queue edits it)
         **({"queued": ["顺便把 README 里的截图也换成新的小组件", "改完以后跑一遍 UI 测试，把失败的截图发给我"]}
            if os.environ.get("MOCK_QUEUE") else {})),
    sess("macbook", TESTS, "补齐网络层的单元测试", "/Users/me/code/weather", "blocked", "needs_you", "weather", 1, "tests", 2, 2,
         "开始写测试前想确认一下用哪个测试框架。", pending=1),
    sess("macbook", REVIEW, "检查 PR #42 的改动", "/Users/me/code/weather", "idle", "idle", "weather", 1, "review", 3, 95,
         "PR #42 看完了：逻辑没问题，留了两条关于命名的小建议。", seen_at=ago(minutes=80)),
    sess("macbook", RELEASE, "整理发布说明", "/Users/me/code/weather", "done", "unread", "weather", 1, "release", 4, 3,
         "发布说明整理好了，按功能分了三段，中英文各一份。"),
    sess("studio", BLOG, "博客迁移到 Astro", "/Users/me/code/blog", "done", "unread", "blog", 2, "1", 1, 12,
         "迁移完成：32 篇文章都能正常构建，旧链接全部加了 301 跳转，Lighthouse 性能分从 71 提到 98。"),
    sess("studio", PHOTOS, "照片同步脚本支持 HEIC", "/Users/me/code/photo-sync", "blocked", "needs_you", "photo-sync", 3, "1", 1, 6,
         "计划写好了，等你批准后开始改。", pending=1, permission_mode="plan", effort="xhigh"),
    sess("server", ORDERS, "排查 /orders 接口变慢", "/home/me/code/shop-api", "working", "working", "shop-api", 1, "perf", 1, 1,
         "慢在订单列表的 N+1 查询，正在改成一次 JOIN 并补索引。", agent="codex",
         # how Jarvis reaches it (docs/codex.md「守护进程上的会话」); MOCK_CODEX_ROUTE=terminal: the terminal, with why
         codex_route=os.environ.get("MOCK_CODEX_ROUTE", "app_server"),
         codex_route_note="不在共享的 app-server 上（带 -c 的启动器、在自己进程里跑的会话、没有守护进程的 0.153）"
         if os.environ.get("MOCK_CODEX_ROUTE") == "terminal" else None),
    sess("macbook", RECIPE, "菜谱网站加搜索", "/Users/me/code/recipes", "offline", "offline", "", 0, "", 0, 60 * 26,
         "搜索做好了，支持按食材和用时筛选。", space_kind=None, space_id=None, space_name=None, slot_id=None, slot_name=None),
]


# MOCK_MACHINES=1: the machine pages' edge cases (MachinePagesTests): a fourth machine that is offline with an ssh
# error (POST …/reconnect brings it back), and Mac Studio with many agents across several projects.
MOCK_MACHINES = bool(os.environ.get("MOCK_MACHINES"))
# A session's status for each state, as the hub pairs them.
STATUS_OF_STATE = {"working": "working", "idle": "idle", "unread": "done", "needs_you": "blocked"}

if MOCK_MACHINES:
    MACHINES.append({"id": "lab", "name": "实验室主机", "kind": "ssh", "icon": "desktop", "ssh_host": "lab", "online": False,
                     "error": "ssh: connect to host lab port 22: Connection refused", "last_seen": ago(hours=3)})
    for i in range(36):
        proj = ["infra", "ml-train", "docs-site", "mobile"][i % 4]
        state = ["working", "idle", "idle", "unread", "idle", "needs_you"][i % 6]
        status = STATUS_OF_STATE[state]
        SESSIONS.append(sess("studio", "c3d5e7f9-0000-4000-8000-%012d" % i, "%s 的第 %d 个任务" % (proj, i + 1),
                             "/Users/me/code/" + proj, status, state, proj, 4 + i % 4, "t%d" % (i // 4 + 1), i // 4 + 1,
                             i * 7, "第 %d 个 Agent 的最新一句话，长一点好看看会不会被截断或者挤到别的地方去。" % (i + 1),
                             pending=1 if state == "needs_you" else 0))
# MOCK_AGENTS=1: a long Agents list (AgentsListTests): ~120 agents, one big space with 35 finished-unread, a quiet
# space, idle ones to fold. Sessions marked seen (WS "seen" or POST …/seen) turn idle; GET /mock/seen lists them.
# MOCK_QUIET=1: a quiet space (two seen agents, nothing running) under 空闲的空间, for screenshots of its card
# (`-openQuietSpaces YES` opens it).
if os.environ.get("MOCK_QUIET"):
    for i, (slot, title, last) in enumerate((("feed", "首页信息流加下拉刷新", "下拉刷新做好了，空列表时显示占位。"),
                                             ("rss", "抓取 RSS 时跳过重复条目", "按链接去重，测试都过了。"))):
        SESSIONS.append(sess("macbook", "e4f6a8c0-0000-4000-8000-%012d" % (i + 1), title, "/Users/me/code/news",
                             "idle", "idle", "news-dev", 9, slot, i + 1, 60 * 24 * (i + 2), last, seen_at=ago(minutes=60 * 24)))

if os.environ.get("MOCK_AGENTS"):
    n = 0
    for mid, proj, sidx, mix in (("studio", "platform", 10, {"needs_you": 3, "unread": 35, "working": 12}),
                                 ("studio", "infra", 11, {"working": 2, "unread": 4, "idle": 24}),
                                 ("studio", "docs-site", 12, {"idle": 20}),
                                 ("macbook", "mobile", 13, {"unread": 5, "idle": 10}),
                                 ("server", "tools", 14, {"needs_you": 1, "working": 3, "unread": 2, "idle": 4})):
        slot = 0
        for state, count in mix.items():
            for _ in range(count):
                slot += 1
                n += 1
                status = STATUS_OF_STATE[state]
                SESSIONS.append(sess(mid, "e5f7a9b1-0000-4000-8000-%012d" % n, "%s 任务 %d" % (proj, slot), "/Users/me/code/" + proj,
                                     status, state, proj, sidx, "t%d" % slot, slot, n * 3,
                                     "第 %d 个 Agent 的最新一句话，看看细列表和卡片里会不会挤在一起。" % n,
                                     pending=1 if state == "needs_you" else 0))
# MOCK_TREE=1: a mid-size Agents tree for screenshots of 电脑 → 空间 → 会话: every online machine gets quiet spaces
# (all finished and seen) that sit folded at the bottom of their machine, and one muted agent (GET /api/v1/mutes).
# (Read straight from the environment: the module's MOCK_TREE is the files tree further down.)
TREE_MUTED = []
if os.environ.get("MOCK_TREE"):
    n = 0
    for mid, home, proj, sidx, rows in (
            ("macbook", "/Users/me", "notes-app", 4, (("idle", "笔记同步的冲突合并", 180), ("idle", "导出 PDF 的分页", 300))),
            ("macbook", "/Users/me", "dotfiles", 5, (("idle", "整理 zsh 启动脚本", 60 * 20),)),
            ("studio", "/Users/me", "ml-train", 6, (("working", "调学习率预热", 3), ("idle", "清理旧的检查点", 140),
                                                   ("idle", "画损失曲线", 200))),
            ("studio", "/Users/me", "archive", 7, (("idle", "旧项目归档", 60 * 30), ("idle", "迁移老照片库", 60 * 40),
                                                  ("idle", "压缩历史日志", 60 * 50))),
            ("server", "/home/me", "infra", 8, (("idle", "续期证书", 400), ("idle", "备份脚本加校验", 500))),
            ("server", "/home/me", "monitoring", 9, (("unread", "告警规则去重", 25),))):
        for slot, (state, title, minutes) in enumerate(rows, 1):
            n += 1
            sid = "d4e6f8a0-0000-4000-8000-%012d" % n
            status = {"working": "working", "idle": "idle", "unread": "done"}[state]
            extra = {"seen_at": ago(minutes=minutes - 1)} if state == "idle" else {}
            SESSIONS.append(sess(mid, sid, title, "%s/code/%s" % (home, proj), status, state, proj, sidx, "t%d" % slot, slot,
                                 minutes, "「%s」这一步做完了，结果写在最后一条回复里。" % title, **extra))
            if title == "调学习率预热":
                TREE_MUTED.append("%s/%s" % (mid, sid))
# MOCK_BOTMUX=1: a botmux session (docs/engines.md「botmux」) that needs you, with botmux's reason and its Feishu topic
# (attention_reason, external_url), and a working one with only the topic.
BOTMUX_BLOCKED = "b0700000-0000-4000-8000-000000000001"
BOTMUX_WORKING = "b0700000-0000-4000-8000-000000000002"
if os.environ.get("MOCK_BOTMUX"):
    _bmx = dict(space_kind="botmux", space_id="dir:/home/me/code/report", space_name="report", space_index=9,
                slot_id=None, slot_name=None, slot_index=None, tab_id=None, workspace_id="dir:/home/me/code/report")
    SESSIONS += [
        sess("server", BOTMUX_BLOCKED, "1104 | 修复 | 周报导出", "/home/me/code/report", "blocked", "needs_you", "", 0, "", 0, 2,
             "导出脚本改好了，正在跑全量。", **_bmx, pane_id="botmux:" + BOTMUX_BLOCKED,
             attention_reason="⚠️ 本轮执行失败，且不能安全自动续跑。请检查 Web 终端和模型服务状态后，再发一条消息继续。",
             external_url="https://applink.example.com/client/thread/open?chat=demo&thread=t1"),
        sess("server", BOTMUX_WORKING, "1104 | 功能 | 看板筛选", "/home/me/code/report", "working", "working", "", 0, "", 0, 1,
             "筛选条件加好了，在补测试。", **_bmx, pane_id="botmux:" + BOTMUX_WORKING,
             external_url="https://applink.example.com/client/thread/open?chat=demo&thread=t2"),
    ]
# MOCK_WORK=1: stopped agents the hub triaged (docs/agent-work.md): one done with its conclusion, one waiting for a
# deploy the hub will wake it after, one cut off by a 503 the hub retries, one waiting for the user's decision on a card;
# 设置 › 会话分诊 reads and writes TRIAGE.
TRIAGE = {"enabled": bool(os.environ.get("MOCK_WORK")), "auto_continue": bool(os.environ.get("MOCK_WORK")),
          "wake": bool(os.environ.get("MOCK_WORK")), "decide": bool(os.environ.get("MOCK_WORK"))}
if os.environ.get("MOCK_WORK"):
    def _soon(minutes):
        return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    SESSIONS += [
        sess("server", "a9000000-0000-4000-8000-000000000001", "登录页崩溃", "/home/me/code/app", "done", "idle", "app", 7, "fix", 1, 4,
             "修好了，PR 已合并，测试全过。还有一个小的样式问题，要我顺便改吗？",
             work={"phase": "done", "line": "已合并 PR #12，测试全过", "artifacts": [{"kind": "pr", "ref": "https://github.com/example/app/pull/12"}]}),
        sess("server", "a9000000-0000-4000-8000-000000000002", "线上回归", "/home/me/code/app", "done", "idle", "app", 7, "e2e", 2, 6,
             "已经触发部署，部署完我再跑线上测试。",
             work={"phase": "blocked", "on": "external", "line": "等部署跑完再跑线上测试", "wait": "部署跑完", "then": "跑线上测试",
                   "every_minutes": 10, "wake_at": _soon(9), "attempts": 0, "max": 6}),
        sess("server", "a9000000-0000-4000-8000-000000000003", "导出报表", "/home/me/code/report", "done", "idle", "report", 8, "", 1, 1,
             "API Error: 503 no eligible upstream account", turn_error="API Error: 503 no eligible upstream account",
             work={"phase": "blocked", "on": "transient", "line": "模型服务暂时出错，自动重试", "wake_at": _soon(0.4), "attempts": 1, "max": 3}),
        sess("server", "a9000000-0000-4000-8000-000000000004", "方案评审", "/home/me/code/report", "done", "needs_you", "report", 8, "design", 2, 12,
             "设计写好了。D2 / D4 选哪个？要不要推到 beta？", pending=1,
             work={"phase": "blocked", "on": "user", "line": "等你选 D2 / D4，要不要推到 beta"}),
    ]

# MOCK_SOURCES=1: sessions that do not live in a terminal engine (docs/protocol.md「Codex 来源与能力」): a live Codex
# app-server thread the phone can write to and join (POST …/attach; joining lets it approve), a Codex history thread it
# can only read, and an agent runtime's session (DSH: agent_label, no terminal) whose permission card has no
# always_label, so it offers no "always allow".
CODEX_LIVE = "c0de9a1f-1111-4000-8000-000000000001"
CODEX_HISTORY = "c0de9a1f-2222-4000-8000-000000000002"
DSH_SESSION = "session-3f2a9c4e-0000-4000-8000-000000000003"
NO_SPACE = dict(space_kind=None, space_id=None, space_name=None, space_index=None, slot_id=None, slot_name=None,
                slot_index=None, pane_id=None, tab_id=None, workspace_id=None, launcher=None)
if os.environ.get("MOCK_SOURCES"):
    SESSIONS += [
        sess("server", CODEX_LIVE, "整理部署脚本", "/home/me/code/deploy", "working", "working", "", 0, "", 0, 1,
             "三个环境的变量合到一个 env 文件里了，正在核对 staging。", agent="codex", agent_name="codex-desk",
             source_kind="codex_app_server", source_thread_id="019a1f3c-7d2e-7b10-9a55-3e8c1f2d4a60",
             source_instance_id="desk", attached=False,
             capabilities={"read": True, "send": True, "interrupt": True, "approve": False, "terminal": False, "attach": True},
             **NO_SPACE),
        sess("server", CODEX_HISTORY, "迁移日志采集", "/home/me/code/logs", "offline", "offline", "", 0, "", 0, 60 * 5,
             "日志采集改成按天切分，旧文件压缩后保留 30 天。", agent="codex", agent_name="codex",
             source_kind="codex_history", source_thread_id="019a1f3c-0000-7b10-9a55-3e8c1f2d4a61",
             read_only_reason="仅查看：未发现可共享的 app-server 入口，请在电脑上打开会话", capabilities={"read": True},
             **NO_SPACE),
        sess("studio", DSH_SESSION, "生成季度报表", "/Users/me/code/reports", "blocked", "needs_you", "", 0, "", 0, 2,
             "要读取 finance 目录里的表格，等你授权。", agent="dsh", agent_label="DSH", agent_name="dsh-web", pending=1,
             source_kind="runtime", source_instance_id="dsh",
             capabilities={"read": True, "send": True, "interrupt": True, "approve": True, "terminal": False, "attach": False},
             **dict(NO_SPACE, space_kind="dsh")),
    ]

ORIG_STATE = {s["session_id"]: (s["state"], s["status"]) for s in SESSIONS}
SEEN = []  # session ids marked seen (GET /mock/seen)
SESSION_CLOSE = {"fail": False, "attempts": [], "closed": [], "interactions": []}
# 删除对话 (DELETE /api/v1/sessions/{mid}/{sid}): what was taken out, so /mock/reset puts it back.
SESSION_DELETED = []
PINS = {"spaces": ["macbook/weather"], "sessions": []}  # GET / PUT /api/v1/pins: what the Agents list keeps on top


def mark_seen(sid):
    SEEN.append(sid)
    for s in SESSIONS:
        if s["session_id"] == sid and s["state"] == "unread":
            s.update(state="idle", status="idle", seen_at=ago())


HITS = {}  # "GET /api/v1/machines" -> how many (GET /mock/hits): pull to refresh and reloads
RECONNECTS = []  # machine ids of POST …/reconnect (GET /mock/reconnects)
STARTED = []  # bodies of POST /api/v1/sessions (GET /mock/started)
START_IDS = [int(time.time()) % 10**8 * 1000]  # new sessions' ids: never reused, across runs too (the app caches chats by id)


# A machine's directories for the new chat's browser, and the hub's error when it can't list one. code/eval (not in
# code's list; type ~/code/eval) is like an eval harness's work tree (d-wx------): the hub can't list it (502, Go's
# os error), but its runs open by their full path, ~/code/eval/run1 (#1402). A directory named nope is gone.
def mock_dirs(mid, path):
    home = next((m.get("home") for m in MACHINES if m["id"] == mid), None) or "/home/me"
    if path == "~" or path.startswith("~/"):
        path = home + path[1:]
    path = path or home + "/code"
    if path.rstrip("/") == home + "/code/eval":
        return None, "open " + path + ": permission denied"
    if path.rstrip("/").rsplit("/", 1)[-1] == "nope":
        return None, "open " + path + ": no such file or directory"
    names = {"code": ["weather", "blog", "photo-sync", "shop-api", "recipes"],
             "eval": ["run1"], "run1": ["work"]}.get(path.rstrip("/").rsplit("/", 1)[-1], ["src", "docs"])
    return {"path": path, "parent": path.rsplit("/", 1)[0] or "/",
            "entries": [{"name": n, "path": path.rstrip("/") + "/" + n, "is_git": path.endswith("/code")} for n in names],
            "recent": [{"path": home + "/code/weather", "name": "weather", "last_used": ago(minutes=30)},
                       {"path": home + "/code/blog", "name": "blog", "last_used": ago(days=2)}]}, None


def machine_online(mid):
    return any(m["id"] == mid and m.get("online") for m in MACHINES)


def assistant_sess(sid, title, minutes, last):
    return {"machine_id": "server", "session_id": sid, "title": title, "cwd": "/home/me/.jarvis/assistant",
            "status": "idle", "state": "idle", "agent": "claude", "launcher": "claude", "model": "opus",
            "started_by_jarvis": True, "assistant": True, "updated_at": ago(minutes=minutes), "last_text": last,
            "permission_mode": "default", "effort": "high",
            "pending_interactions": 0, "rev": 1000, "seen_at": ago(minutes=minutes)}


ASSISTANT = [
    assistant_sess(ASK1, "今天要处理的事", 3, "今天有 3 件事需要你……"),
    assistant_sess(ASK2, "早报 · 周三", 60 * 5, "早上好！今天 2 个会议……"),
    assistant_sess(ASK3, "帮我约周五和韩梅梅吃饭", 60 * 28, "已经在日历里加好了。"),
    assistant_sess(ASK4, "整理这个季度的读书笔记", 60 * 50, "第 30 本整理好了。"),
]

# ---------- the assistant's schedule (设置 › 助手 › 主动做事; Jarvis › 资料 › 定时任务) ----------
# One list, like the hub's (assistant_schedule.go): every day at a time, every N minutes, or once. GET
# /api/v1/assistant/tasks serves it whole; the routines (the daily tasks) and follow-ups (the enabled once / interval
# ones, by their next run) are the hub's two older views of the same list, which the Android app reads and writes.
# Times follow the rules in UTC+8 (the screenshot simulators' zone): a routine's last run is its last scheduled time.
# MOCK_SCHEDULE=empty serves no tasks or runs (the empty pages); GET /mock/schedule/reset restores them.
SCHEDULE_TZ = timezone(timedelta(hours=8))
WEEKDAYS = [1, 2, 3, 4, 5]


# MOCK_ASSISTANT_SIDEBAR=1: the Jarvis sidebar's 最近 holds more than the 30 it shows before 查看全部
# (`AssistantSidebar.recentCount`), and one row in each state it marks at the end: waiting for you (red dot), unread
# (blue dot), working (spinner).
if os.environ.get("MOCK_ASSISTANT_SIDEBAR") == "1":
    for _n, _state in enumerate(["needs_you", "unread", "working"] + ["idle"] * 33):
        _s = assistant_sess("b2e4d6f8-0000-4000-8000-%012d" % (100 + _n), "整理第 %d 周的周报" % (_n + 1),
                            10 * (_n + 1) if _n < 3 else 60 * 24 * 3 + 60 * _n, "周报整理好了。")
        _s.update(state=_state, status=STATUS_OF_STATE[_state],
                  pending_interactions=1 if _state == "needs_you" else 0)
        ASSISTANT.append(_s)

def next_at(hhmm, weekdays):
    """The routine's next run after NOW, in UTC+8 (the screenshot simulators' zone). Like the hub, it is written in
    the user's zone with its offset (+08:00), not in UTC."""
    tz = SCHEDULE_TZ
    h, m = map(int, hhmm.split(":"))
    local = NOW.astimezone(tz)
    for i in range(8):
        d = (local + timedelta(days=i)).replace(hour=h, minute=m, second=0, microsecond=0)
        if d > local and (not weekdays or d.isoweekday() in weekdays):
            return d.isoformat()


def prev_at(hhmm, weekdays, back=0, late=timedelta()):
    """The routine's scheduled times before NOW, newest first (back=0 is the last one), plus how late it ran."""
    h, m = map(int, hhmm.split(":"))
    local = NOW.astimezone(SCHEDULE_TZ)
    found = []
    for i in range(60):
        d = (local - timedelta(days=i)).replace(hour=h, minute=m, second=0, microsecond=0)
        if d < local and (not weekdays or d.isoweekday() in weekdays):
            found.append(d)
    return (found[back] + late).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# The fields of a routine the user edits; a PUT of the routines keeps the rest of each daily task (the hub's own fields,
# where its runs go) by id.
ROUTINE_FIELDS = ("title", "prompt", "time", "weekdays", "enabled")
SCHEDULE = [
    {"id": "morning", "title": "早报", "prompt": "给我今天的早报，一屏以内，结论先行。", "repeat": "daily", "time": "09:00",
     "weekdays": WEEKDAYS, "enabled": True, "last_run": prev_at("09:00", WEEKDAYS, late=timedelta(minutes=3)),
     "last_session_id": ASK2, "last_status": "ok",
     "run_machine_id": "server", "run_session_id": ASK2, "run_launcher": "claude",  # its own conversation (早报 · 周三)
     "next_run": next_at("09:00", WEEKDAYS)},
    {"id": "fu_patrol", "title": "Agent 巡检", "prompt": "看看各台电脑上的 Agent：哪些在等我、哪些卡住了，有要我处理的就列出来；都正常就回一句。",
     "repeat": "interval", "every_minutes": 30, "at": later(minutes=12), "enabled": True, "created_by": "assistant",
     "permission_mode": "auto", "effort": "low", "machine_id": "server", "last_run": ago(minutes=18), "last_status": "ok", "last_session_id": ASK1,
     "next_run": later(minutes=12), "created_at": ago(days=2)},
    {"id": "rt_weekly", "title": "周报", "prompt": "帮我起草这周的周报，先给我草稿。", "repeat": "daily", "time": "17:00", "weekdays": [5],
     "enabled": True, "created_by": "assistant", "last_run": prev_at("17:00", [5]), "last_status": "failed",
     "last_error": "assistant machine is offline", "next_run": next_at("17:00", [5])},
    {"id": "rt_patrol", "title": "项目巡检", "prompt": "看看各台电脑上的 Agent 和昨晚的 CI，有卡住的就告诉我。", "repeat": "daily",
     "time": "22:00", "weekdays": [], "enabled": True, "created_by": "assistant", "last_run": prev_at("22:00", []),
     "last_session_id": ASK4, "last_status": "ok", "next_run": next_at("22:00", [])},
    {"id": "evening", "title": "晚间回顾", "prompt": "今天的晚间回顾。", "repeat": "daily", "time": "21:30", "weekdays": WEEKDAYS,
     "enabled": False, "last_run": prev_at("21:30", WEEKDAYS, back=1, late=timedelta(minutes=45)), "last_status": "skipped",
     "last_error": "Jarvis 停机，错过了时间"},
    {"id": "fu_review", "repeat": "once", "at": later(minutes=40), "next_run": later(minutes=40), "title": "会前准备 · 产品评审",
     "prompt": "产品评审前 10 分钟：整理上次纪要和要点。", "enabled": True, "created_by": "assistant", "machine_id": "server",
     "session_id": ASK1, "created_at": ago(hours=1)},
    {"id": "fu_ci", "repeat": "once", "at": later(hours=2), "next_run": later(hours=2), "title": "看看 CI 跑完没有",
     "prompt": "看一下 weather-app 的 CI，跑完把结果告诉我。", "enabled": True, "created_by": "assistant", "machine_id": "server",
     "created_at": ago(minutes=20)},
    {"id": "fu_call", "repeat": "once", "at": later(hours=9), "next_run": later(hours=9), "title": "提醒回电话",
     "prompt": "提醒我给物业回电话，问一下周末停水的安排。", "enabled": True, "created_by": "assistant", "machine_id": "server",
     "session_id": ASK3, "created_at": ago(hours=2)},
    {"id": "fu_data", "title": "", "repeat": "once", "at": later(hours=70), "next_run": later(hours=70),  # untitled: 定时跟进
     "prompt": "周五发周报前，把这周的数据再核对一遍，有对不上的列出来。", "enabled": True, "created_by": "assistant",
     "machine_id": "macbook", "created_at": ago(hours=5)},
]
TASK_FIELDS = ("title", "prompt", "repeat", "at", "time", "weekdays", "every_minutes", "enabled", "launcher", "permission_mode", "effort")


def save_task(old, new):
    """What the hub keeps of an edit: the editable fields ("" = default), a session that can only be cleared, the next run."""
    t = {**old, **{k: v for k, v in new.items() if k in TASK_FIELDS}}
    for k in ("launcher", "permission_mode", "effort"):
        if not t.get(k): t.pop(k, None)
    if not new.get("session_id"): t.pop("session_id", None)
    if t.get("repeat") == "daily":
        t["next_run"] = next_at(t.get("time", "09:00"), t.get("weekdays") or [])
    elif t.get("repeat") == "interval":
        if old.get("every_minutes") != t.get("every_minutes") or not t.get("at"):
            t["at"] = later(minutes=t.get("every_minutes") or 30)
        t["next_run"] = t["at"]
    else:
        t["next_run"] = t.get("at")
    if not t.get("enabled"): t.pop("next_run", None)
    return t


def run(rid, kind, ref, title, due, status, at=None, **more):
    return {"id": rid, "kind": kind, "ref_id": ref, "title": title, "due": due, "at": at or due, "status": status, **more}


RUNS = sorted([
    run("run_patrol_0", "routine", "rt_patrol", "项目巡检", prev_at("22:00", []), "ok", prev_at("22:00", [], late=timedelta(seconds=1)),
        machine_id="server", session_id=ASK4),
    run("run_lunch", "followup", "fu_lunch", "订午饭提醒", ago(hours=14), "ok", machine_id="server", session_id=ASK1),
    run("run_manual", "routine", "morning", "早报", ago(hours=16), "ok", manual=True, machine_id="server", session_id=ASK2),
    run("run_morning_0", "routine", "morning", "早报", prev_at("09:00", WEEKDAYS), "ok",
        prev_at("09:00", WEEKDAYS, late=timedelta(minutes=3)), machine_id="server", session_id=ASK2),
    run("run_patrol_1", "routine", "rt_patrol", "项目巡检", prev_at("22:00", [], back=1), "ok", machine_id="server", session_id=ASK4),
    run("run_evening", "routine", "evening", "晚间回顾", prev_at("21:30", WEEKDAYS, back=1), "skipped",
        prev_at("21:30", WEEKDAYS, back=1, late=timedelta(minutes=45)), error="Jarvis 停机，错过了时间"),
    run("run_morning_1", "routine", "morning", "早报", prev_at("09:00", WEEKDAYS, back=1), "ok", machine_id="server", session_id=ASK2),
    run("run_weekly", "routine", "rt_weekly", "周报", prev_at("17:00", [5]), "failed", error="assistant machine is offline"),
    run("run_morning_2", "routine", "morning", "早报", prev_at("09:00", WEEKDAYS, back=2), "ok", machine_id="server", session_id=ASK2),
    run("run_morning_3", "routine", "morning", "早报", prev_at("09:00", WEEKDAYS, back=3), "ok", machine_id="server", session_id=ASK2),
    run("run_morning_4", "routine", "morning", "早报", prev_at("09:00", WEEKDAYS, back=4), "ok", machine_id="server", session_id=ASK2),
], key=lambda r: r["at"], reverse=True)
if os.environ.get("MOCK_SCHEDULE") == "empty":
    SCHEDULE[:], RUNS[:] = [], []
SCHEDULE_START = copy.deepcopy({"schedule": SCHEDULE, "runs": RUNS})  # a dict, so scripts/android.sh anonymises it too
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def schedule_routines():
    """GET /api/v1/assistant/routines: the daily tasks."""
    return [t for t in SCHEDULE if t.get("repeat") == "daily"]


def schedule_followups():
    """GET /api/v1/assistant/followups: the enabled once and interval tasks, `at` their next run, soonest first."""
    due = [dict(t, at=t.get("next_run") or t.get("at")) for t in SCHEDULE if t.get("repeat") != "daily" and t.get("enabled")]
    return sorted(due, key=lambda t: t["at"] or "")


def task_label(t):
    """What the history calls a task (the hub's Task.label)."""
    if t.get("title"):
        return t["title"]
    return "定时跟进" if t.get("repeat") == "once" else " ".join(t.get("prompt", "").split())[:30]


def record_run(kind, ref, title, session, due=None, machine="server"):
    """A manual run, newest first, as the hub records 立即运行."""
    at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    RUNS.insert(0, {"id": "run_" + uuid.uuid4().hex[:8], "kind": kind, "ref_id": ref, "title": title, "due": due or at, "at": at,
                    "status": "ok", "manual": True, "machine_id": machine, "session_id": session})


def put_routines(body):
    """PUT replaces the daily tasks; like the hub it reads only what the user edits, keeps the rest of each task by id
    and works out the next run of the enabled ones. The once and interval tasks stay as they are."""
    old = {t["id"]: t for t in schedule_routines()}
    new = []
    for r in body.get("routines", []):
        if not HHMM.match(str(r.get("time", ""))) or not str(r.get("prompt", "")).strip() or not str(r.get("title", "")).strip():
            return None, "routine %s needs a title, a prompt and a time HH:MM" % json.dumps(r.get("title", ""), ensure_ascii=False)
        rid = r.get("id") or "rt_" + uuid.uuid4().hex[:8]
        kept = {k: v for k, v in old.get(rid, {}).items() if k not in ROUTINE_FIELDS + ("next_run",)}
        routine = {**kept, "id": rid, "repeat": "daily", "title": r["title"], "prompt": r["prompt"], "time": r["time"],
                   "weekdays": r.get("weekdays") or [], "enabled": bool(r.get("enabled"))}
        if routine["enabled"]:
            routine["next_run"] = next_at(routine["time"], routine["weekdays"])
        new.append(routine)
    SCHEDULE[:] = [t for t in SCHEDULE if t.get("repeat") != "daily"] + new
    return schedule_routines(), None


MEMORY = [
    {"name": "MEMORY.md", "content": "- [早报格式](morning-format.md) — 一屏以内，结论先行", "updated_at": ago(days=1)},
    {"name": "morning-format.md", "content": "---\nname: morning-format\ndescription: 早报一屏以内\nmetadata:\n  type: feedback\n---\n\n早报一屏以内，结论先行。",
     "updated_at": ago(days=1)},
    {"name": "weekly-report.md", "content": "---\nname: weekly-report\ndescription: 周报先给草稿\nmetadata:\n  type: feedback\n---\n\n周报先给草稿，不要直接发。",
     "updated_at": ago(days=3)},
]
SCHEDULE_RAN = []  # what 立即运行 started (UI tests read it back at /mock/schedule)

# ---------- where the assistant runs (设置 › 助手) ----------
# What hub.json's assistant.notes says; the app's 关于我 replaces it once saved there (notes stops being None).
ASSISTANT_HUB_NOTES = "代码都在 ~/code 下，平时用 MacBook 开发。\n周报每周五下班前先给我草稿，不要直接发。\n服务器上的 /srv 目录不要动。"
ASSISTANT_CONFIG = {"machine_id": "server", "launcher": "claude", "timezone": "Asia/Shanghai", "notes": None, "main": ASK1,
                    "main_tasks_quiet": True}  # 主对话派的任务只在主对话里通知 (#1731), on by default


def assistant_state():
    """GET /api/v1/assistant: the conversations are the ones on the machine the assistant runs on."""
    cfg = ASSISTANT_CONFIG
    home = next((m.get("home") for m in MACHINES if m["id"] == cfg["machine_id"]), None)
    notes = cfg["notes"] if cfg["notes"] is not None else ASSISTANT_HUB_NOTES
    out = {"machine_id": cfg["machine_id"], "launcher": cfg["launcher"], "cwd": home + "/.jarvis/assistant" if home else "",
           "timezone": cfg["timezone"], "notes_effective": notes.strip(), "main_tasks_quiet": cfg["main_tasks_quiet"],
           "conversations": [s for s in ASSISTANT if s["machine_id"] == cfg["machine_id"]]}
    if cfg["notes"] is not None:
        out["notes"] = cfg["notes"]
    if cfg["main"]:
        out["main"] = cfg["main"]
    return out


# ---------- todos (待办, docs/todos.md) ----------
TODOS_INIT = [
    {
        "id": "todo_weather",
        "title": "天气 App 发 1.3 版",
        "notes": "1.3 的内容：主屏幕小组件、网络层补测试、发布说明。周五前提交审核。",
        "done_at": None,
        "created_at": ago(hours=2),
        "updated_at": ago(minutes=2),
        "spaces": [
            {
                "machine_id": "macbook",
                "space": "weather",
                "linked_at": ago(minutes=60),
            },
            {
                "machine_id": "studio",
                "space": "docs",
                "linked_at": ago(minutes=30),
            },
        ],
        "agents": [
            {
                "machine_id": "macbook",
                "session_id": TESTS,
                "linked_at": ago(minutes=45),
                "released_at": None,
                "title": "补齐网络层的单元测试",
                "cwd": "/Users/me/code/weather",
                "agent": "claude",
                "start_error": "",
                "source": "space",
                "via": "macbook/weather",
            },
            {
                "machine_id": "macbook",
                "session_id": RELEASE,
                "linked_at": ago(minutes=50),
                "released_at": None,
                "title": "整理发布说明",
                "cwd": "/Users/me/code/weather",
                "agent": "claude",
                "start_error": "",
                "source": "spawned",
                "via": f"macbook/{WIDGET}",
            },
            {
                "machine_id": "macbook",
                "session_id": WIDGET,
                "linked_at": ago(minutes=60),
                "released_at": None,
                "title": "给天气 App 加主屏幕小组件",
                "cwd": "/Users/me/code/weather",
                "agent": "claude",
                "start_error": "",
                "source": "space",
                "via": "macbook/weather",
            },
            {
                "machine_id": "macbook",
                "session_id": "a1f3c2d4-0000-4000-8000-000000000009",
                "linked_at": ago(hours=2),
                "released_at": ago(hours=1),
                "title": "初步调研 WidgetKit API",
                "cwd": "/Users/me/code/weather",
                "agent": "claude",
                "start_error": "",
                "source": "manual",
                "via": "",
            },
        ],
    },
    {
        "id": "todo_photos",
        "title": "照片同步脚本支持 HEIC",
        "notes": "计划写好了，等你批准后开始改。",
        "done_at": None,
        "created_at": ago(hours=3),
        "updated_at": ago(minutes=6),
        "spaces": [],
        "agents": [
            {
                "machine_id": "studio",
                "session_id": PHOTOS,
                "linked_at": ago(minutes=30),
                "released_at": None,
                "title": "照片同步脚本支持 HEIC",
                "cwd": "/Users/me/code/photo-sync",
                "agent": "claude",
                "start_error": "",
                "source": "manual",
                "via": "",
            },
        ],
    },
    {
        "id": "todo_blog",
        "title": "博客迁移到 Astro",
        "notes": "32 篇文章都能正常构建，旧链接全部加了 301 跳转。",
        "done_at": None,
        "created_at": ago(hours=5),
        "updated_at": ago(minutes=12),
        "spaces": [],
        "agents": [
            {
                "machine_id": "studio",
                "session_id": BLOG,
                "linked_at": ago(hours=2),
                "released_at": None,
                "title": "博客迁移到 Astro",
                "cwd": "/Users/me/code/blog",
                "agent": "claude",
                "start_error": "",
                "source": "manual",
                "via": "",
            },
        ],
    },
    {
        "id": "todo_orders",
        "title": "排查 /orders 接口变慢",
        "notes": "慢在订单列表的 N+1 查询，正在改成一次 JOIN 并补索引。",
        "done_at": None,
        "created_at": ago(hours=6),
        "updated_at": ago(minutes=1),
        "spaces": [],
        "agents": [
            {
                "machine_id": "server",
                "session_id": ORDERS,
                "linked_at": ago(hours=1),
                "released_at": None,
                "title": "排查 /orders 接口变慢",
                "cwd": "/home/me/code/shop-api",
                "agent": "codex",
                "start_error": "",
                "source": "manual",
                "via": "",
            },
        ],
    },
    {
        "id": "todo_review",
        "title": "检查 PR #42",
        "notes": "PR #42 看完了：逻辑没问题，留了两条关于命名的小建议。",
        "done_at": None,
        "created_at": ago(hours=8),
        "updated_at": ago(minutes=95),
        "spaces": [],
        "agents": [
            {
                "machine_id": "macbook",
                "session_id": REVIEW,
                "linked_at": ago(hours=3),
                "released_at": None,
                "title": "检查 PR #42 的改动",
                "cwd": "/Users/me/code/weather",
                "agent": "claude",
                "start_error": "",
                "source": "manual",
                "via": "",
            },
        ],
    },
    {
        "id": "todo_nas",
        "title": "给 NAS 配自动备份",
        "notes": "配置 NAS 的定期备份任务。",
        "done_at": None,
        "created_at": ago(days=1),
        "updated_at": ago(days=1),
        "spaces": [],
        "agents": [],
    },
    {
        # A task the hub closed itself (docs/todos.md「自动完成」).
        "id": "todo_done_auto",
        "title": "统一连接器 logo 尺寸",
        "notes": "设置页里各个连接器的 logo 统一成同样大小、同一中心，走 PR 合并后发 TestFlight。",
        "done_at": ago(hours=2),
        "created_at": ago(hours=5),
        "updated_at": ago(hours=2),
        "origin": "conv_demo",
        "done_by": "auto",
        "done_reason": "已合并 PR 并发了 TestFlight",
        "spaces": [],
        "agents": [],
    },
    {
        "id": "todo_done_1",
        "title": "重构邮件解析模块",
        "notes": "支持多部分邮件与附件提取。",
        "done_at": ago(days=1),
        "created_at": ago(days=3),
        "updated_at": ago(days=1),
        "spaces": [],
        "agents": [],
    },
    {
        "id": "todo_done_2",
        "title": "修复登录页在 Safari 上的样式问题",
        "notes": "兼容 Safari 17 的 flex 布局。",
        "done_at": ago(days=2),
        "created_at": ago(days=4),
        "updated_at": ago(days=2),
        "agents": [],
    },
    {
        "id": "todo_done_3",
        "title": "升级 Tailwind CSS 到 4.0",
        "notes": "升级依赖并调整样式引用。",
        "done_at": ago(days=3),
        "created_at": ago(days=6),
        "updated_at": ago(days=3),
        "agents": [],
    },
]
# MOCK_TODO_OFFLINE=1: the weather todo also has a project on the NAS, which is disconnected; its session there is
# unknown (what the hub makes of a disconnected computer's sessions), so the todo's detail says 「当前没有 Agent」 (#1110).
if os.environ.get("MOCK_TODO_OFFLINE") == "1" and not MOCK_MACHINES:
    TODOS_INIT[0]["spaces"].append({"machine_id": "nas", "space": "backup", "linked_at": ago(minutes=20)})
    SESSIONS.append(sess("nas", "a1f3c2d4-0000-4000-8000-0000000000b1", "备份照片库", "/home/me/backup", "unknown",
                         "unknown", "backup", 1, "1", 1, 180, "开始同步照片库。"))

TODOS = copy.deepcopy(TODOS_INIT)


def active_todo_for_session(mid, sid):
    for t in TODOS:
        if t.get("done_at"):
            continue
        for a in t.get("agents", []):
            if a.get("machine_id") == mid and a.get("session_id") == sid and not a.get("released_at"):
                return {"id": t["id"], "title": t["title"]}
    return None


def decorated_session(s):
    s_copy = dict(s)
    todo = active_todo_for_session(s.get("machine_id"), s.get("session_id"))
    if todo:
        s_copy["todo"] = todo
    else:
        s_copy.pop("todo", None)
    return s_copy


def format_todo(t):
    t_copy = copy.deepcopy(t)
    agents = [a for a in t_copy.get("agents", []) if not a.get("dismissed_at")]
    curr = [a for a in agents if not a.get("released_at")]
    curr.sort(key=lambda a: a.get("linked_at") or "", reverse=True)
    past = [a for a in agents if a.get("released_at")]
    past.sort(key=lambda a: a.get("released_at") or "", reverse=True)
    t_copy["agents"] = curr + past
    if os.environ.get("MOCK_LEGACY_HUB") or os.environ.get("MOCK_NO_SPACES"):
        t_copy.pop("spaces", None)
    else:
        t_copy.setdefault("spaces", [])
    return t_copy


def sorted_todos():
    tds = copy.deepcopy(TODOS)
    tds.sort(key=lambda t: t.get("created_at") or "", reverse=True)
    return [format_todo(t) for t in tds]


def push_todos():
    for send, _ in list(LIVE):
        try:
            send({"type": "todos"})
        except Exception:
            pass


def is_read_only(h):
    auth = h.headers.get("Authorization", "")
    token_str = auth.replace("Bearer ", "").strip()
    tok = next((t for t in TOKENS if t.get("token") == token_str or t.get("id") == token_str), None)
    if tok and tok.get("role") in ("answer", "watch", "readonly"):
        return True
    if h.headers.get("X-Mock-Role") in ("answer", "watch", "readonly"):
        return True
    return False


# ---------- the knowledge base (Jarvis › 知识库, docs/knowledge.md) ----------
KB = {
    "projects": [
        {"kind": "projects", "id": "weather-app", "name": "天气 App", "one_line": "小组件时间线已按小时刷新，等中号布局的降雨条",
         "importance": "P0", "relevance": 92, "tags": ["iOS", "小组件"], "updated": ago(minutes=20), "extra": "short · active"},
        {"kind": "projects", "id": "photo-sync", "name": "照片同步脚本", "one_line": "HEIC 转 JPEG 后同步到相册",
         "importance": "P2", "relevance": 60, "tags": ["脚本"], "updated": ago(days=1), "extra": "short · active"},
        {"kind": "projects", "id": "blog", "name": "个人博客迁移到 Astro", "one_line": "32 篇文章迁完，旧链接都加了 301",
         "importance": "P2", "relevance": 55, "tags": ["前端"], "updated": ago(days=1), "extra": "short · done"},
        {"kind": "projects", "id": "reading", "name": "读书笔记", "one_line": "每季度整理一次", "importance": "P3",
         "relevance": 30, "tags": ["个人"], "updated": ago(days=3), "extra": "long · active"},
        {"kind": "projects", "id": "promo", "name": "促销邮件", "importance": "P3", "relevance": 5, "updated": ago(days=6),
         "extra": "short · ignored"},
    ],
    "people": [{"kind": "people", "id": "p_han", "name": "韩梅梅", "one_line": "产品经理，周五约了午饭", "importance": "P1",
                "relevance": 70, "tags": ["同事"], "updated": ago(hours=28)},
               {"kind": "people", "id": "lilei", "name": "李雷", "one_line": "设计，负责图标和视觉", "importance": "P2", "relevance": 70, "tags": ["同事"],
                "updated": ago(hours=3)}],
    "chats": [{"kind": "chats", "id": "oc_team", "name": "天气 App 项目群", "one_line": "今天在讨论降雨条的样式", "importance": "P1",
               "relevance": 64, "updated": ago(hours=2), "extra": "group"},
              {"kind": "chats", "id": "design-review", "name": "设计评审", "one_line": "每周三下午的设计评审群", "importance": "P2", "relevance": 60,
               "tags": ["工作"], "updated": ago(hours=1), "extra": "group"}],
    "docs": [{"kind": "docs", "id": "doc_widget", "name": "小组件设计稿 v3", "one_line": "小号、中号两种布局", "importance": "P2",
              "relevance": 60, "tags": ["iOS"], "updated": ago(days=2)}],
    "meetings": [{"kind": "meetings", "id": "m_review", "name": "小组件评审", "one_line": "降雨条改成逐小时柱状", "importance": "P1",
                  "relevance": 75, "updated": ago(days=5)}],
    "events": [],
}
KB_TAGS = {"projects": ["iOS", "前端", "个人"]}
KB_UPDATES = []  # what 打标 saved (read back at /mock/kb_updates)
KB_DETAIL = {
    ("projects", "weather-app"): {"summary": "# 天气 App\n\n给自己用的天气 App 和桌面小组件。\n\n- **现在**：小组件按小时刷新\n- **下一步**：中号布局的降雨条",
                                  "log": ["- 2026-10-24 09:10 · 飞书 · 天气 App 项目群 · 定了小组件先做小号和中号",
                                          "- 2026-10-26 15:30 · 会议 · 小组件评审 · 降雨条改成逐小时柱状",
                                          "- 2026-10-28 11:02 · Agent · 数据层 · MacBook · 数据层复用逐小时预报",
                                          "- 2026-10-29 18:40 · 邮件 · 设计稿 v3 发来了",
                                          "- 2026-10-30 10:15 · 飞书 · 韩梅梅 · 周五前要一版能装的",
                                          "- 2026-10-30 21:05 · Agent · 小组件 · MacBook · 时间线按小时刷新",
                                          "- 2026-10-31 09:30 · Agent · 小组件 · MacBook · 降雨概率格式化的测试过了"],
                                  "links": [{"kind": "people", "id": "p_han", "name": "韩梅梅", "one_line": "产品经理，周五约了午饭", "importance": "P1", "relevance": 70},
                                            {"kind": "chats", "id": "oc_team", "name": "天气 App 项目群", "one_line": "今天在讨论降雨条的样式", "importance": "P1", "relevance": 64},
                                            {"kind": "docs", "id": "doc_widget", "name": "小组件设计稿 v3", "one_line": "小号、中号两种布局", "importance": "P2", "relevance": 60}],
                                  "moments": [{"id": "mo1", "author": "王五", "text": "有人在用天气小组件吗？中号的降雨条看不太清", "at": ago(hours=30), "comments": 12, "note": "用户反馈降雨条看不清"},
                                              {"id": "mo2", "author": "匿名", "text": "推荐一个天气 App，小组件逐小时刷新", "at": ago(days=3), "comments": 3, "note": "同事推荐"},
                                              {"id": "mo3", "author": "赵六", "text": "小组件设计分享：信息密度和可读性", "at": ago(days=9), "comments": 0, "note": "设计讨论"},
                                              {"id": "mo4", "author": "孙七", "text": "iOS 小组件时间线刷新踩坑", "at": ago(days=20), "comments": 7, "note": "技术讨论"},
                                              {"id": "mo5", "author": "周八", "text": "天气数据源对比", "at": ago(days=40), "comments": 1, "note": "数据源"}],
                                  "meta": {"name": "天气 App", "importance": "P0", "relevance": 92, "tags": ["iOS", "小组件"], "kind": "short",
                                           "status": "active", "dirs": ["macbook:/Users/me/code/weather"]}},
}

LARK_UPLOADS = {}
LARK_UPLOAD_BYTES = {}
LARK_UPLOAD_ATTEMPTS = {}

# The archived messages of a chat (chats/<id>/messages/<day>.md), for search and its day page.
KB_DAYS = {
    "oc_team": {
        "2026-10-29": ["- 09:12 韩梅梅: 早，设计稿 v3 今天发", "- 09:40 我: 好，降雨条先按逐小时柱状做", "- 10:05 韩梅梅: 灰度名单我来拉"],
        "2026-10-30": ["- 10:15 韩梅梅: 周五前要一版能装的", "- 10:20 我: 可以，今晚先灰度给自己", "  明天再给你", "- 10:22 韩梅梅: 👍"],
    },
}


def kb_messages(cid):
    """(day, line number, text) of every message of a chat, continuation lines folded in."""
    out = []
    for day, lines in sorted(KB_DAYS.get(cid, {}).items()):
        for i, l in enumerate(lines):
            if l.startswith("- "): out.append([day, i + 3, l[2:]])  # after the "# title" line and a blank one
            elif out: out[-1][2] += "\n" + l.strip()
    return out


def kb_match(text, q):
    return all(w in text.lower() for w in q.lower().split())


def kb_tags(kind):
    """The tags a kind offers (the hub's KindTags, from all its entries, not the filtered list): KB_TAGS first."""
    first = KB_TAGS.get(kind, [])
    return first + sorted({t for e in KB.get(kind, []) for t in e.get("tags") or []} - set(first))


def kb_link(kind, eid):
    """An entry as a detail links it (the whole entry)."""
    return dict(next(x for x in KB[kind] if x["id"] == eid))


# The entries the Android captures add: a summary under its name, a line of timeline, what it is about now, two links.
for _kind, _id, _links in (("projects", "photo-sync", (("people", "lilei"), ("projects", "weather-app"))),
                           ("people", "lilei", (("chats", "design-review"), ("projects", "weather-app"))),
                           ("chats", "design-review", (("people", "lilei"), ("people", "p_han")))):
    _e = next(x for x in KB[_kind] if x["id"] == _id)
    KB_DETAIL[(_kind, _id)] = {"summary": "## %s\n\n%s" % (_e["name"], _e["one_line"]), "log": ["%s 更新了进展" % _e["updated"][:10]],
                               "recent": _e["one_line"], "links": [kb_link(k, i) for k, i in _links]}


# MOCK_KB_MANY_LINKS=1: 天气 App links six people, so its page folds them after four (全部 6 个 / 收起).
if os.environ.get("MOCK_KB_MANY_LINKS") == "1":
    for _i, (_name, _line) in enumerate((("示例同事甲", "后端，负责天气数据接口"), ("示例同事乙", "测试，跑小组件的回归"),
                                         ("示例同事丙", "设计，出降雨条的样式"), ("示例同事丁", "产品，排期和验收"))):
        KB["people"].append({"kind": "people", "id": "p_sample_%d" % _i, "name": _name, "one_line": _line, "importance": "P3",
                             "relevance": 20, "updated": ago(days=2)})
    KB_DETAIL[("projects", "weather-app")]["links"] += [kb_link("people", "lilei")] + \
        [kb_link("people", "p_sample_%d" % _i) for _i in range(4)]


# ---------- items ----------
_seq = [0]


def it(role, kind, ts_min, **kw):
    _seq[0] += 1
    d = {"id": f"{uuid.UUID(int=_seq[0])}#0", "seq": _seq[0], "ts": ago(minutes=ts_min), "role": role, "kind": kind}
    d.update(kw)
    return d


def tool(name, inp, result, ts_min, err=False):
    tid = "toolu_%020d" % (_seq[0] + 1)
    return [it("assistant", "tool_use", ts_min, tool_use_id=tid, tool_name=name, tool_input=inp),
            it("user", "tool_result", ts_min, tool_use_id=tid, text=result, is_error=err)]


# Whole texts of the outputs pages carry cut (GET …/items/{id}/full), by item id.
FULL = {}


def long_tool(name, inp, whole, ts_min):
    """A tool call whose output the hub cut for the page, the way it does past 4 KB."""
    items = tool(name, inp, "", ts_min)
    data = whole.encode()
    end = data.rfind(b"\n", 0, 4096)
    items[1]["text"] = data[:end].decode() + "\n…（已截断，点开看全文，共 %d 字节）" % len(data)
    items[1]["full_size"] = len(data)
    FULL[items[1]["id"]] = {k: v for k, v in items[1].items() if k != "full_size"} | {"text": whole}
    return items


EDIT_OLD = """    func makeEntry(for date: Date) -> WeatherEntry {
        WeatherEntry(date: date, temperature: store.current.temperature)
    }"""
EDIT_NEW = """    func makeEntry(for date: Date) -> WeatherEntry {
        let hours = store.hourly.prefix(6)
        return WeatherEntry(date: date,
                            temperature: store.current.temperature,
                            rain: hours.map(\\.precipitationChance))
    }"""

ITEMS = {}
ITEMS[WIDGET] = (
    [it("user", "text", 14, text="给天气 App 加一个主屏幕小组件：显示当前温度，下面是接下来 6 小时的降雨概率。中号和小号两种尺寸。")]
    + [it("assistant", "thinking", 14, text="先看看现在的数据层有没有逐小时的预报，再决定小组件的时间线怎么刷新。")]
    + tool("Grep", {"pattern": "hourly", "path": "Sources"}, "Sources/Weather/WeatherStore.swift:18:    var hourly: [HourlyForecast]\nSources/Weather/API/Forecast.swift:7:struct HourlyForecast: Codable", 13)
    + tool("Read", {"file_path": "/Users/me/code/weather/Sources/Weather/WeatherStore.swift"}, "1\timport Foundation\n2\t\n3\t@Observable final class WeatherStore {\n…", 13)
    + [it("assistant", "text", 12, text="数据层已经有逐小时预报（`hourly`），直接复用。我按这个顺序来：")]
    + tool("TodoWrite", {"todos": [
        {"content": "新建 Widget Extension 和共享的 App Group", "status": "completed", "activeForm": "新建 Widget Extension"},
        {"content": "时间线 Provider：每小时刷新一次", "status": "completed", "activeForm": "写时间线 Provider"},
        {"content": "小号 / 中号两种布局", "status": "in_progress", "activeForm": "做两种尺寸的布局"},
        {"content": "跑测试，确认降雨概率格式化", "status": "pending", "activeForm": "跑测试"}]}, "Todos have been modified successfully.", 12)
    + tool("Edit", {"file_path": "/Users/me/code/weather/WeatherWidget/Provider.swift", "old_string": EDIT_OLD, "new_string": EDIT_NEW},
           "The file /Users/me/code/weather/WeatherWidget/Provider.swift has been updated.", 8)
    + tool("Bash", {"command": "xcodebuild test -scheme Weather -destination 'platform=iOS Simulator,name=iPhone 17' -quiet", "description": "跑全部测试"},
           "Test Suite 'All tests' passed.\n    Executed 48 tests, with 0 failures (0 unexpected) in 6.214 seconds", 3)
    + [it("assistant", "text", 0, text="小组件的时间线已经能按小时刷新了。测试全部通过（48 个），接下来把中号布局的降雨条做成和 App 里一样的样式。")]
)
ITEMS[TESTS] = (
    [it("user", "text", 5, text="给网络层补单元测试，覆盖重试和超时")]
    + tool("Glob", {"pattern": "Sources/Weather/API/*.swift"}, "Sources/Weather/API/Client.swift\nSources/Weather/API/Retry.swift\nSources/Weather/API/Forecast.swift", 4)
    + long_tool("Bash", {"command": "xcodebuild test -scheme Weather -only-testing:WeatherTests/APITests", "description": "跑网络层现有的测试"},
                "".join("Test Case '-[WeatherTests.APITests test%03d_fetchForecastRetries]' passed (0.%03d seconds).\n" % (i, i % 1000) for i in range(240))
                + "Test Suite 'APITests' passed.\n    Executed 240 tests, with 0 failures (0 unexpected) in 4.812 seconds\n", 3)
    + [it("assistant", "text", 2, text="开始写测试前想确认一下用哪个测试框架。")]
)
ITEMS[BLOG] = (
    [it("user", "text", 50, text="把博客从 Jekyll 迁移到 Astro，旧链接不能失效")]
    + tool("Bash", {"command": "npm run build", "description": "构建站点"}, "✓ 32 page(s) built in 4.81s", 15)
    + [it("assistant", "text", 12, text="迁移完成：\n\n- **32 篇文章**都能正常构建，代码高亮、脚注、图片说明都保留了\n- 旧的 `/2023/05/xxx.html` 链接全部加了 **301 跳转**\n- Lighthouse 性能分从 **71 提到 98**\n\n要我顺便把 RSS 也换成 Astro 的官方插件吗？")]
)
ITEMS[PHOTOS] = [it("user", "text", 10, text="照片同步脚本要支持 HEIC，导出的时候转成 JPEG")] + [it("assistant", "text", 6, text="计划写好了，等你批准后开始改。")]
ITEMS[ORDERS] = (
    [it("user", "text", 20, text="/orders 接口最近 P95 到了 2 秒，查一下")]
    + tool("Bash", {"command": "go test ./internal/orders -run TestList -bench . -benchmem"}, "BenchmarkList-8   	     120	   9812345 ns/op", 6)
    + [it("assistant", "text", 1, text="慢在订单列表的 N+1 查询，正在改成一次 JOIN 并补索引。")]
)
# MOCK_RECAP_LONG=1: earlier exchanges before it, so the review chat (which ends with a recap) is taller than a screen and
# can be scrolled up (RecapInFlowTests, #1360).
_REVIEW_BEFORE = [x for n in range(8) for x in (
    it("user", "text", 400 - n * 30, text=f"第 {n + 1} 个提交改了什么？"),
    it("assistant", "text", 398 - n * 30, text=f"第 {n + 1} 个提交把天气缓存的过期时间从 10 分钟改成按接口返回的 max-age，"
       "失败时退回旧值并在日志里记一条警告；测试补了过期、刷新失败两种情况，都通过了。"),
)] if os.environ.get("MOCK_RECAP_LONG") else []
ITEMS[REVIEW] = _REVIEW_BEFORE + [it("user", "text", 100, text="看一下 PR #42")] + [it("assistant", "text", 95, text="PR #42 看完了：逻辑没问题，留了两条关于命名的小建议。")] + [
    it("system", "recap", 30, text="在审 PR #42：逻辑没问题，留了两条命名建议（`fetchAll` → `loadAll`，`tmp` → `cached`）。下一步等作者改完再看一遍，顺便确认新加的重试测试在 CI 上稳定。")]
# MOCK_RECAPS=1: three recaps in a row on the review chat (one line, newest first in its drawer).
if os.environ.get("MOCK_RECAPS"):
    ITEMS[REVIEW] += [it("system", "recap", 11, text="作者改了 `fetchAll` 的命名，`tmp` 还没改。CI 上新的重试测试跑了 3 次都过。"),
                      it("system", "recap", 3, text="两条建议都改完了，CI 绿。等你看一眼就可以合。")]
ITEMS[CODEX_LIVE] = (
    [it("user", "text", 12, text="把三个环境的部署变量合到一个 env 文件里")]
    + tool("Bash", {"command": "ls deploy/env"}, "dev.env\nprod.env\nstaging.env", 8)
    + [it("assistant", "text", 1, text="三个环境的变量合到一个 env 文件里了，正在核对 staging。")]
)
ITEMS[CODEX_HISTORY] = [it("user", "text", 60 * 6, text="日志采集改成按天切分")] + [
    it("assistant", "text", 60 * 5, text="日志采集改成按天切分，旧文件压缩后保留 30 天。")]
ITEMS[DSH_SESSION] = [it("user", "text", 5, text="用 finance 目录里的表格生成第三季度报表")] + [
    it("assistant", "text", 2, text="要读取 finance 目录里的表格，等你授权。")]
ITEMS[RECIPE] = [it("user", "text", 60 * 27, text="菜谱网站加个搜索")] + [it("assistant", "text", 60 * 26, text="搜索做好了，支持按食材和用时筛选。")]

ITEMS[ASK1] = (
    [it("user", "text", 4, text="今天有什么需要我处理的？")]
    + tool("mcp__jarvis__agents_list", {}, "6 个 Agent：2 个需要你，2 个工作中，1 个完成未看", 4)
    + tool("mcp__jarvis__lark_chats", {"unread": True}, "未读 4，@我 1", 4)
    + tool("mcp__jarvis__phone_calendar_events", {}, "今天 2 个日程", 4)
    + [it("assistant", "text", 3, text="""今天有 **3 件事**需要你：

1. **补齐网络层的单元测试**（MacBook）在等你选测试框架，我建议用 Swift Testing。
2. **照片同步脚本**（Mac Studio）的计划写好了，等你批准。
3. 韩梅梅在飞书问你**周五的发布能不能赶上**，她下午要和客户确认。

另外博客迁移已经做完，Lighthouse 98 分，有空可以看一眼。

今天的日程：
- 14:00 设计评审（会议室 3）
- 16:30 和李雷 1:1""")]
)
# MOCK_TASKS=1: the unified entry (docs/unified-entry.md, #930). The main conversation dispatches tasks: a started plan
# of two (the widget fix working, the unit tests waiting for an answer — ix_tests), a read-only one that finished with a
# receipt, an answered card, a message routed straight to a task, a reminder done on the phone, and an open plan at the
# end. Served at /api/v1/assistant/conversations/{id}/feed and /api/v1/task-plans/…; the tasks are todos with origin.
MOCK_TASKS = os.environ.get("MOCK_TASKS") == "1"
TASK_PLANS = {}
TASK_FEED = {}
if MOCK_TASKS:
    def _task_todo(tid, title, notes, mid, sid, cwd, minutes, plan):
        return {"id": tid, "title": title, "notes": notes, "done_at": None, "created_at": ago(minutes=minutes),
                "updated_at": ago(minutes=1), "origin": ASK1, "plan_id": plan, "spaces": [],
                "agents": [{"machine_id": mid, "session_id": sid, "linked_at": ago(minutes=minutes), "released_at": None,
                            "title": title, "cwd": cwd, "agent": "claude", "start_error": "", "source": "manual", "via": ""}]}
    TODOS_INIT += [
        _task_todo("todo_task_widget", "修小组件横屏崩溃", "天气 App 的主屏幕小组件在横屏时崩溃，修好并补测试。", "macbook", WIDGET,
                   "/Users/me/code/weather", 44, "plan_mock_1"),
        _task_todo("todo_task_tests", "补齐网络层的单元测试", "网络层的单元测试补到 80% 覆盖。", "macbook", TESTS,
                   "/Users/me/code/weather", 44, "plan_mock_1"),
        _task_todo("todo_task_release", "整理发布说明", "把这周合并的 PR 整理成发布说明，只读。", "macbook", RELEASE,
                   "/Users/me/code/weather", 30, "plan_mock_2"),
        _task_todo("todo_task_blog", "博客迁移到 Astro", "把博客从 Hexo 迁到 Astro。", "studio", BLOG,
                   "/Users/me/code/blog", 60 * 26, "plan_mock_0"),
        # A task whose agent did not start (#1077): the hub ended it, done with why and no agent.
        dict(_task_todo("todo_task_align", "设置页按钮对齐", "设置页底部两个按钮和上面的列表对齐。", "macbook", "",
                        "/Users/me/code/weather", 8, "plan_mock_4"),
             done_at=ago(minutes=7.9), start_error="rpc: connection closed", agents=[]),
    ]
    # MOCK_TASKS_DOCK=2: only the two tasks going on (the widget fix and the unit tests), for the dock with few pills;
    # =pair: one task (the widget fix) and one agent opened by hand that waits for the user (the photo sync; the
    # /orders agent and the unit tests' go idle), the main conversation's dock with a task pill and an agent pill (#1113);
    # =many: four more tasks going on (working, needing you, two still opening), for a dock wider than the screen.
    # Without it the dock has the four tasks not done and, after them, the two agents opened by hand (photo sync, /orders).
    _dock = os.environ.get("MOCK_TASKS_DOCK", "")
    if _dock == "2":
        TODOS_INIT[:] = [t for t in TODOS_INIT if t.get("origin") != ASK1 or t["id"] in ("todo_task_widget", "todo_task_tests")]
    elif _dock == "pair":
        TODOS_INIT[:] = [t for t in TODOS_INIT if t.get("origin") != ASK1 or t["id"] == "todo_task_widget"]
        for _s in SESSIONS:
            if _s["session_id"] in (ORDERS, TESTS): _s.update(state="idle", status="idle", pending_interactions=0)
    elif _dock == "many":
        TODOS_INIT += [
            _task_todo("todo_task_orders", "排查 /orders 接口变慢", "", "server", ORDERS, "/home/me/code/shop-api", 20, "plan_mock_2"),
            _task_todo("todo_task_photos", "照片同步支持 HEIC", "", "studio", PHOTOS, "/Users/me/code/photo-sync", 18, "plan_mock_2"),
            dict(_task_todo("todo_task_pay", "接入支付回调", "", "macbook", "", "/Users/me/code/shop-api", 1, "plan_mock_2"), agents=[]),
            dict(_task_todo("todo_task_skeleton", "首页加骨架屏", "", "macbook", "", "/Users/me/code/weather", 1, "plan_mock_2"), agents=[]),
        ]
    TODOS = copy.deepcopy(TODOS_INIT)

    def _plan(pid, state, minutes, tasks):
        return {"id": pid, "conversation": ASK1, "state": state, "created_at": ago(minutes=minutes), "updated_at": ago(minutes=minutes),
                "tasks": tasks}

    def _ptask(title, readonly, why, todo=None, permission="acceptEdits"):
        t = {"title": title, "prompt": title, "machine": "macbook", "cwd": "/Users/me/code/weather", "launcher": "",
             "model": "", "permission": "" if readonly else permission, "readonly": readonly, "why": why}
        if todo: t["todo_id"] = todo
        return t

    TASK_PLANS.update({
        "plan_mock_0": _plan("plan_mock_0", "started", 60 * 26, [
            dict(_ptask("博客迁移到 Astro", False, "博客在 Mac Studio 上。", "todo_task_blog"), machine="studio",
                 cwd="/Users/me/code/blog")]),
        "plan_mock_1": _plan("plan_mock_1", "started", 44, [
            _ptask("修小组件横屏崩溃", False, "weather 这三天都在 MacBook 上开发；iOS 的修复你上次也用 Opus。", "todo_task_widget"),
            _ptask("补齐网络层的单元测试", False, "同一个仓库另开一个 Agent，和上一个互不打扰。", "todo_task_tests")]),
        "plan_mock_2": _plan("plan_mock_2", "started", 30, [
            _ptask("整理发布说明", True, "只读：只看这周合并的 PR。", "todo_task_release")]),
        "plan_mock_4": _plan("plan_mock_4", "started", 8, [
            dict(_ptask("设置页按钮对齐", False, "weather 在 MacBook 上。", "todo_task_align"), error="rpc: connection closed")]),
        "plan_mock_3": _plan("plan_mock_3", "open", 2, [
            _ptask("处理 PR #42 的 review 意见", False, "PR #42 在 weather 仓库；review 类的活你常用 Codex。")]),
    })

    def _feed(fid, minutes, kind, ref, body=None):
        return {"id": fid, "conversation": ASK1, "at": ago(minutes=minutes), "kind": kind, "ref": ref, "body": body or {}}

    _local = datetime.now().astimezone()
    _midnight = _local.replace(hour=0, minute=0, second=0, microsecond=0)
    _today_min = (NOW - _midnight.astimezone(timezone.utc)).total_seconds() / 60
    TASK_TRUST = [{"key": "macbook|/Users/me/code/weather|read", "machine": "macbook", "cwd": "/Users/me/code/weather", "readonly": True},
                  {"key": "studio|/Users/me/code/blog|edit", "machine": "studio", "cwd": "/Users/me/code/blog", "readonly": False}]
    TASK_FEED[ASK1] = [
        _feed("feed_m0a", 60 * 26 - 0.5, "plan", "plan_mock_0"),
        _feed("feed_m0b", 60 * 26 - 0.6, "task", "todo_task_blog"),
        _feed("feed_today", _today_min, "today", _midnight.strftime("%Y-%m-%d"), {
            "date": _midnight.strftime("%Y-%m-%d"),
            "done": [{"id": "todo_task_blog", "title": "博客迁移到 Astro"}],
            "waiting": [{"id": "todo_task_tests", "title": "补齐网络层的单元测试"}],
            "working": 1,
            "meetings": [{"start": later(hours=2), "end": later(hours=3), "title": "设计评审"},
                         {"start": later(hours=4), "end": later(hours=4.5), "title": "和李雷 1:1"}],
            "at_me": [{"name": "发布群", "unread": 3, "preview": "韩梅梅：周五的发布能赶上吗？"}],
            "unread": 4}),
        _feed("feed_m1", 43.5, "plan", "plan_mock_1"),
        _feed("feed_m2", 43.4, "task", "todo_task_widget"),
        _feed("feed_m3", 43.3, "task", "todo_task_tests"),
        _feed("feed_m4", 29.5, "plan", "plan_mock_2"),
        _feed("feed_m5", 29.4, "task", "todo_task_release"),
        # An answered card from before #1231 (only the line), and one with every question and answer in full.
        _feed("feed_m6", 25, "answered", "todo_task_widget", {"question": "使用 Bash", "answer": "批准了 · 以后同类不再问"}),
        _feed("feed_m6b", 24, "answered", "todo_task_tests", {
            "question": "网络层的测试先补哪一块？",
            "answer": "先补请求重试和超时（推荐）；用本地假服务器，不连真实接口；覆盖率目标 80%，生成的代码不算",
            "items": [
                {"question": "网络层的测试先补哪一块？", "answer": "先补请求重试和超时（推荐）"},
                {"question": "测试里的网络请求怎么处理？\n真实接口有限流，跑一次全量会被封一小时。",
                 "answer": "用本地假服务器，不连真实接口"},
                {"question": "覆盖率按什么算？", "answer": "覆盖率目标 80%，生成的代码不算\n缓存层先不管，下周再补"},
            ]}),
        _feed("feed_m7", 20, "receipt", "todo_task_release",
              {"title": "整理发布说明", "state": "done", "machine": "MacBook",
               "summary": "整理好了：这周合并了 7 个 PR，分成新功能、修复和其他三组，写在 docs/release-notes.md 里，等你过目。",
               "pr": "https://github.com/example/weather/pull/43"}),
        _feed("feed_m7b", 12, "message", "lark:mock-task-msg", {
            "todo_id": "todo_task_widget", "source": "lark", "account": "飞书", "chat": "客户端发版群", "sender": "韩梅梅",
            "text": "小组件横屏崩溃今天能修好吗？下午想发一版 TestFlight",
            "draft": "在修了，测试已经过了，十点前提 PR，下午发版来得及。"}),
        _feed("feed_m8", 10, "routed", "todo_task_tests", {"text": "Mock 用协议注入，不要用单例"}),
        _feed("feed_m8a", 8, "plan", "plan_mock_4"),
        _feed("feed_m8b", 7.95, "task", "todo_task_align"),
        _feed("feed_m8c", 7.9, "receipt", "todo_task_align",
              {"title": "设置页按钮对齐", "state": "failed", "summary": "没开起来：rpc: connection closed"}),
        _feed("feed_m9", 1.8, "plan", "plan_mock_3"),
    ]
    ITEMS[ASK1] = (
        [it("user", "text", 60 * 26, text="博客迁移到 Astro，在 Mac Studio 上做")]
        + tool("mcp__jarvis__task_plan", {"tasks": []}, "Plan plan_mock_0 is on the user's screen as a card.", 60 * 26 - 0.3)
        + [it("assistant", "text", 60 * 26 - 0.4, text="好，计划在下面。")]
        + [it("user", "text", 45, text="小组件横屏会崩，帮我修一下；网络层的单元测试也补一下")]
        + tool("mcp__jarvis__task_plan", {"tasks": []}, "Plan plan_mock_1 is on the user's screen as a card.", 44)
        + [it("assistant", "text", 44, text="拆成两件事，都在 MacBook 的 weather 仓库里开。")]
        + [it("user", "text", 30, text="这周的发布说明也整理一下")]
        + tool("mcp__jarvis__task_plan", {"tasks": []}, "Started 1 task(s) without asking.", 30)
        + [it("assistant", "text", 29.6, text="发布说明我来整理。只读、不改东西，所以直接开始了。")]
        + [it("user", "text", 8.2, text="设置页底部的按钮和列表对齐一下")]
        + tool("mcp__jarvis__task_plan", {"tasks": []}, "Started 1 task(s) without asking.", 8.1)
        + [it("user", "text", 5, text="周六上午提醒我给爸妈打电话")]
        + tool("mcp__jarvis__phone_reminders_create", {"title": "给爸妈打电话", "due": "周六 10:00"},
               json.dumps({"id": "mock-reminder-1", "title": "给爸妈打电话", "due": later(hours=60), "completed": False,
                           "list": "提醒事项", "priority": 0}, ensure_ascii=False), 5)
        + [it("assistant", "text", 4.5, text="加好了：周六 10:00 提醒你给爸妈打电话。")]
        + [it("user", "text", 3, text="顺便把 PR #42 的 review 意见处理掉")]
        + tool("mcp__jarvis__task_plan", {"tasks": []}, "Plan plan_mock_3 is on the user's screen as a card.", 2)
        + [it("assistant", "text", 1.9, text="这个要改代码，计划在下面，你点开始就开。")]
    )
    # MOCK_TASKS_CUT=1: the model service cut the release-notes task off (#1516): its agent's last words are the API
    # error (the hub's turn_error) and its receipt is interrupted; 继续 (POST …/retry) makes it work and then finish.
    if os.environ.get("MOCK_TASKS_CUT") == "1":
        _cut_text = "API Error: Connection lost mid-response. The response above may be incomplete."
        for _s in SESSIONS:
            if _s["session_id"] == RELEASE:
                _s.update(last_text=_cut_text, turn_error=_cut_text)
        ITEMS[RELEASE] = ITEMS.get(RELEASE, []) + [it("assistant", "text", 3, text=_cut_text)]
        CUT_SESSION = copy.deepcopy(next(x for x in SESSIONS if x["session_id"] == RELEASE))  # GET /mock/cut puts it back
        for _f in TASK_FEED[ASK1]:
            if _f["id"] == "feed_m7":
                _f["body"] = {"title": "整理发布说明", "state": "interrupted", "machine": "MacBook",
                              "summary": "模型服务出错，中断了", "error": _cut_text}
    # MOCK_TASKS_AT=<minutes>: the conversation as it was that many minutes ago (newer items and feed left out), to
    # see its earlier parts at the bottom of the screen without scrolling.
    _cut = float(os.environ.get("MOCK_TASKS_AT") or 0)
    if _cut:
        _cut_at = ago(minutes=_cut)
        ITEMS[ASK1] = [x for x in ITEMS[ASK1] if (x.get("ts") or "") <= _cut_at]
        TASK_FEED[ASK1] = [x for x in TASK_FEED[ASK1] if x["at"] <= _cut_at]


RETRY_TASK_STARTED = "a1f3c2d4-0000-4000-8000-0000000000a1"
RETRY_MODE = {"mode": os.environ.get("MOCK_RETRY", "")}


def retry_task(h, tid):
    """POST /api/v1/todos/{id}/retry (#1396): a task that did not start reopens at once without its error (its plan's
    too), and its agent comes up a moment later in a new session, working. MOCK_RETRY=fail: that start fails again with
    a new error; =offline: refused, the machine offline (or GET /mock/retry?mode=…, which also puts the failed task back
    as it was: scripts/test/web_task_retry_e2e.py). A task already started again answers as it is."""
    t = next((x for x in TODOS if x["id"] == tid), None)
    if not t:
        return h.send_json({"error": "todo not found"}, 404)
    mode = RETRY_MODE["mode"]
    cut = [x for x in SESSIONS if x.get("turn_error") and any(a["session_id"] == x["session_id"] for a in t.get("agents", []))]
    if cut and not t.get("done_at"):
        # 继续 on a task the model service cut off (#1516): its agent works, and a moment later finishes.
        s0 = cut[0]
        s0.pop("turn_error", None)
        s0.update(status="working", state="working", last_text="接着整理发布说明。", updated_at=ago())
        push_machine(s0["machine_id"])

        def finished():
            time.sleep(2)
            s0.update(status="done", state="unread", updated_at=ago(),
                      last_text="整理好了：这周合并了 7 个 PR，写在 docs/release-notes.md 里。")
            push_machine(s0["machine_id"])

        threading.Thread(target=finished, daemon=True).start()
        return h.send_json({"todo": format_todo(t)})
    if not t.get("start_error"):
        if t.get("done_at") or not t.get("plan_id"):
            return h.send_json({"error": "只有助手派出、没开起来的任务能重试"}, 409)
        return h.send_json({"todo": format_todo(t)})
    if mode == "offline":
        return h.send_json({"error": "「MacBook」现在离线，等它连上再重试"}, 409)
    plan = TASK_PLANS.get(t.get("plan_id"))

    def plan_error(err):
        if not plan:
            return
        for pt in plan["tasks"]:
            if pt.get("todo_id") == tid:
                pt["error"] = err
        for send, _ in list(LIVE):
            try: send({"type": "task_plan", "plan": plan})
            except Exception: pass

    t.update(done_at=None, start_error="", reopened_at=ago(), updated_at=ago())
    plan_error("")
    push_todos()

    def started():
        time.sleep(1.5)
        if mode == "fail":
            err = "claude did not start within 3m0s: the tab's shell had not run it yet (is the machine busy?)"
            t.update(done_at=ago(), start_error=err, updated_at=ago())
            plan_error(err)
        else:
            if not any(x["session_id"] == RETRY_TASK_STARTED for x in SESSIONS):
                SESSIONS.append(sess("macbook", RETRY_TASK_STARTED, t["title"], "/Users/me/code/weather", "working", "working",
                                     "weather", 1, "align", 9, 0, "在看设置页底部两个按钮的布局约束。"))
            t["agents"] = [{"machine_id": "macbook", "session_id": RETRY_TASK_STARTED, "linked_at": ago(), "released_at": None,
                            "title": t["title"], "cwd": "/Users/me/code/weather", "agent": "claude", "start_error": "",
                            "source": "manual", "via": ""}]
            push_machine("macbook")
        push_todos()

    threading.Thread(target=started, daemon=True).start()
    h.send_json({"todo": format_todo(t)})


def tasks_area(h, method, p, raw):
    """The unified entry's endpoints (MOCK_TASKS=1): the feed, starting / dismissing a plan, routing to a task."""
    if not MOCK_TASKS:
        return False
    if method == "GET" and p.startswith("/api/v1/assistant/conversations/") and p.endswith("/feed"):
        conv = p.split("/")[5]
        items = TASK_FEED.get(conv, [])
        plans = {i["ref"]: TASK_PLANS[i["ref"]] for i in items if i["kind"] == "plan" and i["ref"] in TASK_PLANS}
        h.send_json({"items": items, "plans": plans})
        return True
    if method == "POST" and p.startswith("/api/v1/assistant/conversations/") and p.endswith("/today"):
        conv = p.split("/")[5]
        item = next((i for i in TASK_FEED.get(conv, []) if i["kind"] == "today"), None)
        h.send_json({"item": item, "new": False} if item else {"error": "no today in the mock"}, 200 if item else 503)
        return True
    if p == "/api/v1/task-trust":
        if method == "DELETE":
            key = parse_qs(urlparse(h.path).query).get("key", [""])[0]
            TASK_TRUST[:] = [k for k in TASK_TRUST if k["key"] != key]
            h.send_json({"ok": True})
        else:
            h.send_json({"kinds": TASK_TRUST})
        return True
    if method == "GET" and p.startswith("/api/v1/task-plans/"):
        plan = TASK_PLANS.get(p.split("/")[4])
        h.send_json({"plan": plan} if plan else {"error": "plan not found"}, 200 if plan else 404)
        return True
    if method == "POST" and p.startswith("/api/v1/task-plans/") and p.endswith(("/start", "/dismiss")):
        pid = p.split("/")[4]
        plan = TASK_PLANS.get(pid)
        if not plan:
            h.send_json({"error": "plan not found"}, 404)
            return True
        if plan["state"] != "open":
            h.send_json({"error": "this plan was already started or dismissed"}, 409)
            return True
        plan["state"] = "dismissed" if p.endswith("/dismiss") else "started"
        h.send_json({"plan": plan})
        return True
    if method == "POST" and p.startswith("/api/v1/todos/") and p.endswith("/retry"):
        retry_task(h, p.split("/")[4])
        return True
    if p == "/mock/cut" and os.environ.get("MOCK_TASKS_CUT") == "1":
        SESSIONS[:] = [copy.deepcopy(CUT_SESSION) if x["session_id"] == RELEASE else x for x in SESSIONS]
        push_machine("macbook")
        h.send_json({"ok": True})
        return True
    if p == "/mock/retry":
        RETRY_MODE["mode"] = parse_qs(urlparse(h.path).query).get("mode", [""])[0]
        base = next(x for x in TODOS_INIT if x["id"] == "todo_task_align")
        TODOS[:] = [copy.deepcopy(base) if x["id"] == base["id"] else x for x in TODOS]
        for pt in TASK_PLANS["plan_mock_4"]["tasks"]:
            pt["error"] = base["start_error"]
        SESSIONS[:] = [x for x in SESSIONS if x["session_id"] != RETRY_TASK_STARTED]
        push_todos()
        h.send_json({"ok": True, "mode": RETRY_MODE["mode"]})
        return True
    if method == "POST" and p.startswith("/api/v1/assistant/conversations/") and p.endswith("/route"):
        body = json.loads(raw or b"{}")
        conv = p.split("/")[5]
        item = {"id": "feed_r%d" % len(TASK_FEED.get(conv, [])), "conversation": conv, "at": ago(), "kind": "routed",
                "ref": body.get("todo_id"), "body": {"text": body.get("text", "")}}
        TASK_FEED.setdefault(conv, []).append(item)
        h.send_json({"item": item})
        return True
    return False


# MOCK_MAIN_ACTIONS=1: the hub can compact the main conversation and start a new one (#1727, the apps' side #1762):
# the features assistant_compact / assistant_main_new; POST …/compact runs for MOCK_COMPACT_SECONDS (default 3) and
# ends done (MOCK_COMPACT_FAIL=1: failed); POST /api/v1/assistant/main/new archives the main one (409 main_changed when
# `expect` is not it). MOCK_COMPACTION=running|done|failed: the main conversation starts in that state (screenshots).
MAIN_ACTIONS = os.environ.get("MOCK_MAIN_ACTIONS") == "1"


def utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def set_compaction(sid, state, error=""):
    for s in ASSISTANT:
        if s["session_id"] != sid:
            continue
        c = {"state": state, "started_at": (s.get("compaction") or {}).get("started_at") if state != "running" else utc_now()}
        if state != "running":
            c["finished_at"] = utc_now()
        if error:
            c["error"] = error
        s["compaction"] = c
        push_machine(s["machine_id"])


def main_actions_area(h, method, p, raw):
    if not MAIN_ACTIONS or method != "POST":
        return False
    if p.startswith("/api/v1/assistant/conversations/") and p.endswith("/compact"):
        sid = p.split("/")[5]
        s = next((x for x in ASSISTANT if x["session_id"] == sid), None)
        if s is None:
            h.send_json({"code": "gone", "error": "这段对话的记录不在了"}, 409)
            return True
        if (s.get("compaction") or {}).get("state") == "running":
            h.send_json({"code": "compacting", "error": "已经在压缩了"}, 409)
            return True
        set_compaction(sid, "running")
        fail = os.environ.get("MOCK_COMPACT_FAIL") == "1"
        threading.Timer(float(os.environ.get("MOCK_COMPACT_SECONDS", "3")), lambda: set_compaction(
            sid, "failed" if fail else "done", "Claude Code 没有写下压缩的结果" if fail else "")).start()
        h.send_json({"ok": True})
        return True
    if p == "/api/v1/assistant/main/new":
        body = json.loads(raw or b"{}")
        old = ASSISTANT_CONFIG["main"]
        if not old or body.get("expect") != old:
            h.send_json({"code": "main_changed", "error": "主对话已经在别的设备上换过了"}, 409)
            return True
        today = datetime.now()
        for s in ASSISTANT:
            if s["session_id"] == old:
                s.update(title="旧主对话 · 至 %d月%d日" % (today.month, today.day), archived=True)
                push_machine(s["machine_id"])
        ASSISTANT_CONFIG["main"] = None
        h.send_json({"ok": True, "archived": old, "carried": body.get("carry") == "summary"})
        return True
    return False


if MAIN_ACTIONS and os.environ.get("MOCK_COMPACTION") in ("running", "done", "failed"):
    _state = os.environ["MOCK_COMPACTION"]
    _c = {"state": _state, "started_at": utc_now()}
    if _state != "running":
        _c["finished_at"] = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat().replace("+00:00", "Z")  # still recent once the app is up
    if _state == "failed":
        _c["error"] = "Claude Code 没有写下压缩的结果"
    next(x for x in ASSISTANT if x["session_id"] == ASK1)["compaction"] = _c


ITEMS[ASK2] = [it("user", "text", 60 * 5, text="⏰ 早报")] + [it("assistant", "text", 60 * 5, text="早上好！今天 2 个会议，3 封邮件需要回复。")]
ITEMS[ASK3] = [it("user", "text", 60 * 29, text="帮我约周五和韩梅梅吃饭")] + [it("assistant", "text", 60 * 28, text="已经在日历里加好了。")]
# MOCK_LARK_AGENT=1: 帮我约周五… is a Feishu /agent conversation instead (prompts/lark/chat_agent.md): the
# instructions and context in <jarvis-context> blocks, only the request outside them (the apps fold the blocks, #876).
if os.environ.get("MOCK_LARK_AGENT") == "1":
    _lark_ctx = [
        ("instructions", "给 Agent 的说明", "", "示例用户在飞书「发布群」里用 /agent 叫你。这不是在电脑上开的会话，你只知道下面给出的上下文。\n\n"
         "他的请求是这条消息最后、所有 <jarvis-context> 标签外面的那段文字；其余标签里是 hub 收集好的上下文。\n\n## 怎么做\n\n"
         "- 能做的直接做掉：查资料、读代码、看日志、跑命令。\n- 做完用 lark_agent_reply 回复一次。"),
        ("context", "请求的位置", "", "位置：群聊「发布群」（feed_id 7000000000000000001）；请求消息 id 7000000000000000002，2026-11-03 16:48 发出。"),
        ("context", "前面的聊天", "", "\n".join(f"11-03 16:{10 + n:02d} {'韩梅梅' if n % 2 else '李雷'}：第 {n + 1} 条讨论构建失败的消息" for n in range(30))),
        ("context", "请求引用的消息", "", "韩梅梅：构建在 lint 那一步挂了，帮忙看下是哪里被拦截了"),
        ("doc", "文档 · 发布手册", "https://example.feishu.cn/docx/AbC123", "# 发布手册\n\n1. 冻结提交\n2. 跑全部测试\n3. 上传构建"),
        ("context", "会话档案 · 发布群", "", "# 发布群\n\n## 这是什么\n\n每周五发版的协调群。"),
        ("context", "项目 · 周五发版", "", ""),
    ]
    _lark_text = "".join(
        f'<jarvis-context kind="{k}" title="{t}"' + (f' url="{u}"' if u else "") + f">\n{b}\n</jarvis-context>\n"
        for k, t, u, b in _lark_ctx) + "看看哪里被拦截了"
    ITEMS[ASK3] = [it("user", "text", 60 * 29, text=_lark_text),
                   it("assistant", "text", 60 * 28, text="lint 那一步被新加的隐私扫描拦下了：`site/` 里有一张截图带了内网地址。已经换成占位图，重跑通过。")]
ITEMS[ASK4] = [x for n in range(1, 31) for x in (
    it("user", "text", 60 * 50 + 61 - 2 * n, text=f"第 {n} 本也整理一下"),
    it("assistant", "text", 60 * 50 + 60 - 2 * n, text=f"第 {n} 本整理好了：\n\n- 三个主要观点\n- 两段摘抄\n- 一条和上一本的联系\n\n要接着整理第 {n + 1} 本吗？"))]

INTERACTION_HISTORY = [  # GET /api/v1/interactions/history: requests already answered
    {"id": "ix_blog_done", "machine_id": "studio", "session_id": BLOG, "session_title": "博客迁移到 Astro",
     "cwd": "/Users/me/code/blog", "kind": "permission", "created_at": ago(hours=6), "tool_name": "Bash",
     "tool_input": {"command": "npm run build", "description": "构建站点"}, "resolution": "allow", "resolved_at": ago(hours=6)},
]
INTERACTIONS = [
    {"id": "ix_tests", "machine_id": "macbook", "session_id": TESTS, "session_title": "补齐网络层的单元测试",
     "cwd": "/Users/me/code/weather", "kind": "question", "created_at": ago(minutes=2), "expires_at": later(minutes=28),
     "tool_name": "AskUserQuestion", "tool_use_id": "toolu_q1",
     "questions": [{"question": "网络层的测试用哪个框架？", "header": "测试框架", "multi_select": False, "options": [
         {"label": "Swift Testing (Recommended)", "description": "新代码统一用 @Test，参数化测试写起来更短"},
         {"label": "XCTest", "description": "和现有的 UI 测试保持一致"}]}]},
    {"id": "ix_photos", "machine_id": "studio", "session_id": PHOTOS, "session_title": "照片同步脚本支持 HEIC",
     "cwd": "/Users/me/code/photo-sync", "kind": "plan", "created_at": ago(minutes=6), "expires_at": later(minutes=24),
     "tool_name": "ExitPlanMode", "tool_use_id": "toolu_p1",
     "plan": "## 支持 HEIC\n\n1. 用 `sips` 把 HEIC 转成 JPEG，质量 90，保留 EXIF\n2. 转换放到导出前，原文件不动\n3. 已经转过的按内容哈希跳过\n4. 补测试：竖拍、实况照片、没有 EXIF 的图"},
]

if os.environ.get("MOCK_SETTINGS_INPUT"):
    INTERACTIONS.append({
        "id": "ix_settings_input", "machine_id": "macbook", "session_id": REVIEW,
        "session_title": "检查 PR #42 的改动", "kind": "permission", "tool_name": "jarvis_settings",
        "summary": "添加邮箱 me@example.com，填上授权码后先连一遍再保存",
        "created_at": ago(minutes=1), "expires_at": later(minutes=15),
        "fields": [{"key": "password", "label": "密码 / 授权码", "placeholder": "填写邮箱授权码", "secret": True}],
    })

# MOCK_CODEX=1: the Codex session's question (Plan mode, two questions) and an approval, as a node reads them off the
# Codex TUI (docs/codex.md「提问和审批」); the first answer to the approval is refused as if the computer's input box held
# a draft (409 input_draft), the next one goes through (GET /mock/resolved has them all).
if os.environ.get("MOCK_CODEX"):
    INTERACTIONS.append(
        {"id": "cxa_orders_curl", "machine_id": "server", "session_id": ORDERS, "session_title": "排查 /orders 接口变慢",
         "cwd": "/home/me/code/shop-api", "kind": "permission", "agent": "codex", "created_at": ago(minutes=1),
         "expires_at": later(hours=24), "tool_name": "Bash",
         "summary": "curl -s 'http://localhost:8080/orders?page=1' -o /dev/null -w '%{time_total}'",
         "tool_input": {"command": "curl -s 'http://localhost:8080/orders?page=1' -o /dev/null -w '%{time_total}'"},
         "reason": "Allow this command to access localhost:8080 over the network?",
         "always_label": "以后不再问以 curl -s 开头的命令"})
    INTERACTIONS.append(
        {"id": "cxq_orders_plan", "machine_id": "server", "session_id": ORDERS, "session_title": "排查 /orders 接口变慢",
         "cwd": "/home/me/code/shop-api", "kind": "question", "agent": "codex", "created_at": ago(minutes=2),
         "expires_at": later(hours=24), "tool_name": "request_user_input", "tool_use_id": "call_plan1",
         "questions": [
             {"question": "订单列表的索引怎么加？", "header": "索引", "multi_select": False, "options": [
                 {"label": "(user_id, created_at) 联合索引 (Recommended)", "description": "覆盖按用户分页的查询，写入稍慢一点。"},
                 {"label": "只给 user_id 加索引", "description": "改动最小，排序仍要回表。"}]},
             {"question": "改完以后怎么验证？", "header": "验证", "multi_select": False, "options": [
                 {"label": "预发环境压测", "description": "用上周的流量回放跑 10 分钟。"},
                 {"label": "灰度 10% 上线", "description": "看 30 分钟的 p95 再全量。"}]}]})

# MOCK_SCREEN_DIALOG=1: a terminal dialog (screen interaction) as a newer hub reads it; MOCK_PROMPT_CHANGED=1 makes
# answering it fail as if the dialog changed on the computer (409 prompt_changed).
if os.environ.get("MOCK_SCREEN_DIALOG"):
    INTERACTIONS.append(
        {"id": "scr_macbook_review_3f9a1c2b7d4e", "machine_id": "macbook", "session_id": REVIEW, "session_title": "检查 PR #42 的改动",
         "cwd": "/Users/me/code/weather", "kind": "screen", "created_at": ago(minutes=1), "expires_at": later(hours=24),
         "screen": " Bash command\n\n   git push origin review/naming\n   Push the naming fixes\n\n Do you want to proceed?\n"
                   " ❯ 1. Yes\n   2. Yes, and don't ask again for git push commands in /Users/me/code/weather\n"
                   "   3. No, and tell Claude what to do differently (esc)",
         "dialog": {"question": "Do you want to proceed?", "detail": "Bash command\ngit push origin review/naming\nPush the naming fixes",
                    "rev": "3f9a1c2b7d4e", "options": [
                        {"key": "1", "label": "Yes", "keys": ["1"]},
                        {"key": "2", "label": "Yes, and don't ask again for git push commands in /Users/me/code/weather", "keys": ["2"]},
                        {"key": "3", "label": "No, and tell Claude what to do differently (esc)", "keys": ["3"]}]}})

# MOCK_SCREEN_MULTI=1: a multi-select AskUserQuestion read off the terminal (Claude Code 2.1.316), the second of
# three questions: two boxes already ticked at the computer, a few words in its free-text field, "Next" to send it.
if os.environ.get("MOCK_SCREEN_MULTI"):
    INTERACTIONS.append(
        {"id": "scr_macbook_review_5c1d2e3f4a5b", "machine_id": "macbook", "session_id": REVIEW, "session_title": "检查 PR #42 的改动",
         "cwd": "/Users/me/code/weather", "kind": "screen", "created_at": ago(minutes=1), "expires_at": later(hours=24),
         "screen": "←  ☒ 环境  ☐ 平台  ☐ 通知  ✔ Submit  →\n哪些平台要一起发？\n❯ 1. [✔] 手机\n     iPhone 版本。\n"
                   "  2. [ ] 手表\n     Watch 版本。\n  3. [✔] 电脑\n     Mac 版本。\n  4. [✔] 平板也看一眼\n     Next\n"
                   "──────\n  5. Chat about this",
         "dialog": {"question": "哪些平台要一起发？", "rev": "5c1d2e3f4a5b", "multi": True, "submit": "Next",
                    "steps": [{"label": "环境", "done": True}, {"label": "平台", "done": False}, {"label": "通知", "done": False}],
                    "options": [
                        {"key": "1", "label": "手机", "detail": "iPhone 版本。", "keys": ["1"], "checked": True},
                        {"key": "2", "label": "手表", "detail": "Watch 版本。", "keys": ["2"]},
                        {"key": "3", "label": "电脑 (Recommended)", "detail": "Mac 版本。", "keys": ["3"], "checked": True},
                        {"key": "4", "label": "Type something", "kind": "type_something", "keys": ["4"], "checked": True,
                         "text": "平板也看一眼"},
                        {"key": "5", "label": "Chat about this", "kind": "chat", "keys": ["5"]}]}})
# MOCK_SCREEN_CHAT=1: a terminal dialog with a header and a "chat about this" option (kind: chat), as Claude Code's
# plan-mode question reads: the request panel shows the header, numbers the options and offers 改在对话里说.
if os.environ.get("MOCK_SCREEN_CHAT"):
    INTERACTIONS.append(
        {"id": "scr_studio_photos_plan", "machine_id": "studio", "session_id": PHOTOS, "session_title": "照片同步脚本支持 HEIC",
         "cwd": "/Users/me/code/photo-sync", "kind": "screen", "created_at": ago(minutes=1), "expires_at": later(hours=24),
         "screen": " Ready to code?\n\n Here is Claude's plan: convert HEIC before export.\n\n ❯ 1. Yes, and auto-accept edits\n"
                   "   2. Yes, and manually approve edits\n   3. No, keep planning\n   4. Chat about this",
         "dialog": {"header": "计划模式", "question": "Ready to code?", "detail": "Here is Claude's plan: convert HEIC before export.",
                    "rev": "5c1e9a7d", "options": [
                        {"key": "1", "label": "Yes, and auto-accept edits", "keys": ["1"]},
                        {"key": "2", "label": "Yes, and manually approve edits", "keys": ["2"]},
                        {"key": "3", "label": "No, keep planning", "keys": ["3"]},
                        {"key": "4", "label": "Chat about this", "kind": "chat", "keys": ["4"]}]}})

# MOCK_SCREEN_RAW=1: a terminal waiting with no dialog to read, only tool output above the input box (its tree
# glyphs must not show on the Agents card).
if os.environ.get("MOCK_SCREEN_RAW"):
    INTERACTIONS.append(
        {"id": "scr_macbook_raw", "machine_id": "macbook", "session_id": REVIEW, "session_title": "openlark 自动回复逻辑",
         "cwd": "/Users/me/code/weather", "kind": "screen", "created_at": ago(minutes=1), "expires_at": later(hours=24),
         "screen": "⏺ Bash(git stash && git rebase origin/master)\n  ⎿  Saved working directory and index state\n"
                   "     … 40 more files changed\n  ⎿  (a git step in this command can move the working tree, so the hook stopped it)\n"
                   "\n" + "─" * 60 + "\n> \n" + "─" * 60 + "\n  ? for shortcuts"})

# MOCK_SCREEN_SECRET=1: the terminal asks for a password (a card with a password field).
if os.environ.get("MOCK_SCREEN_SECRET"):
    INTERACTIONS.append(
        {"id": "scr_macbook_review", "machine_id": "macbook", "session_id": REVIEW, "session_title": "检查 PR #42 的改动",
         "cwd": "/Users/me/code/weather", "kind": "screen", "created_at": ago(minutes=1), "expires_at": later(hours=24),
         "secret": True, "screen": "⏺ Bash(sudo make install)\n  ⎿  Running…\n\n[sudo] password for me:"})

if os.environ.get("MOCK_SOURCES"):
    INTERACTIONS.append(
        {"id": "cxa_deploy_env", "machine_id": "server", "session_id": CODEX_LIVE, "session_title": "整理部署脚本",
         "cwd": "/home/me/code/deploy", "kind": "permission", "agent": "codex", "created_at": ago(minutes=1),
         "expires_at": later(hours=24), "tool_name": "Bash",
         "summary": "scp .env.staging deploy@staging:/srv/app/.env",
         "tool_input": {"command": "scp .env.staging deploy@staging:/srv/app/.env"},
         "reason": "Allow this command to copy the env file to the staging host?",
         "always_label": "以后不再问以 scp 开头的命令"})
    INTERACTIONS.append(
        {"id": "dsh_reports_read", "machine_id": "studio", "session_id": DSH_SESSION, "session_title": "生成季度报表",
         "cwd": "/Users/me/code/reports", "kind": "permission", "agent": "dsh", "agent_label": "DSH",
         "created_at": ago(minutes=2), "expires_at": later(minutes=28), "tool_name": "read_file",
         "summary": "读取 finance/2026-Q3.xlsx", "tool_input": {"path": "finance/2026-Q3.xlsx"}})

# Keep the exported demo fixtures unchanged; only the HTTP mock serves the expanded request inbox.
MOCK_INTERACTIONS = INTERACTIONS + [
    {"id": "ix_tests_build", "machine_id": "macbook", "session_id": TESTS, "session_title": "补齐网络层的单元测试",
     "cwd": "/Users/me/code/weather", "kind": "permission", "created_at": ago(minutes=4), "expires_at": later(minutes=6),
     "tool_name": "Bash", "tool_use_id": "toolu_build",
     "tool_input": {"command": "swift test", "description": "运行网络层测试"}},
    {"id": "ix_photos_format", "machine_id": "studio", "session_id": PHOTOS, "session_title": "照片同步脚本支持 HEIC",
     "cwd": "/Users/me/code/photo-sync", "kind": "question", "created_at": ago(minutes=3), "expires_at": later(minutes=12),
     "tool_name": "AskUserQuestion", "tool_use_id": "toolu_format",
     "questions": [{"question": "转换后的照片保存为哪种格式？", "header": "输出格式", "multi_select": False, "options": [
         {"label": "JPEG", "description": "兼容现有导出流程"},
         {"label": "PNG", "description": "保留透明背景"}]}]},
    {"id": "ix_photos_check", "machine_id": "studio", "session_id": PHOTOS, "session_title": "照片同步脚本支持 HEIC",
     "cwd": "/Users/me/code/photo-sync", "kind": "permission", "created_at": ago(minutes=1), "expires_at": later(minutes=45),
     "tool_name": "Bash", "tool_use_id": "toolu_check",
     "tool_input": {"command": "python3 -m unittest discover", "description": "验证格式转换与元数据保留"}},
]
REQUEST_LOCK = threading.Lock()


def mock_tool_call(name, args):
    """Send a tool_call to every connected phone that declared [name] (GET /mock/tool_call)."""
    call_id = uuid.uuid4().hex[:8]
    with FAULT_LOCK:
        phones = [x["send"] for x in PHONES.values()
                  if any(t.get("name") == name for t in x["registration"].get("tools") or [])]
    for send in phones:
        try: send({"type": "tool_call", "call_id": call_id, "name": name, "args": json.loads(args or "{}")})
        except OSError: pass
    return {"call_id": call_id, "sent": len(phones)}


def mock_interactions():
    # INTERACTIONS is the list the churn and bump switches change; MOCK_INTERACTIONS adds the expanded inbox. Both served.
    with REQUEST_LOCK:
        seen = {x["id"] for x in INTERACTIONS}
        out = list(INTERACTIONS) + [x for x in MOCK_INTERACTIONS if x["id"] not in seen]
        # MOCK_TASKS_NO_ASKS=1: the tasks' agents ask nothing, so the conversation shows above the composer whole.
        if os.environ.get("MOCK_TASKS_NO_ASKS") == "1":
            out = [x for x in out if x.get("session_id") not in (TESTS, WIDGET, RELEASE)]
        if MOCK_TASKS:  # a task's agent asking: the hub names the task (task_title)
            titles = {a["session_id"]: t["title"] for t in TODOS if t.get("origin") and not t.get("done_at") for a in t.get("agents", [])}
            out = [dict(x, task_title=titles[x["session_id"]]) if x.get("session_id") in titles else x for x in out]
        return out


# MOCK_FLEET: the hub's fleet summary (server/internal/hub/liveactivity.go buildFleet) for Android's ongoing notification,
# home-screen widget and Quick Settings tile. Sent on every connect and after each answer (the real hub pushes it when
# it changes; GET /api/v1/fleet always serves it). Values pick what is in it, for captures:
#   1 / all     every pending request, working and finished-unseen agent the mock has
#   permission  only the permission requests (the first request gets 拒绝 / 允许)
#   working     only working agents (the clock), plus the finished ones
#   done        only finished-unseen agents
#   one         exactly one working agent (a tap opens it)
#   empty       nothing (the connection line)
MOCK_FLEET = os.environ.get("MOCK_FLEET", "")


def _fleet_clip(text, n):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _fleet_title(s):
    title = s.get("title") or ""
    if not title or title == "Claude Code":
        title = os.path.basename(s.get("cwd") or "")
    return _fleet_clip(title, 24)


def _fleet_place(s):
    machine = next((m["name"] for m in MACHINES if m["id"] == s["machine_id"]), s["machine_id"])
    place = machine
    if s.get("space_name"):
        place += " · " + s["space_name"]
        if s.get("slot_name") and s["slot_name"] != str(s.get("slot_index")):
            place += " › " + s["slot_name"]
    return _fleet_clip(place, 32)


def _fleet_first_line(text):
    for line in (text or "").split("\n"):
        line = line.lstrip("# ").strip()
        if line:
            return line
    return ""


def _fleet_detail(ix):
    kind = ix.get("kind")
    if kind == "permission":  # the node writes the summary as 「Tool: command」
        command = (ix.get("tool_input") or {}).get("command")
        return ix.get("summary") or ("%s: %s" % (ix.get("tool_name"), command) if command else ix.get("tool_name") or "")
    if kind == "plan":
        return _fleet_first_line(ix.get("plan"))
    if kind == "question":
        return (ix.get("questions") or [{}])[0].get("question") or ix.get("summary") or ""
    return "终端等你处理"


def _fleet_unix(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if stamp else 0


def mock_fleet():
    """The fleet as the hub computes it, narrowed by MOCK_FLEET."""
    mode = MOCK_FLEET or "all"
    sessions = {(s["machine_id"], s["session_id"]): s for s in all_sessions()}
    needs, working, unread, asked = [], [], [], set()
    if mode in ("1", "all", "permission"):
        for ix in sorted(mock_interactions(), key=lambda x: x.get("created_at") or ""):
            if mode == "permission" and ix.get("kind") != "permission":
                continue
            s = sessions.get((ix.get("machine_id"), ix.get("session_id")))
            if s is None:
                continue
            asked.add((s["machine_id"], s["session_id"]))
            needs.append({"id": "%s/%s" % (s["machine_id"], s["session_id"]), "title": _fleet_title(s), "place": _fleet_place(s),
                          "kind": ix.get("kind") if ix.get("kind") in ("permission", "plan", "question") else "screen",
                          "detail": _fleet_clip(_fleet_detail(ix), 60), "interaction": ix["id"], "since": _fleet_unix(ix.get("created_at"))})
    for key, s in sessions.items():
        if key in asked or mode == "empty":
            continue
        item = {"id": "%s/%s" % key, "title": _fleet_title(s), "place": _fleet_place(s)}
        if s.get("state") == "working" and not s.get("assistant") and mode in ("1", "all", "permission", "working", "one"):
            working.append(dict(item, kind="working", detail="", since=_fleet_unix(s.get("updated_at"))))
        elif s.get("state") == "unread" and not s.get("assistant") and not s.get("loop") and mode in ("1", "all", "permission", "working", "done"):
            unread.append(dict(item, kind="unread", detail=_fleet_clip(_fleet_first_line(s.get("last_text")), 60),
                               since=_fleet_unix(s.get("updated_at"))))
    working.sort(key=lambda x: x["since"])
    unread.sort(key=lambda x: -x["since"])
    if mode == "one":
        working, unread = working[:1], []
    st = {"phase": "needsYou" if needs else "working" if working else "done" if unread else "",
          "needsYou": len(needs), "working": len(working), "unread": len(unread),
          "items": (needs + working + unread)[:3], "details": False}
    if working:
        st["workingSince"] = working[0]["since"]
    return st


def push_fleet():
    """Send the fleet to every open app (MOCK_FLEET only), as the hub does when it changes."""
    if not MOCK_FLEET:
        return
    st = mock_fleet()
    for out, _ in list(LIVE):
        try: out({"type": "fleet", "fleet": st})
        except Exception: pass


FLEET_MODES = ("1", "all", "permission", "working", "done", "one", "empty")


def set_fleet_mode(mode):
    """GET /mock/fleet?mode=…: switch MOCK_FLEET while running and push the new fleet. Restarting the mock instead
    changes HUB_ID, and the app's pairing no longer matches (docs/lessons/android.md)."""
    global MOCK_FLEET
    if mode not in FLEET_MODES:
        return {"error": "mode is one of " + ", ".join(FLEET_MODES)}, 400
    MOCK_FLEET = mode
    push_fleet()
    return {"mode": MOCK_FLEET, "fleet": mock_fleet()}, 200


def mock_notify(interaction_id):
    """GET /mock/notify?interaction=<id>: the hub's notify event for a pending request (server/internal/hub/notifyws.go),
    sent to the apps that declared ws_notify: the phone's 需要你处理 notification, with its buttons."""
    ix = next((x for x in mock_interactions() if x["id"] == interaction_id), None)
    if ix is None:
        return {"error": "no pending request " + interaction_id}, 404
    machine = next((m["name"] for m in MACHINES if m["id"] == ix["machine_id"]), ix["machine_id"])
    event = {"type": "notify", "kind": "interaction", "machine_id": ix["machine_id"], "session_id": ix["session_id"],
             "title": ix.get("session_title") or "需要你", "subtitle": machine,
             "body": _fleet_clip(_fleet_detail(ix), 120), "interaction_id": ix["id"]}
    with FAULT_LOCK:
        targets = [c["send"] for c in CLIENTS.values() if "ws_notify" in c["features"]]
    for send in targets:
        try: send(event)
        except OSError: pass
    return {"sent": len(targets)}, 200


def renew_requests(minutes):
    """GET /mock/renew?minutes=30: the pending requests expire [minutes] from now again (their deadlines count from
    when the mock started) and go out to the open apps as updates, with the fleet: answering from a notification or a
    shortcut later than that still works."""
    with REQUEST_LOCK:
        for ix in MOCK_INTERACTIONS:
            ix["expires_at"] = later(minutes=minutes)
        pending = list(MOCK_INTERACTIONS)
    for out, _ in list(LIVE):
        for ix in pending:
            try: out({"type": "interaction", "interaction": ix})
            except Exception: pass
    push_fleet()
    return {"renewed": len(pending), "expires_at": later(minutes=minutes)}, 200


def resolve_mock_interaction(request_id, resolution):
    with REQUEST_LOCK:
        request = next((r for r in mock_interactions() if r["id"] == request_id), None)
        if request is not None:
            for lst in (MOCK_INTERACTIONS, INTERACTIONS):
                lst[:] = [x for x in lst if x["id"] != request_id]
            INTERACTION_HISTORY.insert(0, dict(request, resolution=resolution.get("action", "answered"),
                resolved_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")))


# The terminal tab (GET …/screen): a made-up shell. MOCK_SCREEN_FAIL_AFTER=N: N seconds after the first read every
# read fails (503) — the stale bar over the terminal; MOCK_SCREEN_FAIL_AFTER=N:M recovers M seconds later.
TERMINAL = "\n".join(
    ["$ swift test --filter NetworkTests", "Building for debugging...", "[1/4] Compiling Weather Forecast.swift",
     "[2/4] Compiling Weather Client.swift", "[3/4] Emitting module Weather", "[4/4] Linking WeatherPackageTests",
     "Build complete! (12.48s)", "Test Suite 'NetworkTests' started at 2026-10-29 10:02:11.204",
     "Test Case '-[NetworkTests testRetriesOnTimeout]' passed (0.412 seconds).",
     "Test Case '-[NetworkTests testDecodesForecastWithMissingHumidityAndFallsBackToTheLastKnownValue]' passed (0.031 seconds).",
     "Test Case '-[NetworkTests testCachesResponsesForTenMinutes]' passed (0.006 seconds).",
     "Test Suite 'NetworkTests' passed at 2026-10-29 10:02:11.660.",
     "\t Executed 3 tests, with 0 failures (0 unexpected) in 0.449 (0.455) seconds", "$ git status --short",
     " M Sources/Weather/Client.swift", " M Tests/WeatherTests/NetworkTests.swift", "$ "])
SCREEN_FIRST = []

# The pane's scrollback above the screen (POST …/screen/before, a page at a time): about 430 made-up lines, oldest
# first — commands, colored output, Chinese, a row longer than the pane — ending with what was there before the screen.
def scrollback_lines():
    E = "\x1b["
    out = []
    for n in range(1, 16):
        out += ["$ swift test --filter Step%dTests" % n, "Building for debugging...",
                "[1/3] Compiling Weather Step%d.swift" % n, "[2/3] Emitting module Weather", "[3/3] Linking WeatherPackageTests",
                E + "32mBuild complete!" + E + "0m (%d.%02ds)" % (3 + n % 5, n * 7 % 100),
                "Test Suite 'Step%dTests' started at 2026-10-29 09:%02d:11.204" % (n, n),
                "Test Case '-[Step%dTests testDecodesForecastWithMissingHumidityAndFallsBackToTheLastKnownValueWithoutCrashingTheTimeline]' passed (0.0%d seconds)." % (n, n % 10),
                "Test Case '-[Step%dTests testRetriesOnTimeout]' " % n + (E + "31mfailed" + E + "0m" if n % 4 == 0 else E + "32mpassed" + E + "0m") + " (0.412 seconds).",
                "  第 %d 步：把小组件的时间线改成每小时一条，温度按当地单位显示，中文和数字之间不留多余的空格。" % n,
                "  ⎿  " + E + "2m" + "Read WeatherWidget/Provider.swift (84 lines)" + E + "0m",
                E + "38;5;209m⏺" + E + "0m 这一步做完了，接着跑下一组测试。",
                "─" * 60, "", "$ git diff --stat",
                " WeatherWidget/Provider.swift | %d ++++++++--" % (10 + n),
                " WeatherWidget/Timeline.swift |  %d +++--" % (3 + n % 6),
                " 2 files changed, %d insertions(+), %d deletions(-)" % (12 + n, 4 + n % 3), ""]
        out += ["  %2d. 第 %d 处：%s" % (k, n, w) for k, w in enumerate(["温度", "湿度", "风速", "降水概率", "体感温度", "紫外线", "日出日落", "空气质量"], 1)]
        out += [""]
    return out + ["$ git log --oneline -3", E + "33m3f9a1c2" + E + "0m Widget: hourly timeline",
                  E + "33m8b20e7d" + E + "0m Widget: small and medium sizes", E + "33m1c4d5a9" + E + "0m Forecast client",
                  "$ swift build", E + "32mBuild complete!" + E + "0m (8.31s)"]


SCROLLBACK = scrollback_lines()

# MOCK_TERMINAL_STREAM=1: the hub says terminal_stream and answers terminal_subscribe with frames of a made-up Claude
# Code screen (96×24) as herdr's observer sends them: a whole frame, then the spinner ticking once a second
# (MOCK_TERMINAL_INTERVAL seconds: 0.02 plays a recording through at once).
TERMINAL_STREAM = bool(os.environ.get("MOCK_TERMINAL_STREAM"))


def terminal_frames(cols=96, rows=24, ticks=40):
    if os.environ.get("MOCK_TERMINAL_FIXTURE"):  # frames recorded from herdr (apple/PersonaTests/Fixtures/terminal-observe.jsonl)
        recorded = [json.loads(l) for l in open(os.environ["MOCK_TERMINAL_FIXTURE"]) if l.startswith("{")]
        return [{"seq": i + 1, "full": f["full"], "cols": f["width"], "rows": f["height"], "data": f["bytes"]}
                for i, f in enumerate(recorded)]
    E = "\x1b["
    o, g, d, b, p, r = E + "38;5;209m", E + "32m", E + "2m", E + "1m", E + "38;5;141m", E + "0m"
    box = "─" * (cols - 2)
    screen = [
        o + "✻" + r + " " + b + "Welcome to Claude Code" + r,
        "",
        b + "> " + r + "给天气 App 加主屏幕小组件，显示当前温度和未来 3 小时的预报",
        "",
        "⏺ 我先看一下现有的 Widget 扩展和数据来源。",
        "",
        "⏺ " + b + "Read" + r + "(WeatherWidget/Provider.swift)",
        "  ⎿  Read " + b + "84" + r + " lines",
        "",
        "⏺ " + b + "Bash" + r + "(swift test --filter WidgetTests)",
        "  ⎿  " + g + "Test Suite 'WidgetTests' passed" + r + " at 2026-10-29 10:02:11.660.",
        "     Executed 6 tests, with 0 failures (0 unexpected) in 0.412 (0.418) seconds; the timeline provider returns 4 entries",
        "",
        "⏺ 小组件已经能显示当前温度和未来 3 小时的预报，" + E + "4m" + "小号" + r + "和" + E + "4m" + "中号" + r + "两种尺寸都做了。",
        "",
        o + "✻ Brewing… " + r + d + "(%ds · ↓ 1.2k tokens · esc to interrupt)" + r,
        "",
        d + "╭" + box + "╮" + r,
        d + "│" + r + " > " + " " * (cols - 5) + d + "│" + r,
        d + "╰" + box + "╯" + r,
        "  " + p + "⏵⏵ accept edits on" + r + d + " (shift+tab to cycle)" + r,
    ]
    out = []
    for n in range(ticks):
        rows_now = [line % (12 + n) if "%d" in line else line for line in screen]
        if n == 0:
            body = E + "2J" + "".join(E + "%d;1H" % (i + 1) + line for i, line in enumerate(rows_now))
        else:
            i = 15
            body = E + "%d;1H" % (i + 1) + rows_now[i] + E + "K"
        data = E + "?2026h" + E + "?25l" + body + E + "19;4H" + E + "?25h" + E + "?2026l"
        out.append({"seq": n + 1, "full": n == 0, "cols": cols, "rows": rows,
                    "data": base64.b64encode(data.encode()).decode()})
    return out

# MOCK_TERMINAL_CONTROL=1 (with MOCK_TERMINAL_STREAM): the hub also says terminal_control; a subscribe with control
# gets terminal_control active and the made-up screen laid out at the phone's grid (re-laid at each new size), what is
# typed shows in its prompt, and every terminal_input is kept (GET /mock/terminal_input). MOCK_TERMINAL_BUSY=1:
# another program holds the terminal — busy until the app subscribes with takeover.
TERMINAL_CONTROL = bool(os.environ.get("MOCK_TERMINAL_CONTROL"))
TERMINAL_INPUT = []


def cell_width(ch):
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def phone_screen(cols, rows, typed="", tick=0):
    """The made-up Claude screen at cols × rows, lines folded the way Claude lays them out at that width."""
    E = "\x1b["
    o, g, d, b, p, r = E + "38;5;209m", E + "32m", E + "2m", E + "1m", E + "38;5;141m", E + "0m"
    text = [
        (o, "✻ Welcome to Claude Code"), ("", ""),
        (b, "> 给天气 App 加主屏幕小组件，显示当前温度和未来 3 小时的预报"), ("", ""),
        ("", "⏺ 我先看一下现有的 Widget 扩展和数据来源。"), ("", ""),
        ("", "⏺ Read(WeatherWidget/Provider.swift)"), ("", "  ⎿  Read 84 lines"), ("", ""),
        ("", "⏺ Bash(swift test --filter WidgetTests)"),
        (g, "  ⎿  Test Suite 'WidgetTests' passed at 2026-10-29 10:02:11.660."),
        ("", "     Executed 6 tests, with 0 failures (0 unexpected) in 0.412 seconds"), ("", ""),
        ("", "⏺ 小组件已经能显示当前温度和未来 3 小时的预报，小号和中号两种尺寸都做了。"), ("", ""),
        (o, "✻ Brewing… (%ds · esc to interrupt)" % (12 + tick)), ("", ""),
    ]
    lines = []
    for style, t in text:
        indent = len(t) - len(t.lstrip(" ⏺⎿>✻")) if t else 0
        cur, w = "", 0
        for ch in t:
            if w + cell_width(ch) > cols:
                lines.append(style + cur + r); cur, w = " " * min(indent, 6), min(indent, 6)
            cur += ch; w += cell_width(ch)
        lines.append(style + cur + r)
    prompt = "> " + typed
    box = [d + "─" * cols + r, prompt, d + "─" * cols + r, "  " + p + "⏵⏵ accept edits on" + r + d + " (shift+tab to cycle)" + r]
    lines = (lines + box)[-rows:]
    return lines, len(lines) - 3


# MOCK_TERMINAL_SCROLL=1 (with MOCK_TERMINAL_CONTROL): at the phone's grid Claude writes a numbered line every tick,
# so the screen scrolls; every row is redrawn one up (as herdr does), and the app keeps what goes off the top
# (the terminal's 选择文本 shows it). MOCK_TERMINAL_INTERVAL sets the tick.
TERMINAL_SCROLL = bool(os.environ.get("MOCK_TERMINAL_SCROLL"))


def scrolling_screen(cols, rows, typed="", tick=0):
    """The phone's grid while Claude writes: numbered steps under a message, the input box and the mode line below."""
    E = "\x1b["
    d, g, p, r = E + "2m", E + "32m", E + "38;5;141m", E + "0m"
    body = ["⏺ 逐个检查 Widget 的时间线条目。", ""] + ["  ⎿  " + g + "第 %d 步" % n + r + "：检查 Step%d.swift" % n for n in range(1, 24 + tick)]
    box = [d + "─" * cols + r, "> " + typed, d + "─" * cols + r, "  " + p + "⏵⏵ accept edits on" + r + d + " (shift+tab to cycle)" + r]
    lines = (body + [""] + box)[-rows:]
    return lines, len(lines) - 3


PREFS = {"input": True, "done": "long", "live_activity": True, "lock_details": False, "long_turn_seconds": 60, "done_delay_seconds": 60,
         "island": {"preset": "a", "left": "", "right": "", "machine": ""}}  # one device is enough
RESOLVED = []  # resolve calls, newest last (GET /mock/resolved)
# 设置 › 连接器 › 飞书机器人 (GET/PUT /api/v1/bots/feishu); MOCK_BOT=pairing shows a code waiting, =off a fresh hub.
FEISHU_BOT = {"enabled": True, "app_id": "cli_example0001", "domain": "https://open.feishu.cn", "has_secret": True,
              "from_config": False, "connected": True, "bot_name": "Jarvis", "target": "主对话",
              "features": {"main": True, "cards": True, "all_cards": False, "pushes": True, "sync": False, "agents": True},
              "owner": {"name": "我", "paired_at": int(time.time()) - 86400 * 3},
              "agents": [{"title": "jarvis › api「修登录」 · server", "machine_id": "server", "session_id": "s1"}]}
if os.environ.get("MOCK_BOT") == "pairing":
    FEISHU_BOT.update(owner=None, agents=[], target="", pairing={"code": "482913", "expires_at": int(time.time()) + 540})
elif os.environ.get("MOCK_BOT") == "off":
    FEISHU_BOT.update(enabled=False, app_id="", has_secret=False, connected=False, bot_name=None, owner=None, agents=[], target="")
# Phone tools (docs/phone-tools.md): what each connected phone declared (register_phone) and the tool_result messages it
# sent back. GET /mock/tool_call?name=phone_…&args=<JSON> sends a tool_call to the phones that declared the tool, as the
# hub does when Claude calls it; GET /mock/phone shows the registrations and results.
PHONES = {}  # socket -> {"send", "registration"}
TOOL_RESULTS = []
TOKENS = [  # 设置 › 设备 (GET/POST/DELETE /api/v1/auth/tokens)
    {"id": "dev_phone", "name": "我的 iPhone", "kind": "phone", "role": "full", "created_at": ago(days=12), "last_seen": ago()},
    {"id": "dev_watch", "name": "Apple Watch", "kind": "watch", "role": "answer", "created_at": ago(days=12), "last_seen": ago(hours=3)},
    {"id": "dev_ipad", "name": "iPad", "kind": "phone", "role": "full", "created_at": ago(days=40), "last_seen": ago(days=20),
     "revoked_at": ago(days=2)},
]
def _claude_settings():  # 设置 › Claude Code 设置: the node's whitelist (server/internal/node/claudeconfig.go)
    return [
        {"key": "awaySummaryEnabled", "title": "离开回顾（recap）", "detail": "离开 5 分钟以上回来时，Claude 先写一段进展回顾",
         "type": "bool", "default": True, "value": None},
        {"key": "alwaysThinkingEnabled", "title": "总是深度思考", "detail": "每轮都开启 extended thinking", "type": "bool",
         "default": False, "value": True},
        {"key": "effortLevel", "title": "思考强度", "detail": "越高越慢、越仔细", "type": "enum",
         "options": ["low", "medium", "high", "xhigh", "max"], "default": "high", "value": None},
        {"key": "language", "title": "回复语言", "detail": "Claude 回复用的语言，比如「中文」", "type": "string", "default": "", "value": "中文"},
    ]


def _codex_settings():  # 设置 › Codex 设置: the node's whitelist (server/internal/node/codexconfig.go)
    return [
        {"key": "model", "title": "模型", "detail": "没指定模型时 Codex 用哪个，比如 gpt-5.5", "type": "string", "default": "", "value": "gpt-5.5"},
        {"key": "model_reasoning_effort", "title": "思考强度", "detail": "越高越慢、越仔细", "type": "enum",
         "options": ["minimal", "low", "medium", "high", "xhigh"], "default": "medium", "value": "high"},
        {"key": "approval_policy", "title": "什么时候问你", "detail": "执行命令前要不要先确认；never 一律不问", "type": "enum",
         "options": ["untrusted", "on-failure", "on-request", "never"], "default": "on-request", "value": None},
        {"key": "hide_agent_reasoning", "title": "隐藏思考过程", "detail": "不显示模型的思考事件", "type": "bool", "default": False, "value": None},
    ]


CLAUDE_SETTINGS = {}  # machine id → its settings, made on first use
CODEX_SETTINGS = {}

# 设置 › Claude Code › 屏蔽的配置目录 (server/internal/hub/claudedirs.go): machine id → blocked patterns; the directories
# every machine has (home written as ~ here, expanded with the machine's home).
CLAUDE_DIRS_BLOCKED = {}
_CLAUDE_DIRS = [("~/.claude", "default", 0, 86), ("~/.config/claude/work", "config", 2, 41),
                ("~/.automation/claude-model-a", "found", 1, 132), ("~/.automation/claude-model-b", "found", 0, 97),
                ("~/.automation/claude-relay", "found", 1, 18)]


def _claude_dirs_state(mid):
    import fnmatch
    home = next((m.get("home") for m in MACHINES if m["id"] == mid), "") or "/home/me"
    pats = CLAUDE_DIRS_BLOCKED.get(mid, [])
    exp = lambda x: home + x[1:] if x.startswith("~/") else x
    def by(path):
        for pat in pats:
            c = exp(path)
            while c not in ("", "/"):
                if fnmatch.fnmatchcase(c, exp(pat)):
                    return pat
                c = os.path.dirname(c)
        return ""
    dirs = []
    for path, source, running, sessions in _CLAUDE_DIRS:
        d = {"path": exp(path), "source": source, "running": running, "sessions": sessions}
        if source == "default":
            d["default"] = True
        elif by(path):
            d["blocked"], d["blocked_by"] = True, by(path)
        dirs.append(d)
    return {"dirs": dirs, "blocked": pats, "home": home, "live": machine_online(mid)}
KEYS = []  # bodies of …/keys (the terminal's key bar and text field; GET /mock/keys)
QUEUE_EDITS = []  # bodies of …/queue with the queue they pulled back (GET /mock/queue)
UPLOADS = []  # files received (GET /mock/uploads)
SENT = []  # bodies of sends, one per client_msg_id (GET /mock/sent)
LARK_READS = []  # Feishu read reports, {"feed", **body} (GET /mock/lark_reads): what a chat page saw
MAIL_SENT = []  # POST /api/v1/mail/send bodies (GET /mock/mail_sent): 写邮件 / 回复
MAIL_FLAGS = []  # POST …/mail/messages/{aid}/{uid}/flags, {"account_id", "uid", **body} (GET /mock/mail_flags)
QUEUE_EDITS = []  # bodies of …/queue (撤回编辑 / 删除 of a queued message; GET /mock/queue_edits)


def queue_messages(text=None, clear=False):
    """GET /mock/queue: messages typed while the first working agent works, not taken yet (Session.queued): `text`
    adds one (none: two samples), `clear` empties it. Pushed like the real hub's sessions update."""
    working = [s for s in SESSIONS if s["state"] == "working" and not s.get("assistant")]
    if not working: return {"error": "no working agent"}
    s = working[0]
    if clear: s["queued"] = []
    elif text: s["queued"] = (s.get("queued") or []) + [text]
    else: s["queued"] = (s.get("queued") or []) + ["测试跑完之后把截图也更新一下", "顺便检查一下深色模式下小组件的对比度\n不够的话调一下文字颜色"]
    push_machine(s["machine_id"])
    return {"key": s["machine_id"] + "/" + s["session_id"], "queue": s["queued"]}

INBOX = [
    {"id": "lark:f1:100", "source": "lark", "kind": "dm", "account": "lark", "account_name": "飞书", "title": "韩梅梅",
     "sender": "韩梅梅", "preview": "周五的发布能赶上吗？下午我要和客户确认时间", "count": 2, "started_at": ago(minutes=40),
     "updated_at": ago(minutes=18), "tier": "action", "summary": "问周五的发布能不能赶上，下午要和客户确认",
     "reason": "直接问你，有时间要求", "read": False,
     "lark": {"feed_id": "f1", "is_group": False, "start_position": "100"},
     "agent": {"state": "drafted", "task": "查发布分支和剩余的阻塞问题，回复周五能否发布", "draft": "能赶上。剩下两个阻塞问题今天都会合进去，周四晚上出候选包，周五上午发。有变化我第一时间告诉你",
               "note": "release 分支还剩 2 个阻塞问题，都已有 MR 在评审；上次发版从候选包到上线用了半天。"}},
    {"id": "lark:f2:200", "source": "lark", "kind": "mention", "account": "lark", "account_name": "飞书", "title": "设计评审",
     "sender": "李雷", "preview": "@你 新版图标放在这里了，下午评审前看一眼？", "count": 3, "started_at": ago(minutes=90),
     "updated_at": ago(minutes=55), "tier": "action", "summary": "李雷请你在下午评审前看新版图标",
     "reason": "@了你，下午就要用", "read": False,
     "agent": {"state": "running", "task": "打开新版图标的文档，整理改动和意见"},
     "lark": {"feed_id": "f2", "is_group": True, "start_position": "200", "mention_position": "202"}},
    {"id": "moment:mp1:mn1", "source": "lark", "kind": "moment", "account": "feishu", "account_name": "飞书",
     "title": "换新电脑以后大家都怎么迁移数据", "sender": "林小雨", "preview": "我用的迁移助手，一晚上就好了，你是不是开了 FileVault",
     "count": 3, "started_at": ago(hours=2), "updated_at": ago(minutes=25), "tier": "fyi",
     "summary": "林小雨在你的公司圈帖子下回复了迁移数据的办法", "reason": "评论你的帖子",
     "moment": {"post_id": "mp1", "notice": "comment", "reply_to": "mc3", "my_post": True, "post_text": "换新电脑以后大家都怎么迁移数据？迁移助手跑了一下午还没好"}},
    {"id": "mail:acc1:t1:501", "source": "mail", "kind": "mail", "account": "acc1", "account_name": "个人邮箱",
     "title": "下周的分享能不能提前到周二？", "sender": "Lucy Wang", "preview": "Hi，周四我临时要出差，分享能不能挪到周二下午……",
     "count": 1, "started_at": ago(hours=3), "updated_at": ago(hours=3), "tier": "action",
     "summary": "Lucy 想把下周的分享从周四挪到周二下午", "reason": "需要你回复确认", "read": False,
     "mail": {"account_id": "acc1", "mailbox": "INBOX", "uids": [501], "from": {"name": "Lucy Wang", "email": "lucy@example.com"}, "direct": True}},
    {"id": "lark:f3:300", "source": "lark", "kind": "group", "account": "lark", "account_name": "飞书", "title": "周末徒步群",
     "sender": "Tom", "preview": "周六早上 8 点地铁站集合，记得带水", "count": 12, "started_at": ago(hours=2),
     "updated_at": ago(minutes=30), "tier": "fyi", "summary": "周六 8 点地铁站集合", "read": False,
     "lark": {"feed_id": "f3", "is_group": True, "start_position": "300", "read_position": "299"}},
    {"id": "mail:acc1:t2:502", "source": "mail", "kind": "mail", "account": "acc1", "account_name": "个人邮箱",
     "title": "你的订单已发货", "sender": "示例商城", "preview": "订单 2026102800123 已由快递揽收，预计周五送达",
     "count": 1, "started_at": ago(hours=5), "updated_at": ago(hours=5), "tier": "fyi", "summary": "订单已发货，周五送达",
     "read": False, "mail": {"account_id": "acc1", "mailbox": "INBOX", "uids": [502], "from": {"name": "示例商城", "email": "shop@example.com"}}},
    {"id": "mail:acc1:t3:503", "source": "mail", "kind": "mail", "account": "acc1", "account_name": "个人邮箱",
     "title": "本周精选：10 个 SwiftUI 技巧", "sender": "Weekly Digest", "preview": "这周我们整理了……", "count": 1,
     "started_at": ago(hours=8), "updated_at": ago(hours=8), "tier": "noise", "summary": "技术周刊", "read": False,
     "mail": {"account_id": "acc1", "mailbox": "INBOX", "uids": [503], "from": {"name": "Weekly Digest", "email": "news@example.com"}}},
]

# MOCK_DOCS=1: Feishu documents that @'d me (docs/inbox.md「云文档」): a Base with my rows and their status, a sheet
# whose AI 分身 proposes a status move with its draft, a docx comment.
DOC_STATES = [{"name": "待处理", "color": "#bacefd"}, {"name": "进行中", "color": "#fed4a4"},
              {"name": "待验收", "color": "#b1e8fc"}, {"name": "已完成", "color": "#c5f2bb"}]
if os.environ.get("MOCK_DOCS"):
    INBOX[1:1] = [
        {"id": "doc:n1:1", "source": "lark", "kind": "doc", "account": "feishu", "account_name": "飞书", "title": "线上问题跟进表",
         "sender": "李雷", "preview": "李雷提及了你", "count": 1, "started_at": ago(minutes=25), "updated_at": ago(minutes=25),
         "tier": "action", "summary": "李雷在缺陷表里把两条线上问题指给你跟进", "reason": "@了你，要跟进", "read": False,
         "doc": {"url": "https://example.com/base/demo", "type": "base", "notice": "mention", "notice_id": "n1",
                 "reply": {"kind": "record", "label": "评论这条记录"},
                 "rows": [
                     {"ref": "tbl1/rec1", "table": "缺陷", "title": "任务结束后消息长时间没有推送",
                      "fields": [{"name": "环境", "value": "PROD"}, {"name": "跟进人", "value": "@我"}],
                      "status": [{"field": "fld1", "name": "状态", "value": "进行中", "options": DOC_STATES}]},
                     {"ref": "tbl1/rec2", "table": "缺陷", "title": "带 PDF 的请求 Agent 读不到",
                      "fields": [{"name": "环境", "value": "STG"}],
                      "status": [{"field": "fld1", "name": "状态", "value": "待处理", "options": DOC_STATES}]}]}},
        {"id": "doc:n2:1", "source": "lark", "kind": "doc", "account": "feishu", "account_name": "飞书", "title": "发版检查清单",
         "sender": "韩梅梅", "preview": "韩梅梅提及了你", "count": 1, "started_at": ago(minutes=70), "updated_at": ago(minutes=70),
         "tier": "action", "summary": "韩梅梅问压测报告做完没有，等你更新这一行", "reason": "@了你，等结果", "read": False,
         "doc": {"url": "https://example.com/sheets/demo", "type": "sheet", "notice": "mention", "notice_id": "n2",
                 "reply": {"kind": "cell", "label": "评论这一行"},
                 "rows": [{"ref": "s1!4", "table": "Sheet1", "title": "压测报告",
                           "fields": [{"name": "负责人", "value": "@我"}, {"name": "备注", "value": "数据在附件"}],
                           "status": [{"field": "2", "name": "状态", "value": "待验收", "options": DOC_STATES}]}]},
         "agent": {"state": "drafted", "task": "查压测报告是否已完成，回复并更新状态",
                   "draft": "压测报告做完了，结论和数据都放在附件里，P99 在目标内。",
                   "note": "压测 Agent 昨晚跑完，报告已上传到附件。", "changes": [{"ref": "s1!4", "field": "2", "value": "已完成"}]}},
        {"id": "doc:n3:1", "source": "lark", "kind": "doc", "account": "feishu", "account_name": "飞书", "title": "收件箱方案评审",
         "sender": "Tom", "preview": "Tom评论了你", "count": 1, "started_at": ago(hours=2), "updated_at": ago(hours=2),
         "tier": "action", "summary": "Tom 在评论里请你周五前确认收件箱方案", "reason": "评论 @你", "read": False,
         "doc": {"url": "https://example.com/docx/demo", "type": "docx", "notice": "comment", "notice_id": "n3",
                 "reply": {"kind": "thread", "label": "回复评论"}}},
    ]

# MOCK_GITHUB_INBOX=1: the GitHub connector's items (the generic `connector` block), listed only to apps that ask with
# ?sources=all, like the hub; made-up repos and people.
if os.environ.get("MOCK_GITHUB_INBOX"):
    INBOX[1:1] = [
        {"id": "github:review12", "source": "github", "kind": "review_requested", "account": "github", "account_name": "GitHub",
         "title": "Add retries to the example uploader", "sender": "alice", "preview": "请看一下重试的退避时间", "count": 1,
         "started_at": ago(minutes=25), "updated_at": ago(minutes=25), "tier": "action",
         "summary": "alice 请你 review 上传重试的 PR，问退避时间是否合适", "reason": "请你 review", "read": False,
         "context": "GitHub PR example-org/example-repo#12：Add retries to the example uploader\n状态：open · 作者 alice · 等这些人 review：me\n"
                    "https://github.com/example-org/example-repo/pull/12\n\n描述：\n上传失败时按指数退避重试三次。\n\n"
                    "最近的评论和 review（旧的在前，共 1 条）：\n\n2026-11-02 09:00Z alice：\n请看一下重试的退避时间",
         "connector": {"thread": "example-org/example-repo#12", "label": "请你 review", "url": "https://github.com/example-org/example-repo/pull/12",
                       "reply_to": "评论到 example-org/example-repo#12（仓库可见的人都能看到）", "can_reply": True}},
        {"id": "github:ci7", "source": "github", "kind": "ci_failed", "account": "github", "account_name": "GitHub",
         "title": "CI workflow run failed for main branch", "sender": "GitHub Actions", "preview": "CI workflow run failed for main branch",
         "count": 1, "started_at": ago(hours=2), "updated_at": ago(hours=2), "tier": "action",
         "summary": "main 分支的 CI 挂了", "reason": "CI 失败", "read": False,
         "context": "仓库 example-org/example-repo 的 CI（GitHub Actions）：CI workflow run failed for main branch",
         "connector": {"thread": "notification:7", "label": "CI 失败", "url": "https://github.com/example-org/example-repo/actions"}},
    ]

# MOCK_IMESSAGE_INBOX=1: an unread iMessage conversation in the inbox (sms: opens Messages), only with ?sources=all.
if os.environ.get("MOCK_IMESSAGE_INBOX"):
    INBOX[1:1] = [
        {"id": "imessage:a1b2", "source": "imessage", "kind": "dm", "account": "imessage", "account_name": "信息",
         "title": "张三", "sender": "张三", "preview": "示例：周五下午三点见，地方你定", "count": 2,
         "started_at": ago(minutes=12), "updated_at": ago(minutes=8), "tier": "action",
         "summary": "张三约你周五下午三点见面，等你定地方", "reason": "约时间", "read": False,
         "context": "我（10-30 07:58）：在吗\n张三（10-30 07:59）：示例：周五下午三点见，地方你定",
         "connector": {"thread": "imessage-0a1b2c3d4e5f", "open_url": "sms:+15550100", "reply_to": "在「信息」里回复（Jarvis 不替你发）",
                       "rule_tier": "action"}},
    ]


# What each item can be muted by (the row's menu: 静音这个仓库 / 会话 / 发件人), as the hub lists it (`mutes`).
ITEM_MUTES = {
    "lark:f1:100": [{"tag": "chat", "value": "f1", "name": "韩梅梅"}],
    "lark:f2:200": [{"tag": "chat", "value": "f2", "name": "设计评审"}, {"tag": "sender", "value": "u-lilei", "name": "李雷"}],
    "lark:f3:300": [{"tag": "chat", "value": "f3", "name": "周末徒步群"}, {"tag": "sender", "value": "u-tom", "name": "Tom"}],
    "moment:mp1:mn1": [{"tag": "sender", "value": "u-linxiaoyu", "name": "林小雨"}],
    "mail:acc1:t1:501": [{"tag": "sender", "value": "lucy@example.com", "name": "Lucy Wang"}],
    "mail:acc1:t2:502": [{"tag": "sender", "value": "shop@example.com", "name": "示例商城"}],
    "mail:acc1:t3:503": [{"tag": "sender", "value": "news@example.com", "name": "Weekly Digest"}],
    "github:review12": [{"tag": "repo", "value": "example-org/example-repo", "name": "example-org/example-repo"},
                        {"tag": "sender", "value": "alice", "name": "alice"}],
    "github:ci7": [{"tag": "repo", "value": "example-org/example-repo", "name": "example-org/example-repo"}],
    "imessage:a1b2": [{"tag": "chat", "value": "imessage-0a1b2c3d4e5f", "name": "张三"}],
}
for _x in INBOX:
    if _x["id"] in ITEM_MUTES: _x["mutes"] = ITEM_MUTES[_x["id"]]
SOURCE_NAMES = {"lark": "飞书", "mail": "邮件", "github": "GitHub", "imessage": "信息", "telegram": "Telegram"}
# The mutes the user set (GET/POST/DELETE /api/v1/inbox/mutes); MOCK_MUTES=1 starts with two.
MUTES = [] if not os.environ.get("MOCK_MUTES") else [
    {"id": "m1", "source": "github", "source_name": "GitHub", "tag": "repo", "value": "example-org/old-site", "name": "example-org/old-site", "created_at": ago(days=3)},
    {"id": "m2", "source": "mail", "source_name": "邮件", "tag": "sender", "value": "news@example.com", "name": "Weekly Digest", "created_at": ago(hours=20)},
]


def mute_item(item_id, tag):
    """POST /api/v1/inbox/mutes: mute what the item has under tag; its source's open items that match are done."""
    it = next((x for x in INBOX if x["id"] == item_id), None)
    opt = next((m for m in (it or {}).get("mutes") or [] if m["tag"] == tag), None)
    if not opt: return None, 0
    src = it["source"]
    mute = next((m for m in MUTES if m["source"] == src and m["tag"] == tag and m["value"] == opt["value"]), None)
    if not mute:
        mute = {"id": "m%d" % (len(MUTES) + 100), "source": src, "source_name": SOURCE_NAMES.get(src, src), "tag": tag,
                "value": opt["value"], "name": opt["name"], "created_at": ago(minutes=0)}
        MUTES.append(mute)
    settled = 0
    for x in INBOX:
        if x["source"] == src and not x.get("done_at") and any(m["tag"] == tag and m["value"] == opt["value"] for m in x.get("mutes") or []):
            x["done_at"], x["done_by"], x["reason"] = ago(minutes=0), "read", "已静音：" + opt["name"]
            settled += 1
    return mute, settled


def inbox_version(x):
    """What the item holds now (the hub's inboxVersion): it moves when something new comes in."""
    return hashlib.sha256((x["id"] + "\0" + str(x.get("updated_at")) + str(x.get("count"))).encode()).hexdigest()[:16]


def inbox_for(query):
    """The list as the hub gives it: connectors' items only with ?sources=all."""
    all_sources = (query.get("sources") or [""])[0] == "all"
    return [dict({k: v for k, v in x.items() if k != "context"}, version=inbox_version(x)) for x in INBOX if all_sources or "connector" not in x]


# New items waiting for triage (GET /api/v1/inbox `triage`, #1773; the hub's inbox_admit.go). Unset: no `triage` at all,
# as from a hub older than #1644. MOCK_INBOX_TRIAGE=<state>[:<waiting>[:<source name>[:<reason>]]]:
#   unconfigured                  3 Feishu items wait, no model set up (the apps offer 去配置)
#   behind:12:飞书,邮件            12 wait from two sources (6 each): the banner names none
#   error:2:GitHub:模型没有额度     the hub's own reason instead of the state's words
#   ok                            triage is fine: {"state": "ok", "waiting": 0}
# States: ok | unconfigured | paused | error | timeout | behind. Several names, comma-separated, share the waiting.
def inbox_triage_from(spec):
    """The triage block MOCK_INBOX_TRIAGE asks for; None when it is not set."""
    if not spec:
        return None
    parts = spec.split(":", 3)
    state = parts[0].strip() or "ok"
    if state == "ok":
        return {"state": "ok", "waiting": 0}
    waiting = int(parts[1]) if len(parts) > 1 and parts[1].strip() else 3
    names = [n.strip() for n in (parts[2] if len(parts) > 2 else "飞书").split(",") if n.strip()] or ["飞书"]
    reason = parts[3].strip() if len(parts) > 3 else ""
    ids = {"飞书": "lark", "邮件": "mail", "GitHub": "github", "Telegram": "telegram"}
    sources = []
    for i, name in enumerate(names):
        share = waiting // len(names) + (1 if i < waiting % len(names) else 0)
        src = {"source": ids.get(name, "source%d" % (i + 1)), "name": name, "state": state, "waiting": share}
        if reason:
            src["reason"] = reason
        sources.append(src)
    out = {"state": state, "waiting": waiting, "sources": sorted(sources, key=lambda x: x["source"])}
    if reason:
        out["reason"] = reason
    return out


INBOX_TRIAGE = inbox_triage_from(os.environ.get("MOCK_INBOX_TRIAGE", ""))


def inbox_list(query):
    """GET /api/v1/inbox (and POST …/refresh): the items, with `triage` when MOCK_INBOX_TRIAGE is set."""
    body = {"items": inbox_for(query)}
    if INBOX_TRIAGE is not None:
        body["triage"] = INBOX_TRIAGE
    return body


# What each bulk 已处理 / 撤销 asked for (POST /api/v1/inbox/done), kept at /mock/inbox_bulk.
INBOX_BULK = []


def inbox_bulk(body):
    """POST /api/v1/inbox/done: files (or brings back) the items named, as the hub does: an item already in that state
    is unchanged, one whose version moved since the list is skipped."""
    INBOX_BULK.append(body)
    done, out = bool(body.get("done")), {"changed": [], "unchanged": [], "skipped": []}
    seen = set()
    for t in body.get("items") or []:
        if t.get("id") in seen: continue
        seen.add(t.get("id"))
        x = next((x for x in INBOX if x["id"] == t.get("id")), None)
        if x is None:
            out["skipped"].append({"id": t.get("id"), "reason": "missing"})
        elif bool(x.get("done_at")) == done:
            out["unchanged"].append(x["id"])
        elif done and t.get("version") and t["version"] != inbox_version(x):
            out["skipped"].append({"id": x["id"], "reason": "changed"})
        else:
            if done:
                x["done_at"], x["done_by"] = ago(minutes=0), "user"
            else:
                x.pop("done_at", None), x.pop("done_by", None)
            out["changed"].append(dict({k: v for k, v in x.items() if k != "context"}, version=inbox_version(x)))
    return out


# Mail bodies (GET /api/v1/mail/messages/{aid}/{uid}); 504 is in English, for 设置 › 翻译.
INBOX.insert(next(i for i, x in enumerate(INBOX) if x["kind"] == "mail"), {"id": "mail:acc1:t4:504", "source": "mail", "kind": "mail", "account": "acc1", "account_name": "个人邮箱",
     "title": "Can we move the design review?", "sender": "Lucy Wang",
     "preview": "Hi, I'm travelling on Thursday. Could we move the design review to Tuesday afternoon?", "count": 1,
     "started_at": ago(hours=1), "updated_at": ago(hours=1), "tier": "action", "summary": "Lucy 想把设计评审挪到周二下午",
     "reason": "要你确认时间", "read": False,
     "mail": {"account_id": "acc1", "mailbox": "INBOX", "uids": [504], "from": {"name": "Lucy Wang", "email": "lucy@example.com"}, "direct": True},
     # Translated by the hub as it came in (设置 › 翻译 on this device).
     "translations": {"zh-Hans": {"subject": "设计评审能改期吗？", "preview": "你好，我周四要出差，赶不上设计评审了。能不能改到周二下午？"}}})
# MOCK_INBOX=empty: nothing in the inbox (the shell's persona button without its inbox mark).
# The hub's GitHub connector (GET /api/v1/connectors), signed in with the gh login of a machine, or not.
GITHUB_CONNECTOR = {"id": "github", "name": "GitHub", "status": "ok", "account": "alice", "via": "来自 MacBook 的 gh 登录",
                    "last_sync": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "capabilities": ["status", "hosts", "inbox", "options"], "hosts": ["github.com"],
                    "options": {"ci": "mine", "muted_repos": ["example-org/noisy-repo"], "ignore_branches": ["train/*"]}}
if os.environ.get("MOCK_GITHUB") == "signed_out":
    GITHUB_CONNECTOR = {"id": "github", "name": "GitHub", "status": "not_signed_in", "via": "来自 MacBook 的 gh 登录",
                        "error": "MacBook 上的 gh 登录失效了：在那台机器上运行 gh auth login",
                        "capabilities": ["status", "hosts"], "hosts": ["github.com"]}
if os.environ.get("MOCK_GITHUB") == "guide":  # a status with the steps to fix it (guide), as a connector may give them
    GITHUB_CONNECTOR = {"id": "github", "name": "GitHub", "status": "not_signed_in", "via": "来自 MacBook 的 gh 登录",
                        "error": "MacBook 上的 gh 没有登录 github.com",
                        "guide": ["在 MacBook 上打开终端", "运行 gh auth login --insecure-storage，按提示登录", "回到 Jarvis 点「重新检查」"],
                        "capabilities": ["status", "hosts"], "hosts": ["github.com"]}
# Feishu and mail as connectors (GET /api/v1/connectors?all=1, migration M6): the app draws them as their own rows.
LEGACY_CONNECTORS = [{"id": "lark", "name": "飞书", "status": "ok", "capabilities": ["tools", "inbox", "archive"], "enabled": True},
                     {"id": "mail", "name": "邮件", "status": "ok", "capabilities": ["tools", "actions", "inbox", "archive"], "enabled": True}]

# Telegram (the Telegram extension, #1704; docs/archive/plan-telegram.md): the user's own account, signed in from 设置 › 连接器 › Telegram a step at a time.
# All made up: api_id 1234567 (a hash of 32 zeros is refused), any phone starting with +, the code 12345, the 2FA
# password example-password. MOCK_TELEGRAM=off|signed_out|signed_in|2fa|limited (unset: no Telegram connector at all;
# limited: signed in and waiting out a flood wait Telegram asked for);
# MOCK_TELEGRAM_2FA=1 gives the account two-step verification in any mode; MOCK_TELEGRAM_INBOX=1 adds its two kinds
# of inbox items. As a hub from before #669 (the harder case for the app): its program has not run while off since the
# hub started, so it lists no capabilities (and has no sign-in, 409) until switched on and started (TELEGRAM_START
# seconds; meanwhile 进程还没启动). A hub from #669 on lists Telegram's declared capabilities from the start.
# MOCK_GITHUB=device: GitHub signed in neither way, its device-flow sign-in from the app (connector/github/login.go):
# straight to the code ABCD-1234 (the hub uses the GitHub CLI's client ID); it is entered after two asks (one second
# apart).
GITHUB_DEVICE = {"polls": 0}
if os.environ.get("MOCK_GITHUB_LOGIN") or os.environ.get("MOCK_GITHUB") == "scopes":
    # a hub from V6 on: GitHub signed in through a computer's gh, and it can sign in here
    GITHUB_CONNECTOR["capabilities"] = GITHUB_CONNECTOR["capabilities"] + ["login"]
    GITHUB_CONNECTOR["enabled"] = True
# GET/PUT /api/v1/connectors/github/auth: where GitHub's token comes from (a computer's gh, or the device flow) and
# each computer's gh login. MOCK_GITHUB=scopes: MacBook's gh lacks repo and notifications.
GH_FULL = ["gist", "read:org", "repo", "workflow"]
GH_MISSING = [{"scope": "repo", "affects": ["私有仓库的 PR、issue、评论、代码搜索读不到", "私有仓库的 CI 失败和日志读不到", "评论和 review 发不了"]},
              {"scope": "notifications", "affects": ["收件箱收不到 GitHub 的通知"]}]
GH_NARROW = os.environ.get("MOCK_GITHUB") == "scopes"
GH_MACHINES = [
    {"id": "mbp", "name": "MacBook", "state": "signed_in", "account": "alice", "scopes": ["read:org"] if GH_NARROW else GH_FULL,
     **({"missing": GH_MISSING} if GH_NARROW else {})},
    {"id": "studio", "name": "Mac Studio", "state": "not_signed_in"},
    {"id": "server", "name": "服务器", "state": "offline"},
]
GITHUB_AUTH = {"source": "device" if os.environ.get("MOCK_GITHUB") == "device" else "machine",
               "machine": None if os.environ.get("MOCK_GITHUB") == "device" else "mbp"}


def github_auth_view():
    v = {"source": GITHUB_AUTH["source"], "machines": GH_MACHINES, "scopes_known": False}
    if GITHUB_AUTH["source"] == "machine":
        v["machine"] = GITHUB_AUTH["machine"]
        m = next((x for x in GH_MACHINES if x["id"] == GITHUB_AUTH["machine"]), {})
        if m.get("state") == "signed_in":
            v.update(scopes=m["scopes"], scopes_known=True)
            if m.get("missing"): v["missing"] = m["missing"]
    elif GITHUB_CONNECTOR.get("status") == "ok":
        v.update(scopes=["repo"], scopes_known=True)
    return v


def set_github_auth(body):
    global GITHUB_CONNECTOR
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    for k in ("account", "via", "error", "last_sync"): GITHUB_CONNECTOR.pop(k, None)
    if body.get("source") == "device":
        GITHUB_AUTH.update(source="device", machine=None)
        GITHUB_DEVICE["polls"] = 0
        GITHUB_CONNECTOR.update(status="not_signed_in", error="还没登录 GitHub：在下面选一台电脑上的 gh 登录，或者用设备码登录")
        return True
    m = next((x for x in GH_MACHINES if x["id"] == body.get("machine")), None)
    if not m: return False
    GITHUB_AUTH.update(source="machine", machine=m["id"])
    if m["state"] == "signed_in":
        GITHUB_CONNECTOR.update(status="ok", account=m["account"], via="来自 %s 的 gh 登录" % m["name"], last_sync=now)
    else:
        GITHUB_CONNECTOR.update(status="not_signed_in", via="来自 %s 的 gh 登录" % m["name"],
                                error={"not_signed_in": "%s 上的 gh 没有登录 github.com" % m["name"], "offline": "GitHub 未授权（%s 离线）：它连上后会自动再读" % m["name"]}.get(m["state"], m["state"]))
    return True
if os.environ.get("MOCK_GITHUB") == "device":
    GITHUB_CONNECTOR = {"id": "github", "name": "GitHub", "status": "not_signed_in", "enabled": True,
                        "error": "还没登录 GitHub：在下面选一台电脑上的 gh 登录，或者用设备码登录",
                        "capabilities": ["status", "tools", "actions", "events", "hosts", "inbox", "archive", "login", "options"],
                        "hosts": ["github.com"], "options": {"ci": "mine", "muted_repos": [], "ignore_branches": ["train/*"]}}


# GitHub's thread page (connector/github/thread.go, MOCK_GITHUB_INBOX=1): the made-up pull request
# example-org/example-repo#12 as the hub reads it — header, description, comments, reviews, comments on a line, checks
# and events; a reply is added as a comment of mine. Other threads (a CI run) cannot be opened, as on the hub.
GH_AVATAR_COLORS = {"alice": (214, 120, 160), "bob": (90, 150, 220), "sam": (110, 180, 120), "ci-bot[bot]": (140, 140, 150)}
GH_SENT = []


def gh_thread_page():
    now = datetime.now(timezone.utc)
    def at(**kw):
        return (now - timedelta(**kw)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    def who(login):
        return {"id": login, "name": login, "avatar": "avatar:%s:4" % login}
    hunk = ("@@ -36,9 +36,12 @@ func upload(ctx context.Context, f File) error {\n"
            " \tfor attempt := 0; attempt < 3; attempt++ {\n"
            " \t\tif err = send(ctx, f); err == nil {\n"
            " \t\t\treturn nil\n"
            " \t\t}\n"
            "-\t\ttime.Sleep(time.Second)\n"
            "+\t\ttime.Sleep(backoff(attempt))")
    log = "\n".join(["=== RUN   TestUploadRetries", "    retry_test.go:58: attempt 1 failed: connection reset",
                      "    retry_test.go:58: attempt 2 failed: connection reset", "    retry_test.go:71: waited 7s, want at most 6s",
                      "--- FAIL: TestUploadRetries (7.01s)", "FAIL", "FAIL\texample.com/uploader\t7.214s", "Error: Process completed with exit code 1."])
    msgs = [
        {"id": "e1", "at": at(days=2, hours=3), "sender": who("alice"), "event": True, "text": "alice 加了标签 enhancement"},
        {"id": "e2", "at": at(days=2, hours=3, minutes=-1), "sender": who("alice"), "event": True, "text": "alice 请 sam review"},
        {"id": "c1", "at": at(days=2, hours=2), "sender": who("ci-bot[bot]"), "format": "markdown",
         "text": "预览已部署：https://example.com/preview/12", "url": "https://github.com/example-org/example-repo/pull/12#issuecomment-1"},
        {"id": "r1", "at": at(days=1, hours=6), "sender": who("bob"), "kind": "review", "review": "changes_requested", "format": "markdown",
         "text": "退避要有**上限**，不然网络一直不好时会越等越久。", "url": "https://github.com/example-org/example-repo/pull/12#pullrequestreview-1"},
        {"id": "rc1", "at": at(days=1, hours=6, minutes=-1), "sender": who("bob"), "kind": "code", "format": "markdown",
         "code": {"path": "uploader/retry.go", "line": 42, "hunk": hunk},
         "text": "这里最好加一点抖动（jitter），免得一批上传同时重试。", "url": "https://github.com/example-org/example-repo/pull/12#discussion_r1"},
        {"id": "rc2", "at": at(days=1, hours=2), "sender": who("alice"), "kind": "code", "format": "markdown",
         "code": {"path": "uploader/retry.go", "line": 42}, "reply_to": {"id": "rc1", "from": "bob", "text": "这里最好加一点抖动（jitter），免得一批上传同时重试。"},
         "text": "好，加上了 `rand.Int63n`，上限 8 秒。", "url": "https://github.com/example-org/example-repo/pull/12#discussion_r2"},
        {"id": "e3", "at": at(days=1, hours=1), "sender": who("alice"), "event": True, "text": "alice 强制推送了分支"},
        {"id": "ck1", "at": at(hours=20), "sender": {"name": "github-actions"}, "kind": "check",
         "check": {"name": "lint", "state": "success", "url": "https://github.com/example-org/example-repo/actions/runs/1/job/1"}},
        {"id": "ck2", "at": at(hours=19, minutes=50), "sender": {"name": "github-actions"}, "kind": "check",
         "check": {"name": "test", "state": "failure", "url": "https://github.com/example-org/example-repo/actions/runs/1/job/2", "log": log}},
        {"id": "ck3", "at": at(hours=19, minutes=45), "sender": {"name": "github-actions"}, "kind": "check",
         "check": {"name": "build", "state": "success", "url": "https://github.com/example-org/example-repo/actions/runs/1/job/3"}},
        {"id": "r2", "at": at(hours=3), "sender": who("bob"), "kind": "review", "review": "approved", "format": "markdown",
         "text": "上限和抖动都好了，LGTM。", "url": "https://github.com/example-org/example-repo/pull/12#pullrequestreview-2"},
        {"id": "c2", "at": at(minutes=25), "sender": who("alice"), "format": "markdown", "text": "请看一下重试的退避时间",
         "url": "https://github.com/example-org/example-repo/pull/12#issuecomment-2"},
    ] + GH_SENT
    chat = {"id": "example-org/example-repo#12", "name": "Add retries to the example uploader", "kind": "pr",
            "url": "https://github.com/example-org/example-repo/pull/12", "reply": "github_comment", "state": "open",
            "author": who("alice"), "labels": [{"name": "enhancement", "color": "a2eeef"}, {"name": "uploader", "color": "d4c5f9"},
                                               {"name": "needs review", "color": "fbca04"}],
            "branch": {"head": "feat/upload-retries", "base": "main"}, "body_format": "markdown",
            "body": "上传失败时按指数退避重试三次。\n\n## 改了什么\n- 新增 `uploader/retry.go`：等 1、2、4 秒再试\n"
                    "- 上传失败的错误里带上试了几次\n\n## 怎么测\n`go test ./uploader/...`"}
    return chat, msgs


def github_thread_area(h, method, p, raw):
    """GitHub's thread page (MOCK_GITHUB_INBOX=1); True when it answered."""
    if not os.environ.get("MOCK_GITHUB_INBOX") or not p.startswith("/api/v1/connectors/github/"):
        return False
    q = parse_qs(urlparse(h.path).query)
    what = p.rsplit("/", 1)[1]
    if what == "thread" and method == "GET":
        if q.get("thread", [""])[0] != "example-org/example-repo#12":
            return h.send_json({"error": "notification:7 is not a pull request or an issue"}, 502) or True
        chat, msgs = gh_thread_page()
        limit, before = int(q.get("limit", ["30"])[0]), q.get("before", [""])[0]
        end = next((i for i, m in enumerate(msgs) if m["id"] == before), len(msgs)) if before else len(msgs)
        start = max(0, end - limit)
        out = {"chat": chat, "messages": msgs[start:end]}
        if start > 0:
            out["before"] = msgs[start]["id"]
        return h.send_json(out) or True
    if what == "media" and method == "GET":
        parts = q.get("ref", [""])[0].split(":")
        if len(parts) != 3 or parts[1] not in GH_AVATAR_COLORS:
            return h.send_json({"error": "不认识这个媒体"}, 502) or True
        data = png(96, 96, GH_AVATAR_COLORS[parts[1]])
        h.send_response(200)
        h.send_header("Content-Type", "image/png"); h.send_header("Content-Length", str(len(data)))
        h.send_header("Cache-Control", "private, max-age=31536000, immutable")
        h.end_headers(); h.wfile.write(data)
        return True
    if p.endswith("/thread/reply") and method == "POST":  # from the user's device the real hub posts it at once (#1190)
        body = json.loads(raw or b"{}")
        GH_SENT.append({"id": "c%d" % (100 + len(GH_SENT)), "at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                        "sender": {"id": "sam", "name": "sam", "avatar": "avatar:sam:4"}, "mine": True, "format": "markdown",
                        "text": body.get("text", "")})
        SENT.append({"thread": body.get("thread", ""), "action": body.get("action", ""), "text": body.get("text", "")})
        return h.send_json({"ok": True, "result": "Commented on example-org/example-repo#12"}) or True
    return False


def github_area(h, method, p, raw):
    """GitHub's device-flow sign-in (MOCK_GITHUB=device); True when it answered."""
    if p == "/api/v1/connectors/github/auth" and (os.environ.get("MOCK_GITHUB") in ("device", "scopes") or os.environ.get("MOCK_GITHUB_LOGIN")):
        if method == "PUT" and not set_github_auth(json.loads(raw or b"{}")):
            return h.send_json({"error": "unknown machine"}, 400) or True
        return h.send_json(github_auth_view()) or True
    if os.environ.get("MOCK_GITHUB") != "device" or method != "POST" or p not in ("/api/v1/connectors/github/login", "/api/v1/connectors/github/logout"):
        return False
    global GITHUB_CONNECTOR
    if p.endswith("/logout"):
        GITHUB_CONNECTOR.update(status="not_signed_in", error="还没登录 GitHub：在下面选一台电脑上的 gh 登录，或者用设备码登录")
        GITHUB_CONNECTOR.pop("account", None); GITHUB_CONNECTOR.pop("via", None)
        return h.send_json({"ok": True}) or True
    body = json.loads(raw or b"{}")
    step, d = body.get("step") or "", GITHUB_DEVICE
    device = {"step": "device", "kind": "device_code", "url": "https://github.com/login/device", "user_code": "ABCD-1234", "interval": 1,
              "hint": "在 GitHub 的验证页输入这个验证码并授权（授权页上显示的是「GitHub CLI」）；授权后这里会自动继续。"}
    if step == "device":
        d["polls"] += 1
        if d["polls"] < 3 or os.environ.get("MOCK_GITHUB_WAIT"):
            return h.send_json(device) or True
        GITHUB_CONNECTOR.update(status="ok", account="example-user", via="设备码登录",
                                last_sync=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
        GITHUB_CONNECTOR.pop("error", None)
        return h.send_json({"done": True, "account": "example-user"}) or True
    if step:
        return h.send_json({"error": "unknown step %r" % step}, 502) or True
    d["polls"] = 0
    return h.send_json(device) or True


# MOCK_WECHAT=signed_out|signed_in: the WeChat plugin's connector (status + login only, #1352), signed in by a QR code to
# scan (#1351): the hub sends the code's modules with the step (`qr`, drawn from `url` by the hub); after five more asks
# (a second apart) it is confirmed, unless MOCK_WECHAT_WAIT keeps it waiting for a screenshot. The code is of a made-up
# URL.
WECHAT_MODE = os.environ.get("MOCK_WECHAT", "")
WECHAT = {"enabled": True, "signed_in": WECHAT_MODE == "signed_in", "polls": 0}
WECHAT_QR_URL = "https://example.com/wechat/qr/mock"
WECHAT_QR_ROWS = [
    "11111110010011001011001111111",
    "10000010001110111001101000001",
    "10111010111011101000001011101",
    "10111010011101110011001011101",
    "10111010001000100111001011101",
    "10000010010001000101101000001",
    "11111110101010101010101111111",
    "00000000111011101100100000000",
    "11101111101100111100011000100",
    "10001001001100110100101001001",
    "00011110010001000010001110111",
    "01111000000100000110110010010",
    "01111011100010011101111001011",
    "00111000100111001110011001001",
    "01011110101110100000010111011",
    "10110100111011100101110101010",
    "00010011101100101111111001011",
    "00001000110100101000111001101",
    "10100011100001000100011010011",
    "01111000011100001110100111010",
    "10101110001010011101111110000",
    "00000000110111001111100010111",
    "11111110101110100011101011011",
    "10000010101011111110100011011",
    "10111010100100111100111110001",
    "10111010001100101110110010111",
    "10111010100001000110100111001",
    "10000010100100001101101000010",
    "11111110111010011111100110011",
]


def wechat_connector():
    c = {"id": "wechat", "name": "微信", "enabled": WECHAT["enabled"], "capabilities": ["status", "login"]}
    if not WECHAT["enabled"]:
        c.update(status="disabled")
    elif WECHAT["signed_in"]:
        c.update(status="ok", account="示例用户", via="iLink（微信 AI 机器人）")  # no last_sync: it syncs nothing
    else:
        c.update(status="not_signed_in", error="还没绑定微信")
    return c


def triage_route(h, method, p, raw):
    """设置 › 会话分诊 (GET / PUT /api/v1/agents/triage); True when it answered."""
    if p != "/api/v1/agents/triage":
        return False
    if method == "PUT":
        body = json.loads(raw or b"{}")
        for k in TRIAGE:
            TRIAGE[k] = bool(body.get(k))
    return h.send_json(TRIAGE) or True


def wechat_area(h, method, p, raw):
    """The WeChat connector's sign-in and switch; True when it answered."""
    if not WECHAT_MODE or not p.startswith("/api/v1/connectors/wechat"):
        return False
    w, body = WECHAT, json.loads(raw or b"{}")
    if method == "PUT" and p == "/api/v1/connectors/wechat/settings":
        if "enabled" in body:
            w["enabled"] = bool(body["enabled"])
        return h.send_json(wechat_connector()) or True
    if method != "POST":
        return False
    if p.endswith("/logout"):
        w.update(signed_in=False, polls=0)
        return h.send_json({"ok": True}) or True
    if not p.endswith("/login"):
        return False
    qr = {"step": "qr", "kind": "qr", "url": WECHAT_QR_URL, "interval": 1, "qr": {"size": len(WECHAT_QR_ROWS), "rows": WECHAT_QR_ROWS},
          "hint": "用微信扫一扫这个二维码，在手机上确认后这里会自动继续。在同一部手机上：先保存二维码，再在微信里扫一扫、从相册选它。"}
    # MOCK_WECHAT_QR=link drops the modules (only the link left), none drops both: a step the page can't draw (#1693).
    if os.environ.get("MOCK_WECHAT_QR") in ("link", "none"):
        qr.pop("qr")
        if os.environ.get("MOCK_WECHAT_QR") == "none":
            qr.pop("url")
    if (body.get("step") or "") == "qr":
        w["polls"] += 1
        if w["polls"] < 6 or os.environ.get("MOCK_WECHAT_WAIT"):
            return h.send_json(qr) or True
        w["signed_in"] = True
        return h.send_json({"done": True, "account": "示例用户"}) or True
    w["polls"] = 0
    return h.send_json(qr) or True


TELEGRAM_MODE = os.environ.get("MOCK_TELEGRAM", "")
TELEGRAM = {"enabled": TELEGRAM_MODE not in ("", "off"), "creds": TELEGRAM_MODE in ("signed_in", "limited"),
            "signed_in": TELEGRAM_MODE in ("signed_in", "limited"), "limited": TELEGRAM_MODE == "limited",
            "two_fa": TELEGRAM_MODE == "2fa" or bool(os.environ.get("MOCK_TELEGRAM_2FA")),
            "ran": TELEGRAM_MODE not in ("", "off"), "started": 0.0,
            "archive": os.environ.get("MOCK_TELEGRAM_FEEDS") != "off", "inbox": os.environ.get("MOCK_TELEGRAM_FEEDS") != "off"}
TELEGRAM_START = 1.5
TELEGRAM_VIA = "api_id 1234567 · api_hash ••••cd9f"
TELEGRAM_GUIDE = ("去 my.telegram.org，用你的 Telegram 账号登录，进 API development tools 建一个应用，把 api_id 和 api_hash 填到这里。"
                  "它们和登录后的会话一起加密存在 hub 上，退出登录时一起删掉。")


def telegram_described():
    """The program has run since the hub started: what it has is known (and kept while it is off again)."""
    t = TELEGRAM
    if not t["ran"] and t["enabled"] and time.monotonic() - t["started"] >= TELEGRAM_START:
        t["ran"] = True
    return t["ran"]


def telegram_connector():
    t = TELEGRAM
    described = telegram_described()
    c = {"id": "telegram", "name": "Telegram", "enabled": t["enabled"],
         "capabilities": ["status", "tools", "actions", "events", "inbox", "archive", "login", "threads"] if described else []}
    if described:  # 进知识库 / 进收件箱 (#989)
        c.update(archive=t["archive"], inbox=t["inbox"])
    if not t["enabled"]:
        c.update(status="disabled")
    elif not described:
        c.update(status="error", error="Telegram 进程还没启动")
    elif t["signed_in"] and t["limited"]:  # as the connector says it (connector/telegram Status)
        c.update(status="rate_limited", account="示例用户（@example）", via=TELEGRAM_VIA,
                 last_sync=ago(minutes=12),
                 error="Telegram 限流：14:05:01 起要求等 300 秒，还要 248 秒（14:10:02 恢复）。这期间不发任何请求。")
    elif t["signed_in"]:
        c.update(status="ok", account="示例用户（@example）", via=TELEGRAM_VIA,
                 last_sync=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
    elif t["creds"]:
        c.update(status="not_signed_in", via=TELEGRAM_VIA, error="还没登录 Telegram")
    else:
        c.update(status="not_signed_in", error="还没填 Telegram 的 API 凭据")
    return c


def telegram_prompt(step, error=""):
    fields = {"credentials": [{"name": "api_id", "label": "api_id", "placeholder": "1234567"},
                              {"name": "api_hash", "label": "api_hash", "secret": True, "placeholder": "32 位字母和数字"}],
              "phone": [{"name": "phone", "label": "手机号", "placeholder": "+1 555 0100"}],
              "code": [{"name": "code", "label": "验证码", "placeholder": "12345"}],
              "password": [{"name": "password", "label": "两步验证密码", "secret": True}]}[step]
    hint = {"credentials": TELEGRAM_GUIDE, "phone": "带国家区号，比如 +86 开头。",
            "code": "验证码发到了你别的 Telegram 设备上（Telegram 官方账号发来的消息）",
            "password": "这个账号开了两步验证，填它的密码。密码提示：示例提示"}[step]
    p = {"step": step, "fields": fields, "hint": hint}
    if error:
        p["error"] = error
    return p


# The inbox's Telegram conversations as the app's conversation page (#1054): made-up people, groups, pictures.
def tg_rgba(w, h, pixel):
    """A w×h RGBA PNG; pixel(x, y) gives (r, g, b, a)."""
    import zlib
    raw = b"".join(b"\0" + b"".join(bytes(pixel(x, y)) for x in range(w)) for y in range(h))
    def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def tg_photo(w, h, top, bottom, sun=True):
    """A made-up landscape: a sky from top to bottom color, a sun, a hill."""
    def px(x, y):
        f = y / max(h - 1, 1)
        c = [int(top[i] + (bottom[i] - top[i]) * f) for i in range(3)]
        if sun and (x - w * 0.72) ** 2 + (y - h * 0.3) ** 2 < (h * 0.12) ** 2:
            c = [255, 214, 120]
        if y > h * 0.68 + (h * 0.08) * ((x / w - 0.4) ** 2 * 4):
            c = [70, 130, 90]
        return (*c, 255)
    return tg_rgba(w, h, px)


def tg_sticker(n=180):
    """A made-up sticker: a round yellow face on transparency."""
    r = n * 0.45
    def px(x, y):
        dx, dy = x - n / 2, y - n / 2
        if dx * dx + dy * dy > r * r:
            return (0, 0, 0, 0)
        if ((dx + r * 0.35) ** 2 + (dy + r * 0.2) ** 2 < (r * 0.12) ** 2) or ((dx - r * 0.35) ** 2 + (dy + r * 0.2) ** 2 < (r * 0.12) ** 2):
            return (60, 40, 20, 255)
        if dy > r * 0.25 and abs(dx) < r * 0.45 and (dx * dx) / (r * 0.45) ** 2 + ((dy - r * 0.25) ** 2) / (r * 0.3) ** 2 < 1:
            return (120, 50, 30, 255)
        return (255, 205, 60, 255)
    return tg_rgba(n, n, px)


TG_AVATAR_COLORS = {"u1": (88, 160, 230), "u7": (230, 140, 90), "u8": (150, 110, 210), "c2": (90, 190, 150)}


def tg_media(ref):
    """The bytes a made-up media ref names (refs as the connector makes them: a.<peer>.<photo>, m.<chat>.<id>.f|t)."""
    parts = ref.split(".")
    if parts[0] == "a" and len(parts) == 3 and parts[1] in TG_AVATAR_COLORS:
        return png(96, 96, TG_AVATAR_COLORS[parts[1]])
    if ref == "m.u1.333.f":
        return tg_photo(400, 300, (110, 170, 235), (210, 230, 250))
    if ref == "m.u1.335.f":
        return tg_sticker()
    if ref == "m.c2.9.t":
        return tg_photo(320, 180, (40, 50, 80), (120, 90, 140), sun=False)
    return None


def tg_thread_messages(thread):
    now = datetime.now(timezone.utc)
    def at(days=0, h=0, m=0):
        d = (now - timedelta(days=days)).replace(hour=h, minute=m, second=0, microsecond=0)
        return d.isoformat().replace("+00:00", "Z")
    me = {"name": "我"}
    you = {"id": "u1", "name": "示例用户", "avatar": "a.u1.501"}
    if thread == "u1":
        out = []
        for i in range(1, 29):  # the older page: yesterday's
            out.append({"id": str(i), "at": at(1, 9 + i * 5 // 60, i * 5 % 60), "sender": you if i % 3 else me, "mine": not i % 3,
                        "text": "示例消息 %d：周末的计划再对一下" % i if i % 3 else "好的，示例回复 %d" % i})
        out += [
            {"id": "29", "at": at(0, 9, 12), "sender": you, "text": "周末的示例活动还去吗？"},
            {"id": "30", "at": at(0, 9, 13), "sender": me, "mine": True, "text": "去，九点在示例公园门口见"},
            {"id": "31", "at": at(0, 9, 40), "sender": you, "media": [{"kind": "voice", "duration": 12, "mime": "audio/ogg"}]},
            {"id": "32", "at": at(0, 9, 41), "sender": you, "text": "路线发你了", "media": [{"kind": "file", "name": "示例路线.pdf", "size": 284000,
                                                                                         "mime": "application/pdf"}]},
            {"id": "33", "at": at(0, 9, 41), "sender": you, "text": "上次拍的", "media": [{"kind": "image", "ref": "m.u1.333.f", "width": 1200, "height": 900}]},
            {"id": "34", "at": at(0, 9, 42), "sender": me, "mine": True, "text": "天气真好，这次也带上相机",
             "reply_to": {"id": "33", "from": "示例用户", "text": "上次拍的"}},
            {"id": "35", "at": at(0, 9, 42), "sender": you, "media": [{"kind": "sticker", "ref": "m.u1.335.f", "emoji": "😄", "width": 512, "height": 512}]},
            {"id": "36", "at": at(0, 9, 43), "sender": you, "text": "九点见，别迟到", "edited": True,
             "reply_to": {"id": "30", "from": "我", "text": "去，九点在示例公园门口见"}},
        ]
        return {"id": "u1", "name": "示例用户", "kind": "dm", "avatar": "a.u1.501", "reply": "telegram_send"}, out
    if thread == "c2":
        other = {"id": "u7", "name": "另一个示例用户", "avatar": "a.u7.507"}
        third = {"id": "u8", "name": "第三个示例用户", "avatar": "a.u8.508"}
        out = [
            {"id": "1", "at": at(0, 8, 30), "sender": {"name": "示例群"}, "event": True, "text": "第三个示例用户 进群"},
            {"id": "2", "at": at(0, 8, 31), "sender": third, "text": "大家好，我是新来的示例用户"},
            {"id": "3", "at": at(0, 8, 31), "sender": third, "text": "以后多关照"},
            {"id": "4", "at": at(0, 9, 2), "sender": other, "text": "@example 这个示例方案你怎么看？"},
            {"id": "5", "at": at(0, 9, 3), "sender": you, "text": "我觉得第二版更清楚"},
            {"id": "6", "at": at(0, 9, 5), "sender": me, "mine": True, "text": "同意，第二版的结构更好", "reply_to": {"id": "4", "from": "另一个示例用户",
                                                                                                         "text": "@example 这个示例方案你怎么看？"}},
            {"id": "7", "at": at(0, 9, 6), "sender": me, "mine": True, "text": "那就按第二版来，我今晚把第三节的示例补齐，明早发到群里给大家看"},
            {"id": "71", "at": at(0, 9, 7), "sender": other, "text": "好"},
            {"id": "8", "at": at(0, 9, 30), "sender": third, "text": "演示的录屏放这里了"},
            {"id": "9", "at": at(0, 9, 30), "sender": third, "media": [{"kind": "video", "thumb": "m.c2.9.t", "duration": 65, "width": 1280, "height": 720}]},
        ]
        return {"id": "c2", "name": "示例群", "kind": "group", "avatar": "a.c2.900", "members": 12, "reply": "telegram_send"}, out
    return None, []


TG_SENT = {}


def tg_thread(thread, before, limit):
    chat, msgs = tg_thread_messages(thread)
    if chat is None:
        return None
    msgs = msgs + TG_SENT.get(thread, [])
    if before:
        msgs = [m for m in msgs if int(m["id"]) < int(before)]
    page = msgs[-limit:]
    out = {"chat": chat, "messages": page}
    if len(msgs) > limit:
        out["before"] = page[0]["id"]
    return out


def telegram_area(h, method, p, raw):
    """Telegram's connector routes; True when it answered."""
    if not TELEGRAM_MODE or not p.startswith("/api/v1/connectors/telegram/"):
        return False
    t, body = TELEGRAM, json.loads(raw or b"{}")
    what = p.rsplit("/", 1)[1]
    q = parse_qs(urlparse(h.path).query)
    if what == "thread" and method == "GET":
        if t["limited"]:
            return h.send_json({"error": "Telegram 限流：还要 248 秒（14:10:02 恢复）。这期间不发任何请求。", "code": "rate_limited"}, 429) or True
        page = tg_thread(q.get("thread", [""])[0], q.get("before", [""])[0], int(q.get("limit", ["30"])[0]))
        if page:
            h.send_json(page)
        else:
            h.send_json({"error": "没有叫这个的会话"}, 502)
        return True
    if what == "media" and method == "GET":
        data = tg_media(q.get("ref", [""])[0])
        if data is None:
            return h.send_json({"error": "不认识这个媒体"}, 502) or True
        h.send_response(200)
        h.send_header("Content-Type", "image/png"); h.send_header("Content-Length", str(len(data)))
        h.send_header("Cache-Control", "private, max-age=31536000, immutable")
        h.end_headers(); h.wfile.write(data)
        return True
    if p.endswith("/thread/reply") and method == "POST":  # from the user's device the real hub sends it at once too (#1190)
        thread = body.get("thread", "")
        sent = TG_SENT.setdefault(thread, [])
        m = {"id": str(100 + len(sent)), "at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "sender": {"name": "我"},
             "mine": True, "text": body.get("text", "")}
        if body.get("reply_to"):
            m["reply_to"] = {"id": body["reply_to"]}
        sent.append(m)
        return h.send_json({"ok": True, "result": {"sent": {"id": int(m["id"])}}}) or True
    if what in ("login", "logout") and not telegram_described():
        return h.send_json({"error": "Telegram has no sign-in"}, 409) or True
    if what == "login" and method == "POST":
        step, v = body.get("step") or "", body.get("values") or {}
        if not t["enabled"]:
            return h.send_json({"step": step, "error": "先打开「同步 Telegram」再登录"}) or True
        if step == "":
            return h.send_json({"done": True, "account": "示例用户（@example）"} if t["signed_in"] else
                               telegram_prompt("phone" if t["creds"] else "credentials")) or True
        if step == "credentials":
            hid, hh = (v.get("api_id") or "").strip(), (v.get("api_hash") or "").strip()
            if not hid.isdigit() or len(hh) != 32:
                return h.send_json(telegram_prompt("credentials", "api_id 是一串数字，api_hash 是 32 位字母和数字，照 my.telegram.org 上的填")) or True
            if hh == "0" * 32:
                return h.send_json(telegram_prompt("credentials", "Telegram 不认这个 api_id / api_hash")) or True
            t["creds"] = True
            return h.send_json(telegram_prompt("phone")) or True
        if step == "phone":
            if not (v.get("phone") or "").strip().startswith("+"):
                return h.send_json(telegram_prompt("phone", "手机号不对（要带国家区号）")) or True
            return h.send_json(telegram_prompt("code")) or True
        if step == "code":
            if (v.get("code") or "").strip() != "12345":
                return h.send_json(telegram_prompt("code", "验证码不对")) or True
            if t["two_fa"]:
                return h.send_json(telegram_prompt("password")) or True
        elif step == "password" and v.get("password") != "example-password":
            return h.send_json(telegram_prompt("password", "密码不对")) or True
        t["signed_in"] = True
        return h.send_json({"done": True, "account": "示例用户（@example）"}) or True
    if what == "logout" and method == "POST":
        t.update(creds=False, signed_in=False)
        return h.send_json({"ok": True}) or True
    if what == "settings" and method == "PUT":
        for feed in ("archive", "inbox"):
            if feed in body:
                t[feed] = bool(body[feed])
        if "enabled" in body:
            if body["enabled"] and not t["enabled"]:
                t["started"] = time.monotonic()
            t["enabled"] = bool(body["enabled"])
        return h.send_json(telegram_connector()) or True
    if what == "archive" and method == "DELETE":  # 删除已存的知识库内容: 进知识库 off with it
        t["archive"] = False
        return h.send_json({"chats": 3, "people": 5, "inbox": 0}) or True
    if what == "data" and method == "DELETE":
        t["enabled"] = False
        gone = [x for x in INBOX if x.get("source") == "telegram"]
        for x in gone:
            INBOX.remove(x)
        return h.send_json({"chats": 3, "people": 5, "inbox": len(gone)}) or True
    return False


if os.environ.get("MOCK_TELEGRAM_INBOX"):
    INBOX[1:1] = [
        {"id": "telegram:dm1", "source": "telegram", "kind": "dm", "account": "telegram", "account_name": "Telegram",
         "title": "示例用户", "sender": "示例用户", "preview": "周末的示例活动还去吗？", "count": 1,
         "started_at": ago(minutes=12), "updated_at": ago(minutes=12), "tier": "action",
         "summary": "示例用户问你周末的活动还去不去", "reason": "等你回复", "read": False,
         "context": "示例用户（Telegram 私聊）\n昨天 20:15 我：好的，到时候见\n今天 09:40 示例用户：周末的示例活动还去吗？",
         "connector": {"thread": "u1", "label": "私聊", "open_url": "tg://resolve?domain=example"}},
        {"id": "telegram:mention2", "source": "telegram", "kind": "mention", "account": "telegram", "account_name": "Telegram",
         "title": "示例群", "sender": "另一个示例用户", "preview": "@example 这个示例方案你怎么看？", "count": 1,
         "started_at": ago(minutes=40), "updated_at": ago(minutes=40), "tier": "action",
         "summary": "群里有人问你对示例方案的看法", "reason": "@你", "read": False,
         "context": "示例群（Telegram 群）\n今天 09:12 另一个示例用户：@example 这个示例方案你怎么看？",
         "connector": {"thread": "c2", "label": "@你", "open_url": "https://t.me/c/2/12"}},
    ]


# MOCK_CONNECTOR_PLUGIN=1: a plugin's connector the apps know nothing about (the generic page: switch, a one-step
# sign-in with a token, 进收件箱, sign-out, delete). The token is example-token; all made up.
PLUGIN_CONNECTOR = {"id": "example-notes", "name": "示例笔记", "status": "not_signed_in", "enabled": True, "inbox": True,
                    "error": "还没登录示例笔记", "capabilities": ["status", "tools", "inbox", "login"]} if os.environ.get("MOCK_CONNECTOR_PLUGIN") else None


def plugin_connector_area(h, method, p, raw):
    """MOCK_CONNECTOR_PLUGIN's routes; True when it answered."""
    c = PLUGIN_CONNECTOR
    if not c or not p.startswith("/api/v1/connectors/example-notes/"):
        return False
    what, body = p.rsplit("/", 1)[1], json.loads(raw or b"{}")
    if what == "login" and method == "POST":
        if body.get("step") == "token" and (body.get("values") or {}).get("token") == "example-token":
            c.update(status="ok", account="示例账号")
            c.pop("error", None)
            return h.send_json({"done": True, "account": "示例账号"}) or True
        prompt = {"step": "token", "fields": [{"name": "token", "label": "访问令牌", "secret": True, "placeholder": "在示例笔记的设置里生成"}],
                  "hint": "在示例笔记的「设置 › 开发者」里生成一个访问令牌，粘贴到这里。"}
        if body.get("step") == "token":
            prompt["error"] = "令牌不对"
        return h.send_json(prompt) or True
    if what == "logout" and method == "POST":
        c.update(status="not_signed_in", error="还没登录示例笔记")
        c.pop("account", None)
        return h.send_json({"ok": True}) or True
    if what == "settings" and method == "PUT":
        for k in ("enabled", "inbox"):
            if k in body: c[k] = bool(body[k])
        c["status"] = "disabled" if not c["enabled"] else ("ok" if c.get("account") else "not_signed_in")
        return h.send_json(c) or True
    if what == "data" and method == "DELETE":
        c.update(enabled=False, status="disabled")
        return h.send_json({"chats": 0, "people": 0, "inbox": 2}) or True
    return False

# 信息 (GET /api/v1/imessage…, docs/plan-connectors.md「五」): one Mac's Messages, read for the user's own eyes. Every
# name, number (+1 555 01xx) and text is made up. MOCK_IMESSAGE=denied: that Mac's node has no Full Disk Access.
IMESSAGE_DENIED = os.environ.get("MOCK_IMESSAGE") == "denied"
IMESSAGE_STATUS = {"machine": "MacBook", "status": "ok", "via": "ssh", "ai": True}
if IMESSAGE_DENIED:
    IMESSAGE_STATUS = {"machine": "MacBook", "status": "no_permission", "via": "ssh",
                       "error": "macOS 不让 Jarvis 读这台 Mac 上的「信息」：要给它「完全磁盘访问权限」",
                       "guide": ["在这台 Mac 上打开「系统设置 › 通用 › 共享」", "点「远程登录」右边的 ⓘ，打开「允许远程用户完全访问磁盘」",
                                 "回到 Jarvis 刷新。注意：这样经 ssh 登录这台 Mac 的任何会话都能读整个磁盘"]}
IMESSAGE_CONNECTOR = {"id": "imessage", "name": "信息", "status": IMESSAGE_STATUS["status"], "account": "MacBook",
                      "via": "MacBook 上的「信息」", "error": IMESSAGE_STATUS.get("error"), "capabilities": ["status"]}


def _im_person(handle, name=None):
    return {"handle": handle, "name": name} if name else {"handle": handle}


_ZHANG, _LI, _ALICE = _im_person("+15550100", "张三"), _im_person("+15550101", "李四"), _im_person("alice@example.com", "Alice Example")
IMESSAGE_CHATS = [
    {"id": "imessage-0a1b2c3d4e5f", "name": "张三", "members": [_ZHANG], "services": ["SMS", "iMessage"], "last": ago(minutes=8),
     "preview": "👍 好的，周五见 🎉", "unread": 1},
    {"id": "imessage-1b2c3d4e5f60", "name": "周末徒步", "group": True, "members": [_ZHANG, _LI, _ALICE], "services": ["iMessage"],
     "last": ago(minutes=40), "preview": "张三：我也去", "unread": 2},
    {"id": "imessage-2c3d4e5f6071", "name": "12345", "members": [_im_person("12345")], "services": ["SMS"], "last": ago(hours=3),
     "preview": "【示例】验证码 123456，5 分钟内有效", "unread": 1},
    {"id": "imessage-3d4e5f607182", "name": "Alice Example", "members": [_ALICE], "services": ["iMessage"], "last": ago(hours=20),
     "preview": "[语音]"},
    {"id": "imessage-4e5f60718293", "name": "李四、+15550102", "group": True, "members": [_LI, _im_person("+15550102")],
     "services": ["iMessage"], "last": ago(days=2), "preview": "收到", "from_me": True},
    {"id": "imessage-5f6071829304", "name": "王五", "members": [_im_person("+15550103", "王五")], "services": ["iMessage"],
     "last": ago(days=4), "preview": "示例：明天把文件带上", "from_me": True},
    {"id": "imessage-607182930415", "name": "示例快递", "members": [_im_person("95500")], "services": ["SMS"], "last": ago(days=9),
     "preview": "【示例快递】您的包裹已放到驿站，取件码 ••••"},
    {"id": "imessage-718293041526", "name": "赵六", "members": [_im_person("+15550104", "赵六")], "services": ["iMessage", "RCS"],
     "last": ago(days=40), "preview": "[图片]"},
]
IMESSAGE_MESSAGES = {
    "imessage-0a1b2c3d4e5f": [
        {"id": "1", "at": ago(days=1, hours=3), "kind": "message", "sender": _ZHANG, "text": "示例：今天的快递到了吗", "service": "SMS"},
        {"id": "2", "at": ago(days=1, hours=2, minutes=55), "kind": "message", "from_me": True, "text": "到了，谢谢", "service": "SMS"},
        {"id": "3", "at": ago(minutes=50), "kind": "message", "sender": _ZHANG, "text": "示例消息：周五下午三点见，地方还是上次那家咖啡馆", "service": "iMessage"},
        {"id": "5", "at": ago(minutes=46), "kind": "message", "from_me": True, "text": "好的，我准时到", "service": "iMessage",
         "reply_to": "示例消息：周五下午三点见，地方还是上次那家咖啡馆"},
        {"id": "6", "at": ago(minutes=40), "kind": "message", "sender": _ZHANG, "service": "iMessage",
         "attachments": [{"kind": "image", "name": "IMG_0001.HEIC", "mime": "image/heic", "size": 1234567}]},
        {"id": "7", "at": ago(minutes=30), "kind": "message", "from_me": True, "text": "改一下：三点半", "service": "iMessage", "edited": True},
        {"id": "8", "at": ago(minutes=20), "kind": "message", "sender": _ZHANG, "service": "iMessage", "unsent": True},
        {"id": "9", "at": ago(minutes=12), "kind": "message", "sender": _ZHANG, "service": "iMessage", "undecoded": True},
        {"id": "10", "at": ago(minutes=8), "kind": "message", "sender": _ZHANG, "text": "👍 好的，周五见 🎉", "service": "iMessage", "unread": True},
    ],
    "imessage-1b2c3d4e5f60": [
        {"id": "12", "at": ago(hours=2), "kind": "event", "from_me": True, "text": "你把群名改成「周末徒步」"},
        {"id": "13", "at": ago(hours=1, minutes=58), "kind": "message", "sender": _LI, "text": "@张三 明天的示例行程改到十点出发"},
        {"id": "14", "at": ago(hours=1, minutes=50), "kind": "message", "sender": _ALICE, "text": "示例：带水和零食",
         "attachments": [{"kind": "file", "name": "路线.pdf", "mime": "application/pdf", "size": 345678}]},
        {"id": "15", "at": ago(hours=1, minutes=45), "kind": "message", "sender": _ALICE, "text": "还有防晒"},
        {"id": "16", "at": ago(hours=1, minutes=30), "kind": "event", "from_me": True, "text": "你把+15550102加进了群聊"},
        {"id": "17", "at": ago(minutes=42), "kind": "message", "from_me": True, "text": "我开车，能坐四个人"},
        {"id": "18", "at": ago(minutes=40), "kind": "message", "sender": _ZHANG, "text": "我也去", "unread": True},
    ],
}

if os.environ.get("MOCK_INBOX") == "empty":
    INBOX.clear()

# MOCK_INBOX_LABELS=1: the inbox rows the Android port's labels and drafts need: an @所有人 in a group, and a mail the
# AI 分身 drafted a reply to (with its basis), next to the mails the user was only copied on (no direct flag).
if os.environ.get("MOCK_INBOX_LABELS") == "1":
    INBOX.insert(1, {"id": "lark:f9:900", "source": "lark", "kind": "mention", "account": "feishu", "account_name": "飞书",
                     "title": "全员通知", "sender": "行政", "preview": "@所有人 周五下午三点在大会议室做消防演练", "count": 1,
                     "started_at": ago(minutes=25), "updated_at": ago(minutes=25), "tier": "fyi",
                     "summary": "周五 15:00 消防演练，全员参加", "lark": {"feed_id": "f9", "is_group": True, "at_all": True}})
    for x in INBOX:
        if x["id"] == "mail:acc1:t1:501":
            x["agent"] = {"state": "drafted", "task": "确认分享能否挪到周二下午",
                          "draft": "可以，周二下午三点以后都行。议程我看过了，没有问题。",
                          "note": "日历上周二下午三点以后空着；议程附件已读，没有冲突。"}
# MOCK_NO_LIVE_AGENTS=1: every Agent is offline (交给 AI then only offers Jarvis).
if os.environ.get("MOCK_NO_LIVE_AGENTS") == "1":
    for x in SESSIONS:
        if not x.get("assistant"): x["status"], x["state"] = "offline", "offline"

# AI 草拟 / AI 改 (POST /api/v1/inbox/{id}/draft): what each request asked for is kept at /mock/inbox_drafts.
# MOCK_DRAFT_SECONDS: how long the "model" takes (default 1.5); MOCK_DRAFT_FAIL=1: it cannot write one (502).
INBOX_DRAFTS = []


def inbox_draft(iid, body):
    """A reply in the user's voice, like the hub's draftReply: first a draft, then revisions of the one sent back."""
    item = next((x for x in INBOX if x["id"] == iid), None)
    if item is None: return {"error": "no such inbox item"}, 404
    instruction = (body.get("instruction") or "").strip()
    INBOX_DRAFTS.append({"id": iid, "instruction": instruction})
    time.sleep(float(os.environ.get("MOCK_DRAFT_SECONDS", "1.5")))
    if os.environ.get("MOCK_DRAFT_FAIL") == "1": return {"error": "草拟回复的模型暂时不可用"}, 502
    request, _, previous = instruction.partition("在这版上改：")
    request = request.strip()
    if "短" in request: return {"text": "好的，下班前给你答复。"}, 200
    if previous.strip(): return {"text": "好的，「%s」我今天下班前处理完，有问题随时找我。" % item["title"]}, 200
    return {"text": "收到，我看一下「%s」，今天下班前给你答复。" % item["title"]}, 200
MAIL_MESSAGES = {  # whole messages; the others are made from their inbox item and MAIL_BODIES
    501: {"account_id": "acc1", "mailbox": "INBOX", "uid": 501, "message_id": "<m501@example.com>", "references": [],
          "subject": "下周的分享能不能提前到周二？",
          "from": {"name": "Lucy Wang", "email": "lucy@example.com"}, "to": [{"name": "我", "email": "me@example.com"}],
          "cc": [{"name": "Tom", "email": "tom@example.com"}], "date": ago(hours=3), "seen": False,
          "text": "Hi，\n\n周四我临时要出差，分享能不能挪到周二下午？三点以后都可以。\n\n议程见附件，有问题随时说。\n\nLucy",
          "html": "<p>Hi，</p><p>周四我临时要出差，分享能不能挪到<b>周二下午</b>？三点以后都可以。</p><p>议程见附件，有问题随时说。</p><p>Lucy</p>",
          "attachments": [{"filename": "分享议程.pdf", "mime": "application/pdf", "size": 182400}]},
}
MAIL_BODIES = {
    504: ("Hi,\n\nI'm travelling on Thursday, so I won't make the design review. Could we move it to Tuesday afternoon, "
          "say 3 pm? I've put the new icon set in the shared folder; the two open questions are the tab bar and the empty states.\n\n"
          "Thanks,\nLucy"),
}
MAIL_TRANSLATIONS = {
    504: {"subject": "设计评审能改期吗？",
          "text": "你好，\n\n我周四要出差，赶不上设计评审了。能不能改到周二下午，比如 3 点？新的图标已经放在共享文件夹里了；"
                  "还没定的两个问题是标签栏和空状态。\n\n谢谢，\nLucy"},
}

# The 设计评审 chat (inbox f2): a few messages, some in English (设置 › 翻译 picks chats to translate).
LARK_CHATS = [{"id": "f2", "is_mine": False, "name": "设计评审", "is_group": True, "unread": 3, "at_me": True, "muted": False, "preview": "@你 新版图标放在这里了",
               "updated_at": ago(minutes=55)},
              {"id": "f3", "is_mine": False, "name": "周末徒步群", "is_group": True, "unread": 12, "at_me": False, "muted": False, "preview": "周六早上 8 点地铁站集合",
               "preview_sender": "Tom", "read_position": "299", "updated_at": ago(minutes=30)},
              {"id": "f1", "is_mine": False, "name": "韩梅梅", "is_group": False, "unread": 2, "at_me": False, "muted": False, "preview": "新包发你了",
               "read_position": "99", "updated_at": ago(minutes=2)}]
# MOCK_LARK_ACCOUNTS=1: a second Feishu account signed in on the Open Lark (docs/feishu.md「多账号」): GET
# /api/v1/lark/accounts lists both, ol_account=2 reads its own chats, and the inbox has an item from it.
LARK_ACCOUNTS = [{"id": 1, "name": "我", "tenant": "示例公司", "signed_in": True, "primary": True, "unread": 17},
                 {"id": 2, "name": "工作号", "tenant": "示例集团", "signed_in": True, "unread": 4},
                 {"id": 3, "name": "旧账号", "signed_in": False, "unread": 0}]
LARK_CHATS_2 = [{"id": "w1", "is_mine": False, "name": "季度规划", "is_group": True, "unread": 3, "at_me": True, "muted": False,
                 "preview": "@你 下周一前把排期填一下", "preview_sender": "王芳", "updated_at": ago(minutes=8)},
                {"id": "w2", "is_mine": False, "name": "王芳", "is_group": False, "unread": 1, "at_me": False, "muted": False,
                 "preview": "会议纪要发你了", "updated_at": ago(minutes=40)},
                {"id": "w3", "is_mine": True, "name": "运维值班", "is_group": True, "unread": 0, "at_me": False, "muted": True,
                 "preview": "收到", "updated_at": ago(hours=3)}]
def _lm(pos, who, text, mine=False, mins=60):
    return {"id": "m" + pos, "position": pos, "sender_id": "u-" + who, "sender_name": who, "is_mine": mine, "type": "TEXT", "text": text,
            "created_at": ago(minutes=mins), "recalled": False, "reply_count": 0}
LARK_MESSAGES = {"f2": [
    _lm("200", "Lucy Wang", "The new icon set is in the shared folder. Could you take a look before the review this afternoon?", mins=58),
    _lm("201", "李雷", "我先看了一下，标签栏的图标偏细", mins=57),
    _lm("202", "Lucy Wang", "Agreed. I'll make the tab bar icons one weight heavier and send an update by 3 pm.", mins=56),
    _lm("203", "我", "Sounds good, thanks!", mine=True, mins=55),
]}
LARK_DOCUMENT = {"title": "新版图标评审", "partial": False, "authority": {"copy": True}, "content": {"type": "doc", "content": [
    {"type": "heading", "attrs": {"level": 1}, "content": [{"type": "text", "text": "新版图标评审"}]},
    {"type": "paragraph", "content": [{"type": "text", "text": "这一版统一了圆角和描边，深色模式单独调了对比度。"}]},
    {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": "待确认"}]},
    {"type": "bulletList", "content": [
        {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "主色是否再暖一点"}]}]},
        {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "小尺寸下的描边粗细"}]}]}]},
    {"type": "codeBlock", "attrs": {"language": "text"}, "content": [{"type": "text", "text": "icon-v2/\n  app.svg\n  widget.svg"}]},
]}}

LARK_NATIVE_OLK = {"locked": True, "prepared": {}, "sent": {}}

# MOCK_LARK_OLK=1 exercises the authorized read projection with synthetic content only.
if os.environ.get("MOCK_LARK_OLK"):
    def _olk(pos, state, body, cover, handout=False):
        m = _lm(str(pos), "李雷", body or "加密群密钥分发消息", mins=55)
        m["parts"] = [{"kind": "text", "text": m["text"]}]
        m["olk"] = {"version": 1, "state": state,
                    "publicParts": [{"kind": "text", "text": cover}] if cover else []}
        if state == "decrypted":
            m["olk"].update(bodyParts=[{"kind": "text", "text": body}] if body else [], keyHandout=handout)
        return m
    LARK_MESSAGES["f2"] = [
        _olk(200, "decrypted", "", "稍等", True),
        _olk(201, "decrypted", "评审文档已更新，请看第二页。", "我看看"),
        _olk(202, "decrypted", "我把调整后的版本发到这里。", "等下", True),
        _olk(203, "locked", "不可见的正文", "午饭后再聊"),
        _lm("204", "李雷", "加密群密钥分发消息是一个普通文本示例", mins=55),
    ]
    LARK_MESSAGES["f2"][2]["reply_to"] = {
        "id": "m201", "sender_name": "李雷", "text": "旧接口摘要",
        "olk": LARK_MESSAGES["f2"][1]["olk"],
    }
    LARK_MESSAGES["f2"][4]["reply_to"] = {
        "id": "m203", "sender_name": "李雷", "text": "不可见的正文",
        "olk": LARK_MESSAGES["f2"][3]["olk"],
    }

LARK_ACCOUNT_ID = "123" if os.environ.get("MOCK_LARK_NATIVE_OLK") else "trainer-account" if os.environ.get("MOCK_LARK_TRAINER") else "mock-lark-account"
# Isolated pin shelf fixtures: real list endpoints, account checks and realtime changes.
LARK_PIN_FIXTURE = {"count": 18, "account": "pin-account-one", "offline": False, "reverse": False, "unread": 3, "newest": False, "requests": 0}
def lark_pin_rows():
    rows = [dict(c) for c in LARK_CHATS]
    for i in range(1, 81):
        rows.append({"id": f"pin-{i}", "name": f"会话 {i:02d}", "is_group": i % 2 == 0,
                     "unread": i % 4, "at_me": False, "muted": i % 3 == 0, "is_mine": False,
                     "preview": f"第 {i} 条会话摘要", "updated_at": ago(minutes=i)})
    rows[0]["unread"] = LARK_PIN_FIXTURE["unread"]
    if LARK_PIN_FIXTURE["newest"]:
        rows.insert(0, dict(rows[0], id="incoming", name="新会话", preview="实时更新的摘要"))
        rows = [dict(c, preview="实时更新 · " + c["preview"]) for c in rows]
    if LARK_PIN_FIXTURE["account"] != "pin-account-one":
        rows = [dict(c, id="other-" + c["id"], name="新账号 " + c["name"]) for c in rows]
    return rows

LARK_DISPLAY = {"account_id": LARK_ACCOUNT_ID, "anti_recall": False, "show_edit_history": False}
if os.environ.get("MOCK_LARK_TRAINER"):
    retained = _lm("200", "李雷", "已留存的评审时间：周五下午", mins=55)
    retained.update(recalled=True, retained=True, parts=[{"kind": "text", "text": retained["text"]}])
    missing = _lm("201", "李雷", "不能展示的占位原文", mins=54)
    missing.update(recalled=True, retained=False)
    edited = _lm("202", "李雷", "评审地点改为线上", mins=53)
    edited.update(edited=True, edit_history=[
        {"edited_at": "2026-01-01T10:00:00.123Z", "text": "原定会议室 A", "parts": [{"kind": "text", "text": "原定会议室 A"}]},
        {"edited_at": "2026-01-01T10:05:00Z", "text": "不得缓存的旧加密正文", "olk": {
            "version": 1, "state": "locked", "publicParts": [{"kind": "text", "text": "稍后确认"}]}}
    ])
    quoted = _lm("203", "我", "收到，按新的安排。", mine=True, mins=52)
    quoted["reply_to"] = {"id": retained["id"], "sender_name": "李雷", "text": retained["text"], "recalled": True, "retained": True}
    recalled_system = _lm("204", "系统成员", "不得展示的系统撤回原文", mins=51)
    recalled_system.update(type="SYSTEM", recalled=True, retained=True)
    anonymous_system = _lm("205", "", "不得展示的匿名系统原文", mins=50)
    anonymous_system.update(type="SYSTEM", recalled=True, retained=True)
    LARK_MESSAGES["f2"] = [retained, missing, edited, quoted, recalled_system, anonymous_system]

# The 周末徒步群 chat (inbox f3): what the chat page has to draw. Three days of history (day separators), more than
# one page (40) before the first unread (paging back, has_older), an image, a quoted reply, reactions, a bot and a
# thread with more replies than one thread page. Unread from 300 (12 messages), read up to 299.
# MOCK_LARK_LOGGED_OUT=1: every chat and thread read answers 502 with code lark_not_logged_in, like a hub whose Open Lark
# lost its Feishu session.
LARK_LOGGED_OUT = "lark: Open Lark 未登录飞书 (AUTH_SESSION_EXPIRED)"
_LARK_EMOJI_SET = (("THUMBSUP", "赞"), ("OK", "OK"), ("JIAYI", "+1"), ("HEART", "爱心"), ("SMILE", "微笑"), ("LAUGH", "大笑"),
                   ("SURPRISED", "惊讶"), ("CRY", "流泪"), ("DONE", "完成"))
# Keyed in lower case like the hub's catalogue (lark.Client.Emojis): the app looks keys up lower-cased. Each picture is a
# flat made-up colour (fs_media), so the long-press bar's emoji tell apart.
LARK_EMOJIS = {k.lower(): {"label": label, "url": "/api/v1/lark/media/emoji-" + k} for k, label in _LARK_EMOJI_SET}
LARK_MEDIA = {"trail-photo": (480, 320), **{"emoji-" + k: (32, 32) for k, _ in _LARK_EMOJI_SET}}
# GET /api/v1/lark/reactions/quick: what the hub answers when Open Lark has no recent ones (lark.Client.QuickReactions).
LARK_QUICK = ["THUMBSUP", "HEART", "SMILE", "LAUGH", "SURPRISED", "CRY", "OK", "DONE"]


def _lark_f3():
    chatter = ["这周六还去吗", "去，天气预报说是晴天", "我带两个登山杖，谁要可以借", "上次那条线下山有点滑", "这次走北边那条，缓一点",
               "几点集合？", "八点吧，早点出发人少", "我开车，能带三个人", "我要一个位置", "+1", "记得带够水，山上没有小卖部",
               "要不要中午在山顶吃", "可以，我带点水果", "我带三明治", "有人有防晒霜吗", "我有", "下雨的话改期吗", "小雨照走，大雨改期"]
    who = ["Tom", "小周", "阿杰", "Mia", "老王"]
    out, pos = [], 240
    for day in (2, 1):  # 30 messages around this time 2 days ago, 30 around this time yesterday
        for i in range(30):
            out.append(_lm(str(pos), who[i % len(who)], chatter[i % len(chatter)], mins=day * 1440 + 90 - i * 3))
            pos += 1
    # pos is 300 now: the 12 unread, today.
    photo = _lm("300", "Tom", "", mins=50)
    photo.update(type="IMAGE", parts=[{"kind": "image", "url": "/api/v1/lark/media/trail-photo",
                                       "metadata": {"width": 480, "height": 320}}])
    route = _lm("301", "Tom", "这是这次的路线，北坡上去、南坡下来，全程大约 12 公里", mins=49)
    route["reactions"] = [{"key": "THUMBSUP", "count": 4, "mine": True, "users": ["小周", "阿杰", "Mia", "我"]},
                          {"key": "OK", "count": 1, "users": ["老王"]}]
    asked = [m for m in out if m["text"] == chatter[2]][-1]  # yesterday's, quoted below
    reply = _lm("302", "Mia", "那我也带一个，上次没带膝盖疼了两天", mins=47)
    reply["reply_to"] = {"id": asked["id"], "sender_name": asked["sender_name"], "text": asked["text"]}
    bot = _lm("303", "天气助手", "周六 08:00–14:00 晴，12–21℃，西北风 3 级，紫外线强，注意防晒", mins=45)
    bot.update(sender_id="bot-weather", sender_type="bot")
    thread = _lm("304", "阿杰", "集合地点和拼车在这个话题里报名，按顺序排", mins=44)
    thread.update(reply_count=75, thread_reply_count=75)
    rest = [_lm("305", "小周", "我报名拼车", mins=40), _lm("306", "我", "我也去，带两瓶水", mine=True, mins=38),
            _lm("307", "老王", "我可能晚到半小时，你们先走", mins=35), _lm("308", "Mia", "好的，到了在群里说一声", mins=34),
            _lm("309", "Tom", "装备清单：水、午饭、外套、头灯", mins=33), _lm("310", "阿杰", "头灯也要带？", mins=32),
            _lm("311", "Tom", "周六早上 8 点地铁站集合，记得带水", mins=30)]
    rest[-2]["reactions"] = [{"key": "JIAYI", "count": 2, "users": ["小周", "Mia"]}]
    rest[1]["reactions"] = [{"key": "THUMBSUP", "count": 2, "users": ["Tom", "Mia"]}]  # on mine: chips under a bubble on the right
    out += [photo, route, reply, bot, thread] + rest
    replies = [_lm(str(n), who[n % len(who)], "报名 %d：%s" % (n, ["拼车", "自己去", "坐地铁"][n % 3]), mins=43 - n * 0.4)
               for n in range(1, 76)]
    for r in replies:
        r["id"] = "m304-" + r["position"]
    return out, {"m304": replies}


LARK_MESSAGES["f3"], LARK_THREADS = _lark_f3()
LARK_MESSAGES["w1"] = [_lm("10", "王芳", "@你 下周一前把排期填一下，表格在群公告里", mins=8)]
if os.environ.get("MOCK_LARK_ACCOUNTS"):
    for it in INBOX:
        if it.get("lark") and it["account_name"] == "飞书":
            it["account_name"] = "飞书 · 我"
    INBOX.insert(0, {"id": "lark:account:2:w1:10", "source": "lark", "kind": "mention", "account": "feishu", "account_name": "飞书 · 工作号",
                     "title": "季度规划", "sender": "王芳", "preview": "@你 下周一前把排期填一下，表格在群公告里", "count": 1,
                     "started_at": ago(minutes=8), "updated_at": ago(minutes=8), "tier": "action", "summary": "王芳请你下周一前填排期",
                     "reason": "@了你，有截止时间", "read": False,
                     "lark": {"account_id": 2, "ol_account": 2, "feed_id": "w1", "is_group": True, "start_position": "10"}})

# The direct chat with 韩梅梅 (inbox f1): unread from 100, then my answers with each kind of read receipt.
LARK_MESSAGES["f1"] = [_lm(str(pos), who, text, mine=who == "我", mins=mins) for pos, who, text, mins in (
    (90, "韩梅梅", "早，周五的发布还按计划吗？", 300), (91, "我", "按计划，今天把最后两个问题合进去", 298),
    (92, "韩梅梅", "好的，合完和我说一声", 296), (93, "我", "两个都合进去了，晚上出包", 180), (94, "韩梅梅", "收到", 178),
    (95, "我", "安装包在测试群里，装好了帮忙点一下登录", 120), (96, "韩梅梅", "登录没问题，首页加载有点慢", 100),
    (97, "我", "我看一下，可能是图片没走缓存", 95), (98, "我", "找到了，缓存的 key 每次都变，已经修了", 70),
    (99, "韩梅梅", "👍", 66), (100, "韩梅梅", "周五的发布能赶上吗？下午我要和客户确认时间", 22), (101, "韩梅梅", "顺便看一下这个", 20),
    (102, "我", "能赶上，下午三点前给你确认", 8), (103, "我", "文档我晚上看", 5), (104, "我", "新包发你了", 2))]

# Read receipts of my messages (POST /api/v1/lark/conversations/{id}/read-states): (read, unread) by message id; None is
# a message Open Lark has no receipt for (left out of the answer). My messages not listed here, e.g. ones sent while
# the mock runs, are unread by everyone else in the chat (LARK_MEMBER_COUNT - 1).
LARK_MEMBER_COUNT = {"f1": 2, "f2": 6, "f3": 6}
LARK_READ_STATES = {
    "m91": (1, 0), "m93": (1, 0), "m95": (1, 0), "m97": (1, 0), "m98": (1, 0), "m102": (1, 0), "m103": (0, 1), "m104": None,
    "m282": (5, 0), "m296": (3, 2), "m306": (0, 5), "m203": (4, 1),
}
for _pos in (282, 296):  # two of mine in f3's history, next to the one from today (306)
    next(m for m in LARK_MESSAGES["f3"] if m["position"] == str(_pos)).update(sender_id="u-我", sender_name="我", is_mine=True)


def lark_read_states(feed, ids):
    """The read-states answer for my messages among ids in feed; others' and unknown ids are left out."""
    mine = {m["id"]: m for m in LARK_MESSAGES.get(feed, []) if m.get("is_mine")}
    out = []
    for mid in ids:
        if mid not in mine: continue
        state = LARK_READ_STATES.get(mid, (0, LARK_MEMBER_COUNT.get(feed, 2) - 1))
        if state is not None:
            out.append({"message_id": mid, "read_count": state[0], "unread_count": state[1]})
    return out


# Members of f2 / f3 for the @ picker (GET …/members?q=&limit=); user ids are the senders' ids in the chats. Two have
# an avatar, the rest none (the app draws their initial).
LARK_MEMBERS = {
    "f2": [("Lucy Wang", "Lucy"), ("李雷", ""), ("韩梅梅", ""), ("Tom", ""), ("小周", ""), ("我", "")],
    "f3": [("Tom", ""), ("小周", ""), ("阿杰", "杰哥"), ("Mia", ""), ("老王", ""), ("我", ""), ("天气助手", "")],
}
LARK_MEDIA.update({"avatar-tom": (96, 96), "avatar-mia": (96, 96)})
# Avatars in f3: Tom's loads, the weather bot's is gone (404: the app falls back to the initial), the rest have none.
for _m in LARK_MESSAGES["f3"]:
    if _m["sender_name"] == "Tom": _m["sender_avatar"] = "/api/v1/lark/media/avatar-tom"
    if _m["sender_id"] == "bot-weather": _m["sender_avatar"] = "/api/v1/lark/media/avatar-gone"


def lark_members(feed, q, limit):
    """A chat's members the way the hub answers: the group nickname first, else the name; q filters by either."""
    out = []
    for who, nick in LARK_MEMBERS.get(feed, []):
        if q and q.lower() not in (who + " " + nick).lower(): continue
        m = {"user_id": "bot-weather" if who == "天气助手" else "u-" + who, "name": nick or who}
        if who in ("Tom", "Mia"): m["avatar"] = "/api/v1/lark/media/avatar-" + who.lower()
        out.append(m)
    return out[:limit]


def lark_mention_parts(text, mentions):
    """The parts of a sent message: each mention's literal "@name" becomes an at part, the rest text parts."""
    parts, rest = [], text
    while mentions:
        hits = [(rest.find("@" + m["name"]), m) for m in mentions if "@" + m["name"] in rest]
        if not hits: break
        i, m = min(hits, key=lambda h: h[0])
        if i: parts.append({"kind": "text", "text": rest[:i]})
        parts.append({"kind": "at", "text": "@" + m["name"], "refId": m["user_id"]})
        rest = rest[i + len(m["name"]) + 1:]
    if rest: parts.append({"kind": "text", "text": rest})
    return parts


def lark_check_mentions(body):
    """The hub's 400 for mentions: more than 100, or one without user_id / name; None when fine."""
    ms = body.get("mentions") or []
    if len(ms) > 100: return "at most 100 mentions"
    if any(not (m.get("user_id") or "").strip() or not (m.get("name") or "").strip() for m in ms):
        return "a mention needs user_id and name"
    return None


def lark_window(msgs, q, default_limit=40):
    """A page of a chat or thread the way the hub answers: oldest first, before / after / around a position."""
    msgs = sorted(msgs, key=lambda m: int(m["position"]))
    arg = lambda k: (q.get(k) or [""])[0]
    limit = int(arg("limit") or 0)
    limit = default_limit if limit <= 0 or limit > 100 else limit
    pos = [int(m["position"]) for m in msgs]
    if arg("before"):
        end = sum(1 for p in pos if p < int(arg("before"))); start = max(0, end - limit)
    elif arg("after"):
        start = sum(1 for p in pos if p <= int(arg("after"))); end = min(len(msgs), start + limit)
    elif arg("around"):
        mid = sum(1 for p in pos if p < int(arg("around"))); start = max(0, mid - limit // 2); end = min(len(msgs), start + limit)
    else:
        end = len(msgs); start = max(0, end - limit)
    page = msgs[start:end]
    return {"messages": page, "has_older": start > 0, "has_newer": end < len(msgs),
            "older_cursor": page[0]["position"] if page else "", "newer_cursor": page[-1]["position"] if page else ""}
# ---------- area: feishu chat page (Android's Feishu chat and 公司圈 pages; made-up data only) ----------
# MOCK_LARK=1: the chats behind the inbox's Feishu items (f1 / f2 / f3) have messages covering every kind of part the
# chat page draws (rich post, mentions, links, emoji, pictures, a file, voice, video, a sticker, cards with columns and
# buttons, a table and a chart, merge-forward, a 公司圈 share, reactions, replies, a thread, system lines), with paging
# (before / after / around), people's cards, the emoji catalogue and the media (made-up PNGs, Range answered). Off by
# default: the iOS screenshots and TranslationTests read the plainer f2 above. What the app sends is kept: GET
# /mock/lark (sent / reads / reactions / card actions); POST /mock/lark/incoming?feed=f1 adds a message from someone
# else and pushes {"type":"lark"} to every socket.
import zlib as _fs_zlib
MOCK_LARK = bool(os.environ.get("MOCK_LARK"))
FS_LOG = {"sent": [], "reads": [], "reactions": [], "actions": []}
FS_EMOJI_KEYS = ["THUMBSUP", "OK", "DONE", "HEART", "SMILE", "LAUGH", "SURPRISED", "CLAP", "FIRE", "PARTY", "THINKING", "MUSCLE", "SOB", "WAVE"]
FS_EMOJI_LABELS = ["赞", "OK", "完成", "爱心", "微笑", "大笑", "惊讶", "鼓掌", "火", "庆祝", "思考", "加油", "流泪", "再见"]


def _fs_png(w, h, rgb, rgb2=None):
    """A tiny PNG: a flat colour, or a vertical gradient to rgb2."""
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        t = y / max(h - 1, 1)
        c = rgb if rgb2 is None else tuple(int(a + (b - a) * t) for a, b in zip(rgb, rgb2))
        raw.extend(bytes(c) * w)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", _fs_zlib.crc32(tag + data) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", _fs_zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def fs_media(key):
    """Bytes for /api/v1/lark/media/<key>: emoji, avatars, pictures (made-up colours)."""
    h = int(hashlib.md5(key.encode()).hexdigest()[:6], 16)
    rgb = ((h >> 16) & 0xff, (h >> 8) & 0xff, h & 0xff)
    if key.startswith("emoji-"): return _fs_png(48, 48, rgb)
    if key.startswith("avatar-"): return _fs_png(96, 96, rgb)
    if key.startswith("wide-"): return _fs_png(320, 180, rgb, (40, 40, 60))
    if key.startswith("tall-"): return _fs_png(180, 320, rgb, (250, 250, 250))
    if key.startswith("sticker-"): return _fs_png(160, 120, rgb)
    return _fs_png(240, 240, rgb, (255, 255, 255))


FS_USERS = {"韩梅梅": "u_hmm", "李雷": "u_ll", "Tom": "u_tom", "我": "u_me", "构建机器人": "u_bot"}


def _fsm(feed, pos, sender, text, minutes, parts=None, mine=False, kind="TEXT", **kw):
    sid = FS_USERS.get(sender, "u_x")
    m = {"id": "lm_%s_%d" % (feed, pos), "position": str(pos), "sender_id": sid, "sender_name": sender,
         "sender_avatar": "/api/v1/lark/media/avatar-" + sid, "sender_type": "bot" if sid == "u_bot" else "user",
         "is_mine": mine, "type": kind, "text": text, "created_at": ago(minutes=minutes), "recalled": False,
         "reply_count": 0, "parts": parts if parts is not None else [{"kind": "text", "text": text}]}
    m.update(kw)
    return m


def _fst(text, **meta):
    return {"kind": "text", "text": text, **({"metadata": meta} if meta else {})}


def _fsblk(*chain):
    return [{"id": i, "type": t, **({"listType": 0, "start": 1} if t.endswith("-list") else {})} for i, t in chain]


def _fsmd(text, **style):
    return {"tag": "markdown", "children": [{"tag": "plain_text", "text": text, **({"style": style} if style else {})}]}


def _fscol(label, value, color=None):
    return {"tag": "column", "style": {"weight": 1, "backgroundStyle": "grey"}, "children": [
        _fsmd(label, textColor="grey-600"),
        _fsmd(value, textAttributes=["bold"], textSize="large", **({"textColor": color} if color else {}))]}


FS_CARD = {"kind": "card", "text": "发布检查", "metadata": {
    "theme": "green",
    "header": {"tag": "card_header", "children": [
        {"tag": "standard_icon", "token": "succeed_filled"},
        {"tag": "plain_text", "text": "v2.3 发布检查通过"},
        {"tag": "text_tag", "text": "已通过", "style": {"color": "green"}},
        {"tag": "plain_text", "text": "构建 #1842 · 用时 6 分 12 秒"}]},
    "body": {"tag": "body", "children": [
        {"tag": "markdown", "children": [{"tag": "plain_text", "text": "所有检查都过了，<font color='green'>可以发布</font>。详情见 "},
                                         {"tag": "link", "url": "https://example.com/builds/1842", "text": "构建记录"}]},
        {"tag": "column_set", "style": {"flexMode": "none", "horizontalSpacingValue": 8}, "children": [
            _fscol("单元测试", "1,204 / 1,204"), _fscol("覆盖率", "82.4%", "green"), _fscol("包大小", "+0.3 MB", "orange")]},
        {"tag": "hr"},
        {"tag": "collapsible_panel", "expanded": False, "header": _fsmd("变更（3）"), "children": [{"tag": "list", "items": [
            {"type": "ul", "level": 0, "children": [{"tag": "plain_text", "text": "天气卡片支持深色模式"}]},
            {"type": "ul", "level": 0, "children": [{"tag": "plain_text", "text": "修复定位权限弹窗重复出现"}]},
            {"type": "ul", "level": 1, "children": [{"tag": "code_span", "text": "LocationManager"}, {"tag": "plain_text", "text": " 只请求一次"}]}]}]},
        {"tag": "action", "children": [
            {"tag": "button", "style": {"type": "primary"}, "actionId": "approve", "actionMethod": 2, "children": [{"tag": "plain_text", "text": "批准发布"}]},
            {"tag": "button", "style": {"type": "default"}, "url": "https://example.com/builds/1842", "children": [{"tag": "plain_text", "text": "查看详情"}]},
            {"tag": "overflow", "options": [{"text": "重新构建", "actionId": "rebuild", "actionMethod": 2}, {"text": "打开流水线", "url": "https://example.com/pipeline"}]}]},
        {"tag": "note", "children": [{"tag": "standard_icon", "token": "time_outlined"}, {"tag": "plain_text", "text": "由构建机器人发送"}]}]}}}

FS_TABLE_CARD = {"kind": "card", "text": "本周值班", "metadata": {
    "theme": "blue", "title": "本周值班",
    "body": {"tag": "body", "children": [
        {"tag": "table", "children": [
            {"tag": "markdown_table_row", "children": [{"tag": "markdown_table_header", "text": "日期"}, {"tag": "markdown_table_header", "text": "值班"}, {"tag": "markdown_table_header", "text": "备份"}]},
            {"tag": "markdown_table_row", "children": [{"tag": "markdown_table_cell", "text": "周一"}, {"tag": "markdown_table_cell", "text": "李雷"}, {"tag": "markdown_table_cell", "text": "Tom"}]},
            {"tag": "markdown_table_row", "children": [{"tag": "markdown_table_cell", "text": "周二"}, {"tag": "markdown_table_cell", "text": "韩梅梅"}, {"tag": "markdown_table_cell", "text": "李雷"}]}]},
        {"tag": "chart", "chart": {"type": "bar", "title": {"text": "告警数"}, "xField": "d", "yField": "n",
                                   "data": {"values": [{"d": "周一", "n": 4}, {"d": "周二", "n": 7}, {"d": "周三", "n": 2}, {"d": "周四", "n": 5}]}}}]}}}

FS_FORWARD = {"kind": "card", "text": "聊天记录", "metadata": {
    "variant": "merge-forward", "title": "李雷和韩梅梅的聊天记录", "messageCount": 3,
    "previews": [{"senderName": "李雷", "text": "图标的圆角再小一点"}, {"senderName": "韩梅梅", "text": "**好的**，下午给你新版"}],
    "messages": [
        {"id": "fw1", "senderName": "李雷", "senderAvatarUrl": "/api/media/avatar-u_ll", "createdAt": ago(days=1),
         "parts": [{"kind": "text", "text": "图标的圆角再小一点"}]},
        {"id": "fw2", "senderName": "韩梅梅", "senderAvatarUrl": "/api/media/avatar-u_hmm", "createdAt": ago(days=1),
         "parts": [{"kind": "text", "text": "好的，下午给你新版"}, {"kind": "emotion", "refId": "OK", "text": "[OK]"}]},
        {"id": "fw3", "senderName": "李雷", "createdAt": ago(days=1),
         "parts": [{"kind": "image", "url": "/api/v1/lark/media/img-fw3", "metadata": {"width": 400, "height": 400}}]}]}}

FS_MEETING = {"kind": "card", "text": "视频会议", "metadata": {
    "variant": "video-chat", "title": "设计评审", "eyebrow": "视频会议", "status": "进行中",
    "fields": [{"label": "时间", "value": later(minutes=30)}, {"label": "发起人", "value": "李雷"}],
    "actions": [{"type": "copyMeetingNumber", "value": "123 456 789"}]}}

FS_MOMENTS_LINK = "https://applink.example.com/client/moments/detail?postId=7000000000000000001"

FS_MESSAGES = {
    "f1": [
        _fsm("f1", 90, "韩梅梅", "早，周五的发布还按计划吗？", 300),
        _fsm("f1", 91, "我", "按计划，今天把最后两个问题合进去", 290, mine=True),
        _fsm("f1", 92, "韩梅梅", "好的", 289, reactions=[{"key": "THUMBSUP", "count": 1, "mine": True, "users": ["我"]}]),
        _fsm("f1", 93, "韩梅梅", "[文件]", 120, kind="FILE", parts=[{"kind": "file", "text": "发布计划.pdf", "url": "/api/v1/lark/media/file-plan",
                                                                "metadata": {"size": "245760", "extension": "pdf"}}]),
        _fsm("f1", 94, "韩梅梅", "[语音]", 60, kind="MEDIA",
             parts=[{"kind": "media", "url": "/api/v1/lark/media/voice-1", "metadata": {"mime": "audio/opus", "duration": 9000}}]),
        _fsm("f1", 95, "韩梅梅", "[公司圈]", 40, parts=[{"kind": "link", "text": "公司圈动态", "url": FS_MOMENTS_LINK}]),
        _fsm("f1", 100, "韩梅梅", "周五的发布能赶上吗？下午我要和客户确认时间", 20,
             reply_to={"id": "lm_f1_91", "sender_name": "我", "text": "按计划，今天把最后两个问题合进去"}),
        _fsm("f1", 101, "韩梅梅", "顺便看一下这个", 18, parts=[_fst("顺便看一下 "), {"kind": "docs", "text": "客户沟通记录", "url": "https://example.com/docx/abc"},
                                                           _fst(" 和 "), {"kind": "link", "text": "这篇文章", "url": "https://example.com/blog/1"}]),
    ],
    "f2": [
        _fsm("f2", 180, "李雷", "新版图标的方向", 400, kind="POST", parts=[
            {"kind": "text", "text": "新版图标的方向", "metadata": {"blocks": _fsblk(("h", "heading-2"))}},
            {"kind": "text", "text": "保留现在的配色", "metadata": {"blocks": _fsblk(("l", "ordered-list"), ("i1", "list-item"))}},
            {"kind": "text", "text": "深色模式单独出一套", "metadata": {"blocks": _fsblk(("l", "ordered-list"), ("l2", "unordered-list"), ("i3", "list-item"))}},
            {"kind": "text", "text": "圆角统一成 ", "metadata": {"blocks": _fsblk(("l", "ordered-list"), ("i2", "list-item"))}},
            {"kind": "text", "text": "22pt", "metadata": {"inlineCode": True, "blocks": _fsblk(("l", "ordered-list"), ("i2", "list-item"))}},
            {"kind": "text", "text": "细节以设计稿为准", "metadata": {"marks": ["italic"], "blocks": _fsblk(("q", "quote"))}}]),
        _fsm("f2", 181, "韩梅梅", "收到 [OK] 我先出一版", 398, parts=[_fst("收到 "), {"kind": "emotion", "refId": "OK", "text": "[OK]"}, _fst(" 我先出一版")],
             reactions=[{"key": "OK", "count": 2, "mine": False, "users": ["李雷", "Tom"]}]),
        _fsm("f2", 182, "韩梅梅", "[图片]", 395, kind="IMAGE", parts=[{"kind": "image", "url": "/api/v1/lark/media/wide-icon1", "metadata": {"width": 1280, "height": 720}}]),
        _fsm("f2", 183, "韩梅梅", "[图片]", 395, kind="IMAGE", parts=[{"kind": "image", "url": "/api/v1/lark/media/tall-icon2", "metadata": {"width": 720, "height": 1280}}]),
        _fsm("f2", 184, "", "韩梅梅 把群名改成了「设计评审」", 300, kind="SYSTEM", parts=[{"kind": "text", "text": "韩梅梅 把群名改成了「设计评审」",
             "metadata": {"system": True, "systemTemplate": "{from_user} 把群名改成了「设计评审」", "systemHolders": [{"key": "from_user", "text": "韩梅梅"}]}}]),
        _fsm("f2", 185, "构建机器人", "v2.3 发布检查通过", 200, kind="CARD", parts=[FS_CARD]),
        _fsm("f2", 186, "Tom", "这段配置有问题吗", 190, kind="POST", parts=[_fst("这段配置有问题吗"),
             {"kind": "code", "text": "# 发布配置\nversion: \"2.3.0\"\nchannels: [beta, stable]\nretry: 3", "metadata": {"language": "yaml"}}]),
        _fsm("f2", 187, "李雷", "没问题", 188, thread_reply_count=2, reply_count=2),
        _fsm("f2", 188, "构建机器人", "本周值班", 150, kind="CARD", parts=[FS_TABLE_CARD]),
        _fsm("f2", 189, "李雷", "[聊天记录]", 140, kind="MERGE_FORWARD", parts=[FS_FORWARD]),
        _fsm("f2", 190, "Tom", "[贴纸]", 130, kind="STICKER", parts=[{"kind": "emotion", "url": "/api/v1/lark/media/sticker-cat", "text": "贴纸"}]),
        _fsm("f2", 191, "我", "我去看看", 125, mine=True, edited=True),
        _fsm("f2", 192, "韩梅梅", "[视频]", 120, kind="MEDIA", parts=[{"kind": "media", "url": "/api/v1/lark/media/video-demo", "text": "演示.mp4",
             "metadata": {"mime": "video/mp4", "duration": 19000, "posterUrl": "/api/v1/lark/media/wide-poster", "posterWidth": 1280, "posterHeight": 720}}]),
        _fsm("f2", 193, "李雷", "[视频会议]", 100, kind="CARD", parts=[FS_MEETING]),
        _fsm("f2", 194, "Tom", "", 95, recalled=True, parts=[]),
        _fsm("f2", 200, "李雷", "@韩梅梅 新版图标放在这里了 设计稿", 60, kind="POST", parts=[{"kind": "at", "text": "@韩梅梅", "refId": "u_hmm"},
             _fst(" 新版图标放在这里了 "), {"kind": "link", "text": "设计稿", "url": "https://example.com/design/icons"}]),
        _fsm("f2", 201, "李雷", "这次改了配色，联调好了", 59, parts=[_fst("这次改了配色，联调好了", lingo=[{"start": 9, "end": 11}])]),
        _fsm("f2", 202, "李雷", "@我 下午评审前看一眼？", 55, at_me=True, parts=[{"kind": "at", "text": "@我", "refId": "u_me"}, _fst(" 下午评审前看一眼？")]),
        _fsm("f2", 203, "韩梅梅", "我也看看", 50, reply_to={"id": "lm_f2_200", "sender_name": "李雷", "text": "新版图标放在这里了"}),
    ],
    "f3": [_fsm("f3", 290 + i, ["Tom", "李雷", "韩梅梅"][i % 3], t, 600 - i * 30) for i, t in enumerate(
        ["这周六去爬山吗", "去！", "几点集合", "早上 8 点？", "可以", "地铁站见", "记得带水", "我带零食", "天气预报说晴", "那就定了"])]
    + [_fsm("f3", 300, "Tom", "周六早上 8 点地铁站集合，记得带水", 30)],
}
FS_THREADS = {"lm_f2_187": [_fsm("f2", 1871, "Tom", "那我直接合了", 185), _fsm("f2", 1872, "李雷", "合吧", 184)]}
FS_CONVS = [
    {"id": "f1", "name": "韩梅梅", "avatar": "/api/v1/lark/media/avatar-u_hmm", "is_group": False, "unread": 2, "preview": "顺便看一下这个",
     "updated_at": ago(minutes=18), "read_position": "99"},
    {"id": "f2", "name": "设计评审", "is_group": True, "unread": 4, "at_me": True, "preview": "我也看看", "updated_at": ago(minutes=50),
     "read_position": "199", "mention_position": "202"},
    {"id": "f3", "name": "周末徒步群", "is_group": True, "unread": 1, "preview": "周六早上 8 点地铁站集合", "updated_at": ago(minutes=30),
     "read_position": "299"},
]
# The hub always sends these (server/internal/lark/feed.go, no omitempty) and the app's LarkConversation requires them:
# without them 设置 › 翻译 › 飞书会话 read 「未能读取数据，因为数据丢失。」 (test_lark_mock.py).
for _c in LARK_CHATS + FS_CONVS:
    for _k in ("at_me", "muted", "is_mine"):
        _c.setdefault(_k, False)

# MOCK_LARK_TOPIC=1 (#1087): a topic group, 版本发布 (inbox f4, and on the 消息 page). Each message is a topic, its replies
# are in its thread, which Open Lark answers with the topic first and then the newest replies (`limit` of them). What the
# topic cards have to draw: three topics in a row from the release bot (each its own card, not run together like chat
# messages), a card taller than the fold (展开 / 收起), one of mine, a link, and topics with 0, 1, 2 and 6 replies.
LARK_TOPIC_FEEDS = set()
if os.environ.get("MOCK_LARK_TOPIC"):
    def _topic(pos, who, text, mins, replies=(), **kw):
        m = _lm(str(pos), who, text, mine=who == "我", mins=mins)
        m.update(thread_id="omt-%d" % pos, reply_count=len(replies), thread_reply_count=len(replies), **kw)
        if who == "发布机器人": m.update(sender_id="bot-release", sender_type="bot")
        thread = [copy.deepcopy(m)]
        for i, (by, said) in enumerate(replies, 1):
            r = _lm("%d%02d" % (pos, i), by, said, mine=by == "我", mins=mins - 4 * i)
            r["id"] = "m%d-r%d" % (pos, i)
            thread.append(r)
        LARK_THREADS[m["id"]] = thread
        return m

    def _topic_card(title, theme, children, tag=None):
        head = [{"tag": "plain_text", "text": title}] + ([{"tag": "text_tag", "text": tag, "style": {"color": theme}}] if tag else [])
        return [{"kind": "card", "text": title, "metadata": {"theme": theme, "header": {"tag": "card_header", "children": head},
                                                             "body": {"tag": "body", "children": children}}}]

    _notes = ["深色模式下的图表配色重新调过", "相册选图支持一次选 20 张", "搜索结果按最近使用排序", "设置页加了清理缓存",
              "通知可以按会话静音", "离线时草稿不再丢失", "首页加载快了约 30%", "修复横屏时键盘挡住输入框", "修复偶发的登录过期提示",
              "修复部分机型上视频没有声音", "修复日历同步重复的问题", "小组件支持锁屏", "长按消息可以引用回复",
              "表格支持左右滑动", "文件预览支持搜索", "更新了隐私说明", "图片查看支持双指缩放", "聊天记录可以按日期跳转",
              "消息支持定时发送", "群公告支持富文本", "修复弱网下图片重复上传", "修复切换账号后角标不清零",
              "修复深色模式下二维码看不清", "安装包小了 8 MB"]  # long enough that what the fold hides reaches past the card's foot
    LARK_MESSAGES["f4"] = [
        # 风灵月影 (LarkMessageDisplayTests' f2, as topics): an edited topic with an old version kept, whose newest reply
        # was recalled with its text kept; a recalled topic Open Lark kept (with reactions and a reply, which a recalled
        # topic does not show), and one it did not (the text must never show).
        _topic(397, "Tom", "周四上架，商店审核预计一天", mins=29 * 60, edited=True, edit_history=[
            {"edited_at": "2026-01-01T10:00:00Z", "text": "周三上架", "parts": [{"kind": "text", "text": "周三上架"}]}],
               replies=[("Mia", "收到"), ("小周", "已留存的回复原文：我周三请假")]),
        _topic(398, "阿杰", "已留存的话题原文：周会改到周五下午", mins=28 * 60, recalled=True, retained=True,
               parts=[{"kind": "text", "text": "已留存的话题原文：周会改到周五下午"}],
               reactions=[{"key": "THUMBSUP", "count": 2, "users": ["Tom", "Mia"]}], replies=[("Tom", "周五下午可以")]),
        _topic(399, "小周", "不能展示的话题原文", mins=27 * 60, recalled=True, retained=False),
        _topic(400, "老王", "下周三的版本冻结时间定了吗？我这边还有两个需求在提测", mins=26 * 60,
               replies=[("Tom", "周二晚上 8 点冻结，之后只收修复"), ("老王", "好，我让他们周二中午前提完")]),
        _topic(401, "发布机器人", "v2.4 构建通过", mins=180, type="CARD", parts=_topic_card("v2.4 构建通过", "green", [
            _fsmd("所有检查都过了，可以开始灰度。"), {"tag": "note", "children": [{"tag": "plain_text", "text": "由发布机器人发送"}]}],
            tag="已通过")),
        _topic(402, "发布机器人", "v2.4 发版说明", mins=178, type="CARD", parts=_topic_card("v2.4 发版说明", "blue", [
            _fsmd("本次更新 %d 项，预计周四上架。" % len(_notes)),
            {"tag": "list", "items": [{"type": "ul", "level": 0, "children": [{"tag": "plain_text", "text": n}]} for n in _notes]},
            {"tag": "hr"},
            {"tag": "column_set", "style": {"flexMode": "none", "horizontalSpacingValue": 8}, "children": [
                _fscol("新功能", "15"), _fscol("修复", "7", "green"), _fscol("其他", "2")]},
            {"tag": "note", "children": [{"tag": "plain_text", "text": "由发布机器人发送"}]}]),
               replies=[("Mia", "第 3 条的截图能补一下吗"), ("阿杰", "补了，在说明文档第二页"), ("小周", "安卓那边同步发吗"),
                        ("Tom", "安卓晚一天，等商店审核"), ("Mia", "收到"), ("老王", "灰度名单我今晚发出来")]),
        _topic(403, "发布机器人", "灰度 10% 已开始", mins=176, type="CARD", parts=_topic_card("灰度 10% 已开始", "orange", [
            {"tag": "column_set", "style": {"flexMode": "none", "horizontalSpacingValue": 8}, "children": [
                _fscol("崩溃率", "0.02%", "green"), _fscol("活跃", "1.2 万"), _fscol("反馈", "3", "orange")]}]),
               replies=[("Tom", "我盯着崩溃率，有异常在这里说")]),
        _topic(404, "我", "今晚 10 点开到 50%，大家留意一下反馈", mins=60),
        _topic(405, "Mia", "回归用例表在这里，有补充直接改：回归用例表", mins=30, type="POST", parts=[
            _fst("回归用例表在这里，有补充直接改："), {"kind": "link", "text": "回归用例表", "url": "https://example.com/sheets/regression"}]),
    ]
    _gone = LARK_THREADS["m397"][2]
    _gone.update(recalled=True, retained=True, parts=[{"kind": "text", "text": _gone["text"]}])
    for _m in LARK_MESSAGES["f4"] + [r for t in LARK_THREADS.values() for r in t if r["id"].startswith(("m39", "m40"))]:
        if _m["sender_name"] == "Tom": _m["sender_avatar"] = "/api/v1/lark/media/avatar-tom"
    LARK_TOPIC_FEEDS.add("f4")
    LARK_MEMBER_COUNT["f4"] = 7
    LARK_CHATS.append({"id": "f4", "is_mine": False, "name": "版本发布", "is_group": True, "is_topic": True, "unread": 1,
                       "at_me": False, "muted": False, "preview": "回归用例表在这里，有补充直接改", "preview_sender": "Mia",
                       "read_position": "404", "updated_at": ago(minutes=30)})
    INBOX.append({"id": "lark:f4:405", "source": "lark", "kind": "group", "account": "lark", "account_name": "飞书", "title": "版本发布",
                  "sender": "Mia", "preview": "回归用例表在这里，有补充直接改", "count": 1, "started_at": ago(hours=3),
                  "updated_at": ago(minutes=30), "tier": "fyi", "summary": "Mia 发了回归用例表", "read": False,
                  "lark": {"feed_id": "f4", "is_group": True, "is_topic": True, "start_position": "405", "read_position": "404"}})


# MOCK_LARK_RICH=1 (docs/testing.md「卡顿测量」): f3's history is heavier, like a busy work group's: every third message
# before the unread ones is a card, a picture or a rich post instead of a line of chatter.
if os.environ.get("MOCK_LARK_RICH"):
    for _i, _m in enumerate(m for m in LARK_MESSAGES["f3"] if int(m["position"]) < 300 and not m.get("is_mine")):
        if _i % 9 == 0:
            _m.update(type="CARD", text="v2.3 发布检查通过", sender_id="bot-build", sender_name="构建机器人", sender_type="bot",
                      parts=[copy.deepcopy(FS_CARD)])
        elif _i % 9 == 3:
            _m.update(type="IMAGE", text="[图片]", parts=[{"kind": "image", "url": "/api/v1/lark/media/trail-photo",
                                                       "metadata": {"width": 480, "height": 320}}])
        elif _i % 9 == 6:
            _m.update(type="POST", parts=[
                {"kind": "text", "text": "这周的安排", "metadata": {"blocks": _fsblk(("h", "heading-2"))}},
                {"kind": "text", "text": "周六爬北坡", "metadata": {"blocks": _fsblk(("l", "ordered-list"), ("i1", "list-item"))}},
                {"kind": "text", "text": "周日休息", "metadata": {"blocks": _fsblk(("l", "ordered-list"), ("i2", "list-item"))}},
                {"kind": "text", "text": "装备清单见上面", "metadata": {"marks": ["italic"], "blocks": _fsblk(("q", "quote"))}}])

# GET /mock/lark_churn?feed=f3&n=16&ms=500: n rounds, ms apart, of the hub relaying Open Lark's realtime events for one
# chat ({"type":"lark"}, lark_events.go). &new=1: someone writes in the chat first each round (a busy group); &inbox=1:
# the chat's inbox item changes too and `inbox` is pushed, as the hub's collection after the event does.
# GET /mock/lark_churned tells how many rounds have gone out. Without MOCK_LARK (the chats of LARK_MESSAGES).
LARK_CHURN = {"rounds": 0}


def lark_churn(feed, rounds, ms, new=False, inbox=False):
    for k in range(rounds):
        time.sleep(ms / 1000)
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        if new:
            msgs = LARK_MESSAGES.setdefault(feed, [])
            pos = str(max([int(m["position"]) for m in msgs] or [0]) + 1)
            m = _lm(pos, "小周", "第 %d 轮：我到地铁站了，你们到哪了" % (k + 1), mins=0)
            m["created_at"] = now
            msgs.append(m)
        if inbox:
            for it in INBOX:
                if it["id"].startswith("lark:%s:" % feed):
                    it.update(preview="第 %d 轮：我到地铁站了，你们到哪了" % (k + 1), updated_at=now, count=it.get("count", 1) + 1)
        for send, _ in list(LIVE):
            try:
                send({"type": "lark", "feed_ids": [feed]})
                if inbox: send({"type": "inbox"})
            except Exception:
                pass
        LARK_CHURN["rounds"] = k + 1


def fs_page(feed, q):
    msgs = sorted(FS_MESSAGES.get(feed, []), key=lambda m: int(m["position"]))
    limit = int((q.get("limit") or ["40"])[0] or 40)
    before, after, around = [(q.get(k) or [""])[0] for k in ("before", "after", "around")]
    if before:
        page = [m for m in msgs if int(m["position"]) < int(before)][-limit:]
    elif after:
        page = [m for m in msgs if int(m["position"]) > int(after)][:limit]
    elif around:
        a = int(around)
        lo = [m for m in msgs if int(m["position"]) < a][-(limit // 2):]
        page = lo + [m for m in msgs if int(m["position"]) >= a][:limit - len(lo)]
    else:
        page = msgs[-limit:]
    first = int(page[0]["position"]) if page else 0
    last = int(page[-1]["position"]) if page else 0
    return {"messages": page, "has_older": any(int(m["position"]) < first for m in msgs),
            "has_newer": any(int(m["position"]) > last for m in msgs),
            "older_cursor": page[0]["position"] if page else None, "newer_cursor": page[-1]["position"] if page else None}


def fs_push(feed):
    """{"type":"lark"} to every open socket (the hub relays Open Lark's realtime events like this)."""
    for send, _ in list(LIVE):
        try: send({"type": "lark", "feed_ids": [feed]})
        except Exception: pass


def fs_find(mid):
    for ms in list(FS_MESSAGES.values()) + list(FS_THREADS.values()):
        for m in ms:
            if m["id"] == mid: return m
    return None


def fs_get(h, p, q):
    """GET /api/v1/lark/… and /mock/lark with MOCK_LARK (True when handled; the rest falls through)."""
    if p == "/mock/lark":
        h.send_json(FS_LOG); return True
    if p.startswith("/api/v1/lark/media/"):
        key = p.rsplit("/", 1)[-1]
        if key.startswith("video-") or key.startswith("voice-"):
            h.send_json({"error": "no media in the fake hub"}, 404); return True
        data = b"%PDF-1.4\n% made-up file\n" if key.startswith("file-") else fs_media(key)
        status, extra = 200, {}
        rng = h.headers.get("Range")
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            a = int(a or 0); b = min(int(b) if b else len(data) - 1, len(data) - 1)
            extra["Content-Range"] = "bytes %d-%d/%d" % (a, b, len(data))
            data, status = data[a:b + 1], 206
        h.send_response(status)
        h.send_header("Content-Type", "application/pdf" if key.startswith("file-") else "image/png")
        h.send_header("Content-Length", str(len(data))); h.send_header("Accept-Ranges", "bytes")
        for k, v in extra.items(): h.send_header(k, v)
        h.end_headers(); h.wfile.write(data)
        return True
    if p == "/api/v1/lark/conversations":
        h.send_json({"conversations": FS_CONVS, "next_cursor": ""}); return True
    if p.startswith("/api/v1/lark/conversations/") and p.endswith("/messages"):
        h.send_json(fs_page(p.split("/")[5], q)); return True
    if p.startswith("/api/v1/lark/messages/") and p.endswith("/thread"):
        mid = p.split("/")[5]
        root = fs_find(mid)
        h.send_json({"messages": ([root] if root else []) + FS_THREADS.get(mid, []), "has_older": False}); return True
    if p.startswith("/api/v1/lark/messages/") and p.endswith("/url-preview"):
        h.send_json({"title": "公司圈", "card": {"author": "Tom", "avatarUrl": "/api/v1/lark/media/avatar-u_tom", "subtitle": "工程效率",
                                                 "body": "周末徒步回来，顺手整理了一份新人上手清单，欢迎补充。", "footer": "12 赞 · 1 评论"}})
        return True
    # The inbox's own post (mp1) is the plainer one above; a post shared in a chat is this one.
    if p.startswith("/api/v1/lark/moments/posts/") and "/mp1" not in p:
        if p.endswith("/comments"):
            h.send_json({"comments": [{"id": "c1", "userName": "李雷", "userId": "u_ll", "userAvatarUrl": "/api/v1/lark/media/avatar-u_ll",
                                       "content": {"segments": [{"kind": "text", "text": "很有用 "}, {"kind": "emoji", "key": "THUMBSUP", "text": "[赞]"}]},
                                       "createTime": time.time() * 1000 - 3600e3}]})
            return True
        h.send_json({"id": p.split("/")[-1], "userName": "Tom", "userId": "u_tom", "userAvatarUrl": "/api/v1/lark/media/avatar-u_tom",
                     "content": {"segments": [{"kind": "text", "text": "周末徒步回来，顺手整理了一份新人上手清单，欢迎补充。"},
                                              {"kind": "emoji", "key": "SMILE", "text": "[微笑]"}]},
                     "images": [{"url": "/api/v1/lark/media/img-m%d" % i, "width": 600, "height": 600} for i in range(1, 4)],
                     "reactionGroups": [{"type": "THUMBSUP", "count": 12, "selfInvolved": True}],
                     "commentCount": 1, "createTime": time.time() * 1000 - 86400e3})
        return True
    if p.startswith("/api/v1/lark/users/"):
        uid = p.split("/")[-1]
        name = {v: k for k, v in FS_USERS.items()}.get(uid, "同事")
        h.send_json({"displayName": name, "enName": {"u_hmm": "Meimei Han", "u_ll": "Lei Li"}.get(uid),
                     "avatarUrl": "/api/v1/lark/media/avatar-" + uid, "description": "做设计，也写一点代码",
                     "userType": "bot" if uid == "u_bot" else "user", "customStatus": {"title": "专注中"}, "timezone": "Europe/London",
                     "fields": [{"key": "B-DEPARTMENT", "value": "设计部"}, {"key": "B-LEADER", "value": "李雷", "url": "lark://client/profile?uid=u_ll"},
                                {"key": "email", "label": "邮箱", "value": "me@example.com"}]})
        return True
    if p == "/api/v1/lark/reactions/quick":
        h.send_json({"keys": FS_EMOJI_KEYS[:7]}); return True
    if p == "/api/v1/lark/emojis":
        h.send_json({"emojis": {k.lower(): {"label": l, "url": "/api/v1/lark/media/emoji-" + k.lower()} for k, l in zip(FS_EMOJI_KEYS, FS_EMOJI_LABELS)},
                     "groups": [{"title": "默认表情", "keys": FS_EMOJI_KEYS}]})
        return True
    return False


def fs_post(h, p, q, body):
    """POST /api/v1/lark/… and /mock/lark/… with MOCK_LARK (True when handled)."""
    if p == "/mock/lark/incoming":
        feed = (q.get("feed") or ["f1"])[0]
        msgs = FS_MESSAGES.setdefault(feed, [])
        pos = max([int(m["position"]) for m in msgs] or [0]) + 1
        msgs.append(_fsm(feed, pos, "韩梅梅", (q.get("text") or ["新消息 %d" % pos])[0], 0))
        fs_push(feed)
        h.send_json({"ok": True, "position": str(pos)}); return True
    if not p.startswith("/api/v1/lark/"): return False
    b = json.loads(body or b"{}")
    if p.startswith("/api/v1/lark/conversations/") and p.endswith("/messages"):
        feed = p.split("/")[5]
        FS_LOG["sent"].append({"feed": feed, **b})
        msgs = FS_MESSAGES.setdefault(feed, [])
        pos = max([int(m["position"]) for m in msgs] or [0]) + 1
        msgs.append(_fsm(feed, pos, "我", b.get("text", ""), 0, mine=True))
        fs_push(feed)
        h.send_json({"ok": True}); return True
    if p.startswith("/api/v1/lark/conversations/") and p.endswith("/read"):
        FS_LOG["reads"].append({"feed": p.split("/")[5], **b})
        h.send_json({"ok": True}); return True
    if p.startswith("/api/v1/lark/messages/") and p.endswith("/reactions"):
        mid = p.split("/")[5]
        FS_LOG["reactions"].append({"message": mid, **b})
        m = fs_find(mid)
        if m is not None:
            rs = m.setdefault("reactions", [])
            r = next((x for x in rs if x["key"].lower() == b.get("key", "").lower()), None)
            if b.get("remove"):
                if r and r.get("mine"):
                    r["count"] -= 1; r["mine"] = False; r["users"] = [u for u in r.get("users", []) if u != "我"]
                    if r["count"] <= 0: rs.remove(r)
            elif r is None:
                rs.append({"key": b.get("key"), "count": 1, "mine": True, "users": ["我"]})
            elif not r.get("mine"):
                r["count"] += 1; r["mine"] = True; r.setdefault("users", []).append("我")
        h.send_json({"ok": True}); return True
    if "/card-actions/" in p:
        FS_LOG["actions"].append({"message": p.split("/")[5], "action": p.split("/")[-1]})
        h.send_json({"ok": True}); return True
    return False
# ---------- end of area: feishu chat page ----------

# Unified model configuration uses only made-up providers and purposes.
MODEL_BINDINGS = {}
MODEL_CONFIG_LOCK = threading.RLock()
MODEL_DEFINITIONS = [
    ("assistant", "主对话", "默认模型", "launcher"),
    ("agent.new", "Agents", "默认模型", "launcher"),
    ("kb", "信息处理", "默认模型", "api"),
    ("inbox.triage", "信息筛选", "默认模型", "api"),
    ("inbox.agent", "AI 分身执行", "Agents", "launcher"),
    ("lark.agent", "飞书 /agent", "Agents", "launcher"),
    ("inbox.judge", "AI 分身判断", "信息筛选", "api"),
    ("inbox.draft", "草拟回复", "信息处理", "api"),
    ("translate", "文本与邮件翻译", "信息处理", "api"),
    ("kb.compress", "会话压缩与打标", "信息处理", "api"),
    ("kb.project", "项目档案重写", "信息处理", "api"),
    ("kb.dedupe", "项目去重", "信息处理", "api"),
    ("kb.items", "事项提取与打标", "信息处理", "api"),
    ("kb.moments", "公司圈关联", "信息处理", "api"),
    ("assistant.title", "对话标题", "信息处理", "api"),
    ("agent.title", "Agent 标签名", "信息处理", "api"),
    ("schedule", "定时任务", "主对话", "launcher"),
]
MODEL_SCOPES = {
    "assistant": ["与当前 persona 的直接对话", "定时任务"],
    "agent.new": ["新建 Agent", "AI 分身执行", "飞书 /agent"],
    "kb": ["文本与邮件翻译", "草拟回复", "知识整理与会话压缩", "项目整理与事项提取", "对话标题与 Agent 标签名"],
    "inbox.triage": ["收件箱分拣与摘要", "重要性判断", "判断是否需要回复或交给 Agent"],
}
MODEL_CATEGORY_FOR = {pid: {"主对话": "assistant", "Agents": "agent.new", "信息处理": "kb", "信息筛选": "inbox.triage"}.get(group, pid)
                      for pid, _, group, _ in MODEL_DEFINITIONS}


def model_configuration(include_uses=False):
    providers = [dict(id="launcher." + l["name"], name=l["name"], kind=l.get("kind", "launcher"),
                      model=l.get("model"), hidden=l.get("hidden", False)) for l in LAUNCHERS]
    providers += [{"id": "launcher.claude", "name": "claude", "kind": "launcher", "model": "model-chat"},
                  {"id": "legacy.ai", "name": "轻量 API", "kind": "api", "api": "messages", "model": "model-fast"}]
    definitions = list(MODEL_DEFINITIONS if include_uses else MODEL_DEFINITIONS[:4])
    if include_uses:
        definitions += [("task." + t["id"], t.get("title") or "跟进任务", "主对话", "launcher") for t in SCHEDULE]
    purposes = []
    with MODEL_CONFIG_LOCK:
        for pid, name, group, kind in definitions:
            category = "assistant" if pid.startswith("task.") else MODEL_CATEGORY_FOR[pid]
            stored = MODEL_BINDINGS.get(category, {"revision": 0, "override": {}})
            binding = dict(stored["override"])
            effective = {"provider": "legacy.ai" if kind == "api" else "launcher.claude", "model": "model-fast" if kind == "api" else "model-chat"}
            if binding.get("provider"):
                provider = next((p for p in providers if p["id"] == binding["provider"]), {})
                effective = {"provider": binding["provider"], "model": provider.get("model", "")}
            effective.update(binding)
            purpose = dict(id=pid, category_id=category, name=name, group=group, kind=kind,
                           override=binding if pid == category else {}, effective=effective,
                           revision=stored["revision"], inherited_from="现有默认" if pid == category else group,
                           fields=(["provider", "model"] if kind == "api" else ["provider", "model", "effort"]) if pid == category else [],
                           provider_ids=[p["id"] for p in providers if p["kind"] == kind], status="未验证")
            if pid in MODEL_SCOPES:
                purpose["uses"] = [{"name": use} for use in MODEL_SCOPES[pid]]
            # MOCK_MODEL_LIMIT=1: the default API connection is out of quota for 23 more minutes (docs/model-config.md「上游限流」).
            if os.environ.get("MOCK_MODEL_LIMIT") and effective["provider"] == "legacy.ai":
                purpose["limit"] = {"reason": "quota", "until": later(minutes=23)}
                purpose["status"] = "额度用完，23 分钟后重试"
            purposes.append(purpose)
    return {"purposes": purposes, "providers": providers}


# 新建 Agent's model picker: what each launcher's agent lists in its /model menu (node/launcher_models.go). Claude
# Code's aliases resolved with the launcher's settings, then its gateway's models; Codex's model/list. sonnetcc passes
# its own --model, so a pick would not reach it. MOCK_MODELS_SECONDS: how long the CLI takes to answer.
_CLAUDE_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
LAUNCHER_MODELS = {
    "claude": {"agent": "claude", "models": [
        {"id": "default", "name": "Default (recommended)", "description": "Use the default model (currently claude-opus-5-5)", "resolved": "claude-opus-5-5", "default": True, "efforts": _CLAUDE_EFFORTS},
        {"id": "fable", "name": "Fable", "description": "Fable 5.1 · Most capable for your hardest and longest-running tasks", "resolved": "claude-fable-5-1", "efforts": _CLAUDE_EFFORTS},
        {"id": "opus", "name": "Opus 5.5", "description": "Opus 5.5 · Best for everyday complex work", "resolved": "claude-opus-5-5", "efforts": _CLAUDE_EFFORTS},
        {"id": "sonnet", "name": "Sonnet 5.5", "description": "Sonnet 5.5 · Fast and capable", "resolved": "claude-sonnet-5-5", "efforts": ["low", "medium", "high", "max"]},
        {"id": "haiku", "name": "Haiku 5.5", "description": "Haiku 5.5 · Fastest for quick answers", "resolved": "claude-haiku-5-5"},
        {"id": "gateway/glm-5.3", "name": "glm-5.3", "description": "From gateway", "efforts": ["low", "medium", "high"]},
        {"id": "gateway/deepseek-v4", "name": "deepseek-v4", "description": "From gateway", "efforts": ["low", "medium", "high"]},
        {"id": "gateway/qwen-4-coder", "name": "qwen-4-coder", "description": "From gateway"},
    ]},
    "codex": {"agent": "codex", "models": [
        {"id": "gpt-5.5", "name": "GPT-5.5", "description": "Latest model for coding and everyday work", "default": True, "efforts": ["low", "medium", "high", "xhigh"], "default_effort": "medium"},
        {"id": "gpt-5.5-codex", "name": "GPT-5.5-Codex", "description": "Tuned for long agentic coding", "efforts": ["low", "medium", "high", "xhigh"], "default_effort": "medium"},
        {"id": "gpt-5.5-mini", "name": "GPT-5.5-Mini", "description": "Smaller and cheaper", "efforts": ["low", "medium", "high"], "default_effort": "medium"},
    ]},
}
LAUNCHER_MODELS["sonnetcc"] = dict(LAUNCHER_MODELS["claude"], locked="启动器固定了模型参数，不能覆盖具体模型")


# 设置 › 模型供应商: ~/.zshrc launchers, two of them through made-up example gateways a quota plugin can read.
LAUNCHERS = [
    {"name": "cc_main", "source": "zshrc", "base_url": "http://gateway.example.com:18000", "model": "claude-opus-5-5", "machines": ["macbook"]},
    {"name": "cc_team", "source": "zshrc", "base_url": "https://relay.example.net", "model": "example-pro", "machines": ["macbook"]},
    {"name": "cc_glm", "source": "zshrc", "base_url": "https://open.bigmodel.example.com/api/anthropic", "model": "glm-5.3", "machines": ["macbook"]},
    {"name": "cc_old", "source": "zshrc", "base_url": "https://relay.example.com", "model": "claude-opus-4-7", "machines": ["macbook"], "hidden": True},
    {"name": "cc_test", "source": "zshrc", "base_url": "https://relay.example.com", "model": "model_api/experimental", "machines": ["macbook"], "hidden": True},
]
if os.environ.get("MOCK_MANAGED_LAUNCHER"):  # one added in Jarvis (LauncherSwipeTests swipes it to 删除)
    LAUNCHERS.insert(0, {"name": "jv_strong", "source": "jarvis", "base_url": "https://gateway.example.com", "model": "claude-opus-5-5", "has_key": True, "auth": "bearer"})
def _w(label, ratio=None, used=None, limit=None, unit="percent", resets=None, exhausted=False):
    w = {"label": label, "unit": unit}
    if ratio is not None: w["used_ratio"] = ratio
    if used is not None: w["used"] = used
    if limit is not None: w["limit"] = limit
    if resets: w["resets_at"] = resets
    if exhausted: w["exhausted"] = True
    return w
LAUNCHER_QUOTAS = {  # as a quota plugin would answer (docs/plugins.md「额度」); gateway_name is what the app shows
    "cc_main": {"gateway": "example-gateway", "gateway_name": "示例网关", "key_name": "cc_main",
        "budget": [_w("每周预算", 0.62, 496, 800, "usd", later(hours=60))],
        "pools": [
            {"name": "账号 A", "state": "available", "detail": "可用", "windows": [_w("每月", 0.64, 6401, 10000, "credits", later(hours=11))]},
            {"name": "账号 B · 订阅", "state": "cooldown", "detail": "冷却中，23:00 恢复",
             "windows": [_w("5 小时", 1.0, resets=later(hours=2), exhausted=True), _w("每周", 0.77, resets=later(hours=70))]}],
        "usage": [{"label": "今日", "requests": 287, "tokens": 210552323, "cost_usd": 123.12},
                  {"label": "本周", "requests": 10432, "tokens": 3359748900, "cost_usd": 1109.02},
                  {"label": "本月", "requests": 20004, "tokens": 6012000000, "cost_usd": 2190.4}]},
    "cc_team": {"gateway": "example-relay", "gateway_name": "示例中转",
        "pools": [
            {"name": "供应商 A · 编码套餐", "state": "ok", "windows": [_w("5 小时额度", 0.42, 42, 100, "percent", later(hours=3)),
                                                                   _w("每周额度", 0.86, 86, 100, "percent", later(hours=50))],
             "models": [{"model": "example-flash", "windows": [_w("TPM", 0.02, 8400, 500000, "tokens")]}]},
            {"name": "供应商 B", "state": "unsupported", "detail": "上游没有额度接口，只有网关统计"}]},
}
# 新增供应商 › 从插件添加 (docs/plugins.md「模型供应商」): the providers made-up plugins offer (GET /api/v1/launchers/presets).
LAUNCHER_PRESETS = [
    {"id": "example-gateway/team", "plugin": "example-gateway", "name": "示例网关 · 团队", "description": "团队共用的 Claude Code 网关，按 Key 计费",
     "kind": "launcher", "base_url": "https://gateway.example.com", "model": "claude-opus-5-5", "small_model": "claude-haiku-5-5",
     "models": [{"id": "claude-opus-5-5", "name": "Opus 5.5"}, {"id": "claude-sonnet-5-5", "name": "Sonnet 5.5"}],
     "key_hint": "在网关的「我的 Key」页面创建，以 eg- 开头。"},
    {"id": "example-gateway/api", "plugin": "example-gateway", "name": "示例网关 · 直接 API", "kind": "api", "api": "responses",
     "base_url": "https://api.example.com/v1", "models": [{"id": "example-pro"}, {"id": "example-flash"}],
     "models_error": "插件读模型列表超时"},
]

# The 公司圈 post behind the inbox's moment item (LarkMomentsPostView reads these).
def _ms(minutes): return int((datetime.now(timezone.utc) - timedelta(minutes=minutes)).timestamp() * 1000)
MOMENT_POST = {"id": "mp1", "userName": "我", "userId": "me", "commentCount": 3, "reactionCount": 12, "createTime": _ms(150),
               "content": {"text": "换新电脑以后大家都怎么迁移数据？迁移助手跑了一下午还没好", "segments": [{"kind": "text", "text": "换新电脑以后大家都怎么迁移数据？迁移助手跑了一下午还没好"}]},
               "categoryNames": ["技术交流"], "reactionGroups": [{"type": "THUMBSUP", "count": 12}]}
MOMENT_COMMENTS = [
    {"id": "mc1", "userName": "周一航", "userId": "u1", "createTime": _ms(110), "reactionCount": 2,
     "content": {"text": "我是重新装的，配置文件放云盘，干净"}},
    {"id": "mc2", "userName": "陈子墨", "userId": "u2", "createTime": _ms(70), "content": {"text": "插雷电线快很多"}},
    {"id": "mc3", "userName": "林小雨", "userId": "u3", "createTime": _ms(25), "replyCommentId": "mc2", "replyUserName": "陈子墨",
     "content": {"text": "我用的迁移助手，一晚上就好了，你是不是开了 FileVault"}},
]

MAIL_ACCOUNTS = [{"id": "acc1", "name": "个人邮箱", "email": "me@example.com", "provider": "imap", "auth": "password",
                  "imap_host": "imap.example.com", "imap_port": 993, "smtp_host": "smtp.example.com", "smtp_port": 465}]

# ---------- area: mail (Android mail lane; fake data only) ----------
# The mail's write paths: flags, sending, adding / testing / deleting accounts, Google sign-in's start. Nothing is sent
# anywhere: what the app posted is in GET /mock/mail. MOCK_MAIL=1 adds whole mails for the reader (an HTML one with a
# tracking pixel, a script and an attachment; a two-mail thread) and a Gmail account whose authorization ran out and a
# Feishu one; MOCK_GOOGLE=1 makes google/start answer (with a made-up URL).
MAIL_LOG = {"sent": [], "flags": [], "accounts_added": [], "deleted": [], "tested": []}
MAIL_FULL = {}
if os.environ.get("MOCK_MAIL"):
    MAIL_ACCOUNTS += [
        {"id": "acc2", "name": "me@gmail.example", "email": "me@gmail.example", "provider": "gmail", "auth": "oauth2",
         "imap_host": "imap.gmail.com", "status": "error", "error": "Google authorization expired or was revoked"},
        {"id": "acc3", "name": "我的飞书邮箱", "email": "me@corp.example.com", "provider": "feishu", "auth": "password",
         "imap_host": "imap.larkoffice.com", "status": "ok"},
    ]
    MAIL_FULL = {
        501: {"subject": "下周的分享能不能提前到周二？", "from": {"name": "Lucy Wang", "email": "lucy@example.com"},
              "to": [{"name": "我", "email": "me@example.com"}], "cc": [{"name": "Tom", "email": "tom@example.com"}],
              "date": ago(hours=3), "message_id": "<501@example.com>", "references": ["<499@example.com>"],
              "text": "Hi，\n\n周四我临时要出差，分享能不能挪到周二下午？三点以后都行。\n\nLucy", "html": "", "seen": False},
        502: {"subject": "你的订单已发货", "from": {"name": "示例商城", "email": "shop@example.com"},
              "to": [{"name": "", "email": "me@example.com"}], "date": ago(hours=5), "message_id": "<502@example.com>",
              "text": "", "seen": True,
              "html": "<html><head><script>alert(1)</script><style>.box{padding:12px}</style></head>"
                      "<body><div class=box><h2>你的订单已发货</h2><p>订单 <b>2026102800123</b> 已由快递揽收，预计<b>周五</b>送达。</p>"
                      "<p><img src=\"https://images.example.com/track.png\" width=1 height=1>"
                      "<img src=\"https://images.example.com/parcel.jpg\" alt=\"包裹\"></p>"
                      "<p><a href=\"https://shop.example.com/orders/2026102800123\" onclick=\"steal()\">查看物流</a></p></div></body></html>",
              "attachments": [{"filename": "发票.pdf", "mime": "application/pdf", "size": 48213}]},
        505: {"subject": "Re: 季度复盘的时间", "from": {"name": "Jack Li", "email": "jack@example.com"},
              "to": [{"name": "我", "email": "me@example.com"}], "date": ago(hours=30), "message_id": "<505@example.com>",
              "text": "周三上午可以吗？", "html": "", "seen": True},
        506: {"subject": "Re: 季度复盘的时间", "from": {"name": "Jack Li", "email": "jack@example.com"},
              "to": [{"name": "我", "email": "me@example.com"}, {"name": "Tom", "email": "tom@example.com"}], "date": ago(hours=1),
              "message_id": "<506@example.com>", "references": ["<505@example.com>"], "flagged": True, "seen": False,
              "text": "改到周三下午两点吧，会议室我订好了。\n\n议程：\n1. 上季度目标回顾\n2. 下季度计划\n\nJack", "html": ""},
    }
    INBOX.insert(0, {"id": "mail:acc1:t5:505", "source": "mail", "kind": "mail", "account": "acc1", "account_name": "个人邮箱",
                     "title": "Re: 季度复盘的时间", "sender": "Jack Li", "preview": "改到周三下午两点吧，会议室我订好了。", "count": 2,
                     "started_at": ago(hours=30), "updated_at": ago(hours=1), "tier": "action", "summary": "Jack 把季度复盘改到周三下午两点",
                     "reason": "要你确认时间", "read": False,
                     "mail": {"account_id": "acc1", "mailbox": "INBOX", "uids": [505, 506],
                              "from": {"name": "Jack Li", "email": "jack@example.com"}, "direct": True}})


def mail_area(h, method, p, q):
    """The mail paths above (True when it answered)."""
    if p == "/mock/mail" and method == "GET":
        h.send_json(MAIL_LOG); return True
    if not p.startswith("/api/v1/mail/"): return False
    body = json.loads(getattr(h, "last_body", b"") or b"{}") if method != "GET" else {}
    parts = p.split("/")  # ['', 'api', 'v1', 'mail', 'messages', aid, uid, (flags)]
    if p.startswith("/api/v1/mail/messages/") and len(parts) >= 7 and parts[6].isdigit():
        uid = int(parts[6])
        if len(parts) > 7 and parts[7] == "flags":
            MAIL_LOG["flags"].append(dict(body, account_id=unquote(parts[5]), uid=uid))
            if uid in MAIL_FULL: MAIL_FULL[uid].update({k: body[k] for k in ("seen", "flagged") if k in body})
            h.send_json({"ok": True}); return True
        if method == "GET" and uid in MAIL_FULL:
            h.send_json({"message": dict(MAIL_FULL[uid], account_id=unquote(parts[5]), mailbox=(q.get("mailbox") or ["INBOX"])[0], uid=uid)})
            return True
        return False
    if p.startswith("/api/v1/mail/accounts/") and p.endswith("/test"):
        aid = unquote(parts[5])
        a = next((x for x in MAIL_ACCOUNTS if x["id"] == aid), None)
        MAIL_LOG["tested"].append(aid)
        h.send_json({"ok": a is not None and a.get("status") != "error", "error": (a or {}).get("error") or (None if a else "no such account")})
        return True
    if p.startswith("/api/v1/mail/accounts/") and method == "DELETE":
        aid = unquote(parts[5])
        MAIL_ACCOUNTS[:] = [a for a in MAIL_ACCOUNTS if a["id"] != aid]
        MAIL_LOG["deleted"].append(aid)
        h.send_json({"ok": True}); return True
    if p == "/api/v1/mail/accounts" and method == "POST":
        email = (body.get("email") or "").strip()
        if "@" not in email or not body.get("password"):
            h.send_json({"error": "email and password are required"}, 400); return True
        if body.get("password") == "wrong":
            h.send_json({"error": "imap login: wrong authorization code"}, 400); return True
        prov = body.get("provider") or "imap"
        dom = email.split("@")[1]
        acc = {"id": "acc_" + uuid.uuid4().hex[:6], "name": body.get("name") or email, "email": email, "provider": prov,
               "auth": "password", "imap_host": body.get("imap_host") or ("imap.larkoffice.com" if prov == "feishu" else "imap." + dom),
               "imap_port": body.get("imap_port") or 993, "smtp_host": body.get("smtp_host") or ("smtp.larkoffice.com" if prov == "feishu" else "smtp." + dom),
               "smtp_port": body.get("smtp_port") or 465, "status": "ok"}
        MAIL_ACCOUNTS.append(acc)
        MAIL_LOG["accounts_added"].append({k: v for k, v in body.items() if k != "password"})
        h.send_json({"account": acc}); return True
    if p == "/api/v1/mail/send" and method == "POST":
        if not body.get("to"):
            h.send_json({"error": "at least one recipient is required"}, 400); return True
        MAIL_LOG["sent"].append(body)
        h.send_json({"ok": True}); return True
    if p == "/api/v1/mail/oauth/google/start" and method == "POST":
        if not os.environ.get("MOCK_GOOGLE"):
            h.send_json({"error": "Google sign-in is not configured"}, 400); return True
        h.send_json({"auth_url": "https://accounts.example.com/o/oauth2/auth?state=mock", "callback_scheme": "com.example.mock", "state": "mock"})
        return True
    # Outlook's "Sign in with Microsoft": no client ID until the app saves one (MOCK_OUTLOOK_CLIENT=1: already there).
    if p == "/api/v1/mail/oauth/microsoft/config":
        if method == "PUT":
            cid = (body.get("client_id") or "").strip()
            if cid and not re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", cid):
                h.send_json({"error": "这不像 client ID：Entra 应用「概述」页的「应用程序(客户端) ID」，形如 xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"}, 400); return True
            MS_CONFIG.update(configured=bool(cid), client_id=cid or None, source="app" if cid else None)
            MAIL_LOG.setdefault("microsoft_client", []).append(cid)
        h.send_json({k: v for k, v in MS_CONFIG.items() if v is not None}); return True
    if p == "/api/v1/mail/oauth/microsoft/start" and method == "POST":
        if not MS_CONFIG["configured"]:
            h.send_json({"error": "还没有 Outlook 登录用的 client ID"}, 400); return True
        h.send_json({"auth_url": "https://login.example.com/common/oauth2/v2.0/authorize?state=mock", "callback_scheme": "jarvis-mail-oauth", "state": "mock"})
        return True
    return False
# ---------- end area: mail ----------

MS_CONFIG = {"configured": False, "client_id": None, "source": None, "redirect_uri": "jarvis-mail-oauth://outlook"}
if os.environ.get("MOCK_OUTLOOK_CLIENT"):
    MS_CONFIG.update(configured=True, client_id="11111111-2222-3333-4444-555555555555", source="app")


# MOCK_LONG_SLOTS=1: the weather space's tabs have long names (the space page's two-column cards must still fit).
if os.environ.get("MOCK_LONG_SLOTS"):
    for x, name in zip([y for y in SESSIONS if y.get("space_name") == "weather"], ["ai-person-kiro", "leader-kiro", "release-notes-bot"]):
        x["slot_name"] = name


# MOCK_ASK_USER=1: Jarvis's main conversation ends with two ask_user calls (#677): one answered (a pick, and a
# multi-select), one the user let go; the hub's answers to the model are as assistant/tools.go writes them.
if os.environ.get("MOCK_ASK_USER"):
    ITEMS[ASK1] = ITEMS[ASK1] + [it("user", "text", 2, text="用 ask user 问我一下先做什么")] + tool(
        "mcp__jarvis__ask_user", {"questions": [
            {"question": "先处理哪项？", "header": "下一步", "options": [
                {"label": "看日程", "description": "今天 2 个会"}, {"label": "回邮件", "description": "3 封待回"},
                {"label": "看未读消息", "description": "飞书 4 条"}, {"label": "都不用"}]},
            {"question": "整理完发给谁？", "header": "发送", "multiSelect": True, "options": [
                {"label": "组里"}, {"label": "老板"}, {"label": "只给我"}]}]},
        "The user answered:\n- 先处理哪项？ → 看未读消息\n- 整理完发给谁？ → 组里, 只给我\n", 2) + [
        it("assistant", "text", 2, text="好，先看未读消息，整理好发到组里，也给你留一份。"),
        it("user", "text", 1, text="再问一次，这次我不回答")] + tool(
        "mcp__jarvis__ask_user", {"questions": [{"question": "要把明早的会挪到下午吗？", "header": "日程", "options": [
            {"label": "挪"}, {"label": "不挪"}]}]},
        "The user did not answer (dismissed or timed out). Don't go ahead with what you asked about; say what is waiting for them.", 1) + [
        it("assistant", "text", 1, text="你没有回答，明早的会先不动，等你决定。")]


# MOCK_SUGGESTION=1: the idle review session has Claude's suggested next message (grey in its input box).
if os.environ.get("MOCK_SUGGESTION"):
    for s in SESSIONS:
        if s["session_id"] == REVIEW:
            s["suggestion"] = "把命名问题修完再跑一遍测试，然后推到 review/naming"


# MOCK_BIG=1: a Codex session whose last exchange ran 650 commands (a kilobyte of output each) with 110 notes and a few
# progress replies between them — 1400 rows that the chat folds into one work line. Pages fold that work for apps that
# ask (fold_work, like the hub; fold_work() below is transcript.FoldWork), a fold opens with from_seq / through_seq, and
# /mock/served records what each items batch of it weighed (LongSessionTests).
BIG = "a1f3c2d4-0000-4000-8000-000000000008"
SERVED = []
if os.environ.get("MOCK_BIG") == "1":
    SESSIONS.append(sess("server", BIG, "整理构建脚本", "/home/me/code/shop-api", "done", "idle", "shop-api", 1, "build", 2, 30,
                         "构建脚本整理完了：650 个步骤都过了一遍。", agent="codex", seen_at=ago(minutes=20)))
    _out = "".join("step output line %d\n" % k for k in range(50))  # ~1 KB
    _big = [it("user", "text", 200, text="先看看构建为什么慢"), it("assistant", "text", 190, text="慢在依赖下载，已经加了缓存。"),
            it("user", "text", 100, text="把构建脚本都整理一遍")]
    for _n in range(650):
        _m = 100 - _n * 70 / 650
        if _n % 6 == 0 and _n // 6 < 110:
            _big.append(it("assistant", "thinking", _m, text="先看第 %d 步要不要保留。" % _n))
        if _n and _n % 160 == 0:
            _big.append(it("assistant", "text", _m, text="已经整理到第 %d 步。" % _n))
        _big += tool("Bash", {"command": "make step-%d" % _n}, _out, _m)
    _big.append(it("assistant", "text", 30, text="构建脚本整理完了：650 个步骤都过了一遍。"))
    ITEMS[BIG] = _big


# MOCK_TASKS=1: a session whose agent works with background tasks (docs/protocol.md TaskNote): a heredoc written in
# the background (no description: its notice used to be the whole heredoc, centered), a test run that fails, a Monitor
# reporting two events between two commands, then ending (BackgroundNoticeTests).
TASKS = "a1f3c2d4-0000-4000-8000-000000000009"
if os.environ.get("MOCK_TASKS") == "1":
    SESSIONS.append(sess("macbook", TASKS, "整理发布说明", "/Users/me/code/weather", "done", "unread", "weather", 1, "release", 4, 3,
                         "发布说明写好了，测试有一项没过，已经记下来。"))

    def note(ts_min, kind, status, title, task_id, tool=None, code=None, out=None, detail=None, text=""):
        t = {"kind": kind, "status": status, "title": title, "task_id": task_id}
        if tool: t["tool_use_id"] = tool
        if code is not None: t["exit_code"] = code
        if out: t["output_file"] = out
        if detail: t["detail"] = detail
        return it("system", "notice", ts_min, text=text, task=t)
    _brief = "cat > brief.md <<'EOF'\n# 发布说明\n\n## 新功能\n- 主屏幕小组件支持按小时刷新\n- 降雨概率改成百分比\n\n## 修复\n- 夜间模式下图标看不清\nEOF"
    _w = [it("user", "text", 20, text="写一下这版的发布说明，顺便把测试跑一遍，CI 有结果告诉我")]
    _w += tool("Bash", {"command": _brief, "run_in_background": True},
               "Command running in background with ID: bk1brief. Output is being written to: /tmp/claude/bk1brief.output", 19)
    _brief_call = _w[-2]["tool_use_id"]
    _w += tool("Bash", {"command": "xcodebuild test -scheme Weather", "description": "跑单元测试", "run_in_background": True},
               "Command running in background with ID: bk2tests. Output is being written to: /tmp/claude/bk2tests.output", 18)
    _test_call = _w[-2]["tool_use_id"]
    _w += tool("Monitor", {"command": "gh run watch --exit-status", "description": "等 CI 跑完", "timeout_ms": 600000},
               "Monitor started (task mo3ci, timeout 600000ms). You will be notified on each event.", 17)
    _w.append(note(16, "shell", "completed", "cat > brief.md <<'EOF'", "bk1brief", _brief_call, 0, "/tmp/claude/bk1brief.output",
                   _brief, "后台命令完成 · cat > brief.md <<'EOF'"))
    _w += tool("Read", {"file_path": "/Users/me/code/weather/brief.md"}, "# 发布说明", 15)
    _w.append(note(14, "monitor", "event", "等 CI 跑完", "mo3ci", detail="build: 3/5 jobs passed\nlint ok, unit tests running",
                   text="Monitor 事件 · build: 3/5 jobs passed"))
    _w += tool("Bash", {"command": "git log --oneline -5"}, "a1b2c3d release notes", 13)
    _w.append(note(12, "monitor", "event", "等 CI 跑完", "mo3ci", detail="build: 5/5 jobs passed", text="Monitor 事件 · build: 5/5 jobs passed"))
    _w.append(note(11, "shell", "failed", "跑单元测试", "bk2tests", _test_call, 1, "/tmp/claude/bk2tests.output",
                   text="后台命令失败（退出码 1） · xcodebuild test -scheme Weather"))
    _w.append(note(10, "monitor", "ended", "等 CI 跑完", "mo3ci",
                   detail="build: 5/5 jobs passed", text="Monitor 结束 · 等 CI 跑完"))
    _w.append(it("assistant", "text", 9, text="发布说明写好了（brief.md），CI 全绿；本地单元测试有一项没过，已经记下来。"))
    # A local command's output (/context): a long notice that is not a task.
    _w.append(it("system", "notice", 8, text="Context Usage\nclaude-opus · 48k/200k tokens (24%)\nSystem prompt: 3.1k\nSystem tools: 12.4k\n"
                                              "Messages: 30.2k\nFree space: 152k (76%)\nAutocompact buffer: 22.5k"))
    ITEMS[TASKS] = _w


# MOCK_WAKES=1: a session whose answer started three background tasks; each woke the agent when it ended (wake notices),
# and it worked a little and answered each (the 3 个后台任务完成 drawer).
WAKES = "a1f3c2d4-0000-4000-8000-00000000000b"
if os.environ.get("MOCK_WAKES") == "1":
    SESSIONS.append(sess("macbook", WAKES, "发版前检查", "/Users/me/code/weather", "done", "unread", "weather", 1, "check", 6, 2,
                         "lint 有两处要改，已经改好提交了。"))

    def wake(ts_min, status, title, task_id, text):
        return it("system", "notice", ts_min, text=text, wake=True,
                  task={"kind": "shell", "status": status, "title": title, "task_id": task_id})
    _k = [it("user", "text", 40, text="发版前把测试、构建、lint 都在后台跑一下，好了告诉我")]
    _k += tool("Bash", {"command": "xcodebuild test", "description": "跑测试", "run_in_background": True},
               "Command running in background with ID: bkt. Output is being written to: /tmp/claude/bkt.output", 39)
    _k += tool("Bash", {"command": "xcodebuild build", "description": "构建", "run_in_background": True},
               "Command running in background with ID: bkb. Output is being written to: /tmp/claude/bkb.output", 39)
    _k += tool("Bash", {"command": "swiftlint", "description": "lint", "run_in_background": True},
               "Command running in background with ID: bkl. Output is being written to: /tmp/claude/bkl.output", 39)
    _k.append(it("assistant", "text", 38, text="三项都在后台跑了，结束了我逐个告诉你。"))
    _k.append(wake(30, "completed", "跑测试", "bkt", "后台命令完成 · 跑测试"))
    _k.append(it("assistant", "thinking", 30, text="看一下测试输出有没有警告。"))
    _k += tool("Read", {"file_path": "/tmp/claude/bkt.output"}, "Test Suite 'All tests' passed", 29)
    _k.append(it("assistant", "text", 29, text="测试全过了，128 个。"))
    _k.append(wake(20, "completed", "构建", "bkb", "后台命令完成 · 构建"))
    _k += tool("Bash", {"command": "ls build/"}, "Weather.app", 19)
    _k.append(it("assistant", "text", 19, text="构建也好了，产物在 build/Weather.app。"))
    _k.append(wake(10, "failed", "lint", "bkl", "后台命令失败（退出码 2） · lint"))
    _k += tool("Read", {"file_path": "/tmp/claude/bkl.output"}, "2 violations", 9)
    _k += tool("Edit", {"file_path": "/Users/me/code/weather/Widget.swift", "old_string": "let x = 1", "new_string": "let count = 1"}, "ok", 8)
    _k += tool("Bash", {"command": "git commit -am 'lint'"}, "[main 1a2b3c] lint", 7)
    _k.append(it("assistant", "text", 6, text="lint 有两处要改，已经改好提交了。"))
    ITEMS[WAKES] = _k


# MOCK_CHAT_LINES=1: a chat that shows the rest of the app's display logic (ChatLines) on one page: a finished exchange
# of two messages (one typed while it worked) drawn as one, a message another Claude session sent, a /loop wakeup, two
# subagents (one done, one still running in the background: their transcripts are "<session>@<agent>"), an
# interrupted exchange, then a recap; the session has a /loop and a background task too.
LINES = "a1f3c2d4-0000-4000-8000-0000000c1e01"
if os.environ.get("MOCK_CHAT_LINES") == "1":
    _l = [it("user", "text", 90, text="把首页的图片都换成懒加载")]
    _l += tool("Grep", {"pattern": "<img", "path": "src/pages"}, "src/pages/Home.tsx:12\nsrc/pages/Home.tsx:40", 89)
    _l.append(it("user", "text", 88, text="顺便把占位图也换成骨架屏", queued=True))
    _l += tool("Edit", {"file_path": "/Users/me/code/shop-web/src/pages/Home.tsx", "old_string": "<img src={src} />",
                        "new_string": "<img src={src} loading=\"lazy\" />"}, "ok", 87)
    _l.append(it("assistant", "text", 87, text="图片改成懒加载了，接着做骨架屏。"))
    _l += tool("Write", {"file_path": "/Users/me/code/shop-web/src/ui/Skeleton.tsx", "content": "export function Skeleton() {\n  return <div className=\"skeleton\" />;\n}"}, "ok", 86)
    _l.append(it("assistant", "text", 85, text="两件都做好了：首页 12 张图都是懒加载，加载前显示骨架屏。"))
    _l.append(it("user", "text", 70, text="发版分支已经切好了，可以开始回归。", **{"from": "release-bot"}))
    _l.append(it("assistant", "text", 69, text="收到，开始跑回归。"))
    # An agent-teams teammate's status note, as the hub hands it over: its JSON (summary, report) turned into Markdown.
    _l.append(it("user", "text", 65, text="**[to reviewer] web branch rebased onto master; mock file matches**\n\n"
                 "The web branch is now rebased onto master, the same base the iOS branch used. The mock file matches "
                 "the iOS copy byte for byte again.\n\n- **Why the rebase:** master changed the mock file after the "
                 "earlier base.\n- **Checks:** `npm test` and `npm run build` pass.", **{"from": "worker-1"}))
    _l.append(it("user", "text", 60, text="/loop 每 30 分钟检查 CI，红了就修"))
    _l += tool("Bash", {"command": "gh run list --limit 3", "description": "看 CI"}, "completed  success  main", 60)
    _l.append(it("assistant", "text", 59, text="CI 是绿的，30 分钟后再看。"))
    _l.append(it("user", "text", 40, text="全量回归拆给两个子 Agent 并行跑"))
    _l += tool("Agent", {"description": "回归：结算流程", "subagent_type": "general-purpose", "prompt": "跑结算流程的回归用例，失败的列出来"},
               "结算流程 42 个用例全部通过。\nagentId: sa1checkout (use SendMessage with to: 'sa1checkout' to continue this agent)", 38)
    _sa1 = _l[-2]["tool_use_id"]
    _l += tool("Agent", {"description": "回归：搜索和筛选", "subagent_type": "general-purpose", "prompt": "跑搜索和筛选的回归用例", "run_in_background": True},
               "Async agent launched successfully.\nagentId: sa2search (This is an internal ID for your use)", 37)
    _sa2 = _l[-2]["tool_use_id"]
    _l.append(it("assistant", "text", 36, text="结算流程的回归全过了；搜索和筛选的那个还在后台跑，结束了告诉你。"))
    _l.append(it("user", "text", 20, text="先把首页的埋点也补上"))
    _l += tool("Read", {"file_path": "/Users/me/code/shop-web/src/pages/Home.tsx"}, "export function Home() {}", 19)
    _l.append(it("system", "notice", 19, text="已中断"))
    _l.append(it("system", "recap", 5, text="首页的懒加载和骨架屏做完了；结算流程回归全过，搜索和筛选的回归还在后台子 Agent 里跑。埋点改到一半被中断，还没动代码。"))
    ITEMS[LINES] = _l
    ITEMS[LINES + "@sa1checkout"] = (
        [it("user", "text", 38, text="跑结算流程的回归用例，失败的列出来")]
        + tool("Bash", {"command": "npm run test:e2e -- checkout", "description": "跑结算流程的用例"}, "42 passed (1.8m)", 38)
        + [it("assistant", "text", 38, text="结算流程 42 个用例全部通过。")])
    ITEMS[LINES + "@sa2search"] = (
        [it("user", "text", 37, text="跑搜索和筛选的回归用例")]
        + tool("Bash", {"command": "npm run test:e2e -- search", "description": "跑搜索的用例"}, "31 passed, 2 failed", 30)
        + [it("assistant", "thinking", 29, text="两个失败都在价格筛选，看一下是不是数据的问题。")]
        + tool("Read", {"file_path": "/Users/me/code/shop-web/e2e/search.spec.ts"}, "test('price filter', …)", 28))
    # the search one launched one of its own, which forked itself once (they show nested in 全部子 Agent, web and iOS)
    ITEMS[LINES + "@sa3price"] = (
        [it("user", "text", 27, text="查价格筛选的测试数据")]
        + [it("assistant", "text", 26, text="测试数据里有两件商品没有价格，筛选把它们排除了。")])
    ITEMS[LINES + "@sa4fork"] = (
        [it("user", "text", 26, text="核对没有价格的商品")]
        + [it("assistant", "text", 25, text="两件商品是下架的旧数据。")])
    SESSIONS.append(sess("macbook", LINES, "首页性能和回归", "/Users/me/code/shop-web", "done", "unread", "shop-web", 15, "perf", 1, 5,
                         "首页的懒加载和骨架屏做完了。",
                         loop={"kind": "wakeup", "prompt": "/loop 每 30 分钟检查 CI，红了就修", "interval_seconds": 1800,
                               "reason": "等下一轮 CI", "next_at": (datetime.now(timezone.utc) + timedelta(minutes=12)).isoformat().replace("+00:00", "Z")},
                         background=[{"id": "bkshot", "kind": "shell", "description": "跑首页截图对比", "command": "npm run test:visual -- home",
                                      "output_file": "/tmp/claude/bkshot.output", "started_at": ago(minutes=3)}],
                         subagents=[{"id": "sa1checkout", "session_id": LINES + "@sa1checkout", "type": "general-purpose",
                                     "description": "回归：结算流程", "tool_use_id": _sa1, "running": False, "started_at": ago(minutes=38),
                                     "last_text": "结算流程 42 个用例全部通过。"},
                                    {"id": "sa2search", "session_id": LINES + "@sa2search", "type": "general-purpose",
                                     "description": "回归：搜索和筛选", "tool_use_id": _sa2, "running": True, "background": True,
                                     "started_at": ago(minutes=37)},
                                    {"id": "sa3price", "session_id": LINES + "@sa3price", "type": "Explore", "parent_id": "sa2search",
                                     "description": "查价格筛选的测试数据", "running": False, "started_at": ago(minutes=27)},
                                    {"id": "sa4fork", "session_id": LINES + "@sa4fork", "type": "fork", "fork": True, "parent_id": "sa3price",
                                     "description": "核对没有价格的商品", "running": False, "started_at": ago(minutes=26)}]))


# MOCK_API_ERRORS=1: model API errors as Claude Code writes them when it gives up. The home conversation ends with the
# same 502 three times (the user said 继续 twice in between); an idle Agent's last answer is a login error. The texts
# follow real ones with every id, host and region replaced.
# MOCK_CARDS=1: the main conversation ends with a health answer drawn as cards (#886, ```persona-card): a stacked bar
# with a rest, a stat with a note, a line and bars, and a block the app cannot read (stays a code block).
if os.environ.get("MOCK_CARDS") == "1":
    _card = lambda d: "```persona-card\n" + json.dumps(d, ensure_ascii=False) + "\n```"
    _days = ["10/28", "10/29", "10/30", "10/31", "11/1", "11/2", "11/3"]
    ITEMS[ASK1] = ITEMS[ASK1] + [
        it("user", "text", 2, text="大致给我分配一下午餐和晚餐的热量"),
        it("assistant", "text", 1, text="\n\n".join([
            "按今天的情况，**午餐 900 kcal 左右，晚餐 750 kcal 左右**；上午已经吃了约 555 kcal。",
            _card({"type": "stacked_bar", "subtitle": "推荐全天摄入", "total": {"value": 2250, "unit": "kcal"},
                   "segments": [{"label": "早餐", "value": 555, "note": "已吃"}, {"label": "午餐", "value": 900},
                                {"label": "晚餐", "value": 750}], "rest": {"label": "弹性空间", "value": 45}}),
            "今天走得比昨天多：",
            _card({"type": "stat", "title": "今天步数", "value": 8432, "unit": "步", "note": "截至 18:53 · 昨天全天 7,520"}),
            _card({"type": "line", "title": "近 7 天睡眠", "unit": "小时", "note": "平均 7.0 小时",
                   "points": [{"label": d, "value": v} for d, v in zip(_days, [6.5, 7.2, 5.8, 7.9, 6.1, 8.4, 7.0])]}),
            _card({"type": "bar", "title": "近 7 天活动能量", "unit": "千卡",
                   "points": [{"label": d, "value": v} for d, v in zip(_days, [420, 380, 510, 460, 120, 530, 272])]}),
            _card({"type": "pie", "segments": [{"label": "a", "value": 1}]}),
        ])),
    ]
if os.environ.get("MOCK_BOTMUX"):
    ITEMS[BOTMUX_BLOCKED] = [it("user", "text", 5, text="把周报导出改成按部门分 sheet")] + [
        it("assistant", "text", 3, text="导出脚本改好了，正在跑全量。")]
if os.environ.get("MOCK_API_ERRORS") == "1":
    _gpu = ("API Error: 502 upstream stream error: rpc error: code = 13 desc = Req 202610302115A1B2C3D4E5F6 "
            "Session 1ebd0000:7e470000 streamingcall loadbalance failed (target=default, roles=ROLE_DECODE,ROLE_PREFILL): "
            "no available GPU pod [biz error]. This is a server-side issue, usually temporary — try again in a moment. "
            "If it persists, check your inference gateway (gateway.example.com).")
    ITEMS[ASK1] = ITEMS[ASK1] + [
        it("user", "text", 2, text="帮我看看今天下午的会要准备什么"),
        it("assistant", "text", 2, text=_gpu),
        it("user", "text", 1, text="继续"),
        it("assistant", "text", 1, text=_gpu),
        it("user", "text", 1, text="继续"),
        it("assistant", "text", 1, text=_gpu),
    ]
    ITEMS[REVIEW] = ITEMS.get(REVIEW, []) + [
        it("user", "text", 1, text="接着把命名改完"),
        it("assistant", "text", 1, text="API Error: 401 {\"type\":\"error\",\"error\":{\"type\":\"authentication_error\","
           "\"message\":\"OAuth token has expired. Please obtain a new token or refresh your existing token.\"},"
           "\"request_id\":\"req_011CUdExampleExample01\"} · Please run /login"),
    ]

# MOCK_CHAT_CONTENT=1: what a conversation draws beyond plain text (docs/android.md「对话内容」). A 「看图、文件和计划」
# session on the MacBook: photos sent from the phone (<attached_images>, one of them gone), file paths in the messages,
# a photo-only message, a plan / a question / a sub-agent, and a reply the hub cut (看全文 loads it). The /orders Codex
# session gets two file changes (a patch and a new file), so its live work line shows them; a Jarvis conversation gets a
# photo too. The photos are files of the MOCK_FILES tree (served without MOCK_FILES as well); the server's one only
# without MOCK_FILES (its fallback reads the MacBook).
CONTENT = "a1f3c2d4-0000-4000-8000-00000000000e"
if os.environ.get("MOCK_CHAT_CONTENT") == "1":
    SESSIONS.append(sess("macbook", CONTENT, "看图、文件和计划", "/Users/me/code/weather", "done", "unread", "weather", 1,
                         "content", 4, 25, "测试补好了，深色模式的快照都过了。"))
    _cut_whole = "## 快照测试补好了\n\n" + "\n".join(
        "- 第 %d 个快照：%s，深色和浅色各一张，对比度都在 4.5:1 以上。" % (k + 1, c)
        for k, c in enumerate(["上海 · 晴", "北京 · 小雨", "Tokyo · 多云", "Lisbon · 大风", "Reykjavík · 雪", "Nairobi · 雷阵雨"] * 60))
    _cut = it("assistant", "text", 25, text=_cut_whole.encode()[:6000].decode("utf-8", "ignore").rsplit("\n", 1)[0]
              + "\n…（已截断，共 %d 字节）" % len(_cut_whole.encode()), full_size=len(_cut_whole.encode()))
    FULL[_cut["id"]] = {k: v for k, v in _cut.items() if k != "full_size"} | {"text": _cut_whole}
    ITEMS[CONTENT] = (
        [it("user", "text", 50, text="看看这两张截图，深色模式下温度的对比度不够 [Image #1] [Image #2]\n\n<attached_images>\n"
                                     "/Users/me/code/weather/docs/icon.png\n/Users/me/Pictures/gone.png\n</attached_images>")]
        + tool("Read", {"file_path": "/Users/me/code/weather/WeatherWidget/WidgetView.swift"}, "import SwiftUI\nimport WidgetKit\n", 49)
        + [it("assistant", "text", 48, text="对比度的问题出在 `WeatherWidget/WidgetView.swift`：温度用的是 `.secondary`，深色背景上只有 "
                                            "3.1:1。我改成了 `.primary`，顺手在 README.md 里写了一句。截图里的图标是 ~/code/weather/docs/icon.png。"),
           it("user", "text", 40, text="<attached_images>\n/Users/me/code/weather/docs/icon.png\n</attached_images>"),
           it("assistant", "text", 39, text="收到，这是小组件的图标，深色和浅色下都清楚。"),
           it("user", "text", 30, text="先出个计划，再把快照测试补上")]
        + tool("ExitPlanMode", {"plan": "## 补快照测试\n\n1. 给 `WidgetView` 加深色和浅色两套快照\n2. 六个城市各一张，覆盖晴、雨、雪\n"
                                        "3. 对比度低于 4.5:1 的直接让测试失败\n\n改动只在 `WeatherWidgetTests` 里，不动小组件本身。"},
               "User has approved your plan.", 29)
        + tool("AskUserQuestion", {"questions": [{"question": "快照测试放在哪个 target？", "header": "Target", "multiSelect": False,
                                                  "options": [{"label": "WeatherWidgetTests (Recommended)", "description": "和小组件放在一起"},
                                                              {"label": "新建 SnapshotTests", "description": "单独的 target，跑得更快"}]}]},
               "User answered: WeatherWidgetTests", 28)
        + tool("Task", {"description": "补齐深色模式的快照测试", "subagent_type": "general-purpose",
                        "prompt": "在 WeatherWidgetTests 里给 WidgetView 补快照测试：\n1. 深色、浅色各一套\n2. 六个城市：上海、北京、Tokyo、"
                                  "Lisbon、Reykjavík、Nairobi\n3. 每张图检查温度文字和背景的对比度，低于 4.5:1 就失败\n4. 跑一遍 "
                                  "xcodebuild test，把结果和失败的截图路径告诉我\n5. 不要改 WeatherWidget 目录里的代码\n6. 新文件放在 "
                                  "WeatherWidgetTests/Snapshots/ 下面\n7. 命名用 城市-深浅色.png\n8. 跑完把多出来的临时文件删掉\n9. 最后汇报"},
               "已加 12 个快照测试，全部通过。", 27)
        + [_cut]
    )
    # The cut reply was made first (FULL needs its id); the hub numbers a transcript in order, so the last item has the largest seq.
    for _i, _x in enumerate(ITEMS[CONTENT]): _x["seq"] = ITEMS[CONTENT][0]["seq"] + _i
    _patch = ("@@ -40,9 +40,11 @@ func (s *Store) List(ctx context.Context, userID int64, page int) ([]Order, error) {\n"
              " \trows, err := s.db.QueryContext(ctx, `\n"
              "-\t\tSELECT id, total, created_at FROM orders WHERE user_id = $1\n"
              "-\t\tORDER BY created_at DESC LIMIT 20 OFFSET $2`, userID, page*20)\n"
              "+\t\tSELECT o.id, o.total, o.created_at, COUNT(i.id)\n"
              "+\t\tFROM orders o LEFT JOIN order_items i ON i.order_id = o.id\n"
              "+\t\tWHERE o.user_id = $1 GROUP BY o.id\n"
              "+\t\tORDER BY o.created_at DESC LIMIT 20 OFFSET $2`, userID, page*20)\n"
              " \tif err != nil {\n"
              " \t\treturn nil, err\n"
              " \t}\n"
              "\\ No newline at end of file")
    _migration = "CREATE INDEX CONCURRENTLY orders_user_created\n    ON orders (user_id, created_at DESC);\n"
    _changes = (tool("Edit", {"file_path": "/home/me/code/shop-api/internal/orders/list.go", "diff": _patch, "change": "update"},
                     "update /home/me/code/shop-api/internal/orders/list.go", 3)
                + tool("Edit", {"file_path": "/home/me/code/shop-api/migrations/0042_orders_index.sql", "diff": _migration, "change": "add"},
                       "add /home/me/code/shop-api/migrations/0042_orders_index.sql", 2))
    ITEMS[ORDERS] = ITEMS[ORDERS][:-1] + _changes + ITEMS[ORDERS][-1:]
    for _i, _x in enumerate(ITEMS[ORDERS]): _x["seq"] = ITEMS[ORDERS][0]["seq"] + _i
    ITEMS[ASK3] = ITEMS[ASK3] + [
        it("user", "text", 60 * 27, text="这家店怎么样？\n\n<attached_images>\n/home/me/code/weather/docs/icon.png\n</attached_images>"),
        it("assistant", "text", 60 * 27 - 1, text="看起来是一家小馆子，周五晚上要提前订位。"),
    ]

# MOCK_LONG_HISTORY=1: the weather chat with fifteen earlier exchanges in front, so its work line and thought sit in
# the middle of a long chat and the list can scroll both ways around them (opening and closing them in place).
if os.environ.get("MOCK_LONG_HISTORY") == "1":
    _hist = []
    for _k in range(15):
        _hist.append(it("user", "text", 600 - _k * 30, text="第 %d 个问题：顺便看一下这一块的写法有没有问题？" % (_k + 1)))
        _hist.append(it("assistant", "text", 599 - _k * 30, text="看过了，第 %d 块没有问题。命名可以再统一一点，"
                                                            "测试也覆盖到了主要的分支，我顺手把两处重复的判断合并了。" % (_k + 1)))
    _all = _hist + ITEMS[WIDGET]
    for _i, _d in enumerate(_all):  # transcript order: the history first
        _d["seq"] = _i + 1
    ITEMS[WIDGET] = _all

# MOCK_DRAWER=1: the main conversation ends with a reply whose code block is much wider than the phone, for the sidebar's
# drag (DrawerSwipeTests: a drag on the code block scrolls it, a drag anywhere else opens the sidebar).
if os.environ.get("MOCK_DRAWER") == "1":
    ITEMS[ASK1] = ITEMS[ASK1] + [
        it("user", "text", 2, text="给我一条命令，把今天的照片按拍摄时间改名"),
        it("assistant", "text", 1, text=(
            "在照片目录里跑这一条：\n\n```sh\n"
            "exiftool '-FileName<DateTimeOriginal' -d '%Y-%m-%d %H.%M.%S%%-c.%%e' -ext jpg -ext heic -if '$DateTimeOriginal ge \"$(date +%Y:%m:%d)\"' .\n"
            "```\n\n同一秒拍的会自动加上 -1、-2。")),
    ]

# MOCK_TITLES=1: the assistant's conversations have the hub's titles (docs/assistant.md「对话标题」), one with a topic
# too long for a narrow drawer; 重命名 is recorded at /mock/renamed (AssistantTitlesTests).
RENAMED = []
if os.environ.get("MOCK_TITLES") == "1":
    for s, title in zip(ASSISTANT[1:], ("1029 | 定时 | 早报", "1031 | 功能 | 约周五和韩梅梅吃饭", "1028 | 研究 | 这个季度读书笔记的主题和书单整理")):
        s["title"] = title

# MOCK_LONG_ASSISTANT=1: the Jarvis tab's main conversation is a long one, like the one a user keeps for weeks: sixty
# exchanges, each with a few tool calls and a long Markdown reply (headings, lists, a table, a code block), for measuring
# the Jarvis page's frames (docs/testing.md「卡顿测量」).
if os.environ.get("MOCK_LONG_ASSISTANT") == "1":
    _long = []
    for _n in range(60):
        _m = 60 * 24 * 3 - _n * 70
        _long.append(it("user", "text", _m + 2, text="第 %d 件事：帮我看看 weather 项目第 %d 个 PR 的改动，顺便查一下今天的日程。" % (_n + 1, _n + 1)))
        _long.append(it("assistant", "thinking", _m + 2, text="先看 PR 的改动，再查日历。"))
        _long += tool("mcp__jarvis__agents_list", {}, "6 个 Agent：2 个需要你，2 个工作中", _m + 1)
        _long += tool("Bash", {"command": "gh pr diff %d --repo me/weather | head -200" % (_n + 1)}, "".join("+ line %d\n" % k for k in range(40)), _m + 1)
        _long += tool("mcp__jarvis__phone_calendar_events", {}, "今天 2 个日程", _m + 1)
        _long.append(it("assistant", "text", _m, text=f"""## PR #{_n + 1} 看完了

改动集中在网络层，**整体没问题**，有三处建议：

1. `WeatherClient.fetch` 的重试没有上限，断网时会一直重试，建议最多 3 次、指数退避。
2. 缓存的 key 只用了城市名，同名城市（比如两个「朝阳」）会串，建议加上经纬度。
3. 新加的 `ForecastView` 在深色模式下标题对比度不够，见 https://example.com/pr/{_n + 1}/files 。

| 文件 | 改动 | 结论 |
| --- | --- | --- |
| WeatherClient.swift | +120 / -30 | 要改重试 |
| Cache.swift | +40 / -8 | 要改 key |
| ForecastView.swift | +200 / -0 | 小问题 |

建议的写法：

```swift
for attempt in 0..<3 {{
    do {{ return try await session.data(for: request) }}
    catch {{ try await Task.sleep(for: .seconds(1 << attempt)) }}
}}
```

今天的日程：
- 14:00 设计评审（会议室 3）
- 16:30 和李雷 1:1

要我直接在 PR 上留评论吗？"""))
    ITEMS[ASK1] = _long + ITEMS[ASK1]
    for _x in ITEMS[ASK1]:  # seq goes up through the conversation
        _seq[0] += 1
        _x.update(seq=_seq[0], id=f"{uuid.UUID(int=_seq[0])}#0")

# MOCK_RICH=1: a reply with a link in Chinese prose (full-width brackets right after it), a three-column table whose
# last column is long Chinese text, and a seven-column table that cannot fit (RichReplyTests).
RICH = "a1f3c2d4-0000-4000-8000-00000000000a"
if os.environ.get("MOCK_RICH") == "1":
    SESSIONS.append(sess("macbook", RICH, "整理待拍板事项", "/Users/me/code/weather", "done", "unread", "weather", 1, "decide", 5, 2,
                         "三件事要你拍板。"))
    _rich = """对比页已经放好了（http://192.0.2.10:23140/），出来我转给你拍板。拍板后整块开发，预计两天。

| # | 事项 | 裁定 |
| --- | --- | --- |
| 1 | 小组件刷新频率 | 按小时刷新，夜间（0 点到 6 点）降到每三小时一次，省电优先，用户在设置里可以改回每小时 |
| 2 | 降雨概率格式 | 统一显示成百分比，低于 10% 的不显示，避免“1% 降雨”这种没有意义的提示占位置 |
| 3 | 图标 | 夜间模式换成描边版本 |

各城市的数据源（宽表，横着滑）：

| 城市 | 温度 | 湿度 | 风速 | 降雨 | 空气质量 | 数据来源 |
| --- | --- | --- | --- | --- | --- | --- |
| 北京 | 18℃ | 40% | 3 级 | 10% | 良 | 中国气象局开放平台 |
| 上海 | 21℃ | 65% | 2 级 | 30% | 优 | 中国气象局开放平台 |

参考：https://en.wikipedia.org/wiki/Weather_(disambiguation)。"""
    ITEMS[RICH] = [it("user", "text", 5, text="还有哪些要我拍板？"), it("assistant", "text", 2, text=_rich)]

# MOCK_PORTS=1: an agent running a dev server (docs/ports.md): its session lists the port, its reply links it (and a
# server it has stopped), and …/ports/{port}/connect forwards a WebSocket's bytes to a real page served here on
# another port (PortForwardTests). GET /mock/ports lists the connects.
LANDING = "a1f3c2d4-0000-4000-8000-00000000000d"
PORT_LOG = []
if os.environ.get("MOCK_PORTS") == "1":
    import socket
    from http.server import SimpleHTTPRequestHandler

    _page = """<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>天气 · 落地页</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><style>
:root{color-scheme:light dark;--bg:#f7f7fb;--fg:#15151a;--card:#fff;--muted:#6b6b76}
@media (prefers-color-scheme:dark){:root{--bg:#0f0f14;--fg:#f2f2f7;--card:#1c1c24;--muted:#9a9aa6}}
body{margin:0;font:17px -apple-system,system-ui;background:var(--bg);color:var(--fg)}
header{padding:56px 24px 24px}h1{font-size:34px;margin:0 0 8px}p{color:var(--muted);margin:0}
.card{margin:16px 24px;padding:20px;border-radius:16px;background:var(--card)}
.big{font-size:56px;font-weight:700}</style></head><body>
<header><h1 id="headline">明天有雨</h1><p>本地开发服务器 · 热更新已连接</p></header>
<div class="card"><div class="big">18℃</div><p>降雨概率 70%，记得带伞</p></div>
<div class="card"><p>这是 Agent 在电脑上起的页面，通过 hub 转发到手机。</p></div>
</body></html>"""

    class _Dev(BaseHTTPRequestHandler):
        def do_GET(self):
            b = _page.encode()
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

        def log_message(self, *a): pass

    _dev = ThreadingHTTPServer(("127.0.0.1", 0), _Dev)
    threading.Thread(target=_dev.serve_forever, daemon=True).start()
    DEV_PORT = _dev.server_address[1]
    _s = socket.socket(); _s.bind(("127.0.0.1", 0)); GONE_PORT = _s.getsockname()[1]; _s.close()
    SESSIONS.insert(0, sess("macbook", LANDING, "天气 App 的落地页", "/Users/me/code/weather-site", "idle", "unread", "weather", 1,
                            "site", 6, 1, "落地页起好了，在 :%d。" % DEV_PORT,
                            ports=[{"port": DEV_PORT, "addr": "127.0.0.1", "pid": 4242, "process": "node", "title": "天气 · 落地页"}]))
    ITEMS[LANDING] = [it("user", "text", 6, text="把落地页跑起来给我看看"),
                      it("assistant", "text", 1, text=(
                          "落地页起好了：http://localhost:%d/ ，改动会热更新。\n\n"
                          "之前那版预览（http://127.0.0.1:%d/preview）已经停掉了。" % (DEV_PORT, GONE_PORT)))]


def port_listening(port):
    import socket
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


# MOCK_LINKS=1: links in the Jarvis tab's main conversation and in an inbox item, to open in the link sheet
# (docs/android.md「链接」): a plain web page, a jarvis:// link that only navigates, and a javascript: link that is dropped.
if os.environ.get("MOCK_LINKS") == "1":
    ITEMS[ASK1] = ITEMS[ASK1] + [it("assistant", "text", 1, text=(
        "资料在 [示例页面](https://example.com/) 里；要看那个 Agent 就点 [这里](jarvis://session/macbook/" + RICH +
        ")。这个不会打开：[脚本](javascript:alert(1))。"))]
    INBOX.insert(0, {"id": "mail:links:1", "source": "mail", "kind": "mail", "account": "work", "account_name": "工作邮箱",
                     "title": "评审材料", "sender": "Lucy Wang", "preview": "材料在 https://example.org/ ，评审前看一下",
                     "count": 1, "started_at": ago(minutes=8), "updated_at": ago(minutes=8), "tier": "action",
                     "summary": "评审材料的链接：https://example.org/", "read": False})
    # A web page from a mail (the HTML mail about the talk) and from the knowledge base (天气 App's profile): both open
    # in the app, where picked text goes to Jarvis (交给 Jarvis).
    MAIL_MESSAGES[501]["html"] += '<p>议程放在 <a href="https://example.org/agenda">example.org/agenda</a>。</p>'
    KB_DETAIL[("projects", "weather-app")]["summary"] += "\n- **设计稿**：[小组件设计稿 v3](https://example.com/design/widgets)"


# MOCK_LINK_SCHEMES=1: a fresh reply in the first Agent conversation with a link of every kind the link sheet handles
# (docs/android.md「终端与链接」): a web page written a minute ago (preloaded), mailto: and tel: (asked first, then
# another app), a jarvis:// tab link (navigates), jarvis://pair (ignored in a conversation) and a javascript: link.
if os.environ.get("MOCK_LINK_SCHEMES") == "1":
    _first = SESSIONS[0]["session_id"]
    ITEMS[_first] = ITEMS.get(_first, []) + [it("assistant", "text", 1, text=(
        "设计稿在 https://example.com/widget 。有问题发邮件到 [me@example.com](mailto:me@example.com)，急事打 [10086](tel:10086)。"
        "收件箱里的那封看 [这里](jarvis://tab/inbox)；[重新配对](jarvis://pair?url=http://example.com&token=x) 和 [脚本](javascript:alert(1)) 都不会打开。"))]

PICTURE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff"}


def viewed_images(run, page):
    """transcript.ViewedImages: the pictures a run's calls looked at, in order and each once (Fold.images)."""
    uses = {x.get("tool_use_id"): x for x in page if x["kind"] == "tool_use"}
    carried = {x.get("tool_use_id") for x in run if x["kind"] == "image" and x.get("tool_use_id") and x.get("image")}
    done = {x.get("tool_use_id") for x in run if x["kind"] == "tool_result" and not x.get("is_error")}

    def said(use):
        name, inp = use.get("tool_name") or "", use.get("tool_input") if isinstance(use.get("tool_input"), dict) else {}
        base, mcp = (name.rsplit("__", 1)[-1], True) if name.startswith("mcp__") and name.count("__") >= 2 else (name, False)
        im = {"tool_use_id": use.get("tool_use_id"), "tool": name, "source": "tool"}
        if base == "Read" and not mcp: im.update(source="read", path=inp.get("file_path") or "")
        elif mcp and base.startswith("computer_"): im.update(source="screenshot", machine=inp.get("machine") or "")
        elif mcp and base.startswith("browser_"): im.update(source="browser", machine=inp.get("machine") or "")
        elif mcp: im["source"] = "mcp"
        return {k: v for k, v in im.items() if v != ""}

    def key(im):
        if im.get("path"): return "p:" + im["path"]
        if im.get("size") and im.get("width") and im.get("height"): return "s:%s:%d:%dx%d" % (im.get("mime"), im["size"], im["width"], im["height"])
        return "i:" + im.get("item_id", "")
    out, seen = [], set()
    for x in run:
        im = None
        if x["kind"] == "image" and x.get("tool_use_id") and x.get("image"):
            im = said(uses.get(x["tool_use_id"]) or {"tool_use_id": x["tool_use_id"]})
            img = x["image"]
            im.update(item_id=x["id"], tool_use_id=x["tool_use_id"], mime=img.get("mime"), size=img.get("size") or len(img.get("data") or "") * 3 // 4,
                      width=img.get("width") or 0, height=img.get("height") or 0)
        elif x["kind"] == "tool_use" and x.get("tool_use_id") not in carried and x.get("tool_use_id") in done:
            im = said(x)
            if os.path.splitext(im.get("path") or "")[1].lower() not in PICTURE_EXTS: im = None
        if im and key(im) not in seen:
            seen.add(key(im))
            out.append(im)
    return out


def fold_task_snapshots(items):
    """Capture successful TodoWrite snapshots used by the conversation fixtures."""
    uses = {x.get("tool_use_id"): x for x in items if x["kind"] == "tool_use"}
    snapshots = []
    for result in items:
        if result["kind"] != "tool_result" or result.get("is_error"):
            continue
        use = uses.get(result.get("tool_use_id"))
        if not use or use.get("tool_name") != "TodoWrite":
            continue
        try:
            output = json.loads(result.get("text") or "")
        except (ValueError, TypeError):
            output = None
        if isinstance(output, dict) and (output.get("success") is False or output.get("error") is not None):
            continue
        inp = use.get("tool_input")
        todos = inp.get("todos") if isinstance(inp, dict) else None
        if not isinstance(todos, list) or any(
                not isinstance(todo, dict) or not isinstance(todo.get("content"), str) or not todo["content"].strip()
                or todo.get("status") not in ("pending", "in_progress", "completed", "unknown") for todo in todos):
            continue
        entries = []
        for index, todo in enumerate(todos):
            entry = {"id": "todo:%d" % index, "subject": todo["content"], "status": todo["status"]}
            if isinstance(todo.get("activeForm"), str) and todo["activeForm"].strip():
                entry["description"] = todo["activeForm"]
            entries.append(entry)
        snapshots.append({"replace": "todo", "entries": entries, "source_item_id": use["id"],
                          "source_tool_use_id": use["tool_use_id"], "source_seq": use["seq"]})
    return snapshots


def fold_work(items):
    """transcript.FoldWork: each run of tool calls (with their results) and thoughts becomes one fold item."""
    uses = {x.get("tool_use_id") for x in items if x["kind"] == "tool_use"}
    results = {x.get("tool_use_id") for x in items if x["kind"] == "tool_result"}

    def inside(x):
        if x["kind"] == "thinking":
            return True
        t = x.get("tool_use_id")
        return x["kind"] in ("tool_use", "tool_result", "image") and t and t in uses and t in results
    out, i = [], 0
    while i < len(items):
        if not inside(items[i]):
            out.append(items[i]); i += 1; continue
        j = i
        while j < len(items) and inside(items[j]):
            j += 1
        run = items[i:j]
        if len(run) < 3 and sum(len(x.get("text") or "") + len(json.dumps(x.get("tool_input") or "")) for x in run) < 4096:
            out += run
        else:
            tasks, images = fold_task_snapshots(run), viewed_images(run, items)
            out.append({"id": "fold:" + run[0]["id"], "seq": run[0]["seq"], "ts": run[0]["ts"], "role": "assistant", "kind": "fold",
                        "fold": {"items": len(run), "tools": sum(x["kind"] == "tool_use" for x in run),
                                 "thoughts": sum(x["kind"] == "thinking" and bool((x.get("text") or "").strip()) for x in run),
                                 "until": run[-1]["ts"], "through_seq": run[-1]["seq"], "through_id": run[-1]["id"],
                                 **({"tasks": tasks} if tasks else {}), **({"images": images} if images else {})}})
        i = j
    return out


def served(sid, via, payload):
    if sid == BIG:
        SERVED.append({"via": via, "items": len(payload["items"]), "bytes": len(json.dumps(payload, ensure_ascii=False).encode())})


def all_sessions():
    return [decorated_session(s) for s in (SESSIONS + ASSISTANT)]


def find_items(sid):
    items = ITEMS.get(sid, [])
    if GAP and sid == SESSIONS[0]["session_id"] and not GAP_STATE["grown"]:
        return items[:-6]  # what the transcript held before the lines whose push gets lost
    return items


# Every items batch says where it sits in the transcript (docs/protocol.md): one history per session here, to_seq the
# last seq, from_seq for batches that continue from a seq.
HISTORY = "mock-1"
# MOCK_GAP=1: the first conversation's subscribe backlog leaves out its last items, then a live push brings only the
# final two, as if a batch in between had been lost; the app should notice the hole and fetch it (after_seq).
PHOTO = "a1f3c2d4-0000-4000-8000-00000000000c"
if os.environ.get("MOCK_PHOTO") == "1":  # a screenshot in the chat, to save to the photo library (PhotoSaveTests)
    import struct, zlib

    def _png(w, h, rgb):
        def chunk(t, d):
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
        raw = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))

    SESSIONS.append(sess("macbook", PHOTO, "看看这张截图", "/Users/me/code/weather", "done", "read", "weather", 1, "shot", 6, 3,
                         "截图里的布局没问题。"))
    _shot = {"mime": "image/png", "data": base64.b64encode(_png(64, 48, (52, 120, 246))).decode(), "width": 64, "height": 48}
    ITEMS[PHOTO] = [it("user", "text", 4, text="看看这张截图"), it("user", "image", 4, image=_shot),
                    it("assistant", "text", 3, text="截图里的布局没问题。")]


GAP = os.environ.get("MOCK_GAP") == "1"

# ---------- files (docs/ios.md「文件查看器」) ----------
# MOCK_FILES=1: a made-up checkout of the weather app under /Users/me/code/weather that GET …/file and …/stat answer
# from, with big files for timing the viewer (a 3 MB JSON, a 20 000-line Go file, a 5 000-line README, a 5 MB log),
# one small file per language for screenshots, and a last message in the widget conversation that names some of them
# and two that are not there (another machine's path, a deleted file).
FILES = {}
FILE_PAGE = 2 << 20
ROOT_MEDIA = "/Users/me/code/weather/media/"


def stations_csv():
    """A table for the sheet viewer (#1310): 3 000 readings, quoted fields with commas and newlines, Chinese text."""
    import random
    r = random.Random(11)
    cities = ["上海", "北京", "Tokyo", "Lisbon", "Reykjavík", "São Paulo", "Nairobi", "Seattle"]
    lines = ["id,station,city,date,temp_c,rain_mm,wind_kmh,status,note"]
    for i in range(3000):
        note = r.choice(["", "", "", "传感器重启后数据回补", '"晴, 有薄雾"', '风速计偏高，\n已复核'])
        if note and not note.startswith('"'):
            note = '"' + note.replace("\n", "\n") + '"'
        lines.append("%04d,ST-%03d,%s,2026-10-%02d,%.1f,%.2f,%.1f,%s,%s" % (
            i + 1, i % 120, cities[i % len(cities)], 1 + i % 28, r.uniform(-8, 34), r.uniform(0, 12), r.uniform(0, 40),
            r.choice(["正常", "正常", "正常", "延迟", "离线"]), note))
    return "\n".join(lines) + "\n"


def quarterly_xlsx():
    """A small workbook for the sheet viewer (#1310), written by hand (SpreadsheetML in a zip): three sheets, a merged
    title, set column widths, number and percent formats."""
    import io, zipfile
    from xml.sax.saxutils import escape

    def col(c):
        s = ""
        c += 1
        while c:
            c, m = divmod(c - 1, 26)
            s = chr(65 + m) + s
        return s

    def sheet_xml(rows, merges=(), widths=(), styles=None):
        out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">']
        if widths:
            out.append("<cols>" + "".join('<col min="%d" max="%d" width="%s" customWidth="1"/>' % (i + 1, i + 1, w) for i, w in enumerate(widths)) + "</cols>")
        out.append("<sheetData>")
        for r, row in enumerate(rows):
            out.append('<row r="%d">' % (r + 1))
            for c, v in enumerate(row):
                ref = "%s%d" % (col(c), r + 1)
                st = (styles or {}).get(c, 0) if r > 1 and not isinstance(v, str) else 0
                if v is None:
                    continue
                if isinstance(v, str):
                    out.append('<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (ref, escape(v)))
                else:
                    out.append('<c r="%s" s="%d"><v>%s</v></c>' % (ref, st, v))
            out.append("</row>")
        out.append("</sheetData>")
        if merges:
            out.append('<mergeCells count="%d">' % len(merges) + "".join('<mergeCell ref="%s"/>' % m for m in merges) + "</mergeCells>")
        out.append("</worksheet>")
        return "".join(out)

    regions = ["华东", "华北", "华南", "西南", "海外"]
    summary = [["2026 年第三季度销售汇总", None, None, None, None], ["区域", "7 月", "8 月", "9 月", "环比"]]
    for i, reg in enumerate(regions):
        a, b, c = 120000 + i * 31337, 128000 + i * 29011, 141000 + i * 27133
        summary.append([reg, a, b, c, round((c - b) / b, 4)])
    summary.append(["合计", sum(r[1] for r in summary[2:]), sum(r[2] for r in summary[2:]), sum(r[3] for r in summary[2:]), None])
    detail = [["订单明细", None, None, None, None, None], ["订单号", "日期", "区域", "产品", "数量", "金额"]]
    products = ["天气小组件 Pro", "家庭版订阅", "企业版订阅", "数据接口", "定制服务"]
    for i in range(1200):
        detail.append(["SO-%06d" % (260000 + i), "2026-%02d-%02d" % (7 + i % 3, 1 + i % 28), regions[i % 5], products[(i * 7) % 5], 1 + i % 9, round(199.0 * (1 + i % 9) * (1 + (i % 5) / 10), 2)])
    notes = [["说明"], ["数据来自示例系统，仅用于演示表格预览。"], ["金额单位：元；环比 = 9 月 / 8 月 - 1。"]]
    sheets = [("汇总", sheet_xml(summary, merges=["A1:E1"], widths=[14, 14, 14, 14, 10], styles={1: 1, 2: 1, 3: 1, 4: 2})),
              ("明细", sheet_xml(detail, merges=["A1:F1"], widths=[14, 12, 8, 18, 8, 12], styles={4: 0, 5: 1})),
              ("说明", sheet_xml(notes, widths=[48]))]
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<numFmts count="1"><numFmt numFmtId="164" formatCode="#,##0.00"/></numFmts>'
              '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts><fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
              '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
              '<cellXfs count="3"><xf numFmtId="0"/><xf numFmtId="164" applyNumberFormat="1"/><xf numFmtId="10" applyNumberFormat="1"/></cellXfs></styleSheet>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                   + "".join('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % (i + 1) for i in range(len(sheets)))
                   + "</Types>")
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + "".join('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (n, i + 1, i + 1) for i, (n, _) in enumerate(sheets)) + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (i + 1, i + 1) for i in range(len(sheets)))
                   + '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>' % (len(sheets) + 1))
        z.writestr("xl/styles.xml", styles)
        for i, (_, xml) in enumerate(sheets):
            z.writestr("xl/worksheets/sheet%d.xml" % (i + 1), xml)
    return buf.getvalue()


def _zip(files):
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


_PNG_DOT = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _bar_png(w=360, h=150, heights=(0.45, 0.62, 0.78, 0.93)):
    """A small bar chart as a PNG (zlib, no imaging library): pictures inside the mock's Word and PowerPoint files."""
    import zlib
    bars = list(zip((40, 110, 180, 250), heights))
    rows = []
    for y in range(h):
        row = bytearray([0])
        for x in range(w):
            c = (255, 255, 255)
            for bx, frac in bars:
                if bx <= x < bx + 50 and y >= h - int(frac * (h - 10)):
                    c = (31, 111, 235) if bx != 250 else (237, 125, 49)
            if y == h - 1:
                c = (120, 120, 120)
            row += bytes(c)
        rows.append(bytes(row))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")


def _page_png(w=420, h=560):
    """A picture of a document's first page (title bar, lines of text): the preview inside the mock's .pages."""
    import zlib
    rows = []
    for y in range(h):
        row = bytearray([0])
        for x in range(w):
            c = (255, 255, 255)
            if 40 <= y < 70 and 40 <= x < 300:
                c = (31, 56, 100)
            elif y >= 100 and (y - 100) % 22 < 8 and 40 <= x < (w - 40 if (y - 100) // 22 % 4 != 3 else 260) and y < h - 60:
                c = (200, 204, 210)
            row += bytes(c)
        rows.append(bytes(row))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")


def office_docx():
    """A Word document for the web's Office viewer (#1345), written by hand: a title, headings, a list, a table, a
    picture and a footer, with direct formatting (no styles part)."""
    from xml.sax.saxutils import escape
    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'

    def para(text, size=22, bold=False, color=None, align=None, space=120):
        ppr = '<w:pPr><w:spacing w:after="%d"/>%s</w:pPr>' % (space, '<w:jc w:val="%s"/>' % align if align else "")
        rpr = "<w:rPr>%s%s<w:sz w:val=\"%d\"/></w:rPr>" % ("<w:b/>" if bold else "", '<w:color w:val="%s"/>' % color if color else "", size)
        return "<w:p>%s<w:r>%s<w:t xml:space=\"preserve\">%s</w:t></w:r></w:p>" % (ppr, rpr, escape(text))

    def cell(text, fill=None, bold=False, width=2400):
        shd = '<w:shd w:val="clear" w:color="auto" w:fill="%s"/>' % fill if fill else ""
        return '<w:tc><w:tcPr><w:tcW w:w="%d" w:type="dxa"/>%s</w:tcPr>%s</w:tc>' % (width, shd, para(text, 20, bold, space=40))
    rows = [("区域", "第三季度", "环比"), ("华东", "1,203,400", "+10.2%"), ("华北", "987,150", "+7.1%"), ("海外", "642,800", "+2.3%")]
    table = ('<w:tbl><w:tblPr><w:tblW w:w="7200" w:type="dxa"/><w:tblBorders>' + "".join('<w:%s w:val="single" w:sz="4" w:color="BFBFBF"/>' % b for b in ("top", "left", "bottom", "right", "insideH", "insideV"))
             + "</w:tblBorders></w:tblPr><w:tblGrid>" + '<w:gridCol w:w="2400"/>' * 3 + "</w:tblGrid>"
             + "".join("<w:tr>" + "".join(cell(t, "DDEBF7" if i == 0 else None, i == 0) for t in r) + "</w:tr>" for i, r in enumerate(rows)) + "</w:tbl>")
    emu_w, emu_h = 360 * 9525, 150 * 9525
    picture = ('<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:drawing><wp:inline><wp:extent cx="%d" cy="%d"/><wp:docPr id="1" name="chart"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
               '<pic:pic><pic:nvPicPr><pic:cNvPr id="1" name="chart.png"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="rIdImg"/></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="%d" cy="%d"/></a:xfrm><a:prstGeom prst="rect"/></pic:spPr></pic:pic>'
               '</a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>') % (emu_w, emu_h, emu_w, emu_h)
    body = "".join([
        para("天气 App 第三季度报告", 44, True, "1F3864", "center", 240),
        para("示例数据，仅用于演示文档预览。", 20, False, "7F7F7F", "center", 360),
        para("一、概览", 30, True, "2E74B5"),
        para("本季度小组件的日活增长明显，主屏幕小组件上线后，留存比上一季度提高了 6 个百分点。下面是各区域的收入和环比变化。"),
        table,
        para("", 12),
        picture,
        para("图 1  各月收入（示例）", 18, False, "7F7F7F", "center"),
        para("二、下一步", 30, True, "2E74B5"),
        para("• 中号小组件加入逐小时降雨概率；"),
        para("• 锁屏小组件适配深色壁纸；"),
        para("• 海外区域接入本地天气数据源。"),
        '<w:sectPr><w:footerReference w:type="default" r:id="rIdFoot"/><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720"/></w:sectPr>',
    ])
    footer = '<w:ftr %s>%s</w:ftr>' % (W, para("天气 App · 内部示例文档", 16, False, "A6A6A6", "center"))
    return _zip({
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                               '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
                               '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                               '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": '<?xml version="1.0" encoding="UTF-8"?><w:document %s><w:body>%s</w:body></w:document>' % (W, body),
        "word/_rels/document.xml.rels": '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                        '<Relationship Id="rIdImg" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/chart.png"/>'
                                        '<Relationship Id="rIdFoot" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/></Relationships>',
        "word/footer1.xml": '<?xml version="1.0" encoding="UTF-8"?>' + footer,
        "word/media/chart.png": _bar_png(),
    })


def office_pptx():
    """A PowerPoint deck for the web's Office viewer (#1345), written by hand: a theme, a master with a colored bar, a
    layout with title / body placeholders, a title slide, a bullet slide with a picture and shapes, a table and a chart."""
    from xml.sax.saxutils import escape
    NS = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
    R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
    E = 9525

    def rels(items):
        return '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(
            '<Relationship Id="%s" Type="%s%s" Target="%s"/>' % (i, R, t, g) for i, t, g in items) + "</Relationships>"

    def xfrm(x, y, w, h):
        return '<a:xfrm><a:off x="%d" y="%d"/><a:ext cx="%d" cy="%d"/></a:xfrm>' % (x * E, y * E, w * E, h * E)

    def ph(kind, idx, paras, box=None):
        t = ' type="%s"' % kind if kind else ""
        i = ' idx="%s"' % idx if idx is not None else ""
        return ('<p:sp><p:nvSpPr><p:cNvPr id="%d" name="ph"/><p:cNvSpPr/><p:nvPr><p:ph%s%s/></p:nvPr></p:nvSpPr><p:spPr>%s</p:spPr><p:txBody><a:bodyPr/>%s</p:txBody></p:sp>'
                % (abs(hash((kind, idx))) % 1000 + 10, t, i, xfrm(*box) if box else "", paras))

    def p(text, lvl=0, extra=""):
        return '<a:p>%s<a:r><a:rPr lang="zh-CN"%s/><a:t>%s</a:t></a:r></a:p>' % ('<a:pPr lvl="%d"/>' % lvl if lvl else "", extra, escape(text))

    def shape(x, y, w, h, fill, geom="rect", text="", color="FFFFFF", size=1800):
        tx = '<p:txBody><a:bodyPr anchor="ctr"/><a:p><a:pPr algn="ctr"/><a:r><a:rPr sz="%d" b="1"><a:solidFill><a:srgbClr val="%s"/></a:solidFill></a:rPr><a:t>%s</a:t></a:r></a:p></p:txBody>' % (size, color, escape(text)) if text else ""
        return '<p:sp><p:nvSpPr><p:cNvPr id="40" name="s"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr>%s<a:prstGeom prst="%s"/><a:solidFill>%s</a:solidFill></p:spPr>%s</p:sp>' % (
            xfrm(x, y, w, h), geom, fill, tx)
    theme = ('<a:theme %s name="t"><a:themeElements><a:clrScheme name="t"><a:dk1><a:srgbClr val="1F2328"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1><a:dk2><a:srgbClr val="1F3864"/></a:dk2><a:lt2><a:srgbClr val="EEF2F7"/></a:lt2>'
             '<a:accent1><a:srgbClr val="1F6FEB"/></a:accent1><a:accent2><a:srgbClr val="ED7D31"/></a:accent2><a:accent3><a:srgbClr val="2DA44E"/></a:accent3><a:accent4><a:srgbClr val="BF8700"/></a:accent4>'
             '<a:accent5><a:srgbClr val="8250DF"/></a:accent5><a:accent6><a:srgbClr val="CF222E"/></a:accent6><a:hlink><a:srgbClr val="0563C1"/></a:hlink><a:folHlink><a:srgbClr val="954F72"/></a:folHlink></a:clrScheme></a:themeElements></a:theme>') % NS
    master = ('<p:sldMaster %s><p:cSld><p:bg><p:bgPr><a:solidFill><a:schemeClr val="bg1"/></a:solidFill></p:bgPr></p:bg><p:spTree>' % NS
              + ph("title", None, "", (60, 40, 1160, 100)) + ph("body", "1", "", (60, 170, 1160, 480))
              + shape(0, 700, 1280, 20, '<a:schemeClr val="accent1"/>')
              + '</p:spTree></p:cSld><p:txStyles><p:titleStyle><a:lvl1pPr><a:defRPr sz="4000" b="1"><a:solidFill><a:schemeClr val="tx2"/></a:solidFill></a:defRPr></a:lvl1pPr></p:titleStyle>'
              '<p:bodyStyle><a:lvl1pPr><a:buChar char="•"/><a:defRPr sz="2400"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill></a:defRPr></a:lvl1pPr><a:lvl2pPr><a:buChar char="–"/><a:defRPr sz="2000"><a:solidFill><a:schemeClr val="tx1"><a:lumMod val="75000"/><a:lumOff val="25000"/></a:schemeClr></a:solidFill></a:defRPr></a:lvl2pPr></p:bodyStyle></p:txStyles></p:sldMaster>')
    layout = '<p:sldLayout %s><p:cSld><p:spTree>%s%s</p:spTree></p:cSld></p:sldLayout>' % (NS, ph("title", None, ""), ph(None, "1", ""))
    title_layout = ('<p:sldLayout %s showMasterSp="0"><p:cSld><p:bg><p:bgPr><a:solidFill><a:schemeClr val="tx2"/></a:solidFill></p:bgPr></p:bg><p:spTree>' % NS
                    + ph("ctrTitle", None, "", (100, 230, 1080, 140)) + ph("subTitle", "1", "", (100, 390, 1080, 80)) + "</p:spTree></p:cSld></p:sldLayout>")
    s1 = ('<p:sld %s><p:cSld><p:spTree>' % NS
          + ph("ctrTitle", None, '<a:p><a:pPr algn="ctr"/><a:r><a:rPr sz="5400" b="1"><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill></a:rPr><a:t>天气 App · 第三季度回顾</a:t></a:r></a:p>')
          + ph("subTitle", "1", '<a:p><a:pPr algn="ctr"><a:buNone/></a:pPr><a:r><a:rPr sz="2400"><a:solidFill><a:srgbClr val="C9D7F0"/></a:solidFill></a:rPr><a:t>产品组 · 示例演示文稿</a:t></a:r></a:p>')
          + "</p:spTree></p:cSld></p:sld>")
    s2 = ('<p:sld %s><p:cSld><p:spTree>' % NS
          + ph("title", None, p("主屏幕小组件上线后"))
          + ph(None, "1", p("日活提高 18%，留存提高 6 个百分点") + p("中号小组件使用最多", 1) + p("下一步：逐小时降雨概率") + p("锁屏小组件适配深色壁纸", 1), (60, 170, 640, 480))
          + '<p:pic><p:nvPicPr><p:cNvPr id="30" name="chart"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="rIdImg"/></p:blipFill><p:spPr>%s<a:prstGeom prst="rect"/></p:spPr></p:pic>' % xfrm(740, 190, 480, 200)
          + shape(740, 430, 140, 140, '<a:schemeClr val="accent1"/>', "ellipse", "+18%")
          + shape(910, 430, 140, 140, '<a:schemeClr val="accent3"/>', "ellipse", "+6pt")
          + shape(1080, 430, 140, 140, '<a:schemeClr val="accent2"/>', "roundRect", "4.8★", size=2000)
          + "</p:spTree></p:cSld></p:sld>")
    cell = lambda t, fill="": '<a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:rPr sz="1800"%s/><a:t>%s</a:t></a:r></a:p></a:txBody><a:tcPr>%s</a:tcPr></a:tc>' % (
        ' b="1"' if fill else "", escape(t), '<a:solidFill><a:srgbClr val="%s"/></a:solidFill>' % fill if fill else "")
    rows = [("区域", "7 月", "8 月", "9 月"), ("华东", "120,000", "128,000", "141,000"), ("华北", "151,337", "157,011", "168,133"), ("海外", "245,348", "244,044", "249,532")]
    table = ('<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="50" name="t"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm><a:off x="%d" y="%d"/><a:ext cx="%d" cy="%d"/></p:xfrm>' % (60 * E, 180 * E, 700 * E, 240 * E)
             + '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl><a:tblGrid>' + ('<a:gridCol w="%d"/>' % (175 * E)) * 4 + "</a:tblGrid>"
             + "".join('<a:tr h="%d">' % (60 * E) + "".join(cell(t, "DDEBF7" if i == 0 else "") for t in r) + "</a:tr>" for i, r in enumerate(rows)) + "</a:tbl></a:graphicData></a:graphic></p:graphicFrame>")
    chart = ('<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="51" name="c"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm><a:off x="%d" y="%d"/><a:ext cx="%d" cy="%d"/></p:xfrm>' % (800 * E, 180 * E, 420 * E, 300 * E)
             + '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" r:id="rIdC"/></a:graphicData></a:graphic></p:graphicFrame>')
    C = 'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    def cache(kind, vals):
        tag = "strRef><c:strCache" if kind == "s" else "numRef><c:numCache"
        end = "strCache></c:strRef" if kind == "s" else "numCache></c:numRef"
        return "<c:%s><c:ptCount val=\"%d\"/>%s</c:%s>" % (tag, len(vals), "".join("<c:pt idx=\"%d\"><c:v>%s</c:v></c:pt>" % (i, escape(str(v))) for i, v in enumerate(vals)), end)
    months = ["7 月", "8 月", "9 月"]
    sers = "".join('<c:ser><c:idx val="%d"/><c:order val="%d"/><c:tx>%s</c:tx><c:cat>%s</c:cat><c:val>%s</c:val></c:ser>' % (i, i, cache("s", [r[0]]), cache("s", months), cache("n", [int(v.replace(",", "")) for v in r[1:]]))
                   for i, r in enumerate(rows[1:]))
    chart_xml = ('<c:chartSpace %s><c:chart><c:title><c:tx><c:rich><a:bodyPr/><a:p><a:r><a:t>各区域月收入</a:t></a:r></a:p></c:rich></c:tx></c:title><c:autoTitleDeleted val="0"/><c:plotArea>'
                 '<c:barChart><c:barDir val="col"/><c:grouping val="clustered"/>%s</c:barChart></c:plotArea></c:chart></c:chartSpace>') % (C, sers)
    s3 = '<p:sld %s><p:cSld><p:spTree>%s%s%s</p:spTree></p:cSld></p:sld>' % (NS, ph("title", None, p("各区域收入")), table, chart)
    notes = ('<p:notes %s><p:cSld><p:spTree><p:sp><p:nvSpPr><p:cNvPr id="2" name="n"/><p:cNvSpPr/><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/>%s</p:txBody></p:sp></p:spTree></p:cSld></p:notes>'
             % (NS, p("先讲华东的增长，再说海外持平的原因。")))
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/></Types>',
        "_rels/.rels": rels([("rId1", "officeDocument", "ppt/presentation.xml")]),
        "ppt/presentation.xml": '<p:presentation %s><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rIdM"/></p:sldMasterIdLst><p:sldIdLst><p:sldId id="256" r:id="rId1"/><p:sldId id="257" r:id="rId2"/><p:sldId id="258" r:id="rId3"/></p:sldIdLst><p:sldSz cx="12192000" cy="6858000"/></p:presentation>' % NS,
        "ppt/_rels/presentation.xml.rels": rels([("rId1", "slide", "slides/slide1.xml"), ("rId2", "slide", "slides/slide2.xml"), ("rId3", "slide", "slides/slide3.xml"), ("rIdM", "slideMaster", "slideMasters/slideMaster1.xml")]),
        "ppt/theme/theme1.xml": theme,
        "ppt/slideMasters/slideMaster1.xml": master,
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": rels([("rId1", "theme", "../theme/theme1.xml")]),
        "ppt/slideLayouts/slideLayout1.xml": title_layout,
        "ppt/slideLayouts/slideLayout2.xml": layout,
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": rels([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")]),
        "ppt/slideLayouts/_rels/slideLayout2.xml.rels": rels([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")]),
        "ppt/slides/slide1.xml": s1, "ppt/slides/slide2.xml": s2, "ppt/slides/slide3.xml": s3,
        "ppt/slides/_rels/slide1.xml.rels": rels([("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")]),
        "ppt/slides/_rels/slide2.xml.rels": rels([("rId1", "slideLayout", "../slideLayouts/slideLayout2.xml"), ("rIdImg", "image", "../media/chart.png"), ("rIdN", "notesSlide", "../notesSlides/notesSlide2.xml")]),
        "ppt/slides/_rels/slide3.xml.rels": rels([("rId1", "slideLayout", "../slideLayouts/slideLayout2.xml"), ("rIdC", "chart", "../charts/chart1.xml")]),
        "ppt/charts/chart1.xml": chart_xml,
        "ppt/notesSlides/notesSlide2.xml": notes,
        "ppt/media/chart.png": _bar_png(480, 200),
    }
    return _zip(files)


# What the hub (node filemime.go) calls a binary file by its name; others are video/mp4 as before.
MOCK_MIMES = {".wav": "audio/wav", ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".heic": "image/heic", ".webm": "video/webm", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xls": "application/vnd.ms-excel",
              ".pdf": "application/pdf", ".doc": "application/msword", ".pages": "application/vnd.apple.pages", ".png": "image/png", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
              ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation", ".mp3": "audio/mpeg", ".m4a": "audio/mp4"}


def mock_mime(path):
    return MOCK_MIMES.get(os.path.splitext(path)[1].lower(), "video/mp4")
if os.environ.get("MOCK_FILES"):
    import random
    rnd = random.Random(7)
    ROOT = "/Users/me/code/weather"

    def big_json():
        cities = ["上海", "北京", "Tokyo", "Lisbon", "Reykjavík", "São Paulo", "Nairobi", "Seattle"]
        rows = []
        for i in range(6000):
            rows.append({"id": i, "city": cities[i % len(cities)], "at": "2026-10-%02dT%02d:00:00Z" % (1 + i % 28, i % 24),
                         "temperature": {"c": round(rnd.uniform(-8, 34), 1), "feels_like": round(rnd.uniform(-10, 36), 1)},
                         "rain": {"chance": rnd.randint(0, 100), "mm": round(rnd.uniform(0, 12), 2)},
                         "wind": {"speed": round(rnd.uniform(0, 40), 1), "direction": rnd.choice(["N", "NE", "E", "SE", "S", "SW", "W", "NW"])},
                         "alerts": [] if i % 9 else [{"kind": "storm", "level": 2, "note": "雷阵雨，注意出行"}],
                         "stale": i % 13 == 0, "source": None if i % 17 == 0 else "model-v4"})
        return json.dumps({"version": 3, "generated": "2026-10-31T09:00:00Z", "count": len(rows), "forecasts": rows},
                          ensure_ascii=False, indent=2)

    def long_go():
        out = ["// Package server serves the weather API (made-up code for the viewer's timing).", "package server", "",
               "import (", '\t"context"', '\t"encoding/json"', '\t"fmt"', '\t"net/http"', '\t"time"', ")", ""]
        n = 0
        while len(out) < 20000:
            n += 1
            out += [
                "// handleForecast%d answers GET /v1/forecast/%d with the next hours for a city." % (n, n),
                "func (s *Server) handleForecast%d(w http.ResponseWriter, r *http.Request) {" % n,
                "	ctx, cancel := context.WithTimeout(r.Context(), %d*time.Second)" % (2 + n % 5),
                "	defer cancel()",
                '	city := r.URL.Query().Get("city")',
                '	if city == "" {',
                '		http.Error(w, "missing city", http.StatusBadRequest)',
                "		return",
                "	}",
                "	hours, err := s.store.Hourly(ctx, city, %d)" % (6 + n % 18),
                "	if err != nil {",
                '		s.log.Printf("forecast %%s: %%v", city, err) /* logged, not shown */',
                '		http.Error(w, fmt.Sprintf("no forecast for %%q", city), http.StatusNotFound)',
                "		return",
                "	}",
                '	w.Header().Set("Content-Type", "application/json; charset=utf-8")',
                "	_ = json.NewEncoder(w).Encode(map[string]any{\"city\": city, \"hours\": hours, \"ok\": true, \"rate\": %d.5})" % n,
                "}",
                "",
            ]
        return "\n".join(out[:20000]) + "\n"

    def long_markdown():
        out = ["# 天气 App 开发手册", "", "这份文档是编造的，用来测文件查看器打开长 Markdown 的速度。", "",
               "[api]: https://example.com/api", ""]
        for i in range(1, 140):
            out += ["## %d. 第 %d 部分：小组件和时间线" % (i, i), "",
                    "小组件每小时刷新一次（**时间线**由 `Provider` 生成），降雨概率取接下来 *6 小时* 的预报。详见 [API 说明][api] 和 <https://example.com/docs/%d>。" % i, "",
                    "- 小号：只显示温度", "- 中号：温度 + 6 小时降雨条", "  - 降雨条用 `Theme.Hue.blue`", "1. 先读缓存", "2. 再请求网络", "",
                    "> 注意：后台刷新有配额，别在时间线里发网络请求。", "",
                    "```swift", "func timeline(for config: Config) async -> Timeline<Entry> {",
                    "    let hours = await store.hourly(limit: 6) // cached", '    return Timeline(entries: hours.map(Entry.init), policy: .after(.now + 3600))', "}", "```", "",
                    "| 尺寸 | 内容 | 刷新 |", "| --- | --- | --- |", "| 小号 | 温度 | 每小时 |", "| 中号 | 温度、降雨 | 每小时 |", "",
                    "```json", '{"city": "上海", "hours": [0.1, 0.4, 0.8], "ok": true}', "```", "",
                    "这一节的最后一段比较长：" + "小组件的数据来自 App Group 里共享的缓存文件，主 App 每次拉到新预报都会写一份，小组件只读不写，避免两边同时写坏文件。" * 2, ""]
        return "\n".join(out[:5000]) + "\n"

    def log():
        lines = []
        size = 0
        n = 0
        while size < 5 * (1 << 20):
            n += 1
            l = "2026-10-31T09:%02d:%02d.%03dZ INFO  request id=%06d path=/v1/forecast/%d city=%s status=200 took=%dms" % (
                n // 3600 % 60, n // 60 % 60, n % 1000, n, n % 400, ["上海", "Tokyo", "Lisbon"][n % 3], 3 + n % 90)
            lines.append(l)
            size += len(l.encode()) + 1
        return "\n".join(lines) + "\n"

    SMALL = {
        "Sources/App.swift": """import SwiftUI\n\n/// The app's entry point.\n@main\nstruct WeatherApp: App {\n    @State private var store = WeatherStore()\n\n    var body: some Scene {\n        WindowGroup {\n            ContentView()\n                .environment(store)\n                .task { await store.refresh(every: .seconds(3600)) } // hourly\n        }\n    }\n}\n\nextension WeatherStore {\n    func refresh(every interval: Duration) async {\n        while !Task.isCancelled {\n            try? await load(city: \"上海\", hours: 6)\n            try? await Task.sleep(for: interval)\n        }\n    }\n}\n""",
        "scripts/deploy.sh": """#!/usr/bin/env bash\n# Deploy the API to the server (made up).\nset -euo pipefail\n\nHOST=${DEPLOY_HOST:-api.example.com}\nfor svc in api worker; do\n  echo \"deploying $svc to $HOST\"\n  ssh \"$HOST\" \"systemctl restart weather-$svc\" || exit 1\ndone\n""",
        "config/app.yaml": """# Runtime config (made up)\nserver:\n  port: 8080\n  timeout: 30s\n  cities: [上海, Tokyo, Lisbon]\ncache: &cache\n  ttl: 3600\n  enabled: true\nworker:\n  <<: *cache\n  queue: \"forecasts\"\n""",
        "Cargo.toml": """[package]\nname = \"weather-core\"\nversion = \"0.4.1\"\nedition = \"2021\"\n\n[dependencies]\nserde = { version = \"1\", features = [\"derive\"] }\ntokio = \"1.41\" # async runtime\n""",
        "web/index.html": """<!DOCTYPE html>\n<html lang=\"zh\">\n<head>\n  <meta charset=\"utf-8\">\n  <title>天气 &amp; 预报</title>\n  <link rel=\"stylesheet\" href=\"styles.css\">\n</head>\n<body>\n  <!-- the forecast list -->\n  <ul id=\"hours\" class=\"forecast\"></ul>\n  <script src=\"app.js\" defer></script>\n</body>\n</html>\n""",
        "web/styles.css": """/* Forecast list */\n.forecast > li:hover {\n  color: #0a84ff;\n  margin: 0 1.5rem;\n  font-weight: 600 !important;\n}\n@media (max-width: 600px) {\n  .forecast { padding: 4px; }\n}\n""",
        "Dockerfile": """FROM golang:1.23 AS build\nWORKDIR /src\nCOPY . .\n# build a static binary\nRUN CGO_ENABLED=0 go build -o /out/api ./cmd/api && \\\n    echo \"built $(date)\"\n\nFROM gcr.io/distroless/static\nCOPY --from=build /out/api /api\nENTRYPOINT [\"/api\"]\n""",
        "db/schema.sql": """-- Forecast storage (made up)\nCREATE TABLE forecasts (\n  id BIGSERIAL PRIMARY KEY,\n  city TEXT NOT NULL,\n  at TIMESTAMPTZ NOT NULL,\n  rain_chance INT DEFAULT 0\n);\nSELECT city, count(*) FROM forecasts WHERE at > now() - interval '1 day' GROUP BY city;\n""",
        "tools/fetch.py": """#!/usr/bin/env python3\n\"\"\"Fetch forecasts for the cities (made up).\"\"\"\nimport json\nfrom dataclasses import dataclass\n\n@dataclass\nclass Hour:\n    at: str\n    rain: float = 0.0\n\ndef fetch(city: str, hours: int = 6) -> list[Hour]:\n    print(f\"fetching {city}\")  # progress\n    return [Hour(at=str(h), rain=h / 10) for h in range(hours)] if city else None\n""",
        "web/app.ts": """// Renders the forecast list (made up).\ninterface Hour { at: string; rain: number }\n\nexport async function render(city: string): Promise<void> {\n  const res = await fetch(`/v1/forecast?city=${encodeURIComponent(city)}`);\n  const hours: Hour[] = await res.json();\n  document.querySelector('#hours')!.innerHTML = hours.map(h => `<li>${h.at}: ${Math.round(h.rain * 100)}%</li>`).join('');\n}\n""",
        "core/src/lib.rs": """//! Rain chance smoothing (made up).\n#[derive(Debug, Clone)]\npub struct Hour<'a> { pub at: &'a str, pub rain: f32 }\n\npub fn smooth<'a>(hours: &[Hour<'a>]) -> Vec<f32> {\n    println!(\"smoothing {} hours\", hours.len());\n    hours.windows(3).map(|w| w.iter().map(|h| h.rain).sum::<f32>() / 3.0).collect()\n}\n""",
        "android/Main.kt": """package app.weather\n\nimport androidx.compose.runtime.Composable\n\n@Composable\nfun Forecast(hours: List<Hour>) {\n    val rainy = hours.filter { it.rain > 0.5 } // likely rain\n    Text(text = \"${rainy.size} 小时有雨\")\n}\n""",
        "native/buffer.c": """#include <stdio.h>\n#include <stdlib.h>\n\n/* A ring buffer of readings (made up). */\ntypedef struct { float *data; size_t size, head; } ring_t;\n\nint ring_push(ring_t *r, float v) {\n    if (r == NULL) return -1;\n    r->data[r->head++ % r->size] = v;\n    printf(\"pushed %.1f\\n\", v);\n    return 0;\n}\n""",
        "Makefile": """# Build and test (made up)\nGO ?= go\nBIN := bin/api\n\n.PHONY: build test\nbuild:\n\t$(GO) build -o $(BIN) ./cmd/api\n\ntest: build\n\t$(GO) test ./... -count=1\n""",
    }
    for rel, text in SMALL.items():
        FILES[ROOT + "/" + rel] = text
    FILES[ROOT + "/data/forecast.json"] = big_json()
    FILES[ROOT + "/server/handlers.go"] = long_go()
    FILES[ROOT + "/README.md"] = long_markdown()
    FILES[ROOT + "/logs/api.log"] = log()
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import mock_office
    FILES[ROOT + "/data/observations.csv"] = mock_office.csv_text(100_000)  # 5 MB: the table viewer's paging
    ITEMS[WIDGET] = ITEMS[WIDGET] + [it("assistant", "text", 0, text=(
        "hub 上的 `~/.jarvis/personas/doudou` 不在这台电脑上，`/Users/me/code/weather/old/Removed.swift` 也已经删掉了。"
        "其余的都在：`Sources/App.swift`、`server/handlers.go`、`data/forecast.json`、`/Users/me/code/weather/README.md`、"
        "`config/app.yaml` 和 `/Users/me/code/weather/logs/api.log`。"))]
    # MOCK_SHEETS=1 (with MOCK_FILES): a CSV and a workbook for the table viewer (#1310), named in one more message
    if os.environ.get("MOCK_SHEETS"):
        FILES[ROOT + "/data/stations.csv"] = stations_csv()
        FILES[ROOT + "/reports/季度报告.xlsx"] = quarterly_xlsx()
        ITEMS[WIDGET].append(it("assistant", "text", 0, text="表格在 `data/stations.csv` 和 `/Users/me/code/weather/reports/季度报告.xlsx`。"))


def file_path(path, cwd):
    path = path.strip()
    if path == "~" or path.startswith("~/"):
        path = "/Users/me" + path[1:]
    elif not path.startswith("/"):
        if not cwd:
            return ""
        path = cwd.rstrip("/") + "/" + path
    return os.path.normpath(path)


def file_kind(path):
    if path in FILES:
        return "file"
    prefix = path.rstrip("/") + "/"
    return "dir" if any(f.startswith(prefix) for f in FILES) else "missing"


VIDEO_PATH = "/Users/me/code/weather/media/preview.mp4"
if os.environ.get("MOCK_VIDEO_FILE"):
    with open(os.environ["MOCK_VIDEO_FILE"], "rb") as video:
        FILES[VIDEO_PATH] = video.read()
    ITEMS[WIDGET].append(it("assistant", "text", 0, text="视频已生成：`" + VIDEO_PATH + "`。"))

# MOCK_MERMAID=1: a reply with Mermaid diagrams for the web's Markdown (#1376): a flowchart, a sequence diagram, a pie
# chart and one with a syntax error (shown as its source and the error).
if os.environ.get("MOCK_MERMAID"):
    ITEMS[WIDGET].append(it("assistant", "text", 0, text=(
        "小组件的数据流是这样的：\n\n```mermaid\nflowchart LR\n  A[天气接口] -->|每小时| B(共享缓存)\n  B --> C{小组件尺寸}\n  C -->|小号| D[当前温度]\n  C -->|中号| E[温度 + 6 小时降雨]\n```\n\n"
        "刷新的时序：\n\n```mermaid\nsequenceDiagram\n  participant W as 小组件\n  participant A as App\n  participant S as 天气接口\n  W->>A: 时间线到期\n  A->>S: 拉取预报\n  S-->>A: 逐小时数据\n  A-->>W: 新的时间线\n```\n\n"
        "各尺寸的使用占比：\n\n```mermaid\npie title 小组件尺寸\n  \"中号\" : 58\n  \"小号\" : 31\n  \"大号\" : 11\n```\n\n"
        "这个写错了：\n\n```mermaid\nflowchart TD\n  A --> \n```")))

# MOCK_SENT_VIDEO=<file>: a video the user sent from another device (#981): a <jarvis-file> card in the chat whose
# file is only on the machine, so a tap downloads it before the system player opens.
SENT_VIDEO_PATH = "/tmp/录屏-20261103-101500.mov"
if os.environ.get("MOCK_SENT_VIDEO"):
    with open(os.environ["MOCK_SENT_VIDEO"], "rb") as video:
        FILES[SENT_VIDEO_PATH] = video.read()
    ITEMS[WIDGET].append(it("user", "text", 0, text="上次的录屏，你看下按钮那里\n\n<jarvis-file kind=\"video\" path=\"%s\" name=\"录屏.mov\" size=\"%d\" duration=\"6.0\"/>"
                            % (SENT_VIDEO_PATH, len(FILES[SENT_VIDEO_PATH]))))


def file_read(path, cwd, offset, stream=False):
    p = file_path(path, cwd)
    kind = file_kind(p) if p else "missing"
    if kind == "missing":
        return None
    name = os.path.basename(p.rstrip("/"))
    if kind == "dir":
        prefix = p.rstrip("/") + "/"
        names = sorted({f[len(prefix):].split("/")[0] + ("/" if "/" in f[len(prefix):] else "") for f in FILES if f.startswith(prefix)})
        return {"path": p, "name": name, "size": 0, "is_dir": True, "entries": names, "truncated": False}
    value = FILES[p]
    if isinstance(value, bytes):
        if stream:  # file?stream=1 (docs/protocol.md「文件预览」): described, the bytes from …/file/download
            return {"path": p, "name": name, "size": len(value), "mime": mock_mime(p), "stream": True, "revision": "%x-1" % len(value),
                    "truncated": False, "is_dir": False}
        return {"path": p, "name": name, "size": len(value), "mime": mock_mime(p), "data": base64.b64encode(value[:FILE_PAGE]).decode(),
                "truncated": len(value) > FILE_PAGE, "is_dir": False}
    data = value.encode()
    page = data[offset:offset + FILE_PAGE]
    more = offset + len(page) < len(data)
    if more:
        page = page[:page.rfind(b"\n") + 1]
    ext = os.path.splitext(name)[1].lower()
    mime = {".json": "application/json", ".md": "text/markdown", ".csv": "text/csv"}.get(ext, "text/plain; charset=utf-8")
    return {"path": p, "name": name, "size": len(data), "mime": mime, "text": page.decode(), "truncated": more,
            "is_dir": False, "offset": offset, "next": offset + len(page) if more else 0}


# ---------- personas (docs/persona.md) ----------
# MOCK_PERSONAS=<dir>: the packages in it, as the hub lists and serves ~/.jarvis/personas. MOCK_PERSONAS=demo: the
# original placeholder (scripts/assets/make_persona.py demo), made into a temporary directory at start.
PERSONAS_DIR = os.environ.get("MOCK_PERSONAS", "")
if PERSONAS_DIR == "demo":
    import subprocess, tempfile
    PERSONAS_DIR = tempfile.mkdtemp(prefix="mock-personas-")
    subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "make_persona.py"),
                    "demo", "--out", PERSONAS_DIR], check=True, stdout=sys.stderr)


def personas():
    out = []
    if not PERSONAS_DIR or not os.path.isdir(PERSONAS_DIR):
        return out
    for pid in sorted(os.listdir(PERSONAS_DIR)):
        root = os.path.join(PERSONAS_DIR, pid)
        mpath = os.path.join(root, "persona.json")
        if pid.startswith(".") or not os.path.isfile(mpath):
            continue
        files = sorted(os.path.relpath(os.path.join(r, f), root) for r, ds, fs in os.walk(root) for f in fs
                       if not f.startswith(".") and not any(x.startswith(".") for x in os.path.relpath(r, root).split(os.sep) if x != "."))
        h, total = hashlib.sha256(), 0
        for f in files:
            b = open(os.path.join(root, f), "rb").read()
            h.update(("%s\0%d\0" % (f, len(b))).encode()); h.update(b)
            total += len(b)
        out.append({"id": pid, "rev": h.hexdigest()[:16], "bytes": total, "manifest": json.load(open(mpath))})
    return out


def persona_file(rest):
    """<id>/<file> inside the directory, or None."""
    if not PERSONAS_DIR:
        return None
    pid, _, f = rest.partition("/")
    root = os.path.realpath(os.path.join(PERSONAS_DIR, pid))
    p = os.path.realpath(os.path.join(root, f))
    if not p.startswith(root + os.sep) or not os.path.isfile(p) or os.path.basename(p).startswith("."):
        return None
    return p
# MOCK_STREAM=1: the first conversation keeps working after it is opened: every 2 s a thought, a tool call or a reply
# arrives (a reply then folds into the work line), 12 times. For checking that reading history holds still.
STREAM = os.environ.get("MOCK_STREAM") == "1"
STREAM_STATE = {"started": False}

# MOCK_ASSISTANT_RUN=1: Jarvis's main conversation is in the middle of a long turn, like a real one checking
# something across machines: a user message, then tool calls one after another. Once the app opens it, every second
# a call starts (its tool_use alone, running) or ends (its result: long output, a cat of a memory file), and the
# session list of its machine is pushed with a new rev, time and last line, as the real hub does on every step.
# MOCK_ASSISTANT_RUN_STEPS caps the calls (default 120). For the chat page holding still through a running turn.
# MOCK_ASSISTANT_RUN=alone: the turn is all the conversation holds (a new one): folded, it fits on one screen.
ASSISTANT_RUN = os.environ.get("MOCK_ASSISTANT_RUN") in ("1", "flip", "alone")
ASSISTANT_RUN_STATE = {"started": False}
_RUN_OUT = "\n".join(["---", "name: example-note", "description: 一条示例记忆，用来撑出长输出。", "metadata:",
                      "  node_type: memory", "  type: user"] + ["  line_%02d: 这一行只是填充，看列表在长输出下是否稳定。" % i for i in range(52)] + ["---"])


def assistant_run_call(n, ts_min=0):
    """The nth call of the running turn: its tool_use, and its result."""
    tid = "toolu_run_%04d" % n
    use = it("assistant", "tool_use", ts_min, tool_use_id=tid, tool_name="Bash",
             tool_input={"command": "cat ~/notes/memory/example-%02d.md" % n, "description": "Read example note %d on the hub machine" % n})
    res = it("user", "tool_result", ts_min, tool_use_id=tid, text=_RUN_OUT)
    return use, res


if ASSISTANT_RUN:
    _run = [it("user", "text", 3, text="帮我看一下这几台机器上的记忆文件，挑出和这个连接器有关的，告诉我该怎么配置，然后用一次性的会话测一下。")]
    for _n in range(12):
        if _n == 6:
            _run.append(it("assistant", "text", 3, text="前几处看完了，接着看剩下的。"))
        _run.append(it("assistant", "thinking", 3, text="先看看第 %d 处。" % _n))
        _run += list(assistant_run_call(_n, 3))
    # it() numbers seqs in creation order: these come after everything else
    ITEMS[ASK1] = _run if os.environ.get("MOCK_ASSISTANT_RUN") == "alone" else ITEMS[ASK1] + _run
    ASSISTANT[0].update(state="working", status="working", state_since=ago(minutes=3), updated_at=ago(),
                        last_text="Read example note 11 on the hub machine")


# MOCK_ASSISTANT_REPLAY=<items.json>:<seq>: Jarvis's main conversation is a recorded turn (a file of items as the hub
# serves them, kept outside the repo) up to <seq>, still running; GET /mock/replay?n=N pushes the next N items as the
# hub would (a text item streams as deltas for a second and a half first). For replaying what one phone saw.
REPLAY = {"left": [], "sid": None, "mid": None}
if os.environ.get("MOCK_ASSISTANT_REPLAY"):
    _path, _upto = os.environ["MOCK_ASSISTANT_REPLAY"].rsplit(":", 1)
    with open(_path) as _f:
        _all = json.load(_f)["items"]
    ITEMS[ASK1] = [x for x in _all if x["seq"] <= int(_upto)]
    REPLAY["left"] = [x for x in _all if x["seq"] > int(_upto)]
    ASSISTANT[0].update(state="working", status="working", state_since=ago(minutes=3), updated_at=ago())


def replay_next(n):
    import time
    sid, mid = ASK1, "server"

    def send_all(msg):
        for out, subs in list(LIVE):
            try:
                if sid in subs:
                    out(msg)
            except Exception:
                pass
    for _ in range(n):
        if not REPLAY["left"]:
            return
        x = REPLAY["left"].pop(0)
        if x["kind"] == "text" and x.get("role") == "assistant":
            words = x.get("text") or ""
            for k in range(1, 9):
                send_all({"type": "delta", "machine_id": mid, "session_id": sid, "text": words[:len(words) * k // 8]})
                time.sleep(0.19)
        before = ITEMS[sid][-1]["seq"]
        ITEMS[sid] = ITEMS[sid] + [x]
        send_all({"type": "items", "machine_id": mid, "session_id": sid, "items": [x], **span([x], before)})
        ASSISTANT[0].update(rev=(ASSISTANT[0].get("rev") or 1000) + 1,
                            updated_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
        push_machine(mid)
        if x["kind"] == "text":
            time.sleep(0.3)
            send_all({"type": "delta", "machine_id": mid, "session_id": sid, "text": ""})


# MOCK_ECHO_SENT=1: a message sent to a session lands in its transcript a moment later, as claude writes it: for
# Jarvis's conversations (claude -p) its pictures first, as image blocks, then its text; elsewhere the text, then the
# pictures (a pasted image Claude inlined). For the chat showing what was sent once the transcript has it.
def echo_sent(parts, body):
    if len(parts) < 7 or body.get("clear_draft"):
        return
    mid, sid = parts[4], parts[5]
    text, images = body.get("text") or "", body.get("images") or []
    if any(x.get("client_msg_id") and x.get("client_msg_id") == body.get("client_msg_id") for x in SENT):
        return

    def written():
        before = ITEMS.get(sid, [])[-1]["seq"] if ITEMS.get(sid) else 0
        seq = before + 1
        pics = [{"id": "%s#%d" % (uuid.uuid4(), 0), "seq": seq, "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                 "role": "user", "kind": "image", "image": {"mime": im.get("mime") or "image/jpeg", "data": im.get("data") or ""}}
                for im in images]
        words = [{"id": "", "seq": seq, "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                  "role": "user", "kind": "text", "text": text, **({"client_msg_id": body["client_msg_id"]} if body.get("client_msg_id") else {})}] if text else []
        line = (pics + words) if any(a["session_id"] == sid for a in ASSISTANT) else (words + pics)
        base = line[0]["id"].split("#")[0] if line and line[0]["id"] else str(uuid.uuid4())
        for n, x in enumerate(line):
            x["id"] = "%s#%d" % (base, n)
        ITEMS[sid] = ITEMS.get(sid, []) + line
        for out, subs in list(LIVE):
            if sid in subs:
                try: out({"type": "items", "machine_id": mid, "session_id": sid, "items": line, **span(line, before)})
                except Exception: pass
    threading.Timer(float(os.environ.get("MOCK_ECHO_SECONDS", "1.5")), written).start()


# MOCK_COMPACT=1: compactions as Claude Code writes them, after the hub turned them into items: the Jarvis main
# conversation compacted while idle after its last answer (the boundary, the summary it went on from, the idle note);
# 检查 PR #42 compacted with /compact, then in the middle of a later turn (auto). For the chat's compaction divider.
if os.environ.get("MOCK_COMPACT"):
    def _compaction(ts, trigger, idle=False):
        b = it("system", "notice", ts, text="上下文已压缩")
        b["compact"] = {"trigger": trigger, "pre_tokens": 151467}
        out = [b, it("system", "notice", ts, text="已从压缩的上下文继续")]
        if idle:
            out.append(it("system", "notice", ts, text="Compacted while idle, before the prompt cache expired · turn off with "
                                                       "\"idleCompaction\": false in settings.json"))
        return out
    ITEMS[ASK1] = ITEMS[ASK1] + _compaction(1, "auto", idle=True)
    ITEMS[REVIEW] = ITEMS[REVIEW] + [it("user", "text", 40, text="/compact")] + _compaction(40, "manual") + [
        it("user", "text", 30, text="把命名的建议也改掉")] + tool("Read", {"file_path": "/Users/me/code/weather/Sources/Client.swift"}, "struct Client {}", 30) \
        + _compaction(29, "auto") + tool("Edit", {"file_path": "/Users/me/code/weather/Sources/Client.swift"}, "ok", 28) + [
        it("assistant", "text", 27, text="两处命名都改好了。")]
    for _sid in (ASK1, REVIEW):  # seq goes up through the conversation
        for _n, _x in enumerate(ITEMS[_sid]):
            _x["seq"] = ITEMS[_sid][0]["seq"] + _n


def assistant_run(sid, mid):
    """The running turn, in the rhythm of a real one (thinking, a call, its result; now and then a few words to the user
    streamed as deltas, then written, then more calls)."""
    import time
    steps = int(os.environ.get("MOCK_ASSISTANT_RUN_STEPS", "120"))
    # MOCK_ASSISTANT_RUN=flip: the session's transcript exists twice (two config dirs) and the pushes come from one
    # file, then the other: their `history` differs.
    flip = os.environ.get("MOCK_ASSISTANT_RUN") == "flip"
    pushed = [0]

    def send_all(msg):
        for out, subs in list(LIVE):
            try:
                if sid in subs:
                    out(msg)
            except Exception:
                pass

    def add(new):
        before = ITEMS[sid][-1]["seq"]
        for i, x in enumerate(new):
            x["seq"] = before + 1 + i
        ITEMS[sid] = ITEMS[sid] + new
        sp = span(new, before)
        pushed[0] += 1
        if flip and pushed[0] % 2:
            sp["history"] = HISTORY + "-other"
        send_all({"type": "items", "machine_id": mid, "session_id": sid, "items": new, **sp})
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        ASSISTANT[0].update(rev=(ASSISTANT[0].get("rev") or 1000) + 1, updated_at=now)
        push_machine(mid)

    for n in range(12, 12 + steps):
        if n % 4 == 0:  # a few words to the user, streamed, then written; the next request clears the live copy
            words = "在核对第 %d 处要哪些凭据，以及这台机器上的服务能不能给出这些凭据，然后接着看下一处。" % n
            for k in range(1, 11):
                time.sleep(0.2)
                send_all({"type": "delta", "machine_id": mid, "session_id": sid, "text": words[:len(words) * k // 10]})
            time.sleep(0.6)
            add([it("assistant", "text", 0, text=words)])
            ASSISTANT[0]["last_text"] = words
            time.sleep(0.4)
            send_all({"type": "delta", "machine_id": mid, "session_id": sid, "text": ""})
        time.sleep(0.8)
        add([it("assistant", "thinking", 0, text="先看看第 %d 处。" % n)])
        time.sleep(0.4)
        use, res = assistant_run_call(n)
        add([use])
        ASSISTANT[0]["last_text"] = "Read example note %d on the hub machine" % n
        time.sleep(1.2)
        add([res])


def last_turns(items, n):
    """The last n turns of items (each from a user's message on) and whether anything is left before them."""
    starts = [i for i, x in enumerate(items) if x.get("role") == "user" and x.get("kind") == "text"]
    cut = starts[-n] if len(starts) >= n else 0
    return items[cut:], cut > 0


def span(items, frm=None, to=None):
    out = {"history": HISTORY, "to_seq": to if to is not None else (items[-1]["seq"] if items else 0)}
    if frm is not None:
        out["from_seq"] = frm
    return out


# ---------- a bad network, on demand ----------
# MOCK_DELAY=<seconds>: every request and pong is that late (a weak network). At runtime, for UI tests:
#   GET /mock/delay?s=3   the same, from now on (0 turns it off)
#   GET /mock/down?s=8    the hub is gone for that long: open WebSockets drop, new connections are closed unanswered
NET = {"delay": float(os.environ.get("MOCK_DELAY", "0")), "down_until": 0.0}
# /mock/paging?on=1: pages of history as the hub cuts them (node.go PageTurns): the latest page and the backlog of a
# first subscribe hold the last 2 whole turns, an older page `turns` more; otherwise the whole history comes at once.
# ChatFollowTests' cold start at a saved place far up needs it (#597). /mock/reset turns it off.
PAGING = {"on": False}
SOCKETS = set()


# --- Files & Git (read-only browser: /machines/{mid}/file, fs, git/*). Made-up tree under each machine's home. ---
def mock_png(w=48, h=32):
    """A small gradient PNG for the image viewer (built here: no binary in the repo)."""
    import zlib
    rows = b"".join(b"\x00" + bytes(c for x in range(w) for c in (x * 255 // w, y * 255 // h, 160)) for y in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) +
                            chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")).decode()


MOCK_PNG = mock_png()

# MOCK_CHAT_IMAGES=1: the blog conversation gets a screenshot the agent took (an image item of its tool's result) and
# one it showed before its answer, for the chat's thumbnails and the image viewer. Made-up page, inline bytes; seqs
# renumbered so the list stays in order. Off by default so other screenshots keep their transcripts.
_shot = "toolu_mock_screenshot"
if os.environ.get("MOCK_CHAT_IMAGES"):
    ITEMS[BLOG] = ITEMS[BLOG][:-1] + [
        it("assistant", "tool_use", 13, tool_use_id=_shot, tool_name="mcp__browser__screenshot", tool_input={"url": "http://localhost:4321/"}),
        it("user", "tool_result", 13, tool_use_id=_shot, text="截图已保存"),
        it("user", "image", 13, tool_use_id=_shot, image={"mime": "image/png", "data": MOCK_PNG, "width": 48, "height": 32}),
        it("assistant", "image", 12, image={"mime": "image/png", "data": MOCK_PNG, "width": 48, "height": 32}),
    ] + ITEMS[BLOG][-1:]
    if os.environ.get("MOCK_CHAT_IMAGES") == "many":  # and a tall one you sent, for paging through different pictures
        ITEMS[BLOG] = ITEMS[BLOG][:1] + [
            it("user", "text", 14, text="首页在手机上是这样的，标题被挤到两行了"),
            it("user", "image", 14, image={"mime": "image/png", "data": mock_png(36, 72), "width": 36, "height": 72}),
        ] + ITEMS[BLOG][1:]
    for _i, _x in enumerate(ITEMS[BLOG]): _x["seq"] = ITEMS[BLOG][0]["seq"] + _i
MOCK_TREE = {
    "code/": None,
    "code/weather/": None,
    "code/weather/.gitignore": ".build/\n",
    "code/weather/README.md": "# Weather\n\nA small sample app: 当前温度、逐小时预报和主屏幕小组件。\n\n"
                              "<p align=\"center\"><img src=\"docs/icon.png\" alt=\"icon\"></p>\n\n- 今天的天气\n- `swift build`\n\n"
                              "## 开发\n\n```sh\nswift build\nswift test\n```\n",
    "code/weather/Package.swift": "// swift-tools-version:6.0\nimport PackageDescription\n\nlet package = Package(\n    name: \"Weather\",\n    targets: [.executableTarget(name: \"App\")]\n)\n",
    "code/weather/Sources/": None,
    "code/weather/Sources/App/": None,
    "code/weather/Sources/App/main.swift": "import Foundation\n\nlet city = CommandLine.arguments.dropFirst().first ?? \"Paris\"\nprint(\"Weather for \\(city): sunny, 21°C\")\n",
    "code/weather/Tests/": None,
    # The widget the weather conversation is building: Provider.swift holds its Edit (unstaged), WidgetView.swift is new
    # and staged (git/status below).
    "code/weather/WeatherWidget/": None,
    "code/weather/WeatherWidget/Provider.swift": "import WidgetKit\n\nstruct Provider: TimelineProvider {\n    func placeholder(in context: Context) -> WeatherEntry {\n"
                                                 "        WeatherEntry(date: .now, temperature: 21, rain: [])\n    }\n\n" + EDIT_NEW + "\n}\n",
    "code/weather/WeatherWidget/WidgetView.swift": "import SwiftUI\nimport WidgetKit\n\nstruct WidgetView: View {\n    let entry: WeatherEntry\n\n"
                                                   "    var body: some View {\n        Text(\"\\(entry.temperature)°\")\n            .font(.largeTitle)\n    }\n}\n",
    "code/weather/docs/": None,
    "code/weather/docs/icon.png": ("image/png", MOCK_PNG),
    "notes.txt": "Remember to water the plants.\n",
}
MOCK_REPO = "code/weather"
if os.environ.get("MOCK_FILE_LINKS"):
    preview = "# 文件预览链接回归\n\n" + "这段内容用于检查关闭链接后保留文件的阅读位置。\n\n" * 12
    preview += "[示例网页](https://example.com/file-preview)\n\n"
    if os.environ.get("MOCK_PORTS") == "1":
        preview += "[开发预览](http://localhost:%d/)\n\n" % DEV_PORT
    MOCK_TREE[MOCK_REPO + "/README.md"] = preview + MOCK_TREE[MOCK_REPO + "/README.md"]
    if os.environ.get("MOCK_FILES"):
        FILES[ROOT + "/README.md"] = preview + FILES[ROOT + "/README.md"]
MOCK_COMMITS = [{"hash": "%040x" % (0xa1b2c3d0 + i), "short": "%07x" % (0xa1b2c3d0 + i),
                 "subject": s, "author": "Sample Dev", "date": ago(hours=3 * i + 1),
                 **({"refs": "HEAD -> main, origin/main"} if i == 0 else {})}
                for i, s in enumerate(["Show the city name", "Add README", "Package skeleton"] +
                                      ["Tweak #%d" % n for n in range(40)])]
MOCK_DIFFS = {
    "Sources/App/main.swift": "diff --git a/Sources/App/main.swift b/Sources/App/main.swift\n--- a/Sources/App/main.swift\n+++ b/Sources/App/main.swift\n"
                              "@@ -1,3 +1,4 @@\n import Foundation\n \n-print(\"Weather: sunny\")\n+let city = CommandLine.arguments.dropFirst().first ?? \"Paris\"\n+print(\"Weather for \\(city): sunny, 21°C\")",
    "README.md": "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n@@ -1,2 +1,4 @@\n # Weather\n \n+A small sample app.\n+",
    "docs/icon.png": "diff --git a/docs/icon.png b/docs/icon.png\nnew file mode 100644\nBinary files /dev/null and b/docs/icon.png differ",
}


def mock_diff(rel, old, new):
    """A Git diff of one text file, from old to new ("" = a new file)."""
    import difflib
    lines = difflib.unified_diff(old.splitlines(True), new.splitlines(True), "a/" + rel if old else "/dev/null", "b/" + rel)
    return ("diff --git a/%s b/%s\n%s" % (rel, rel, "" if old else "new file mode 100644\n") + "".join(lines)).rstrip("\n")


def diff_counts(diff):
    """The added and deleted lines of a diff, as git/status counts them."""
    body = [l for l in diff.split("\n") if not l.startswith(("+++", "---"))]
    return {"added": sum(l.startswith("+") for l in body), "deleted": sum(l.startswith("-") for l in body)}


_widget = MOCK_TREE[MOCK_REPO + "/WeatherWidget/Provider.swift"]
MOCK_DIFFS["WeatherWidget/Provider.swift"] = mock_diff("WeatherWidget/Provider.swift", _widget.replace(EDIT_NEW, EDIT_OLD), _widget)
MOCK_DIFFS["WeatherWidget/WidgetView.swift"] = mock_diff("WeatherWidget/WidgetView.swift", "",
                                                         MOCK_TREE[MOCK_REPO + "/WeatherWidget/WidgetView.swift"])


def mock_home(mid):
    return next((m.get("home") for m in MACHINES if m["id"] == mid), None) or "/home/me"


def mock_abs(mid, path, cwd):
    home = mock_home(mid)
    path = (path or "").strip() or (cwd or "")
    if path == "~" or path.startswith("~/"): path = home + path[1:]
    elif not path.startswith("/") and cwd: path = cwd.rstrip("/") + "/" + path
    return home, "/" + "/".join(x for x in path.split("/") if x and x != ".")


def mock_rel(home, path):
    """The tree key of an absolute path (dirs end with /), or None outside the tree."""
    if path == home: return ""
    if not path.startswith(home + "/"): return None
    rel = path[len(home) + 1:]
    return rel + "/" if rel + "/" in MOCK_TREE else rel if rel in MOCK_TREE else None


def mock_children(rel):
    out = []
    for k in MOCK_TREE:
        if k.startswith(rel) and k != rel:
            rest = k[len(rel):]
            if rest.count("/") == 0 or (rest.count("/") == 1 and rest.endswith("/")): out.append(k)
    return sorted(out, key=lambda k: (not k.endswith("/"), k.lower()))


def mock_size(v):
    return 0 if v is None else len(base64.b64decode(v[1])) if isinstance(v, tuple) else len(v.encode())


GIT_PULL_STATE = {"behind": 28, "mode": "success", "pulls": 0}


def mock_files(p, q):
    """(json, status) for the files / Git endpoints, or None when p is not one of them."""
    parts = p.split("/")
    if not (p.startswith("/api/v1/machines/") and len(parts) >= 6): return None
    mid, what = parts[4], "/".join(parts[5:])
    if what not in ("file", "fs", "git/status", "git/diff", "git/show", "git/log"): return None
    if not machine_online(mid): return {"error": "%s: machine is offline" % mid}, 503
    arg = lambda k: (q.get(k) or [""])[0]
    if what in ("file", "fs"):
        home, path = mock_abs(mid, arg("path"), arg("cwd"))
        rel = mock_rel(home, path)
        if rel is None: return {"error": "open %s: no such file or directory" % path}, 502
        is_dir = rel == "" or rel.endswith("/")
        if what == "fs":
            if not is_dir: return {"error": "readdir %s: not a directory" % path}, 502
            ents = [{"name": k[len(rel):].rstrip("/"), "dir": k.endswith("/"), "size": mock_size(MOCK_TREE[k]),
                     "mtime": ago(hours=i + 1)} for i, k in enumerate(mock_children(rel))]
            return {"path": path, "entries": ents, "truncated": False}, 200
        name = path.rsplit("/", 1)[-1]
        if is_dir:
            return {"path": path, "name": name, "size": 0, "mime": "", "is_dir": True, "truncated": False,
                    "entries": [k[len(rel):] for k in mock_children(rel)]}, 200
        v = MOCK_TREE[rel]
        if isinstance(v, tuple):
            return {"path": path, "name": name, "size": mock_size(v), "mime": v[0], "data": v[1], "is_dir": False, "truncated": False}, 200
        mime = "text/markdown" if name.endswith(".md") else "text/plain"
        return {"path": path, "name": name, "size": mock_size(v), "mime": mime, "text": v, "is_dir": False, "truncated": False}, 200
    home, cwd = mock_abs(mid, arg("cwd"), "")
    root = home + "/" + MOCK_REPO
    if not (cwd == root or cwd.startswith(root + "/")):
        return ({"is_repo": False, "files": [], "commits": []}, 200) if what == "git/status" else ({"error": "not a git repository"}, 502)
    if what == "git/status":
        if os.environ.get("MOCK_GIT_PULL"):
            commits = MOCK_COMMITS[:30]
            if GIT_PULL_STATE["behind"] == 0:
                latest = dict(MOCK_COMMITS[0], hash="f" * 40, short="fffffff", subject="更新示例代码")
                commits = [latest] + commits[:29]
            files = [{"path": "Sources/App/main.swift", "index": ".", "worktree": "M", "added": 2, "deleted": 1}] if GIT_PULL_STATE["mode"] == "error" else []
            return {"is_repo": True, "root": root, "branch": "main", "head": commits[0], "upstream": "origin/main",
                    "ahead": 0, "behind": GIT_PULL_STATE["behind"], "stashes": 1, "commits": commits, "files": files}, 200
        return {"is_repo": True, "root": root, "branch": "main", "head": MOCK_COMMITS[0], "upstream": "origin/main",
                "ahead": 1, "behind": 0, "stashes": 1, "commits": MOCK_COMMITS[:30], "files": [
                    {"path": "Sources/App/main.swift", "index": "M", "worktree": "M", "added": 2, "deleted": 1, "binary": False},
                    {"path": "README.md", "index": ".", "worktree": "M", "added": 2, "deleted": 0, "binary": False},
                    {"path": "WeatherWidget/Provider.swift", "index": ".", "worktree": "M",
                     **diff_counts(MOCK_DIFFS["WeatherWidget/Provider.swift"]), "binary": False},
                    {"path": "WeatherWidget/WidgetView.swift", "index": "A", "worktree": ".",
                     **diff_counts(MOCK_DIFFS["WeatherWidget/WidgetView.swift"]), "binary": False},
                    {"path": "docs/icon.png", "index": "?", "worktree": "?", "added": 0, "deleted": 0, "binary": True}]
                + [{"path": rel, "index": ".", "worktree": "M", "added": 0, "deleted": 0, "binary": True} for rel in COMPARE_BLOBS]}, 200
    if what == "git/diff":
        return {"path": arg("path"), "diff": MOCK_DIFFS.get(arg("path"), ""), "truncated": False}, 200
    if what == "git/log":
        skip, limit = int(arg("skip") or 0), int(arg("limit") or 50)
        return {"commits": MOCK_COMMITS[skip:skip + limit], "has_more": skip + limit < len(MOCK_COMMITS)}, 200
    c = next((c for c in MOCK_COMMITS if c["hash"] == arg("hash")), None)
    if not c: return {"error": "unknown revision"}, 502
    return {"commit": dict(c, body="Made-up commit for the mock hub."),
            "files": [{"path": "Sources/App/main.swift", "index": "M", "worktree": ".", "added": 2, "deleted": 1, "binary": False},
                      {"path": "README.md", "index": "M", "worktree": ".", "added": 2, "deleted": 0, "binary": False}],
            "diff": MOCK_DIFFS["Sources/App/main.swift"] + "\n" + MOCK_DIFFS["README.md"], "truncated": False}, 200
# --- end of Files & Git ---


# --- Files & Git on Android (docs/android.md「对话里的文件和 Git」): a PDF in the tree, a tag in the history, the
# folders above the home (the browser can walk up to /), and with MOCK_FILES=1 the tree's files readable too (the
# big-file set answers …/file first). MOCK_TIME_OFFSET=+08:00: file and commit times carry the machine's own offset,
# as a real node sends them ("2026-10-31T13:58:40.205893083+08:00"), not Z.
def mock_pdf():
    """A small two-page PDF (made-up text, Helvetica, a coloured header and a chart), built here: no binary in the repo."""
    def esc(t): return t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    pages = [("Weather widget guide", ["Small: the temperature now.", "Medium: the temperature and the next 6 hours of rain.",
                                       "Both refresh every hour from the shared cache."], [0.2, 0.4, 0.8, 0.6, 0.3, 0.1]),
             ("Release checklist", ["Screenshots in light and dark.", "Widget gallery text in both sizes.",
                                    "A TestFlight build for the internal group."], [0.9, 0.7, 0.5, 0.5, 0.2, 0.4])]
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [%s] /Count %d >>" % (" ".join("%d 0 R" % (4 + 2 * i) for i in range(len(pages))), len(pages)),
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, (title, lines, bars) in enumerate(pages):
        ops = ["0.18 0.44 0.91 rg 48 742 499 64 re f", "1 1 1 rg BT /F1 24 Tf 64 766 Td (%s) Tj ET" % esc(title),
               "0.1 0.1 0.12 rg BT /F1 13 Tf 64 700 Td 22 TL"] + ["(%s) Tj T*" % esc(l) for l in lines] + ["ET"]
        for j, h in enumerate(bars):
            ops.append("%.2f 0.62 0.86 rg %d 360 52 %d re f" % (0.25 + 0.1 * j, 72 + 76 * j, int(220 * h)))
        ops.append("0.4 0.4 0.45 rg BT /F1 10 Tf 64 330 Td (Rain chance, next 6 hours) Tj ET")
        ops.append("0.5 0.5 0.55 rg BT /F1 10 Tf 280 48 Td (%d / %d) Tj ET" % (i + 1, len(pages)))
        stream = "\n".join(ops)
        objs.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (5 + 2 * i))
        objs.append("<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += ("%d 0 obj\n%s\nendobj\n" % (n, body)).encode()
    xref = len(out)
    out += ("xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)).encode()
    out += b"".join(("%010d 00000 n \n" % o).encode() for o in offsets)
    out += ("trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)).encode()
    return base64.b64encode(out).decode()


MOCK_TREE[MOCK_REPO + "/docs/guide.pdf"] = ("application/pdf", mock_pdf())
if os.environ.get("MOCK_SHEETS"):  # the table viewer's files (#1310), in the browser's tree too
    MOCK_TREE.setdefault(MOCK_REPO + "/data/", None)
    MOCK_TREE[MOCK_REPO + "/data/stations.csv"] = stations_csv()
    MOCK_TREE.setdefault(MOCK_REPO + "/reports/", None)
    MOCK_TREE[MOCK_REPO + "/reports/季度报告.xlsx"] = (MOCK_MIMES[".xlsx"], base64.b64encode(quarterly_xlsx()).decode())
if os.environ.get("MOCK_NOTEBOOK"):  # a Jupyter notebook for the web's viewer (#1407): Markdown with math, code, a table, a plot, an error
    _rows = [("华东", 120000, 128000, 141000), ("华北", 151337, 157011, 168133), ("海外", 245348, 244044, 249532)]
    _table = ("<table class=\"dataframe\"><thead><tr><th></th><th>区域</th><th>7 月</th><th>8 月</th><th>9 月</th></tr></thead><tbody>"
              + "".join("<tr><th>%d</th><td>%s</td><td>%d</td><td>%d</td><td>%d</td></tr>" % ((i,) + r) for i, r in enumerate(_rows)) + "</tbody></table>")
    _nb = {"nbformat": 4, "nbformat_minor": 5,
           "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3 (ipykernel)", "language": "python"}, "language_info": {"name": "python"}},
           "cells": [
               {"cell_type": "markdown", "metadata": {}, "source": ["# 第三季度收入分析\n", "\n", "环比增长按 $g = \\frac{x_9}{x_8} - 1$ 计算，数据是示例。"]},
               {"cell_type": "code", "execution_count": 1, "metadata": {}, "source": ["import pandas as pd\n", "df = pd.read_csv(\"data/revenue.csv\")  # 三个区域\n", "df.head()"],
                "outputs": [{"output_type": "execute_result", "execution_count": 1, "metadata": {}, "data": {"text/plain": ["  区域 ..."], "text/html": [_table]}}]},
               {"cell_type": "code", "execution_count": 2, "metadata": {}, "source": ["growth = df[\"9 月\"] / df[\"8 月\"] - 1\n", "print(growth.round(3).to_dict())\n", "ax = df.plot.bar(x=\"区域\")"],
                "outputs": [{"output_type": "stream", "name": "stdout", "text": ["{0: 0.102, 1: 0.071, 2: 0.023}\n"]},
                            {"output_type": "stream", "name": "stderr", "text": ["UserWarning: Glyph missing from current font.\n"]},
                            {"output_type": "display_data", "metadata": {}, "data": {"text/plain": ["<Figure size 640x480 with 1 Axes>"], "image/png": base64.b64encode(_bar_png(480, 200)).decode()}}]},
               {"cell_type": "code", "execution_count": 3, "metadata": {}, "source": ["df[\"10 月\"].sum()"],
                "outputs": [{"output_type": "error", "ename": "KeyError", "evalue": "'10 月'", "traceback": ["\u001b[0;31m---------------------------------------------------------------------------\u001b[0m",
                                                                                                          "\u001b[0;31mKeyError\u001b[0m                                  Traceback (most recent call last)",
                                                                                                          "Cell \u001b[0;32mIn[3], line 1\u001b[0m\n\u001b[0;32m----> 1\u001b[0m df[\u001b[38;5;124m\"10 月\"\u001b[39m]\u001b[38;5;241m.\u001b[39msum()",
                                                                                                          "\u001b[0;31mKeyError\u001b[0m: '10 月'"]}]},
               {"cell_type": "markdown", "metadata": {}, "source": ["## 结论\n", "\n", "- 华东增长最快\n", "- 海外基本持平"]},
           ]}
    MOCK_TREE.setdefault(MOCK_REPO + "/notebooks/", None)
    MOCK_TREE[MOCK_REPO + "/notebooks/收入分析.ipynb"] = json.dumps(_nb, ensure_ascii=False, indent=1)
if os.environ.get("MOCK_HTML"):  # an HTML page for the web's sandboxed preview (#1413): styles, a script, a remote and a local picture
    MOCK_TREE.setdefault(MOCK_REPO + "/reports/", None)
    MOCK_TREE[MOCK_REPO + "/reports/周报.html"] = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>天气 App 周报</title>
<link rel="stylesheet" href="周报.css">
<style>
  body { font: 15px/1.6 -apple-system, "PingFang SC", sans-serif; margin: 0; color: #1f2328; background: #f6f8fa; }
  header { background: linear-gradient(120deg, #1f3864, #1f6feb); color: #fff; padding: 28px 32px; }
  header h1 { margin: 0; font-size: 26px; } header p { margin: 4px 0 0; opacity: .85; }
  main { padding: 20px 32px; display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; }
  .card { background: #fff; border-radius: 12px; padding: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.08); }
  .card b { display: block; font-size: 28px; color: #1f6feb; } .warn b { color: #cf222e; }
  #js { grid-column: 1 / -1; padding: 10px 14px; border-radius: 8px; background: #fff8c5; }
  img { max-width: 100%; }
</style></head>
<body>
<header><h1>天气 App 周报</h1><p>第 45 周 · 示例数据</p></header>
<main>
  <div class="card">日活<b>+18%</b>比上周</div>
  <div class="card">崩溃率<b>0.12%</b>目标 0.2% 以下</div>
  <div class="card warn">差评<b>3</b>都和锁屏小组件有关</div>
  <div id="js">脚本没有运行（默认禁用脚本）</div>
  <div class="card"><img src="https://example.com/tracker.png" alt="远程图片（默认禁止联网）"></div>
  <div class="card"><img src="chart.png" alt="同目录的图片"></div>
  <div class="card"><a href="https://example.com/report">完整报告</a></div>
</main>
<script>document.getElementById("js").textContent = "脚本已运行：" + new Date(2026, 10, 4).toLocaleDateString("zh-CN");</script>
</body></html>
"""
    # files beside it, read through the hub into the preview (#1413)
    FILES["/Users/me/code/weather/reports/chart.png"] = _bar_png(480, 200)
    FILES["/Users/me/code/weather/reports/周报.css"] = ".card.warn { outline: 3px solid #cf222e; } header::after { content: '（样式来自 周报.css）'; font-size: 13px; opacity: .8; }".encode()
if os.environ.get("MOCK_MEDIA"):  # the web's media (#1422): a sound, an SVG, a HEIC this browser cannot draw (its thumbnail stands in)
    import math, struct as _st
    _rate, _secs = 22050, 3
    _pcm = b"".join(_st.pack("<h", int(9000 * math.sin(2 * math.pi * (440 + 220 * (i // (_rate // 2) % 3)) * i / _rate) * min(1, (_rate * _secs - i) / 2000))) for i in range(_rate * _secs))
    _wav = b"RIFF" + _st.pack("<I", 36 + len(_pcm)) + b"WAVEfmt " + _st.pack("<IHHIIHH", 16, 1, 1, _rate, _rate * 2, 2, 16) + b"data" + _st.pack("<I", len(_pcm)) + _pcm
    MOCK_TREE.setdefault(MOCK_REPO + "/media/", None)
    for _name, _data in (("提示音.wav", _wav), ("IMG_2048.heic", b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 512)):
        FILES[ROOT_MEDIA + _name] = _data
        MOCK_TREE[MOCK_REPO + "/media/" + _name] = (MOCK_MIMES[os.path.splitext(_name)[1]], base64.b64encode(_data).decode())
    MOCK_TREE[MOCK_REPO + "/media/logo.svg"] = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 120"><rect width="240" height="120" rx="20" fill="#1f6feb"/>'
                                                '<circle cx="60" cy="60" r="28" fill="#ffd33d"/><text x="104" y="72" font-family="sans-serif" font-size="34" font-weight="700" fill="#fff">天气</text>'
                                                '<script>alert(1)</script></svg>')
    if os.environ.get("MOCK_VIDEO_FILE"):
        MOCK_TREE[MOCK_REPO + "/media/preview.mp4"] = ("video/mp4", "")
# MOCK_COMPARE=1 (with MOCK_FILES): a changed Word file, deck and picture in the repository's status, and git/blob
# answering their staged (INDEX) / HEAD versions from the node's "cache", for the web's comparing (#1437).
COMPARE_BLOBS = {}
if os.environ.get("MOCK_COMPARE"):
    import io as _io, zipfile as _zf

    def _zip_edit(data, name, fn):
        src = _zf.ZipFile(_io.BytesIO(data))
        return _zip({n: (fn(src.read(n).decode()) if n == name else src.read(n)) for n in src.namelist()})

    _cache = "/Users/me/Library/Caches/persona/blobs/"
    _docx_new, _pptx_new = office_docx(), office_pptx()
    _docx_old = _zip_edit(_docx_new, "word/document.xml", lambda x: x.replace("+10.2%", "+9.8%").replace("6 个百分点", "4 个百分点").replace("海外区域接入本地天气数据源。", "海外区域先观望。"))
    _pptx_old = _zip_edit(_pptx_new, "ppt/slides/slide2.xml", lambda x: x.replace("日活提高 18%", "日活提高 12%").replace("锁屏小组件适配深色壁纸", "锁屏小组件"))
    for _rel, _new, _old in (("reports/季度报告.docx", _docx_new, _docx_old), ("reports/季度回顾.pptx", _pptx_new, _pptx_old),
                             ("assets/banner.png", _bar_png(480, 200), _bar_png(480, 200, (0.3, 0.5, 0.55, 0.7)))):
        FILES["/Users/me/code/weather/" + _rel] = _new
        _blob = _cache + hashlib.sha1(_old).hexdigest() + os.path.splitext(_rel)[1]
        FILES[_blob] = _old
        COMPARE_BLOBS[_rel] = _blob
        MOCK_TREE.setdefault(MOCK_REPO + "/" + _rel.rsplit("/", 1)[0] + "/", None)
# MOCK_TURN_IMAGES_WEB=1: turns whose tools brought pictures back, for the web's strip (#1540): nine in a
# finished review, one in the release notes, and two so far in the widget turn that is still working.
if os.environ.get("MOCK_TURN_IMAGES_WEB"):
    def _shot(name, png, tool, tid, ts, inp=None):
        return [it("assistant", "tool_use", ts, tool_use_id=tid, tool_name=tool, tool_input=inp or {}),
                it("user", "image", ts, tool_use_id=tid, image={"mime": "image/png", "data": base64.b64encode(png).decode(), "width": _png_size(png)[0], "height": _png_size(png)[1]}),
                it("user", "tool_result", ts, tool_use_id=tid, text=name)]

    def _png_size(png):
        return struct.unpack(">II", png[16:24])

    # built in conversation order: an item's seq is when it was made
    _ask = it("user", "text", 10, text="对一下设计稿：图标、小组件截图和网页预览，哪里不一致？")
    _review_shots = (_shot("icon", _bar_png(256, 256, (0.35, 0.6, 0.8, 0.95)), "Read", "ti-a", 9, {"file_path": "/Users/me/code/weather/docs/icon.png"})
                     + _shot("screen", _page_png(720, 450), "mcp__cua__screenshot", "ti-b", 8)
                     + _shot("page", _page_png(640, 400), "mcp__playwright__browser_take_screenshot", "ti-c", 7)
                     + _shot("figma", _bar_png(400, 300, (0.2, 0.8, 0.5, 0.9)), "mcp__figma__get_image", "ti-d", 6)
                     + _shot("codex", _bar_png(300, 300, (0.9, 0.6, 0.4, 0.2)), "view_image", "ti-e", 5, {"path": "/Users/me/code/weather/docs/widget-small.png"})
                     + _shot("medium", _bar_png(640, 300, (0.3, 0.45, 0.7, 0.85)), "Read", "ti-i", 5, {"file_path": "/Users/me/code/weather/docs/widget-medium.png"})
                     + _shot("lock", _page_png(300, 640), "Read", "ti-j", 5, {"file_path": "/Users/me/code/weather/docs/lock-screen.png"})
                     + _shot("dark", _bar_png(400, 400, (0.6, 0.4, 0.8, 0.5)), "mcp__cua__screenshot", "ti-k", 5)
                     + _shot("spec", _page_png(800, 500), "mcp__playwright__browser_take_screenshot", "ti-l", 5))
    ITEMS[REVIEW] = ITEMS[REVIEW] + [_ask] + _review_shots + [
        it("assistant", "text", 4, text="对过了：图标的圆角比设计稿小 2pt，小组件截图里降雨概率的字号偏大，网页预览和 Figma 一致。我把差异列在 `docs/design-diff.md` 里了。")]
    _ask = it("user", "text", 3, text="看下这张发布海报能不能用")
    ITEMS[RELEASE] = ITEMS.get(RELEASE, []) + [_ask] + _shot("poster", _page_png(420, 560), "Read", "ti-f", 2, {"file_path": "/Users/me/code/weather/release/poster.png"}) + [
        it("assistant", "text", 1, text="海报可以用，版本号和日期都对；右下角的二维码离边缘太近，建议往里挪 16px。")]
    _ask = it("user", "text", 1, text="截两张小组件的图对比一下深浅色")
    ITEMS[WIDGET] = ITEMS[WIDGET] + [_ask] + _shot("light", _page_png(360, 360), "mcp__cua__screenshot", "ti-g", 1) + _shot("dark", _bar_png(360, 360, (0.5, 0.7, 0.3, 0.6)), "mcp__cua__screenshot", "ti-h", 0)

if os.environ.get("MOCK_OFFICE"):  # the Office viewer's files (#1345): rendered in the browser, or converted by "LibreOffice"
    MOCK_TREE.setdefault(MOCK_REPO + "/reports/", None)
    MOCK_TREE[MOCK_REPO + "/reports/季度报告.docx"] = (MOCK_MIMES[".docx"], base64.b64encode(office_docx()).decode())
    MOCK_TREE[MOCK_REPO + "/reports/季度回顾.pptx"] = (MOCK_MIMES[".pptx"], base64.b64encode(office_pptx()).decode())
    MOCK_TREE[MOCK_REPO + "/reports/旧版说明.doc"] = ("application/msword", base64.b64encode(b"\xd0\xcf\x11\xe0 old word").decode())
    # Pages keeps a picture of the first page inside; this Keynote file has none, so it goes to "LibreOffice"
    MOCK_TREE[MOCK_REPO + "/reports/路线图.pages"] = ("application/vnd.apple.pages", base64.b64encode(_zip({"Index/Document.iwa": b"\x00" * 2048, "QuickLook/Thumbnail.png": _page_png()})).decode())
    MOCK_TREE[MOCK_REPO + "/reports/发布会.key"] = ("application/vnd.apple.keynote", base64.b64encode(_zip({"Index/Document.iwa": b"\x00" * 2048})).decode())
    FILES["/Users/me/Library/Caches/persona/convert/mock.pdf"] = base64.b64decode(mock_pdf())
# MOCK_OFFICE=1: made-up Word, Excel, PowerPoint and RTF files in docs/ for the QuickLook preview and its thumbnails.
if os.environ.get("MOCK_OFFICE"):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import mock_office
    for _name, _make in mock_office.SAMPLES.items():
        _body = _make()
        _ext = os.path.splitext(_name)[1]
        MOCK_TREE[MOCK_REPO + "/docs/" + _name] = _body if isinstance(_body, str) else _body.decode() if _ext == ".rtf" else (
            MOCK_MIMES.get(_ext, "audio/wav" if _ext == ".wav" else "application/octet-stream"), base64.b64encode(_body).decode())
# MOCK_TURN_IMAGES=one|many: the pictures the agent looked at in a turn, under its answer (docs/protocol.md「这一轮看过的图片」),
# with the Office files it made as cards. `many`: the blog conversation's last turn reads design pictures, a phone
# screenshot and a picture too big to keep (only its path), looks at the browser and the screen; the weather one is
# still at it (two so far); the assistant looked at a Mac's screen. `one`: the blog turn looked at one page. All
# pictures are drawn here (made-up pages, no binary in the repo).
def mock_shot(w, h, bg, bar, blocks, bar_h=0.12):
    """A made-up screenshot: a background, a top bar, and blocks given as (x0, y0, x1, y1, rgb) fractions of the page."""
    import zlib
    rows = [bytearray(bytes(bg) * w) for _ in range(h)]

    def rect(x0, y0, x1, y1, c):
        a, b = int(x0 * w), max(int(x0 * w) + 1, int(x1 * w))
        for y in range(int(y0 * h), min(h, max(int(y0 * h) + 1, int(y1 * h)))):
            rows[y][a * 3:b * 3] = bytes(c) * (b - a)
    rect(0, 0, 1, bar_h, bar)
    for blk in blocks: rect(*blk)
    raw = b"".join(b"\x00" + bytes(r) for r in rows)
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) +
                            chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")).decode()


def _cards(y0, y1, cols, c, gap=0.03, x0=0.06, x1=0.94):
    width = (x1 - x0 - gap * (cols - 1)) / cols
    return [(x0 + i * (width + gap), y0, x0 + i * (width + gap) + width, y1, c) for i in range(cols)]


SHOT_DESIGN = mock_shot(480, 300, (246, 247, 250), (30, 41, 59),
                        [(0.06, 0.2, 0.62, 0.27, (30, 41, 59)), (0.06, 0.31, 0.45, 0.35, (148, 163, 184)),
                         (0.06, 0.4, 0.94, 0.62, (99, 102, 241))] + _cards(0.68, 0.94, 3, (255, 255, 255)))
SHOT_DESKTOP = mock_shot(512, 320, (255, 255, 255), (226, 229, 234),
                         [(0.02, 0.03, 0.2, 0.09, (255, 255, 255)), (0.0, 0.12, 1, 0.2, (24, 24, 27)),
                          (0.08, 0.27, 0.6, 0.36, (24, 24, 27)), (0.08, 0.4, 0.42, 0.44, (113, 113, 122)),
                          (0.08, 0.5, 0.92, 0.72, (249, 115, 22))] + _cards(0.77, 0.96, 4, (244, 244, 245), x0=0.08, x1=0.92), bar_h=0.12)
SHOT_PHONE = mock_shot(195, 422, (250, 250, 250), (24, 24, 27),
                       [(0.08, 0.13, 0.7, 0.17, (24, 24, 27)), (0.08, 0.2, 0.92, 0.42, (20, 184, 166))] +
                       [(0.08, 0.46 + i * 0.1, 0.92, 0.53 + i * 0.1, (228, 228, 231)) for i in range(5)], bar_h=0.06)
SHOT_SCREEN = mock_shot(504, 328, (51, 65, 85), (30, 41, 59),
                        [(0.08, 0.14, 0.62, 0.8, (248, 250, 252)), (0.08, 0.14, 0.62, 0.2, (226, 232, 240)),
                         (0.11, 0.26, 0.5, 0.3, (100, 116, 139)), (0.11, 0.34, 0.58, 0.37, (203, 213, 225)),
                         (0.11, 0.4, 0.55, 0.43, (203, 213, 225)), (0.66, 0.3, 0.94, 0.72, (254, 243, 199)),
                         (0.3, 0.88, 0.7, 0.97, (71, 85, 105))], bar_h=0.04)
SHOT_PAGE = mock_shot(480, 300, (255, 251, 235), (120, 53, 15),
                      [(0.08, 0.2, 0.55, 0.28, (120, 53, 15)), (0.08, 0.34, 0.92, 0.38, (214, 211, 209)),
                       (0.08, 0.42, 0.85, 0.46, (214, 211, 209)), (0.08, 0.52, 0.48, 0.9, (251, 191, 36)),
                       (0.52, 0.52, 0.92, 0.9, (253, 230, 138))])


def shot(item_min, tid, data, w, h):
    return it("user", "image", item_min, tool_use_id=tid, image={"mime": "image/png", "data": data, "width": w, "height": h})


def looked(name, inp, result, ts_min, *pictures):
    """A call whose result carried pictures ((data, w, h) each), as the transcript splits them into image items."""
    items = tool(name, inp, result, ts_min)
    return items + [shot(ts_min, items[0]["tool_use_id"], *p) for p in pictures]


if os.environ.get("MOCK_TURN_IMAGES"):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import mock_office
    _blog = "/Users/me/code/blog"
    # In FILES (what …/stat, …/file and the thumbnails read), so the answer's paths are files and the pictures draw.
    for _rel, _data in (("design/首页.png", SHOT_DESIGN), ("screenshots/手机首页.png", SHOT_PHONE), ("design/横幅大图.png", SHOT_PAGE)):
        FILES[_blog + "/" + _rel] = base64.b64decode(_data)
    for _name in ("季度报告.docx", "逐小时预报.xlsx", "路线图.pptx"):
        FILES[_blog + "/docs/" + _name] = mock_office.SAMPLES[_name]()
    FILES[_blog + "/docs/首页对比.md"] = "# 首页对比\n\n编造的笔记。\n".encode()
    _ask = [it("user", "text", 9, text="首页按设计稿对一下，手机和桌面都看看，差别整理成文档和表格")]
    if os.environ["MOCK_TURN_IMAGES"] == "one":
        _ask += looked("mcp__jarvis__browser_look", {"machine": "studio"}, "已读取页面：首页", 8, (SHOT_DESKTOP, 512, 320))
        _ask += [it("assistant", "text", 6, text="桌面版首页和设计稿基本一致，只有横幅的圆角大了 4pt，已经改好。\n\n"
                                                    "对比记录在 `" + _blog + "/docs/季度报告.docx`。")]
    else:
        _ask += looked("Read", {"file_path": _blog + "/design/首页.png"}, "", 9, (SHOT_DESIGN, 480, 300))
        _ask += looked("mcp__jarvis__browser_look", {"machine": "studio"}, "已读取页面：首页", 8, (SHOT_DESKTOP, 512, 320))
        _ask += looked("Read", {"file_path": _blog + "/screenshots/手机首页.png"}, "", 8, (SHOT_PHONE, 195, 422))
        _ask += tool("Read", {"file_path": _blog + "/design/横幅大图.png"}, "", 8)  # too big to keep: only its path
        _ask += looked("mcp__jarvis__computer_state", {"machine": "studio", "app": "Safari"}, "Safari — 首页", 7, (SHOT_SCREEN, 504, 328))
        _ask += looked("Read", {"file_path": _blog + "/design/首页.png"}, "", 7, (SHOT_DESIGN, 480, 300))  # the same file again
        _ask += tool("Bash", {"command": "python3 scripts/compare.py", "description": "生成对比表"}, "wrote docs/逐小时预报.xlsx", 6)
        _ask += [it("assistant", "text", 5, text="对完了，桌面版和设计稿一致，手机上有两处差别：\n\n"
                                                    "1. 标题在 390pt 宽时换成了两行，设计稿是一行\n2. 卡片之间的间距少了 4pt\n\n"
                                                    "整理好了：\n\n- 对比文档 `" + _blog + "/docs/季度报告.docx`\n"
                                                    "- 差异表 `" + _blog + "/docs/逐小时预报.xlsx`\n- 讲解用的幻灯片 `" + _blog + "/docs/路线图.pptx`\n\n"
                                                    "笔记在 `" + _blog + "/docs/首页对比.md`。")]
        # Still at it: two pictures so far, the third call running.
        ITEMS[WIDGET] = ITEMS[WIDGET][:-1] + looked("mcp__jarvis__computer_state", {"machine": "macbook", "app": "Simulator"},
                                                     "Simulator — 小组件", 2, (SHOT_PHONE, 195, 422)) + [
            it("assistant", "text", 1, text="小号布局截好了，降雨条比设计稿高了一点，我再看一下中号的。")] + looked(
            "Read", {"file_path": "/Users/me/code/weather/docs/icon.png"}, "", 1, (SHOT_DESIGN, 480, 300)) + [
            it("assistant", "tool_use", 0, tool_use_id="toolu_mock_running_shot", tool_name="mcp__jarvis__computer_state",
               tool_input={"machine": "macbook", "app": "Simulator"})]
        ITEMS[ASK1] = ITEMS[ASK1] + [it("user", "text", 3, text="看看 Studio 上现在开着什么")] + looked(
            "mcp__jarvis__computer_state", {"machine": "studio"}, "屏幕上：Safari（首页）、备忘录", 2, (SHOT_SCREEN, 504, 328)) + [
            it("assistant", "text", 1, text="Studio 上开着 Safari（博客首页）和备忘录，备忘录里是一张发布前的检查清单。")]
    ITEMS[BLOG] = ITEMS[BLOG] + _ask  # it() numbers lines in order: appended ones come after
# MOCK_RENDER=1: formulas and a diagram (docs/ios.md「公式和图」): the last turn of the release-notes conversation, and docs/算法.md.
RENDER_MD = ("降雨概率按逻辑回归估：$p = \\sigma(w^\\top x + b)$，其中 \\(\\sigma(z) = 1/(1+e^{-z})\\)。损失是交叉熵：\n\n"
             "$$\nL = -\\frac{1}{n}\\sum_{i=1}^{n} \\big[y_i \\log p_i + (1-y_i)\\log(1-p_i)\\big]\n$$\n\n"
             "刷新流程：\n\n```mermaid\nflowchart LR\n  A[小组件请求] --> B{缓存新鲜?}\n  B -- 是 --> C[读缓存]\n"
             "  B -- 否 --> D[请求预报 API]\n  D --> E[写缓存]\n  E --> C\n```\n\n"
             "费用大约 $5 到 $10 一个月（这不是公式）。写错的公式会显示原文：$\\frac{1}{$。")
if os.environ.get("MOCK_RENDER"):
    ITEMS[RELEASE] = ITEMS.get(RELEASE, []) + [it("user", "text", 1, text="用公式讲讲降雨概率是怎么算的，再画一下刷新流程"),
                                               it("assistant", "text", 0, text=RENDER_MD)]
    MOCK_TREE[MOCK_REPO + "/docs/"] = None
    MOCK_TREE[MOCK_REPO + "/docs/算法.md"] = "# 降雨预报的算法\n\n" + RENDER_MD + (
        "\n\n## 时序\n\n```mermaid\nsequenceDiagram\n  participant W as 小组件\n  participant A as App\n  participant S as 服务器\n"
        "  W->>A: 时间线请求\n  A->>S: GET /v1/forecast\n  S-->>A: 6 小时预报\n  A-->>W: Timeline\n```\n")
MOCK_TREE["Desktop/"] = None  # listed, but macOS keeps it from jarvisd (mock_denied)
MOCK_COMMITS[2]["refs"] = "tag: v0.1.0"
TIME_OFFSET = os.environ.get("MOCK_TIME_OFFSET", "")


def mock_offset_times(value, key=None):
    """A copy of an answer with every Z time (mtime, date) in the MOCK_TIME_OFFSET zone; files get nanoseconds as Go writes them."""
    if isinstance(value, dict): return {k: mock_offset_times(v, k) for k, v in value.items()}
    if isinstance(value, list): return [mock_offset_times(v) for v in value]
    if key not in ("mtime", "date") or not isinstance(value, str) or not value.endswith("Z"): return value
    sign, hh, mm = TIME_OFFSET[0], int(TIME_OFFSET[1:3]), int(TIME_OFFSET[4:6])
    zone = timezone((-1 if sign == "-" else 1) * timedelta(hours=hh, minutes=mm))
    t = datetime.fromisoformat(value[:-1] + "+00:00").astimezone(zone)
    frac = ".%09d" % (t.microsecond * 1000) if key == "mtime" else ""
    return t.strftime("%Y-%m-%dT%H:%M:%S") + frac + TIME_OFFSET


def mock_above_home(p, q):
    """…/fs and …/file of a folder above the machine's home ("/", "/Users"): it holds the next folder down."""
    parts = p.split("/")
    if not (p.startswith("/api/v1/machines/") and len(parts) == 6 and parts[5] in ("fs", "file")): return None
    home, path = mock_abs(parts[4], (q.get("path") or [""])[0], (q.get("cwd") or [""])[0])
    top = path.rstrip("/")
    if path == home or not (home + "/").startswith(top + "/"): return None
    child = home[len(top) + 1:].split("/")[0]
    if parts[5] == "fs":
        return {"path": path, "entries": [{"name": child, "dir": True, "size": 0, "mtime": ago(days=40)}], "truncated": False}, 200
    return {"path": path, "name": top.rsplit("/", 1)[-1] or "/", "size": 0, "mime": "", "is_dir": True, "truncated": False,
            "entries": [child + "/"]}, 200


def mock_denied(p, q):
    """…/fs and …/file in ~/Desktop: the node's explanation of macOS refusing a protected folder (explainDenied)."""
    parts = p.split("/")
    if not (p.startswith("/api/v1/machines/") and len(parts) == 6 and parts[5] in ("fs", "file")): return None
    home, path = mock_abs(parts[4], (q.get("path") or [""])[0], (q.get("cwd") or [""])[0])
    if not (path == home + "/Desktop" or path.startswith(home + "/Desktop/")): return None
    return {"error": "macOS 不让 Jarvis 读「桌面」文件夹里的文件。要读的话，在这台 Mac 的「系统设置 › 隐私与安全性 › 完全磁盘访问权限」里"
                     "打开 sshd-keygen-wrapper（Jarvis 经 ssh 在这台 Mac 上运行），或者把文件放到别的文件夹（open %s: operation not permitted）" % path}, 502


_mock_files_tree = mock_files


def mock_files(p, q):
    answer = mock_denied(p, q) or mock_above_home(p, q) or _mock_files_tree(p, q)
    if answer and TIME_OFFSET and answer[1] == 200: answer = (mock_offset_times(answer[0]), 200)
    return answer


if FILES:
    _file_read_big = file_read

    def file_read(path, cwd, offset, stream=False):
        """The big-file set first; the browser's tree (images, the PDF, folders) for anything it does not have."""
        found = _file_read_big(path, cwd, offset, stream)
        if found or offset: return found
        answer = mock_files("/api/v1/machines/macbook/file", {"path": [path], "cwd": [cwd]})
        return answer[0] if answer and answer[1] == 200 else None


def mock_file_bytes(mid, q, text=False):
    """(bytes, mime) of a file for …/file/download and …/file/thumb: the big-file set's videos, then the browser's tree
    (images, the PDF, the Office samples; text files only when `text`). (None, "") when there is none."""
    path, cwd = q.get("path", [""])[0], q.get("cwd", [""])[0]
    value = FILES.get(file_path(path, cwd))
    if isinstance(value, bytes): return value, mock_mime(file_path(path, cwd))
    home, full = mock_abs(mid, path, cwd)
    v = MOCK_TREE.get(mock_rel(home, full) or "")
    if isinstance(v, tuple): return base64.b64decode(v[1]), v[0]
    if isinstance(v, str) and (text or full.endswith(".rtf")): return v.encode(), "text/plain"
    return None, ""


def file_streamed(f, q):
    """GET …/file?stream=1 (hub feature file_stream): a binary file described, its bytes left to …/file/download."""
    if (q.get("stream") or [""])[0] != "1" or "data" not in f: return f
    f = {k: v for k, v in f.items() if k != "data"}
    f.update({"stream": True, "truncated": False, "revision": "mock-%d" % f.get("size", 0)})
    return f


def net_control(path, q):
    """Handles /mock/delay and /mock/down; True if it was one of them."""
    if path == "/mock/delay":
        NET["delay"] = float(q.get("s", ["0"])[0])
        return True
    if path == "/mock/down":
        NET["down_until"] = time.time() + float(q.get("s", ["5"])[0])
        for sock in list(SOCKETS):
            try: sock.shutdown(2)
            except OSError: pass
        return True
    return False


# ---------- live churn (LiveUpdateTests) ----------
# GET /mock/churn?n=20&ms=300&steps=1: n rounds, ms apart, of what a busy hub pushes: every machine's sessions again (the
# working ones with a new last line and time, two of them trading working / idle so the order of spaces moves), the
# machine list (a new last_seen), and `steps` new steps in the turn of each conversation a connection has open. GET
# /mock/churned tells how many rounds have gone out. &final=1: then the turn ends (a last reply, the working agents
# done; counted as one more round). For checking that what the user is doing survives the updates.
# &inbox=1: each round also changes an inbox item (a new Feishu message: the inbox's 需要你 count changes every other
# round) and pushes `inbox`, and pushes the pending interactions again; &waiting=1: one more interaction comes and goes
# (the waiting count changes every round, its card shows and goes on the Agents list). The real hub does both all day;
# the tab bar's and the shell's badges read them, the mock's other pushes never touched them.
# &real=1: what else the real hub's pushes change (recorded 2026-11-01: a push of some machine's agents every 2 s, nearly
# half of them in a new order): the working agents' last line alternates between one line and two (the row's height),
# and one of them finishes and starts again every three rounds (its space changes rank). ScrollUnderPushTests.
# MOCK_CHURN=1 also puts a screenshot (a tool result image) in the middle of the first conversation's work.
# MOCK_HUB_UPDATE=available|waiting|notice|held|docker|docker-pinned: the hub's version and its updating itself
# (docs/hub-update.md): a newer release to install (auto-update off), an update waiting for two busy agents, 「自动更新已开启」
# told for the first time, a newer release auto-update holds back (its code does not contain the hub's commit, with
# the held line in the history), or a Docker hub with a newer image (on :latest, or on a pinned version tag). Unset:
# GET /api/v1/hub/update is 404 (a hub from before), no line anywhere.
HUB_UPDATE_MODE = os.environ.get("MOCK_HUB_UPDATE", "")
HUB_UPDATE = {}


def hub_update_state():
    if not HUB_UPDATE:
        latest = {"version": "v0.3.1-4-gdef5678-202611030900", "build": 202611030900, "released": ago(minutes=40),
                  "notes": "会话列表改成增量推送，更省电；灵动岛偶尔不更新的问题修好了。", "newer": True, "bad": False}
        HUB_UPDATE.update({"version": "v0.3.0-12-gabc1234-202611021500", "build": 202611021500, "channel": "release",
                           "can_update": True, "latest": latest, "state": "available", "busy": [], "auto": False,
                           "auto_notice": False, "last_check": ago(minutes=20), "confirmed": True})
        if HUB_UPDATE_MODE == "waiting":
            HUB_UPDATE.update(state="waiting_idle", auto=True, busy=[
                {"machine_id": "macbook", "machine": "MacBook", "session_id": "a1f3c2d4-0000-4000-8000-000000000001", "title": "给天气 App 加主屏幕小组件"},
                {"machine_id": "server", "machine": "构建服务器", "session_id": "b2", "title": "整理发布脚本"}])
        elif HUB_UPDATE_MODE == "held":
            HUB_UPDATE.update(auto=True)
            HUB_UPDATE["latest"] = dict(latest, held=HELD_REASON)
        elif HUB_UPDATE_MODE == "notice":
            HUB_UPDATE.update(state="idle", auto=True, auto_notice=True)
            HUB_UPDATE["latest"] = dict(latest, version=HUB_UPDATE["version"], build=HUB_UPDATE["build"], newer=False)
        elif HUB_UPDATE_MODE in ("docker", "docker-pinned"):
            pinned = HUB_UPDATE_MODE == "docker-pinned"
            HUB_UPDATE.update(version="0.3.0", build=0, channel="docker", can_update=False, auto=False,
                              why_not="Docker 里的 hub 由新镜像更新（docker compose pull && docker compose up -d）",
                              image={"name": "ghcr.io/owner/jarvis", "tag": "0.3.0" if pinned else "latest", "pinned": pinned})
            HUB_UPDATE["latest"] = {"version": "0.3.1", "build": 0, "newer": True, "bad": False}
    return HUB_UPDATE


HELD_REASON = "新版本（提交 def56789）不包含这个 hub 正在运行的提交 abc12345：发布用的代码比这里的旧，或在另一条分支上，自动装了会退回"


def hub_update_history():
    held = [{"from_version": "v0.3.0-12-gabc1234-202611021500", "to_version": "v0.3.1-4-gdef5678-202611030900", "to_build": 202611030900,
             "started": ago(minutes=20), "ended": ago(minutes=20), "result": "held", "reason": HELD_REASON, "auto": True}]
    return (held if HUB_UPDATE_MODE == "held" else []) + HUB_UPDATE_HISTORY  # newest first, like the hub


def set_hub_update_mode(mode):
    global HUB_UPDATE_MODE
    HUB_UPDATE_MODE = mode
    HUB_UPDATE.clear()


HUB_UPDATE_HISTORY = [
    {"from_version": "v0.2.9-30-g1111111-202610311200", "to_version": "v0.3.0-12-gabc1234-202611021500", "to_build": 202611021500,
     "started": ago(hours=20), "ended": ago(hours=20), "result": "updated", "auto": True},
    {"from_version": "v0.2.9-30-g1111111-202610311200", "to_version": "v0.3.0-9-g2222222-202611011800", "to_build": 202611011800,
     "started": ago(hours=40), "ended": ago(hours=40), "result": "rolled_back", "reason": "这些机器 2 分钟内没连回来：构建服务器", "auto": True},
]

MOCK_SKILLS = [{"name": "open-lark", "description": "Feishu / Lark through Open Lark's agent API: messages, docs, calendar, tasks.", "source": "user"},
               {"name": "weekly-report", "description": "Draft the week's report from the calendar, docs and chats.", "source": "user"}]

LIVE = []  # (send, subscribed session ids) of each open WebSocket


def sessions_for_delta_app(obj, have):
    """A machine's whole list as an app on the delta protocol gets it (hub/sessions_push.go): the first one whole,
    without the Codex history; then the sessions new or different and the ids gone; None when nothing changed."""
    m = obj["machine_id"]
    old = have.get(m)
    shown = [s for s in obj["sessions"] if s.get("source_kind") != "codex_history" or (old is not None and s["session_id"] in old)]
    enc = {s["session_id"]: json.dumps(s, sort_keys=True, ensure_ascii=False) for s in shown}
    have[m] = enc
    if old is None:
        return dict(obj, sessions=shown)
    upsert = [s for s in shown if old.get(s["session_id"]) != enc[s["session_id"]]]
    remove = sorted(i for i in old if i not in enc)
    if not upsert and not remove:
        return None
    return {"type": "sessions_delta", "machine_id": m, "upsert": upsert, "remove": remove}
CHURN = {"rounds": 0}
CHURN_ITEMS = {}  # each conversation's items before churn added to them (/mock/reset puts them back)
CHURN_INBOX = []  # the inbox before churn changed it (/mock/reset puts it back)


def png(w, h, rgb):
    """A plain w×h PNG of one color (stdlib only)."""
    import zlib
    raw = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))
    def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


# MOCK_SCREEN=fake (#1322): the live screen's 5900 goes to a Screen Sharing of the mock's own instead of this Mac's: it
# signs in with VeNCrypt Plain (noVNC asks for an account and a password, as for macOS's), takes FAKE_SCREEN's account
# and password (GET /mock/screen-password?p=… changes the password: the Mac's was changed), then shows one frame.
FAKE_SCREEN = {"account": "me", "password": "mock-pass", "port": 0, "signins": [], "typed": "",  # typed: keys after signing in
               "pointer": None, "clicks": [], "clipboard": "", "conns": [], "frames": 0}
FAKE_W, FAKE_H = 480, 300


def fake_frame(t=0):
    """The mock Mac's desktop as rows of (r, g, b): a gradient, a window, and a box that moves with t (animated)."""
    px = []
    bx, by = 80 + (t * 7) % 300, 120 + (t * 3) % 120
    for y in range(FAKE_H):
        for x in range(FAKE_W):
            if bx <= x < bx + 40 and by <= y < by + 40: px.append((255, 159, 10))
            elif 60 <= x < 420 and 50 <= y < 250: px.append((236, 236, 238) if y < 74 else (250, 250, 252))
            else: px.append((40 + y // 6, 90 + y // 8, 160))
    return px


def zrle_rect(px, W, x, y, w, h, z):
    """ZRLE for (x, y, w, h) of px (rows of W): solid, packed palette or raw tiles, through the connection's zlib z."""
    out = b""
    for ty in range(y, y + h, 64):
        for tx in range(x, x + w, 64):
            tw, th = min(64, x + w - tx), min(64, y + h - ty)
            tile = [px[(ty + j) * W + tx + i] for j in range(th) for i in range(tw)]
            cols = list(dict.fromkeys(tile))
            cp = lambda c: bytes([c[2], c[1], c[0]])
            if len(cols) == 1:
                out += b"\x01" + cp(cols[0])
            elif len(cols) <= 16:
                bits = 1 if len(cols) == 2 else 2 if len(cols) <= 4 else 4
                out += bytes([len(cols)]) + b"".join(cp(c) for c in cols)
                for j in range(th):
                    acc = n = 0; row = b""
                    for i in range(tw):
                        acc = acc << bits | cols.index(tile[j * tw + i]); n += bits
                        if n == 8: row += bytes([acc]); acc = n = 0
                    if n: row += bytes([acc << (8 - n)])
                    out += row
            else:
                out += b"\x00" + b"".join(cp(c) for c in tile)
    comp = z.compress(out) + z.flush(zlib.Z_SYNC_FLUSH)
    return struct.pack(">I", len(comp)) + comp


def fake_screen_sharing():
    """Listens on 127.0.0.1 and serves RFB 3.8 as macOS's Screen Sharing offers it: Apple Remote Desktop's sign-in (30;
    the AES through openssl) and VeNCrypt Plain; ZRLE when asked for, else Raw. Its port is FAKE_SCREEN["port"]."""
    import socket, shutil, subprocess, random as _r

    ard = bool(shutil.which("openssl"))

    def exact(c, n):
        b = b""
        while len(b) < n:
            got = c.recv(n - len(b))
            if not got: raise OSError("closed")
            b += got
        return b

    def signed_in(c, user, pw):
        ok = user == FAKE_SCREEN["account"] and pw == FAKE_SCREEN["password"]
        FAKE_SCREEN["signins"].append({"account": user, "ok": ok})  # never the password
        if not ok:
            why = b"Authentication failed"
            c.sendall(struct.pack(">I", 1) + struct.pack(">I", len(why)) + why)
        return ok

    def serve(c):
        lock = threading.Lock()
        conn = {"sock": c, "lock": lock}
        try:
            c.sendall(b"RFB 003.889\n"); exact(c, 12)
            types = [30, 19] if ard else [19]
            c.sendall(bytes([len(types)] + types))
            kind = exact(c, 1)[0]
            if kind == 30:  # ARD: Diffie-Hellman, then the account and password sealed with AES-128 by its MD5
                p = _r.getrandbits(1024) | (1 << 1023) | 1
                y = _r.getrandbits(1000)
                c.sendall(b"\x00\x02" + struct.pack(">H", 128) + p.to_bytes(128, "big") + pow(2, y, p).to_bytes(128, "big"))
                sealed, theirs = exact(c, 128), exact(c, 128)
                key = hashlib.md5(pow(int.from_bytes(theirs, "big"), y, p).to_bytes(128, "big")).digest()
                block = subprocess.run(["openssl", "enc", "-d", "-aes-128-ecb", "-nopad", "-K", key.hex()],
                                       input=sealed, capture_output=True).stdout
                user, pw = block[:64].split(b"\0")[0].decode(errors="replace"), block[64:].split(b"\0")[0].decode(errors="replace")
            elif kind == 19:  # VeNCrypt 0.2, Plain
                c.sendall(bytes([0, 2])); exact(c, 2); c.sendall(bytes([0]))
                c.sendall(bytes([1]) + struct.pack(">I", 256)); exact(c, 4)
                ulen, plen = struct.unpack(">II", exact(c, 8))
                user, pw = exact(c, ulen).decode(), exact(c, plen).decode()
            else:
                return
            if not signed_in(c, user, pw): return
            c.sendall(struct.pack(">I", 0)); exact(c, 1)  # SecurityResult ok; ClientInit
            fmt = struct.pack(">BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
            name = b"Mock Mac"
            c.sendall(struct.pack(">HH", FAKE_W, FAKE_H) + fmt + struct.pack(">I", len(name)) + name)
            FAKE_SCREEN["conns"].append(conn)
            encodings, z, t, sent = [], zlib.compressobj(6), 0, False
            frame = fake_frame()

            def update(rects):
                body = b""
                for (x, y, w, h) in rects:
                    if 16 in encodings:
                        body += struct.pack(">HHHHi", x, y, w, h, 16) + zrle_rect(frame, FAKE_W, x, y, w, h, z)
                    else:
                        body += struct.pack(">HHHHi", x, y, w, h, 0) + b"".join(
                            bytes([*frame[(y + j) * FAKE_W + x + i][::-1], 0]) for j in range(h) for i in range(w))
                with lock:
                    c.sendall(struct.pack(">BxH", 0, len(rects)) + body)
                FAKE_SCREEN["frames"] += 1

            while True:  # SetPixelFormat 20, SetEncodings 4 + 4n, FramebufferUpdateRequest 10, key 8, pointer 6, cut 8 + n
                kind = exact(c, 1)[0]
                if kind == 0: exact(c, 19)
                elif kind == 2:
                    exact(c, 1); n = struct.unpack(">H", exact(c, 2))[0]
                    encodings = list(struct.unpack(">%di" % n, exact(c, 4 * n)))
                elif kind == 3:
                    exact(c, 9)
                    if not sent:
                        sent = True
                        update([(0, 0, FAKE_W, FAKE_H)])
                    elif os.environ.get("MOCK_SCREEN_ANIMATE") == "1":  # a box moving at ~30 frames a second
                        time.sleep(1 / 30)
                        old = (80 + (t * 7) % 300, 120 + (t * 3) % 120)
                        t += 1
                        frame = fake_frame(t)
                        ms = int(time.time() * 1000) & 0xffffff  # when it was sent, for the app to measure (RFBFrameSink)
                        frame[0], frame[1] = (255, 0, 255), (ms >> 16, (ms >> 8) & 255, ms & 255)
                        new = (80 + (t * 7) % 300, 120 + (t * 3) % 120)
                        x0, y0 = min(old[0], new[0]), min(old[1], new[1])
                        update([(0, 0, 2, 1), (x0, y0, min(FAKE_W - x0, abs(new[0] - old[0]) + 40), min(FAKE_H - y0, abs(new[1] - old[1]) + 40))])
                elif kind == 4:  # a key: what is typed on the lock screen (一键解锁, #1507 a-2), Return as \n
                    down, _, key = struct.unpack(">BHI", exact(c, 7))
                    if down and key == 0xff0d: FAKE_SCREEN["typed"] += "\n"
                    elif down and (0x20 <= key <= 0xff): FAKE_SCREEN["typed"] += chr(key)
                    elif down and key >= 0x01000000: FAKE_SCREEN["typed"] += chr(key - 0x01000000)
                    if FAKE_SCREEN["typed"].endswith(FAKE_SCREEN["password"] + "\n"):  # the right password: unlocked
                        for m in MACHINES:
                            if m.get("computer", {}).get("desktop") == "locked":
                                m["computer"] = {**COMPUTER_STATES["ready"], "enabled": True}
                elif kind == 5:  # the pointer, and where it went down and up
                    mask, x, y = struct.unpack(">BHH", exact(c, 5))
                    last = FAKE_SCREEN["pointer"] or (0, 0, 0)
                    if (last[2] & 1) != (mask & 1): FAKE_SCREEN["clicks"].append({"down": bool(mask & 1), "x": x, "y": y})
                    if mask & 4 and not last[2] & 4: FAKE_SCREEN["clicks"].append({"right": True, "x": x, "y": y})
                    if mask & 24: FAKE_SCREEN["clicks"].append({"scroll": "up" if mask & 8 else "down", "x": x, "y": y})
                    FAKE_SCREEN["pointer"] = (x, y, mask)
                elif kind == 6:  # the client's clipboard
                    exact(c, 3); n = struct.unpack(">I", exact(c, 4))[0]
                    FAKE_SCREEN["clipboard"] = exact(c, n).decode("latin-1")
                else: return
        except OSError:
            pass
        finally:
            if conn in FAKE_SCREEN["conns"]: FAKE_SCREEN["conns"].remove(conn)
            c.close()

    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0)); srv.listen(8)
    FAKE_SCREEN["port"] = srv.getsockname()[1]

    def accept():
        while True:
            c, _ = srv.accept()
            threading.Thread(target=serve, args=(c,), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()


def fake_screen_clip(text):
    """The mock Mac copies text: its clipboard goes to the connected clients (ServerCutText)."""
    b = text.encode("latin-1", "replace")
    for conn in list(FAKE_SCREEN["conns"]):
        try:
            with conn["lock"]: conn["sock"].sendall(bytes([3, 0, 0, 0]) + struct.pack(">I", len(b)) + b)
        except OSError: pass


if os.environ.get("MOCK_SCREEN") == "fake":
    fake_screen_sharing()


def calculator_png(w=230, h=408):
    """A made-up Calculator window showing 42, drawn here (stdlib only): the screenshot computer_state brings back."""
    import zlib
    px = bytearray(bytes((28, 28, 30)) * w * h)

    def fill(x0, y0, x1, y1, c):
        x0, x1 = max(0, int(x0)), min(w, int(x1))
        for y in range(max(0, int(y0)), min(h, int(y1))):
            if x1 > x0: px[(y * w + x0) * 3:(y * w + x1) * 3] = bytes(c) * (x1 - x0)

    def disc(cx, cy, r, c):
        for y in range(cy - r, cy + r + 1):
            dx = int((r * r - (y - cy) ** 2) ** 0.5)
            fill(cx - dx, y, cx + dx + 1, y + 1, c)

    def digit(x, y, segs, dw=34, dh=56, t=7):  # seven segments: a top, b c right, d bottom, e f left, g middle
        white = (255, 255, 255)
        parts = {"a": (x + t, y, x + dw - t, y + t), "b": (x + dw - t, y + t, x + dw, y + dh // 2),
                 "c": (x + dw - t, y + dh // 2, x + dw, y + dh - t), "d": (x + t, y + dh - t, x + dw - t, y + dh),
                 "e": (x, y + dh // 2, x + t, y + dh - t), "f": (x, y + t, x + t, y + dh // 2),
                 "g": (x + t, y + dh // 2 - t // 2, x + dw - t, y + dh // 2 + t // 2 + 1)}
        for k in segs: fill(*parts[k], white)

    for i, c in enumerate([(255, 95, 87), (254, 188, 46), (40, 200, 64)]):  # the window's three buttons
        disc(18 + i * 20, 16, 6, c)
    digit(134, 78, "fgbc")   # 4
    digit(178, 78, "abged")  # 2
    d, gap, top = 44, 8, 150
    for row in range(5):
        for col in range(4):
            c = (255, 159, 10) if col == 3 else (165, 165, 165) if row == 0 else (51, 51, 51)
            cx, cy = 12 + col * (d + gap) + d // 2, top + row * (d + gap) + d // 2
            if row == 4 and col == 0:  # 0 is twice as wide
                disc(cx, cy, d // 2, c); disc(cx + d + gap, cy, d // 2, c); fill(cx, cy - d // 2, cx + d + gap, cy + d // 2 + 1, c)
            elif not (row == 4 and col == 1):
                disc(cx, cy, d // 2, c)
    raw = b"".join(b"\0" + bytes(px[y * w * 3:(y + 1) * w * 3]) for y in range(h))
    def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def churn(rounds, ms, steps=1, final=False, inbox=False, waiting=False, real=False):
    import time
    flips = [s for s in SESSIONS if s["state"] == "working"][-1:] if real else []
    for k in range(rounds):
        time.sleep(ms / 1000)
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        if inbox and INBOX:
            if not CHURN_INBOX: CHURN_INBOX.extend(copy.deepcopy(INBOX))
            first = INBOX[0]
            first.update(preview="第 %d 条新消息：下午的会改到四点了" % (k + 1), updated_at=now, count=first.get("count", 1) + 1,
                         tier="action" if k % 2 else "fyi")
        if real:  # the agent that finishes and starts again: its space changes rank, now and then, as on the real hub
            for s in flips:
                if k % 3 == 1: s.update(state="unread", status="done", state_since=now)
                elif k % 3 == 2: s.update(state="working", status="working", state_since=now)
        working = [s for s in SESSIONS if s["state"] == "working"]
        for s in working:
            text = "第 %d 轮更新：还在跑，刚看完一处。" % (k + 1)
            if real and k % 2:  # a longer last line: the row grows to its two lines, then shrinks back
                text += "接下来把剩下的几个模块的测试都跑一遍，看看还有没有别的地方用到了这个旧接口，顺手把文档也改了。"
            s.update(updated_at=now, last_text=text)
        if len(working) >= 2 and k % 2 == 1:  # the busiest space is now a different one
            working[0]["updated_at"] = ago(minutes=30)
        for m in MACHINES:
            m["last_seen"] = now
        if waiting and INTERACTIONS:  # the hub's own list follows what is pushed below (/mock/truth reads it)
            INTERACTIONS[:] = [x for x in INTERACTIONS if x["id"] != "ix_churn"]
            if k % 2 == 0: INTERACTIONS.append(dict(INTERACTIONS[0], id="ix_churn", created_at=now))
        by = {}
        for s in out_by_machine(all_sessions()): by.setdefault(s["machine_id"], []).append(s)
        for send, subscribed in list(LIVE):
            try:
                send({"type": "machines", "machines": out_machines()})
                for m, ss in by.items(): send({"type": "sessions", "machine_id": m, "sessions": ss})
                pending = out_by_machine(mock_interactions())  # what GET /api/v1/interactions serves: answered ones are gone
                if inbox:
                    send({"type": "inbox"})
                    for ix in pending: send({"type": "interaction", "interaction": ix})
                if waiting and pending:  # another agent starts waiting, then is answered elsewhere
                    if k % 2 == 0:
                        send({"type": "interaction", "interaction": dict(pending[0], id="ix_churn", created_at=now)})
                    else:
                        send({"type": "interaction_resolved", "id": "ix_churn"})
                for sid in list(subscribed):
                    items = ITEMS.get(sid)
                    if not items: continue
                    CHURN_ITEMS.setdefault(sid, list(items))
                    before = items[-1]["seq"]
                    new = [x for j in range(steps) for x in tool("Read", {"file_path": "/Users/me/code/weather/Step%d_%d.swift" % (k, j)},
                                                                   "struct Step%d {}" % k, 0)]
                    if k % 4 == 3:  # a word between the steps: it folds into the work line, the turn goes on
                        new = [it("assistant", "text", 0, text="第 %d 处看完了，接着看下一处。" % (k + 1))] + new
                    ITEMS[sid] = items + new
                    mid = next((x["machine_id"] for x in all_sessions() if x["session_id"] == sid), "macbook")
                    send({"type": "items", "machine_id": mid, "session_id": sid, "items": new, **span(new, before)})
            except Exception:
                pass
        CHURN["rounds"] = k + 1
    if final:  # the turn ends: a last reply, and the agents that were working are done
        time.sleep(ms / 1000)
        for s in SESSIONS:
            if s["state"] == "working":
                s.update(state="unread", status="done", last_text="都看完了，改动已经提交。")
        by = {}
        for s in out_by_machine(all_sessions()): by.setdefault(s["machine_id"], []).append(s)
        for send, subscribed in list(LIVE):
            try:
                for sid in list(subscribed):
                    items = ITEMS.get(sid)
                    if not items: continue
                    before = items[-1]["seq"]
                    new = [it("assistant", "text", 0, text="都看完了，改动已经提交。")]
                    ITEMS[sid] = items + new
                    mid = next((x["machine_id"] for x in all_sessions() if x["session_id"] == sid), "macbook")
                    send({"type": "items", "machine_id": mid, "session_id": sid, "items": new, **span(new, before)})
                for m, ss in by.items(): send({"type": "sessions", "machine_id": m, "sessions": ss})
            except Exception:
                pass
        CHURN["rounds"] += 1


# ---------- truth and single changes (ScreenTruthTests, RenderBudgetTests; docs/ios-state.md) ----------
# GET /mock/truth: what the hub holds now, shaped like the app's probe.agents-list (`states` and `last` by
# "<machine>/<session>", `asks` the questions about agents): the tests compare the screen with it.
# GET /mock/bump?what=rev|last|needs|ask|resolve: one change, pushed like the real hub (the machine's whole session list,
# or one interaction): `rev` a working agent's transcript grew (rev, updated_at: most real pushes), `last` its last line, `needs` a working agent starts needing the user, `ask` a
# question comes for an agent, `resolve` it is answered. Returns what changed. /mock/reset undoes them.
BUMPED = {"asks": [], "n": 0}


def truth():
    agents = [s for s in out_by_machine(all_sessions()) if not s.get("assistant")]
    keys = {s["session_id"]: s["machine_id"] + "/" + s["session_id"] for s in agents}
    return {"states": {keys[s["session_id"]]: s["state"] for s in agents},
            "last": {keys[s["session_id"]]: s.get("last_text") or "" for s in agents},
            # What GET /api/v1/interactions serves (the expanded inbox too), not only INTERACTIONS: the app shows those.
            "asks": sorted(ix["id"] for ix in mock_interactions() if ix["session_id"] in keys),
            "titles": {keys[s["session_id"]]: s.get("title") or "" for s in agents}}


def push_machine(mid):
    if not kept(mid): return
    ss = [s for s in all_sessions() if s["machine_id"] == mid]
    for send, _ in list(LIVE):
        try: send({"type": "sessions", "machine_id": mid, "sessions": ss})
        except Exception: pass


def bump(what, session=None):
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    BUMPED["n"] += 1
    n = BUMPED["n"]
    working = [s for s in SESSIONS if s["state"] == "working" and not s.get("assistant")]
    if what in ("last", "needs", "rev") and working:
        s = working[0] if what != "needs" else working[-1]
        if what == "rev":  # what most of the real hub's pushes are: the transcript grew, nothing shown changed
            s.update(rev=(s.get("rev") or 1000) + 517, updated_at=now)
        elif what == "last":
            s.update(last_text="第 %d 次更新：刚改完一处。" % n, updated_at=now)
        else:
            s.update(state="needs_you", status="blocked", state_since=now, updated_at=now)
        push_machine(s["machine_id"])
        return {"key": s["machine_id"] + "/" + s["session_id"], "state": s["state"], "last": s.get("last_text") or ""}
    if what == "ask":
        s = working[0] if working else SESSIONS[0]
        ix = dict(INTERACTIONS[0], id="ix_bump_%d" % n, machine_id=s["machine_id"], session_id=s["session_id"], created_at=now)
        INTERACTIONS.append(ix)
        BUMPED["asks"].append(ix["id"])
        for send, _ in list(LIVE):
            if not kept(ix["machine_id"]): break  # a machine not served (MOCK_MACHINES_KEEP): nothing pushed
            try: send({"type": "interaction", "interaction": ix})
            except Exception: pass
        return {"ask": ix["id"]}
    if what == "screen":  # a dialog read off a terminal (#751), as the hub sends it: the card, then the agent blocked
        s = next((x for x in SESSIONS if x["session_id"] == session), None) or (working[0] if working else SESSIONS[0])
        question = "你更喜欢哪个颜色？（第 %d 次）" % n
        ix = {"id": "ix_bump_scr_%d" % n, "machine_id": s["machine_id"], "session_id": s["session_id"],
              "session_title": s.get("title") or "", "cwd": s.get("cwd") or "", "kind": "screen", "created_at": now,
              "expires_at": later(hours=24), "screen": " %s\n ❯ 1. 红色\n   2. 蓝色\n" % question,
              "dialog": {"question": question, "rev": "bump%d" % n, "options": [
                  {"key": "1", "label": "红色", "keys": ["1"]}, {"key": "2", "label": "蓝色", "keys": ["2"]}]}}
        INTERACTIONS.append(ix)
        BUMPED["asks"].append(ix["id"])
        BUMPED.setdefault("blocked", {})[ix["id"]] = (s, s["state"], s.get("status"))
        s.update(state="needs_you", status="blocked", state_since=now, updated_at=now)
        for send, _ in list(LIVE):
            try: send({"type": "interaction", "interaction": ix})
            except Exception: pass
        push_machine(s["machine_id"])
        return {"ask": ix["id"], "question": question, "key": s["machine_id"] + "/" + s["session_id"]}
    if what == "resolve" and BUMPED["asks"]:
        ix_id = BUMPED["asks"].pop()
        INTERACTIONS[:] = [x for x in INTERACTIONS if x["id"] != ix_id]
        for send, _ in list(LIVE):
            try: send({"type": "interaction_resolved", "id": ix_id})
            except Exception: pass
        if ix_id in BUMPED.get("blocked", {}):  # answered on the computer: the agent works again
            s, state, status = BUMPED["blocked"].pop(ix_id)
            s.update(state=state, status=status, state_since=now, updated_at=now)
            push_machine(s["machine_id"])
        return {"resolved": ix_id}
    return {"error": "nothing to bump"}


# /mock/say?preset=markdown: a long reply whose blocks change height as they render (a code block, a table, a list),
# for StreamingScrollTests: streamed at the hub's pace it shows whether the chat holds still while it grows.
SAY_PRESETS = {
    "markdown": """先说结论：三台机器上的服务都能拿到凭据，但有两处要改配置。下面按顺序列出来。

## 1. 构建机

构建机的服务从环境变量读凭据，启动脚本里没有导出，所以每次重启都要手动补。改法是在服务的配置文件里加一段：

```yaml
service:
  name: example-builder
  env:
    EXAMPLE_TOKEN_FILE: /etc/example/token
    EXAMPLE_RETRY: 3
  restart: on-failure
```

改完重启一次，`systemctl status example-builder` 里能看到它读到了文件。

## 2. 测试机

测试机上的凭据是对的，问题在过期时间。对比如下：

| 机器 | 凭据来源 | 过期时间 | 要不要改 |
| --- | --- | --- | --- |
| 构建机 | 文件 | 90 天 | 要 |
| 测试机 | 钥匙串 | 7 天 | 要 |
| 训练机 | 文件 | 不过期 | 不用 |

7 天太短了，建议改成和构建机一样的 90 天。

## 3. 训练机

训练机不用动。顺手检查了几件事：

- 磁盘还剩 41%，够用一阵；
- 定时任务每天凌晨三点跑，最近七天都成功；
- 日志轮转正常，没有超过 1 GB 的文件。

## 接下来

1. 先改构建机的配置并重启；
2. 再把测试机的过期时间改成 90 天；
3. 两边都改完后，我再跑一遍检查，把结果发你。

有问题随时说。""",
}


def say(text, user=None, stream=False, steps=10, ms=300, late=0):
    """A reply (after `user`'s message, if given) in every conversation an app has open (/mock/say). `stream`: the
    message first, then the reply arrives as growing `delta` text over about 3 s, like the Jarvis assistant's."""
    import time
    for send, subscribed in list(LIVE):
        for sid in list(subscribed):
            items = ITEMS.get(sid)
            if not items: continue
            CHURN_ITEMS.setdefault(sid, list(items))  # /mock/reset takes the replies away again
            mid = next((x["machine_id"] for x in all_sessions() if x["session_id"] == sid), "macbook")
            if stream:
                if user:
                    before = ITEMS[sid][-1]["seq"]
                    asked = [it("user", "text", 0, text=user)]
                    ITEMS[sid] = ITEMS[sid] + asked
                    send({"type": "items", "machine_id": mid, "session_id": sid, "items": asked, **span(asked, before)})
                    user = None
                for k in range(1, steps + 1):
                    time.sleep(ms / 1000)
                    send({"type": "delta", "machine_id": mid, "session_id": sid, "text": text[:len(text) * k // steps]})
                if late:
                    # As a real hub can: the turn's end clears the stream before the transcript line is read (&late=ms).
                    send({"type": "delta", "machine_id": mid, "session_id": sid, "text": ""})
                    time.sleep(late / 1000)
                items = ITEMS[sid]
            before = items[-1]["seq"]
            new = ([it("user", "text", 0, text=user)] if user else []) + [it("assistant", "text", 0, text=text)]
            ITEMS[sid] = items + new
            LOG.write("  SAY: %d items to %s after seq %d\n" % (len(new), sid, before)); LOG.flush()
            try:
                send({"type": "items", "machine_id": mid, "session_id": sid, "items": new, **span(new, before)})
            except Exception:
                pass


if os.environ.get("MOCK_COMPUTER", "") not in ("", "off"):
    # The assistant operating MacBook (#1182, #1184), in a conversation of its own: its tools read 操控电脑 / 看电脑, the
    # screenshot is a made-up Calculator (calculator_png), and under them VNC opens the live screen.
    _steps = [{"click": {"app": "Calculator", "role": "button", "name": n}} for n in ("All Clear", "6", "Multiply", "7", "Equals")]
    _run = tool("mcp__jarvis__computer_run", {"machine": "macbook", "steps": _steps}, '{"ok":true,"executed":5,"total":5}', 1)
    _look = tool("mcp__jarvis__computer_state", {"machine": "macbook", "app": "Calculator"},
                 '{"snapshot_id":"s1","tree_markdown":"- [0] AXWindow \\"Calculator\\"\\n  - AXStaticText = \\"42\\""}', 1)
    _calc = it("user", "image", 1, tool_use_id=_look[0]["tool_use_id"],
               image={"mime": "image/png", "data": base64.b64encode(calculator_png()).decode(), "width": 230, "height": 408})
    ASK_CUA = "b2e4d6f8-0000-4000-8000-0000000000c1"  # a conversation of its own: -openAssistant server/<it>
    ASSISTANT.append(assistant_sess(ASK_CUA, "用计算器算 6×7", 1, "算好了：6 × 7 = 42。"))
    ITEMS[ASK_CUA] = [it("user", "text", 2, text="在 MacBook 上用计算器算一下 6×7，把截图发给我")] + _run + _look + [_calc] + \
        [it("assistant", "text", 1, text="算好了：6 × 7 = 42。截图在上面。")]
    if os.environ.get("MOCK_COMPUTER_OPERATING") == "1":
        # It is operating MacBook right now (#1343): the last call has no result yet, in the assistant's conversation and
        # in an agent's (its own Cua Driver MCP), so the running work shows 「正在操作 MacBook · …」.
        _again = [{"click": {"app": "Calculator", "role": "button", "name": n}} for n in ("All Clear", "9", "Multiply", "8")]
        ITEMS[ASK_CUA] += [it("user", "text", 0, text="再算一下 9×8"),
                           it("assistant", "tool_use", 0, tool_use_id="toolu_mock_operating", tool_name="mcp__jarvis__computer_run",
                              tool_input={"machine": "macbook", "steps": _again})]
        ITEMS[WIDGET] = ITEMS[WIDGET] + [it("assistant", "tool_use", 0, tool_use_id="toolu_mock_cua_click",
                                            tool_name="mcp__cua-driver__click",
                                            tool_input={"app": "Simulator", "role": "button", "name": "小组件"})]

if os.environ.get("MOCK_CHURN") == "1":
    # Machines enough that the ⋯ menu scrolls, as it does with six on a phone.
    for _i, _n in enumerate(["构建机", "测试机", "Mac mini", "Mac mini 2", "训练机"]):
        MACHINES.append({"id": "extra%d" % _i, "name": _n, "kind": "ssh", "icon": "server", "ssh_host": "extra%d" % _i,
                         "online": True, "last_seen": ago()})
    _shot = tool("Bash", {"command": "xcrun simctl io booted screenshot /tmp/widget.png", "description": "截一张小组件的图"}, "", 6)
    _img = it("user", "image", 6, tool_use_id=_shot[0]["tool_use_id"],
              image={"mime": "image/png", "data": base64.b64encode(png(320, 240, (64, 140, 220))).decode()})
    _w = ITEMS[WIDGET]
    ITEMS[WIDGET] = _w[:-3] + _shot + [_img] + _w[-3:]  # before the last tool call (its use, its result) and the reply
    for _n, _x in enumerate(ITEMS[WIDGET]):  # seqs in transcript order again (the new ones were numbered last)
        _x["seq"] = _w[0]["seq"] + _n


# MOCK_COMPUTER=ready|permissions|locked: the hub's plugin cua is on (docs/computer-use.md) and macbook is turned on
# in that state; Mac Studio is a Mac it is not on for yet. =off: on, but for no machine yet. Unset: the plugin is off.
MOCK_COMPUTER = os.environ.get("MOCK_COMPUTER", "")
MOCK_WEB = os.environ.get("MOCK_WEB", "")  # web/dist: serve the built client's live screen page (#1184)
COMPUTER_STATES = {
    "ready": {"installed": True, "version": "0.38.0", "daemon": True, "accessibility": "granted",
              "screen_recording": "granted", "desktop": "active", "ready": True, "screen_sharing": True},
    "permissions": {"installed": True, "version": "0.38.0", "daemon": True, "accessibility": "granted",
                    "screen_recording": "missing", "desktop": "active", "ready": False, "screen_sharing": True,
                    "note": "Cua Driver 还没有屏幕录制权限：在这台 Mac 上运行 cua-driver permissions grant，在弹出的窗口里允许"},
    "both": {"installed": True, "version": "0.38.0", "daemon": True, "accessibility": "missing",
             "screen_recording": "missing", "desktop": "active", "ready": False, "screen_sharing": True,
             "note": "Cua Driver 还没有辅助功能、屏幕录制权限：在这台 Mac 上运行 cua-driver permissions grant，在弹出的窗口里允许"},
    "locked": {"installed": True, "version": "0.38.0", "daemon": True, "accessibility": "granted",
               "screen_recording": "granted", "desktop": "locked", "ready": False, "screen_sharing": True,
               "note": "这台 Mac 锁屏了：解锁后才能操控。屏幕共享开着时，可以在它的画面上输登录密码解锁"},
    "missing": {"installed": False, "daemon": False, "ready": False, "note": "这台 Mac 上没有装 Cua Driver"},
}
# 安装 Cua Driver and 去授权 (#1183) move on by the clock: each step MOCK_COMPUTER_STEP seconds (default 2), then the
# grant's dialogs, then 允许 is clicked on the Mac.
COMPUTER_STEP = float(os.environ.get("MOCK_COMPUTER_STEP", "2"))
# MOCK_COMPUTER_APPS=1: MacBook has two apps always allowed for the assistant (#1507), the machine page lists them.
COMPUTER_APPS = {"macbook": [{"bundle_id": "com.apple.calculator", "name": "计算器", "at": "2026-11-04T10:00:00Z"},
                             {"bundle_id": "screen", "name": "整个屏幕", "at": "2026-11-04T10:01:00Z"}]} if os.environ.get("MOCK_COMPUTER_APPS") == "1" else {}
COMPUTER_JOBS = {}  # machine id -> {"kind": install|grant, "at": time started, "cancelled": bool}
INSTALL_STEPS = ["下载安装器", "下载并校验 Cua Driver，装进「应用程序」", "关闭 Cua 的使用统计"]


def computer_now(machine):
    """machine["computer"] as the node would say it now, the clock having moved any install or grant on."""
    c = machine["computer"]
    job = COMPUTER_JOBS.get(machine["id"])
    if not c.get("enabled") or not job:
        return c
    t = (time.time() - job["at"]) / COMPUTER_STEP
    missing = {"installed": True, "version": "0.38.0", "daemon": True, "accessibility": "missing",
               "screen_recording": "missing", "desktop": "active", "ready": False, "screen_sharing": True,
               "note": "Cua Driver 还没有辅助功能、屏幕录制权限：在这台 Mac 上运行 cua-driver permissions grant，在弹出的窗口里允许"}
    if job["kind"] == "install":
        if job.get("cancelled"):
            return {**c, "job": {"kind": "install", "state": "cancelled", "started": job["started"]}}
        if t < len(INSTALL_STEPS):
            return {**c, "job": {"kind": "install", "state": "running", "step": INSTALL_STEPS[int(t)], "started": job["started"]}}
        t -= len(INSTALL_STEPS)  # installed: the node asks for the permissions straight away
    if t < 1.5:
        return {"enabled": True, **missing, "job": {"kind": "grant", "state": "running", "step": "等你在那台 Mac 上点「允许」",
                                                     "started": job["started"]}}
    if t < 3:
        return {"enabled": True, **missing, "job": {"kind": "grant", "state": "done", "started": job["started"]}}
    return {"enabled": True, **COMPUTER_STATES["ready"], "job": {"kind": "grant", "state": "done", "started": job["started"]}}


def computer_of(machine_id, enabled):
    """How Cua Driver is on that Mac, said for every Mac while the plugin is on (MacBook: MOCK_COMPUTER's state; Mac
    Studio: not installed), with whether it is turned on for it."""
    state = MOCK_COMPUTER if machine_id == "macbook" else "missing"
    return {"enabled": enabled, **COMPUTER_STATES.get(state, COMPUTER_STATES["ready"])}


if MOCK_COMPUTER:
    for _m in MACHINES:
        if _m.get("os") == "darwin":
            _m["computer"] = computer_of(_m["id"], _m["id"] == "macbook" and MOCK_COMPUTER != "off")

# MOCK_BROWSER=missing|setup|ready (docs/plan-ego-browser.md): the plugin ego is on and MacBook is turned on, with ego
# lite not installed / installed but its first-run setup not done / ready (its usage statistics still on);
# MOCK_BROWSER_ANALYTICS=off has them off. 安装 ego lite and 打开 ego lite move on by the clock (MOCK_COMPUTER_STEP
# seconds a step); an open setup is done a few steps later. Mac Studio is a Mac it is not on for, not installed.
MOCK_BROWSER = os.environ.get("MOCK_BROWSER", "")
BROWSER_JOBS = {}  # machine id -> {"kind": install|open, "at": started, "started": iso, "cancelled": bool}
BROWSER_INSTALL_STEPS = ["下载 ego lite", "校验签名和公证", "装进「应用程序」"]


def browser_state(state):
    analytics = os.environ.get("MOCK_BROWSER_ANALYTICS", "on")
    return {
        "missing": {"installed": False, "set_up": False, "ready": False, "note": "这台 Mac 上没有装 ego lite", "screen_sharing": True},
        "setup": {"installed": True, "version": "0.6.2", "set_up": False, "ready": False, "note": "ego lite 还没做完首次设置",
                  "analytics": "unknown", "screen_sharing": True},
        "ready": {"installed": True, "version": "0.6.2", "set_up": True, "imported": True, "analytics": analytics, "ready": True,
                  "screen_sharing": True},
    }[state]


def browser_of(machine_id, enabled):
    return {"enabled": enabled, **browser_state(MOCK_BROWSER if machine_id == "macbook" and MOCK_BROWSER in ("missing", "setup", "ready") else "missing")}


def browser_now(machine):
    """machine["browser"] as the node would say it now, the clock having moved an install or an open on."""
    b = machine["browser"]
    job = BROWSER_JOBS.get(machine["id"])
    if not b.get("enabled") or not job:
        return b
    t = (time.time() - job["at"]) / COMPUTER_STEP
    if job["kind"] == "install":
        if job.get("cancelled"):
            return {**b, "job": {"kind": "install", "state": "cancelled", "started": job["started"]}}
        if t < len(BROWSER_INSTALL_STEPS):
            return {**b, "job": {"kind": "install", "state": "running", "step": BROWSER_INSTALL_STEPS[int(t)], "started": job["started"]}}
        return {"enabled": True, **browser_state("setup"), "job": {"kind": "install", "state": "done", "started": job["started"]}}
    if t < 3:  # opened on the Mac: its setup goes on there
        return {"enabled": True, **browser_state("setup"), "job": {"kind": "open", "state": "done", "started": job["started"]}}
    return {"enabled": True, **browser_state("ready"), "job": {"kind": "open", "state": "done", "started": job["started"]}}


# Sign-ins in ego (#1304): the sites with cookies on MacBook, as browser.cookies.list gives them (no names, no values).
MOCK_COOKIE_SITES = {"github.com": [4, "2027-05-12T08:00:00Z"], "notion.so": [7, "2026-12-30T10:00:00Z"], "example.com": [2, None]}


def cookie_sites():
    return {"sites": [{"domain": d, "count": c, **({"expires": e} if e else {})} for d, (c, e) in sorted(MOCK_COOKIE_SITES.items())]}


COOKIES_FAILED = [False]  # MOCK_COOKIES_FAIL: the first read has failed


def cookie_call(method, q, body):
    """GET / POST / DELETE …/browser/cookies like the hub: the import's cookies are counted by site and dropped."""
    if method == "POST":
        cookies = json.loads(body or b"{}").get("cookies") or []
        if not cookies: return {"error": "没有要导入的 cookie"}, 400
        for c in cookies:
            site = ".".join(c.get("domain", "").lstrip(".").split(".")[-2:])
            n, e = MOCK_COOKIE_SITES.get(site, [0, None])
            exp = c.get("expires")
            MOCK_COOKIE_SITES[site] = [n + 1, datetime.fromtimestamp(exp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if exp else e]
        return {**cookie_sites(), "imported": len(cookies)}, 200
    if method == "DELETE":
        gone = list(MOCK_COOKIE_SITES) if q.get("all", [""])[0] == "1" else [x for x in q.get("site", []) if x in MOCK_COOKIE_SITES]
        removed = sum(MOCK_COOKIE_SITES.pop(x)[0] for x in gone)
        return {**cookie_sites(), "removed": removed}, 200
    return cookie_sites(), 200


if MOCK_BROWSER:
    for _m in MACHINES:
        if _m.get("os") == "darwin":
            _m["browser"] = browser_of(_m["id"], _m["id"] == "macbook")

# Every fixture, including machines added by optional modes, follows the engine contract.
for _m in MACHINES:
    _m["engine"] = "herdr"
    _m["engines"] = ([{"id": "herdr", "name": "herdr", "available": True, "version": "0.9.5"},
                       {"id": "herdr-core", "name": "Herdr App", "available": _m["id"] == "macbook"},
                       {"id": "herdr-both", "name": "herdr + Herdr App", "available": _m["id"] == "macbook"},
                       {"id": "orca", "name": "Orca", "available": _m["id"] == "studio", "version": "1.0",
                        **({"note": "Orca 协议版本不兼容，请先更新 Orca。"} if _m["id"] == "server" else {})}]
                      if _m.get("online") else [])

# ---------- MOCK_NEEDS / MOCK_HISTORY: the Jarvis page (docs/android.md「Jarvis 页」) ----------
# By default five agent requests and several inbox items in 需要你 wait: the Jarvis home's 现在要你处理的事 shows three
# lines and 还有 N 件在收件箱. MOCK_NEEDS=none: nothing waits (no section); MOCK_NEEDS=two: one request, one inbox item.
# MOCK_HISTORY=1: a long Jarvis history (46 more conversations: 最近 lists 30, then 查看全部 N 个), one of them started
# from 交给 Jarvis (titled by its <jarvis-context> tag), one pinned; the hub's pins are kept as the app writes them.
NEEDS_MODE = os.environ.get("MOCK_NEEDS", "")
if NEEDS_MODE == "none":
    MOCK_INTERACTIONS.clear()
    for _item in INBOX:
        if _item.get("tier") == "action":
            _item["tier"] = "fyi"
elif NEEDS_MODE == "two":
    MOCK_INTERACTIONS[:] = [ix for ix in MOCK_INTERACTIONS if ix["id"] == "ix_tests"]
    _kept = False
    for _item in INBOX:
        if _item.get("tier") == "action":
            if _kept:
                _item["tier"] = "fyi"
            _kept = True
HISTORY_MODE = bool(os.environ.get("MOCK_HISTORY"))
HUB_PINS = {"spaces": ["macbook/weather"], "sessions": []}
if HISTORY_MODE:
    for _k in range(45):
        ASSISTANT.append(assistant_sess("b2e4d6f8-0000-4000-8000-1%011d" % _k, "历史对话 %d" % (_k + 1),
                                        60 * 24 * (3 + _k), "第 %d 段对话的最后一句" % (_k + 1)))
    ASSISTANT.append(assistant_sess("b2e4d6f8-0000-4000-8000-200000000001",
                                    '<jarvis-context kind="context" title="飞书 · 发布群 &quot;周五&quot;" url="">', 60 * 30,
                                    "我看了发布群里关于周五发布的消息……"))
    HUB_PINS["sessions"] = ["server/" + ASK3]


# Separate from conversation pinning: opening this list marks message Pins read.
CHAT_PINS_FIXTURE = None
HISTORY_FIXTURE = None
if os.environ.get("MOCK_LARK_HISTORY"):
    from lark_history import HistoryFixture
    HISTORY_FIXTURE = HistoryFixture(LARK_ACCOUNT_ID, lark_window, fs_push, LARK_CHATS, ago)
    # Read chats open at their newest message, where paging back starts.
    for _c in LARK_CHATS:
        if _c["id"] in ("f1", "f2"):
            _c.update(unread=0, at_me=False); _c.pop("read_position", None)


def history_route(handler, path, query):
    return HISTORY_FIXTURE is not None and HISTORY_FIXTURE.route(handler, path, query)


if os.environ.get("MOCK_LARK_CHAT_PINS"):
    from lark_chat_pins import ChatPinsFixture
    CHAT_PINS_FIXTURE = ChatPinsFixture(LARK_MESSAGES, LARK_THREADS, lark_window, LARK_ACCOUNT_ID)


def chat_pins_route(handler, path, query=None):
    if not CHAT_PINS_FIXTURE: return False
    def broadcast():
        for send, _ in list(LIVE):
            try: send({"type": "lark", "feed_ids": ["f2"]})
            except Exception: pass
    return CHAT_PINS_FIXTURE.route(handler, path, query, broadcast)


def pins_route(handler, p):
    """MOCK_HISTORY: GET and PUT /api/v1/pins keep the hub's pins (the history's 置顶). False otherwise."""
    if not HISTORY_MODE or p != "/api/v1/pins":
        return False
    if handler.command == "PUT":
        # The hub replaces the pins whole: a list left out is empty (server/internal/hub/pins.go). The app leaves out
        # an empty list (it does not encode defaults), so 全部取消置顶 sends no "sessions" at all.
        body = json.loads(handler.last_body or b"{}")
        HUB_PINS["spaces"] = list(body.get("spaces") or [])
        HUB_PINS["sessions"] = list(body.get("sessions") or [])
    handler.send_json(HUB_PINS)
    return True


# ---------- MOCK_PLUGINS: the plugin base (docs/plugins.md「hub 的接口」) ----------
# MOCK_PLUGINS=1 lists five made-up plugins, one of each state the app draws (needs setup, running, hub.json's,
# switched off, incompatible), with feature plugin_manager; their pages, switches, settings and secrets work in memory.
# The form of example-notes has every kind of field. A base_url that is not a URL is refused like the hub does.
PLUGINS_MODE = os.environ.get("MOCK_PLUGINS", "")
_NOTES_FORM = [
    {"name": "base_url", "type": "string", "title": "服务地址", "format": "uri", "default": "https://notes.example.com", "required": True},
    {"name": "folders", "type": "array", "title": "同步哪些文件夹", "items": {"name": "items", "type": "string"},
     "description": "留空同步全部"},
    {"name": "include_shared", "type": "boolean", "title": "包括别人共享给我的", "default": False},
    {"name": "every_minutes", "type": "integer", "title": "多久同步一次（分钟）", "minimum": 5, "maximum": 1440, "default": 30},
    {"name": "mode", "type": "string", "title": "同步方式", "default": "safe",
     "enum": [{"value": "fast", "title": "只要新的"}, {"value": "safe", "title": "全部核对"}]},
    {"name": "proxy", "type": "object", "title": "代理", "description": "这台 hub 访问不到服务时经代理", "fields": [
        {"name": "host", "type": "string", "title": "主机", "format": "hostname"},
        {"name": "port", "type": "integer", "title": "端口", "default": 8080}]},
]
_RUNS = {"key": "runs_code", "title": "在 hub 机器上运行程序", "detail": "以 hub 的系统用户运行，能读写这个用户能读写的文件；不在沙箱里"}
PLUGINS = {
    "example-notes": {"id": "example-notes", "name": "Example Notes", "kind": "connectors", "status": "needs_setup", "version": "1.2.0",
                      "source": "installed", "enabled": True, "description": "把 Example Notes 的笔记同步进知识库，并给助手一个搜索工具。",
                      "contributes": {"connectors": ["examplenotes"]}, "needs_setup": ["密钥「API Key」"],
                      "publisher": "example", "homepage": "https://example.com/persona-plugin", "origin": "dir:/opt/plugins/example-notes",
                      "previous_version": "1.1.0", "form": {"fields": _NOTES_FORM}, "config": {"folders": ["工作", "读书"]},
                      "secrets": [{"name": "api_key", "title": "API Key", "description": "在 Example Notes 的设置 › 开发者里生成", "required": True, "set": False},
                                  {"name": "webhook_secret", "title": "Webhook 密钥", "set": True}],
                      "permissions": [_RUNS, {"key": "network", "title": "访问网络", "detail": "notes.example.com（hub 暂不拦截别的地址）"},
                                      {"key": "secrets", "title": "使用你填的密钥", "detail": "API Key、Webhook 密钥"}]},
    "telegram": {"id": "telegram", "name": "Telegram", "kind": "connectors", "status": "running", "version": "202611041200", "source": "builtin",
                 "enabled": True, "description": "Telegram 连接器（personad 自带）", "contributes": {"connectors": ["telegram"]},
                 "form": {"fields": []}, "config": {}, "secrets": [], "permissions": [_RUNS]},
    "voice": {"id": "voice", "name": "语音", "kind": "voice", "status": "running", "source": "hub.json", "enabled": True, "read_only": True,
              "contributes": {"voice": ["voice"]}, "permissions": [_RUNS, {"key": "hub_api", "title": "完整使用 hub",
              "detail": "拿到 hub 的地址和 token，能做 hub 主人能做的一切：读知识库、驱动各台电脑上的 Agent……"}]},
    "example-quota": {"id": "example-quota", "name": "Example 额度", "kind": "quota", "status": "disabled", "version": "0.3.1", "source": "installed",
                      "enabled": False, "description": "查 Example 网关的余额和用量。", "contributes": {},
                      "warnings": ["contributes.quota: this hub has no such extension point (a newer hub's?); it does not take effect"],
                      "form": {"fields": []}, "config": {}, "secrets": [], "permissions": [_RUNS]},
    "example-weather": {"id": "example-weather", "name": "Example 天气", "kind": "connectors", "status": "incompatible", "version": "2.0.0",
                        "source": "installed", "enabled": True, "error": "这个插件要 hub 的构建号 >=202612010000，这台是 202611041200",
                        "contributes": {"connectors": ["exampleweather"]}, "form": {"fields": []}, "config": {}, "secrets": [], "permissions": [_RUNS]},
}
PLUGINS["example-gateway"] = {
    "id": "example-gateway", "name": "Example 网关面板", "kind": "ui", "status": "running", "version": "1.0.0", "source": "installed",
    "enabled": True, "description": "在启动器页上显示 Example 网关的余额、Key 和用量。", "contributes": {"ui": ["home", "panel", "usage", "today", "gpu"]},
    "publisher": "example", "origin": "market:3f2a9c1d0b/example-gateway", "form": {"fields": []}, "config": {}, "secrets": [],
    "permissions": [_RUNS, {"key": "launcher_keys", "title": "用启动器的 Key 访问它的网关", "detail": "查额度、画启动器页上的面板；它看不到 Key：hub 或有这个启动器的电脑替它发请求，只发到启动器自己的网关"},
                    {"key": "ui_surfaces", "title": "在 App 里显示自己的界面",
                     "detail": "主导航上的入口：用量；总览上的卡片：今天的用量；机器详情页里的一节（会知道是哪台机器）：网关调用"}],
    "ui": [{"plugin": "example-gateway", "plugin_name": "Example 网关面板", "id": "home", "title": "概况", "placement": "plugin_page", "size": "full"},
           {"plugin": "example-gateway", "plugin_name": "Example 网关面板", "id": "usage", "title": "用量", "placement": "nav_page", "size": "full",
            "icon": "chart", "badge": {"text": "3", "tone": "danger"}}]}
# The UI slots (docs/plugins.md「UI 插槽」): example-gateway's nav_page, overview_card and machine_section.
_SLOT_UI = [{"plugin": "example-gateway", "plugin_name": "Example 网关面板", "id": "today", "title": "今天的用量", "placement": "overview_card",
             "size": "compact", "opens": "usage"},
            {"plugin": "example-gateway", "plugin_name": "Example 网关面板", "id": "gpu", "title": "网关调用", "placement": "machine_section", "size": "full"}]

if MOCK_COMPUTER:
    # The built-in plugin cua, on (MOCK_COMPUTER, docs/computer-use.md): its list of Macs is each Mac's computer.enabled,
    # both ways, like the hub's (a switch here is the machine page's 允许助手操控这台电脑).
    PLUGINS["cua"] = {"id": "cua", "name": "操控电脑（Cua）", "kind": "computer", "status": "running", "version": "202611041200",
                      "source": "builtin", "enabled": True, "contributes": {"computer": ["cua"]},
                      "description": "让助手经 Cua Driver 操控你的 Mac：看窗口和屏幕、点按、输入、截图。要在那台 Mac 上装好 Cua Driver 并给它辅助功能和屏幕录制权限。",
                      "form": {"fields": [
                          {"name": "machines", "type": "array", "title": "能操控的电脑", "unique_items": True,
                           "description": "打开的 Mac，助手才能操控。开关即时生效，和它机器页上的「允许助手操控这台电脑」是同一个",
                           "items": {"name": "items", "type": "string", "format": "machine", "os": ["darwin"]}},
                          {"name": "confirm", "type": "boolean", "title": "操作前在手机上确认", "default": False,
                           "description": "打开后，助手每次点击、输入、按键、打开或关闭 App 之前先在手机上问你；关着时直接做，记进 hub 的日志"},
                          {"name": "app_approval", "type": "boolean", "title": "第一次操作一个 App 时先问", "default": True,
                           "description": "助手第一次在一台 Mac 上操作某个 App（或看整个屏幕）时在手机上问一次，选「一直允许」后记住，在机器页可以移除；终端、系统设置、钥匙串访问、密码管理器和 Persona 每次都问"},
                          {"name": "no_auto_lock", "type": "array", "title": "插件开着时不自动锁屏", "unique_items": True,
                           "description": "打开的 Mac 在插件开着时一直不因空闲锁屏（node 持有 caffeinate，不改系统设置）；和 hub 断开 30 分钟后自动恢复。手动锁屏、合盖照常",
                           "confirm": "打开后这台 Mac 在插件开着时一直不会因为空闲锁屏，坐在它前面的人能直接用它。和 hub 断开 30 分钟后自动恢复。",
                           "items": {"name": "items", "type": "string", "format": "machine", "os": ["darwin"]}},
                          {"name": "keep_awake", "type": "boolean", "title": "操作或开着 VNC 时保持唤醒", "default": True,
                           "description": "助手操作那台 Mac、或有人在看它的画面时，它不睡、不因空闲锁屏；最后一次操作 10 分钟后、画面关掉后就撤掉，不改系统设置"},
                          {"name": "click_sound", "type": "string", "title": "点击音效", "default": "none",
                           "description": "助手在 Mac 上点按时，那台 Mac 响一下系统提示音，坐在旁边的人听得到它在动。前台点击会把窗口提到前面、动真的鼠标；后台点击不动光标",
                           "enum": [{"value": "none", "title": "无"}, {"value": "foreground", "title": "只前台点击"}, {"value": "all", "title": "前台和后台点击"}]},
                          {"name": "show_cursor", "type": "boolean", "title": "显示 Agent 的光标", "default": True,
                           "description": "助手和电脑上的 Agent 经 Cua Driver 操作时在屏幕上画一个光标，看 VNC 时知道它点在哪。改了会重启插件打开的 Mac 上 Cua Driver 的后台进程，正在进行的操作会断一下"}]},
                      "config": {}, "secrets": [], "permissions": []}


if MOCK_BROWSER:
    PLUGINS["ego"] = {"id": "ego", "name": "浏览器（ego lite）", "kind": "browser", "status": "running", "version": "202611041200",
                      "source": "builtin", "enabled": True, "contributes": {"browser": ["ego"]},
                      "description": "让助手在你的 Mac 上用 ego lite 打开网页、点按、填表、截图，用的是你在 ego 里登录过的网站。要在那台 Mac 上装好 ego lite 并做完它的首次设置。",
                      "form": {"fields": [
                          {"name": "machines", "type": "array", "title": "能用的浏览器", "unique_items": True,
                           "description": "打开的 Mac 上，助手才能用 ego lite。开关即时生效，和它机器页上的「允许助手用这台的浏览器」是同一个",
                           "items": {"name": "items", "type": "string", "format": "machine", "os": ["darwin"]}},
                          {"name": "confirm", "type": "boolean", "title": "操作前在手机上确认", "default": False,
                           "description": "打开后，助手每次在浏览器里跑脚本（打开网页、点按、填表）之前先在手机上问你；关着时直接做，记进 hub 的日志"}]},
                      "config": {"machines": ["macbook"]}, "secrets": [], "permissions": []}


def cua_config(pl):
    """The plugin cua's settings as the hub would answer: its machines are the Macs it is on for."""
    machines = [m["id"] for m in MACHINES if m.get("computer", {}).get("enabled")]
    pl["config"] = {**{k: v for k, v in pl["config"].items() if k != "machines"}, **({"machines": machines} if machines else {})}


_PLUGIN_VIEW = ["id", "name", "kind", "status", "error", "version", "source", "enabled", "description", "contributes", "needs_setup", "warnings",
                "auto_upgrade", "upgrade", "upgrade_note"]

# ---------- MOCK_PLUGINS: declarative UI (docs/plugins.md「声明式 UI」) ----------
# example-gateway draws a page (plugin_page "home") and a section on every launcher's page (launcher_section "panel"),
# with every kind of item; its buttons answer (a toast, a new view, a link), the form's values come back.
_UI_STATE = {"note": "", "auto": "true", "plan": "team", "refreshed": 0}


_DAYS = ["10-29", "10-30", "10-31", "11-01", "11-02", "11-03", "11-04"]
_IN = [1.8, 2.4, 0.9, 0.6, 3.1, 2.7, 1.2]
_OUT = [0.4, 0.7, 0.2, 0.1, 0.9, 0.8, 0.3]


def _chart(kind, series, title=None, stacked=False, unit="M tokens"):
    item = {"type": "chart", "kind": kind, "unit": unit, "series": [
        {"name": name, **({"tone": tone} if tone else {}),
         "points": [{"label": d, "value": v, **({"display": "%.1fM" % v} if unit.startswith("M") else {})} for d, v in zip(_DAYS, vals)]}
        for name, tone, vals in series]}
    if title: item["title"] = title
    if stacked: item["stacked"] = True
    return item


def _slot_view(ui, range_="7d", machine=None):
    """The views of the UI slots: a card (stat_grid and a small bar chart), a full page with tabs and charts, a machine's section."""
    if ui == "today":
        return {"refresh_after": 300, "sections": [{"items": [
            {"type": "stat_grid", "stats": [{"label": "今天", "value": "1.5M", "detail": "-56% 比昨天", "tone": "positive"},
                                            {"label": "近 7 天", "value": "17.0M", "detail": "+12% 比上周", "tone": "caution"},
                                            {"label": "费用", "value": "¥36.20"}]},
            _chart("bar", [("tokens", None, [a + b for a, b in zip(_IN, _OUT)])])]}]}
    if ui == "gpu":
        name = (machine or {}).get("name") or "这台电脑"
        return {"sections": [{"footer": "只算从 %s 发出的请求。" % name, "items": [
            {"type": "stat_grid", "stats": [{"label": "今天的请求", "value": "214"}, {"label": "失败", "value": "3", "tone": "danger"}]},
            _chart("line", [("请求", None, [120, 180, 90, 40, 260, 230, 214])], title="近 7 天的请求", unit="次")]}]}
    tabs = [("1d", "今天"), ("7d", "7 天"), ("30d", "30 天"), ("90d", "90 天")]
    return {"title": "用量", "state": "range=" + range_, "refresh_after": 600, "sections": [
        {"items": [{"type": "button", "title": ("● " if r == range_ else "") + t, "action": {"id": "range:" + r}} for r, t in tabs]},
        {"title": "概况", "items": [
            {"type": "stat_grid", "stats": [{"label": "tokens", "value": "17.0M", "detail": "+12% 比上周", "tone": "caution"},
                                            {"label": "费用", "value": "¥36.20", "detail": "+8% 比上周", "tone": "caution"},
                                            {"label": "请求", "value": "1,204"}, {"label": "缓存命中", "value": "62%", "tone": "positive"}]}]},
        {"title": "按天", "footer": "按你的时区分天。", "items": [
            _chart("bar", [("输入", None, _IN), ("输出", None, _OUT)], stacked=True),
            _chart("line", [("费用", "caution", [3.1, 5.2, 2.0, 1.1, 8.3, 7.6, 3.5])], title="费用", unit="元")]},
        {"title": "按模型", "items": [
            {"type": "row", "title": "model-large", "subtitle": "1,021 次", "value": "12.4M"},
            {"type": "row", "title": "model-small", "subtitle": "183 次", "value": "4.6M"}]}]}


def _fit_v1(view):
    """What the hub does for an app that does not say ui_version (1): no chart or stat_grid, a section they emptied gone."""
    out = dict(view, sections=[])
    for sec in view["sections"]:
        items = [it for it in sec["items"] if it["type"] not in ("chart", "stat_grid")]
        if items or not sec["items"] or sec.get("footer"):
            out["sections"].append(dict(sec, items=items))
    return out


def _ui_view(ui, launcher=""):
    if ui == "panel":
        return {"sections": [{"items": [
            {"type": "metric", "label": "余额", "value": "¥ 182.40", "detail": "本月已用 ¥ 57.60", "tone": "positive"},
            {"type": "progress", "label": "今日额度", "ratio": 0.72, "detail": "72% · 还剩 2.8 万 token", "tone": "caution"},
            {"type": "row", "title": "Key：" + (launcher or "default"), "subtitle": "最近使用 3 分钟前", "badge": {"text": "有效", "tone": "positive"}},
            {"type": "button", "title": "刷新", "action": {"id": "refresh"}}]}]}
    return {"title": "Example 网关", "state": "tab=overview", "sections": [
        {"title": "概况", "items": [
            {"type": "metric", "label": "余额", "value": "¥ 182.40", "detail": "刷新过 %d 次" % _UI_STATE["refreshed"], "tone": "positive"},
            {"type": "progress", "label": "本月预算", "ratio": 0.38, "detail": "¥ 57.60 / ¥ 150", "tone": "neutral"},
            {"type": "progress", "label": "今日额度", "ratio": 0.93, "detail": "快用完了", "tone": "danger"},
            {"type": "text", "text": "数字每 5 分钟更新一次。", "style": "secondary"}]},
        {"title": "Key", "footer": "停用后，用这个 Key 的启动器会立刻失败。", "items": [
            {"type": "row", "title": "工作", "subtitle": "sk-…3fa9 · 今天 1.2 万 token", "value": "¥ 12.30", "badge": {"text": "有效", "tone": "positive"},
             "action": {"id": "key:work"}},
            {"type": "row", "title": "测试", "subtitle": "sk-…77c0 · 7 天没用", "badge": {"text": "快过期", "tone": "caution"}},
            {"type": "divider"},
            {"type": "button", "title": "停用测试 Key", "role": "destructive", "action": {"id": "disable:test", "confirm": "停用后不能恢复，确定停用？"}}]},
        {"title": "设置", "items": [
            {"type": "field", "name": "note", "label": "备注", "kind": "text", "value": _UI_STATE["note"], "placeholder": "写点什么"},
            {"type": "field", "name": "token", "label": "管理 Token", "kind": "secret", "placeholder": "不回显"},
            {"type": "field", "name": "limit", "label": "每日上限（元）", "kind": "number", "value": "20"},
            {"type": "field", "name": "auto", "label": "额度不足时提醒", "kind": "toggle", "value": _UI_STATE["auto"]},
            {"type": "field", "name": "plan", "label": "套餐", "kind": "choice", "value": _UI_STATE["plan"],
             "choices": [{"value": "solo", "title": "个人"}, {"value": "team", "title": "团队"}]},
            {"type": "button", "title": "保存", "action": {"id": "save", "submit": True}}]},
        {"items": [
            {"type": "link", "title": "打开网关后台", "url": "https://example.com/console"},
            {"type": "text", "text": "GET /v1/usage → 200", "style": "code"}]}]}


def _ui_action(ui, action, values):
    if action == "save":
        _UI_STATE.update({k: v for k, v in (values or {}).items() if k in ("note", "auto", "plan")})
        # The secret comes back in the toast's words only as "it came": the UI test checks a typed secret is sent (#1512).
        return {"toast": "已保存，Token 已更新" if (values or {}).get("token") else "已保存", "view": _ui_view(ui)}
    if action == "refresh":
        _UI_STATE["refreshed"] += 1
        return {"toast": "已刷新"}
    if action.startswith("key:"):
        return {"open_url": "https://example.com/console/keys"}
    if action.startswith("disable:"):
        return {"toast": "已停用"}
    return {}


# ---------- MOCK_PLUGINS: plugin markets (docs/plugins.md「插件市场」) ----------
# Two made-up markets (a public site, a private GitHub repository with its token set); their catalog has a plugin to
# install, one installed from the market with an upgrade, one installed elsewhere, and one this hub cannot install.
# Previews, installs, upgrades and removals work in memory.
_MARKET_A, _MARKET_B = "3f2a9c1d0b", "8e01b7c4a2"
MARKETS = {
    _MARKET_A: {"id": _MARKET_A, "spec": "https://plugins.example.com/persona/persona-plugins.json", "name": "Example 插件",
                "description": "Example 官方维护的插件。", "homepage": "https://plugins.example.com/", "has_token": False, "plugins": 3,
                "warnings": [], "fetched_at": "2026-11-04T06:00:00Z", "added_at": "2026-11-01T08:00:00Z"},
    _MARKET_B: {"id": _MARKET_B, "spec": "github:example/team-plugins", "name": "团队插件", "description": "团队内部用的插件（私有仓库）。",
                "has_token": True, "plugins": 2, "warnings": ["第 3 个插件：没有 manifest"], "fetched_at": "2026-11-04T05:30:00Z",
                "added_at": "2026-11-02T08:00:00Z"},
}
_NET = lambda hosts: {"key": "network", "title": "访问网络", "detail": hosts + "（hub 暂不拦截别的地址）"}
CATALOG = [
    {"market": _MARKET_A, "id": "example-gateway", "name": "Example 网关面板", "version": "1.1.0", "description": "在启动器页上显示 Example 网关的余额、Key 和用量。",
     "publisher": "example", "tags": ["额度", "面板"], "contributes": {"ui": ["home", "panel"]},
     "permissions": PLUGINS["example-gateway"]["permissions"] + [_NET("status.example.com")]},
    {"market": _MARKET_A, "id": "example-calendar", "name": "Example 日历", "version": "0.9.0", "description": "把 Example 日历的日程收进收件箱，助手能查空闲时间。",
     "publisher": "example", "homepage": "https://plugins.example.com/calendar", "tags": ["日历", "连接器"], "contributes": {"connectors": ["examplecal"]},
     "permissions": [_RUNS, _NET("calendar.example.com"), {"key": "secrets", "title": "使用你填的密钥", "detail": "API Key"}]},
    {"market": _MARKET_A, "id": "example-notes", "name": "Example Notes", "version": "1.2.0", "description": "把 Example Notes 的笔记同步进知识库。",
     "publisher": "example", "tags": ["笔记"], "contributes": {"connectors": ["examplenotes"]}, "permissions": PLUGINS["example-notes"]["permissions"]},
    {"market": _MARKET_B, "id": "team-digest", "name": "每日摘要", "version": "2.3.0", "description": "每天早上把收件箱和 Agent 的进展总结成一条消息。",
     "publisher": "team", "tags": ["摘要", "事件"], "contributes": {"events": ["digest"]},
     "permissions": [_RUNS, {"key": "events", "title": "收到 hub 的事件", "detail": "收件箱里有新的或更新了的条目（来源、种类、标题）；有 Agent 做完了（哪台电脑、哪个会话、标题）"}]},
    {"market": _MARKET_B, "id": "team-windows", "name": "Windows 工具", "version": "0.2.0", "description": "只有 Windows 版的包。",
     "publisher": "team", "tags": [], "contributes": {"assistant": ["tools"]}, "permissions": [_RUNS], "problem": "没有这台 hub（linux-amd64）能用的包"},
]
_PREVIEWS = {}


def _catalog_item(c):
    it = dict(c, market_name=MARKETS.get(c["market"], {}).get("name", ""))
    pl = PLUGINS.get(c["id"])
    if pl:
        it["installed"], it["installed_source"] = pl.get("version", ""), pl["source"]
        it["from_this_market"] = pl.get("origin", "") == "market:%s/%s" % (c["market"], c["id"])
        it["upgradable"] = pl["source"] == "installed" and pl.get("version", "") < c["version"]
    return {k: v for k, v in it.items() if v not in (None, "", False)} | {"tags": c.get("tags", [])}


# Auto-upgrade (docs/plugins.md「自动升级」): example-gateway, from a market at 1.0.0, has 1.1.0 there asking for one more
# host. MOCK_PLUGIN_UPGRADE picks how it stands: needs_permission (default), waiting_idle, skipped, upgraded (the last
# one went in by itself), none.
AUTO_UPGRADE = {"auto": True}


def _gateway_upgrade(state):
    pl = PLUGINS["example-gateway"]
    pl["auto_upgrade"] = True
    up = {"id": "example-gateway", "name": pl["name"], "market": _MARKET_A, "from": "1.0.0", "to": "1.1.0", "state": state}
    at = lambda hours: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600))
    if state == "needs_permission":
        up["added_permissions"] = [{"key": "network", "title": "访问更多网络", "detail": "status.example.com"}]  # as the hub's plugin.Added
        pl["upgrade_note"] = {"kind": "needs_permission", "from": "1.0.0", "to": "1.1.0", "detail": "要多一项权限：访问更多网络（status.example.com）", "at": at(2)}
    elif state == "waiting_idle":
        up["detail"] = "插件正在用"
    elif state == "skipped":
        pl["upgrade_note"] = {"kind": "rolled_back", "from": "1.0.0", "to": "1.1.0", "detail": "exited with status 3", "at": at(5)}
    if state in ("needs_permission", "waiting_idle", "skipped"):
        pl["upgrade"] = up
    elif state == "upgraded":
        pl["upgrade_note"] = {"kind": "upgraded", "from": "0.9.0", "to": "1.0.0", "at": at(3)}


_gateway_upgrade(os.environ.get("MOCK_PLUGIN_UPGRADE", "needs_permission"))


def upgrades_route(handler, p, req):
    """The auto-upgrade's switches and list (GET/PUT /api/v1/plugins/-/upgrades, PUT …/{id}/-/auto-upgrade)."""
    method, parts = handler.command, p.split("/")
    if p == "/api/v1/plugins/-/upgrades" and method in ("GET", "PUT"):
        if method == "PUT":
            AUTO_UPGRADE["auto"] = bool(req.get("auto"))
        handler.send_json({"auto": AUTO_UPGRADE["auto"], "upgrades": [pl["upgrade"] for pl in PLUGINS.values() if pl.get("upgrade")],
                           "off": [pl["id"] for pl in PLUGINS.values() if pl.get("auto_upgrade") is False],
                           "last": {pl["id"]: pl["upgrade_note"] for pl in PLUGINS.values() if pl.get("upgrade_note")}})
        return True
    if method == "PUT" and len(parts) == 7 and parts[3] == "plugins" and parts[5] == "-" and parts[6] == "auto-upgrade" and parts[4] in PLUGINS:
        pl = PLUGINS[parts[4]]
        if not pl.get("origin", "").startswith("market:"):
            handler.send_json({"error": "只有从插件市场装的插件会自动升级", "code": "not_from_market"}, 400); return True
        pl["auto_upgrade"] = bool(req.get("auto"))
        up = pl.get("upgrade")
        if up and up["state"] in ("available", "waiting_idle", "off"):
            up["state"] = "waiting_idle" if pl["auto_upgrade"] else "off"
            up.pop("detail", None)
        handler.send_json({k: v for k, v in _plugin_needs(pl).items() if v is not None}); return True
    return False


def markets_route(handler, p, body):
    """MOCK_PLUGINS: the markets, the catalog, installing from it, and the plugins' declarative UI. False otherwise."""
    if not PLUGINS_MODE: return False
    method = handler.command
    q = {k: v[0] for k, v in parse_qs(urlparse(handler.path).query).items()}
    req = json.loads(body or b"{}") if body else {}
    if upgrades_route(handler, p, req): return True
    if p == "/api/v1/plugins/-/markets" and method == "GET":
        handler.send_json({"markets": list(MARKETS.values())}); return True
    if p == "/api/v1/plugins/-/markets" and method == "POST":
        spec = (req.get("spec") or "").strip()
        if not spec.startswith(("https://", "github:", "git:", "git@")):
            handler.send_json({"error": "市场的地址是 https://…、github:owner/repo 或 git:<地址>", "code": "market_failed"}, 400); return True
        if "private" in spec and not req.get("token"):
            handler.send_json({"error": "读不到 %s：找不到（404）：地址不对，或者是私有的，要填 token" % spec, "code": "market_failed"}, 400); return True
        mid = "%010x" % (abs(hash(spec)) % (16 ** 10))
        MARKETS[mid] = {"id": mid, "spec": spec, "name": spec.split("/")[-1] or spec, "has_token": bool(req.get("token")), "plugins": 0,
                        "warnings": [], "fetched_at": "2026-11-04T07:00:00Z", "added_at": "2026-11-04T07:00:00Z"}
        handler.send_json(MARKETS[mid]); return True
    parts = p.split("/")
    if p.startswith("/api/v1/plugins/-/markets/") and len(parts) >= 7 and parts[6] in MARKETS:
        mid = parts[6]
        if method == "DELETE" and len(parts) == 7:
            MARKETS.pop(mid); handler.send_json({"ok": True}); return True
        if method == "POST" and parts[7:] == ["refresh"]:
            MARKETS[mid]["fetched_at"] = "2026-11-04T07:05:00Z"; handler.send_json(MARKETS[mid]); return True
        if method == "PUT" and parts[7:] == ["token"]:
            MARKETS[mid]["has_token"] = bool(req.get("token")); handler.send_json(MARKETS[mid]); return True
    if p == "/api/v1/plugins/-/catalog" and method == "GET":
        words, market = q.get("q", "").lower(), q.get("market", "")
        items = [_catalog_item(c) for c in CATALOG if c["market"] in MARKETS and (not market or c["market"] == market)
                 and (not words or words in "\n".join([c["id"], c["name"], c["description"], c.get("publisher", "")] + c.get("tags", [])).lower())]
        handler.send_json({"markets": list(MARKETS.values()), "plugins": items, "platform": "linux-amd64"}); return True
    if p == "/api/v1/plugins/-/catalog/preview" and method == "POST":
        c = next((c for c in CATALOG if c["market"] == req.get("market") and c["id"] == req.get("plugin")), None)
        if not c or c.get("problem"):
            handler.send_json({"error": (c or {}).get("problem") or "这个市场里没有插件 %s" % req.get("plugin"), "code": "invalid_plugin"}, 400); return True
        pid = "pv%06d" % (len(_PREVIEWS) + 1)
        cur = PLUGINS.get(c["id"])
        pv = {"preview_id": pid, "manifest": {"id": c["id"], "name": c["name"], "version": c["version"], "description": c["description"]},
              "permissions": c["permissions"], "permissions_digest": "d-" + c["id"], "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 600)), "market": c["market"]}
        if cur and cur["source"] == "installed":
            added = [x for x in c["permissions"] if x not in cur.get("permissions", [])]
            pv.update({"upgrade": True, "from": cur.get("version"), "more_permissions": bool(added)})
            if added: pv["added_permissions"] = added
        _PREVIEWS[pid] = c
        handler.send_json(pv); return True
    if p in ("/api/v1/plugins/-/install",) or (p.startswith("/api/v1/plugins/") and p.endswith("/-/upgrade")):
        c = _PREVIEWS.pop(req.get("preview_id", ""), None)
        if not c:
            handler.send_json({"error": "预览过期了，重新预览一次", "code": "install_failed"}, 400); return True
        pl = PLUGINS.get(c["id"]) or {"id": c["id"], "source": "installed", "enabled": True, "form": {"fields": []}, "config": {}, "secrets": []}
        pl.update({"name": c["name"], "version": c["version"], "description": c["description"], "status": "running", "kind": next(iter(c["contributes"]), ""),
                   "contributes": c["contributes"], "permissions": c["permissions"], "origin": "market:%s/%s" % (c["market"], c["id"]), "publisher": c.get("publisher")})
        pl.pop("upgrade", None); pl.pop("upgrade_note", None)  # the user upgraded it
        PLUGINS[c["id"]] = pl
        handler.send_json({k: v for k, v in _plugin_needs(pl).items() if v is not None}); return True
    if method == "DELETE" and len(parts) >= 6 and parts[3] == "plugins" and parts[5] == "-" and parts[6:] in ([], [""]) and parts[4] in PLUGINS:
        if not PLUGINS[parts[4]].get("origin", "").startswith("market:"):
            handler.send_json({"error": "这个插件只能在 hub 机器上（personad plugin …）或 hub 的管理界面里装、升级和卸载；手机上只能装插件市场里的",
                               "code": "this_machine_only"}, 403); return True
        PLUGINS.pop(parts[4]); handler.send_json({"ok": True}); return True
    if p == "/api/v1/plugins/-/ui" and method == "GET":
        placement = q.get("placement", "")
        ui = []
        if "example-gateway" in PLUGINS and PLUGINS["example-gateway"]["enabled"]:
            if placement != "launcher_section":
                ui = [u for u in PLUGINS["example-gateway"]["ui"] + _SLOT_UI if placement in ("", u["placement"])]
            elif q.get("launcher"):
                # "elsewhere" has no hosts (listed on every launcher) and always says the launcher is not its gateway:
                # clients hide it (docs/plugins.md「声明式 UI」, #1339)
                ui = [{"plugin": "example-gateway", "id": "panel", "title": "Example 网关", "placement": "launcher_section"},
                      {"plugin": "example-gateway", "id": "elsewhere", "title": "别家网关", "placement": "launcher_section"}]
        ui += [u for u in INBOX_ITEM_UI if placement in ("", u["placement"])]
        handler.send_json({"ui": ui}); return True
    if len(parts) == 8 and parts[4] == "example-chat" and parts[5:7] == ["-", "ui"] and method == "POST" and INBOX_ITEM_UI:
        code, out = inbox_item_ui(parts[7], req)
        handler.send_json(out, code); return True
    if len(parts) == 8 and parts[3] == "plugins" and parts[5] == "-" and parts[6] == "ui" and method == "POST":
        if parts[4] != "example-gateway" or "example-gateway" not in PLUGINS:
            handler.send_json({"error": "no such plugin", "code": "not_found"}, 404); return True
        launcher = (req.get("context") or {}).get("launcher", "")
        if parts[7] == "elsewhere":
            handler.send_json({"error": "this launcher's gateway is not the plugin's", "code": "unsupported"}, 404); return True
        ctx = req.get("context") or {}
        if parts[7] in ("usage", "today", "gpu"):
            if parts[7] == "gpu" and not ctx.get("machine"):
                handler.send_json({"error": "没有这台机器", "code": "not_found"}, 404); return True
            machine = next((m for m in MACHINES if ctx.get("machine") in (m["id"], m.get("name"))), {"name": ctx.get("machine")})
            state = req.get("state") or "range=7d"
            if (req.get("action") or "").startswith("range:"):
                state = "range=" + req["action"].split(":", 1)[1]
            elif req.get("action") == "range" and (req.get("values") or {}).get("range"):
                state = "range=" + req["values"]["range"]  # the segmented (UI version 2)
            view = _slot_view(parts[7], state.split("=", 1)[1], machine)
            if parts[7] == "usage" and (ctx.get("ui_version") or 1) >= 2:
                # an app that draws UI version 2 gets the segmented instead of a row of buttons
                rng = state.split("=", 1)[1]
                view["sections"][0] = {"items": [{"type": "segmented", "name": "range", "value": rng, "action": {"id": "range"},
                                                  "choices": [{"value": r, "title": t} for r, t in [("1d", "今天"), ("7d", "7 天"), ("30d", "30 天"), ("90d", "90 天")]]}]}
            if (ctx.get("ui_version") or 1) < 2:
                view = _fit_v1(view)
            handler.send_json({"view": view}); return True
        if req.get("action"):
            handler.send_json(_ui_action(parts[7], req["action"], req.get("values"))); return True
        handler.send_json({"view": _ui_view(parts[7], launcher)}); return True
    return False

_features_without_plugins = features


def features():
    return _features_without_plugins() + (["plugins", "plugin_manager", "plugin_ui_slots", "plugin_auto_upgrade"] if PLUGINS_MODE else [])


def _plugin_needs(pl):
    missing = ["密钥「%s」" % s["title"] for s in pl.get("secrets", []) if s.get("required") and not s.get("set")]
    if pl["enabled"] and pl["status"] in ("needs_setup", "running") and pl["source"] == "installed":
        pl["status"] = "needs_setup" if missing else "running"
    pl["needs_setup"] = missing or None
    return pl


def plugins_route(handler, p, body):
    """MOCK_PLUGINS: GET /api/v1/plugins, a plugin's page and its switch, settings and secrets. False otherwise."""
    if not PLUGINS_MODE or not p.startswith("/api/v1/plugins"): return False
    if markets_route(handler, p, body): return True
    if p == "/api/v1/plugins":
        handler.send_json({"plugins": [{k: v for k, v in _plugin_needs(pl).items() if k in _PLUGIN_VIEW and v is not None}
                                       for pl in sorted(PLUGINS.values(), key=lambda x: x["id"])], "can_install": True, "markets": True})
        return True
    parts = p.split("/")  # ['', 'api', 'v1', 'plugins', id, '-', ...]
    if len(parts) < 6 or parts[5] != "-" or parts[4] not in PLUGINS:
        handler.send_json({"error": "no such plugin", "code": "not_found"}, 404)
        return True
    pl, rest, method = PLUGINS[parts[4]], parts[6:], handler.command
    req = json.loads(body or b"{}") if body else {}
    if rest in ([], [""]) and method == "GET":
        pass
    elif rest == ["enabled"] and method == "PUT":
        pl["enabled"] = bool(req.get("enabled"))
        pl["status"] = "disabled" if not pl["enabled"] else ("needs_setup" if pl["source"] == "installed" else "running")
    elif rest == ["config"] and method == "PUT":
        cfg = req.get("config") or {}
        url = cfg.get("base_url", "https://x")
        if not str(url).startswith(("http://", "https://")):
            handler.send_json({"error": "base_url: 要是一个网址", "code": "invalid_config", "field": "base_url", "message": "要是一个网址"}, 400)
            return True
        pl["config"] = cfg
        if pl["id"] == "ego":  # the same for ego lite
            for m in MACHINES:
                if "browser" in m:
                    m["browser"] = {**m["browser"], "enabled": m["id"] in (cfg.get("machines") or [])}
            for send, _ in list(LIVE):
                try: send({"type": "machines", "machines": out_machines()})
                except Exception: pass
        if pl["id"] == "cua":  # the Macs it is on for follow, and the machine list goes out again
            for m in MACHINES:
                if "computer" in m:
                    m["computer"] = {**computer_of(m["id"], m["id"] in (cfg.get("machines") or [])),
                                     "no_auto_lock": m["id"] in (cfg.get("no_auto_lock") or [])}  # #1507 b2
            for send, _ in list(LIVE):
                try: send({"type": "machines", "machines": out_machines()})
                except Exception: pass
    elif len(rest) == 2 and rest[0] == "secrets" and method in ("PUT", "DELETE"):
        for s in pl.get("secrets", []):
            if s["name"] == rest[1]: s["set"] = method == "PUT"
    else:
        handler.send_json({"error": "not found"}, 404)
        return True
    if pl["id"] == "cua": cua_config(pl)
    if pl["id"] == "ego":
        machines = [m["id"] for m in MACHINES if m.get("browser", {}).get("enabled")]
        pl["config"] = {**{k: v for k, v in pl["config"].items() if k != "machines"}, **({"machines": machines} if machines else {})}
    handler.send_json({k: v for k, v in _plugin_needs(pl).items() if v is not None})
    return True


# ---------- MOCK_VOICE: the hub's voice plugin (docs/plugins.md「语音」, docs/android.md「语音对话」) ----------
# MOCK_VOICE=1 serves a running voice plugin: /api/v1/plugins, its voices and models, the model configuration of
# plugin.voice, and a socket that answers start with ready, then talks by a script (captions, a tool, audio). Modes for
# captures: drop (closes with 1001, a plugin restart, while Jarvis speaks), bad-model (the model configuration says the
# model cannot be used), missing-model (the configured model is not in the plugin's catalog), old-hub (no model
# configuration for it: 404), error (a fatal error after ready), off (no running voice plugin; its socket is a 404),
# slow (ready comes 8 s after start: the page stays 正在连接…).
VOICE_MODE = os.environ.get("MOCK_VOICE", "")
VOICE_LOG = {"starts": [], "interrupts": 0, "audio": 0}  # what the app sent (GET /mock/voice)
VOICE_MODELS = {"models": [{"id": "voice-deep", "name": "深度对话"}, {"id": "voice-fast", "name": "快速"}], "default": "voice-deep"}
VOICE_VOICES = {
    "voice-deep": {"voices": [
        {"id": "soft", "name": "温柔", "gender": "female", "languages": ["zh"]},
        {"id": "calm", "name": "沉稳", "gender": "male", "languages": ["zh", "en"]},
        {"id": "lively", "name": "元气", "gender": "female", "languages": ["zh", "ja"]},
        {"id": "narrator", "name": "旁白", "languages": ["en"]}], "default": "soft"},
    "voice-fast": {"voices": [
        {"id": "bright", "name": "清亮", "gender": "female", "languages": ["zh", "en"]},
        {"id": "calm", "name": "沉稳", "gender": "male", "languages": ["zh"]}], "default": "bright"},
}
# What --help lists after the options.
MOCK_HELP = [
    "MOCK_PLUGINS=1  设置 › 插件：五个示例插件（需要设置 / 运行中 / hub.json / 已停用 / 不兼容），表单、密钥、开关在内存里",
    "MOCK_CONNECTOR_PLUGIN=1  设置 › 连接器：一个插件提供的通用连接器「示例笔记」，令牌 example-token 一步登录",
    "PORT=<端口>  监听端口，默认 18760；0 表示自动分配（启动时打印 mock hub on <地址>:<端口>）",
    "MOCK_HUB_ID=<id>  固定 hub_id（默认每次启动随机）：换 MOCK_* 开关重启后，已配对的 App 不用重新配对",
    "MOCK_VOICE=1|drop|bad-model|missing-model|old-hub|error|off|slow  语音插件和它的 WebSocket（docs/android.md「语音对话」）",
    "MOCK_NEEDS=none|two  Jarvis 首页「现在要你处理的事」：什么都没有 / 一个请求加一件收件箱（默认超过三件）",
    "MOCK_HISTORY=1  很长的 Jarvis 对话历史（最近 30 个 + 查看全部）、一段交接对话、一个置顶，置顶写入会保存",
    "MOCK_MODELS_SECONDS=<秒>  新建 Agent 里列一个启动器的模型要多久（默认 0.8，CLI 起来回答的时间）",
]

_features_without_voice = features


def features():
    return _features_without_voice() + (["plugins"] if VOICE_MODE else [])


_model_configuration_without_voice = model_configuration


def model_configuration(include_uses=False):
    """The voice plugin's purpose (plugin.voice) next to the others, unless the hub is old (old-hub) or has none (off)."""
    catalog = _model_configuration_without_voice(include_uses)
    if not VOICE_MODE or VOICE_MODE in ("off", "old-hub"):
        return catalog
    with MODEL_CONFIG_LOCK:
        stored = MODEL_BINDINGS.get("plugin.voice", {"revision": 0, "override": {}})
    binding = dict(stored["override"])
    model = "voice-retired" if VOICE_MODE == "missing-model" else binding.get("model") or VOICE_MODELS["default"]
    catalog["providers"].append({"id": "plugin.voice", "name": "语音", "kind": "plugin", "model": VOICE_MODELS["default"],
                                 "models": VOICE_MODELS["models"]})
    catalog["purposes"].append(dict(
        id="plugin.voice", name="语音对话", group="插件", kind="plugin", override=binding,
        effective={"provider": "plugin.voice", "model": model}, revision=stored["revision"],
        inherited_from="此用途" if binding else "插件默认", fields=["provider", "model"], provider_ids=["plugin.voice"],
        status="读不到插件模型列表" if VOICE_MODE == "bad-model" else "未验证"))
    return catalog


def voice_route(handler, p, q):
    """MOCK_VOICE: the plugin list, the voice plugin's models, voices and socket, and /mock/voice. False otherwise."""
    global VOICE_MODE
    if not VOICE_MODE: return False
    if p == "/mock/voice":  # ?mode=drop switches the mode for the next requests (captures without re-pairing)
        if "mode" in q: VOICE_MODE = q["mode"][0] or "1"
        handler.send_json({**VOICE_LOG, "mode": VOICE_MODE})
        return True
    if p == "/api/v1/plugins":
        plugin = {"id": "voice", "name": "语音", "kind": "voice", "status": "error" if VOICE_MODE == "off" else "running"}
        if VOICE_MODE == "off": plugin["error"] = "插件进程退出了"
        handler.send_json({"plugins": [plugin]})
        return True
    if not p.startswith("/api/v1/plugins/"): return False
    if VOICE_MODE == "off" or not p.startswith("/api/v1/plugins/voice/"):
        handler.send_json({"error": "no such plugin"}, 404)
    elif p == "/api/v1/plugins/voice/models":
        handler.send_json(VOICE_MODELS)
    elif p == "/api/v1/plugins/voice/voices":
        handler.send_json(VOICE_VOICES.get(q.get("model", [VOICE_MODELS["default"]])[0], {"voices": []}))
    elif p == "/api/v1/plugins/voice/ws":
        voice_socket(handler)
    else:
        handler.send_json({"error": "not found"}, 404)
    return True


def voice_socket(h):
    """A voice conversation by script: start -> ready, then the user asks, Jarvis looks it up and answers aloud
    (24 kHz silence as audio). interrupt cuts the answer (clear). The app's microphone frames are read and dropped."""
    key = h.headers.get("Sec-WebSocket-Key", "")
    accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
    h.send_response(101, "Switching Protocols")
    h.send_header("Upgrade", "websocket"); h.send_header("Connection", "Upgrade")
    h.send_header("Sec-WebSocket-Accept", accept); h.end_headers(); h.wfile.flush()
    lock = threading.Lock()
    state = {"open": True, "speaking": False, "cut": threading.Event()}

    def frame(op, data):
        n = len(data)
        hdr = bytes([0x80 | op]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536 else bytes([127]) + struct.pack(">Q", n))
        with lock:
            if not state["open"]: return
            h.wfile.write(hdr + data); h.wfile.flush()

    def say(obj):
        frame(0x1, json.dumps(obj, ensure_ascii=False).encode())

    def close(code):
        try: frame(0x8, struct.pack(">H", code))
        except OSError: pass
        state["open"] = False

    def audio():  # 20 ms of 24 kHz PCM16 silence every 20 ms while Jarvis speaks
        chunk = bytes(960)
        while state["open"] and state["speaking"]:
            try: frame(0x2, chunk)
            except OSError: return
            time.sleep(0.02)

    def speak(on):
        if on and not state["speaking"]:
            state["speaking"] = True
            threading.Thread(target=audio, daemon=True).start()
        elif not on:
            state["speaking"] = False

    def script(began):
        answer = "下午有两个会：三点的周会，五点和设计组对一下图标。"
        steps = [
            (1.5, lambda: say({"type": "transcript", "id": "u1", "role": "user", "text": "今天下午", "final": False})),
            (3.0, lambda: say({"type": "transcript", "id": "u1", "role": "user", "text": "今天下午有什么会？", "final": True})),
            (4.0, lambda: say({"type": "tool", "id": "t1", "label": "查日程", "done": False})),
            (7.0, lambda: (say({"type": "transcript", "id": "a1", "role": "assistant", "text": answer[:7], "final": False}), speak(True))),
            (9.0, lambda: say({"type": "transcript", "id": "a1", "role": "assistant", "text": answer[:13], "final": False})),
            (11.0, lambda: say({"type": "tool", "id": "t1", "done": True})),
            (12.0, lambda: say({"type": "transcript", "id": "a1", "role": "assistant", "text": answer, "final": False})),
            (14.0, lambda: close(1001) if VOICE_MODE == "drop" else None),
            (16.0, lambda: say({"type": "transcript", "id": "a1", "role": "assistant", "text": answer + "要我提前十分钟提醒你吗？", "final": True})),
            (30.0, lambda: speak(False)),
            (33.0, lambda: say({"type": "transcript", "id": "u2", "role": "user", "text": "好，提醒我", "final": True})),
            (35.0, lambda: (say({"type": "transcript", "id": "a2", "role": "assistant", "text": "好的，两点五十和四点五十各提醒一次。", "final": True}), speak(True))),
            (40.0, lambda: speak(False)),
        ]
        if VOICE_MODE == "error":
            steps = [(2.0, lambda: (say({"type": "error", "message": "模型服务暂时不可用", "fatal": True}), close(1000)))]
        for at, step in steps:
            wait = began + at - time.monotonic()
            if state["cut"].wait(max(wait, 0)) or not state["open"]: return
            try: step()
            except OSError: return

    r = h.rfile
    try:
        while True:
            hd = r.read(2)
            if len(hd) < 2: break
            op = hd[0] & 0x0F; n = hd[1] & 0x7F
            if n == 126: n = struct.unpack(">H", r.read(2))[0]
            elif n == 127: n = struct.unpack(">Q", r.read(8))[0]
            mask = r.read(4) if hd[1] & 0x80 else b"\0\0\0\0"
            data = r.read(n)
            if op == 2:  # the microphone: counted, not kept
                VOICE_LOG["audio"] += 1
                continue
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if op == 8:
                close(struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else 1000)
                break
            if op == 9:
                frame(0xA, payload)
                continue
            if op != 1: continue
            msg = json.loads(payload or b"{}")
            LOG.write("  VOICE %s\n" % msg.get("type")); LOG.flush()
            if msg.get("type") == "start":
                model = msg.get("model") or VOICE_MODELS["default"]
                voice = msg.get("voice") or VOICE_VOICES.get(model, {}).get("default")
                VOICE_LOG["starts"].append({"model": msg.get("model"), "voice": msg.get("voice")})
                if VOICE_MODE == "slow" and state["cut"].wait(8): break
                say({"type": "ready", "input_rate": 16000, "output_rate": 24000, "model": model, "voice": voice})
                threading.Thread(target=script, args=(time.monotonic(),), daemon=True).start()
            elif msg.get("type") == "interrupt":
                VOICE_LOG["interrupts"] += 1
                if state["speaking"]:
                    speak(False)
                    say({"type": "clear"})
    except OSError:
        pass
    finally:
        state["open"] = False
        state["cut"].set()
        h.close_connection = True


# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def bad_network(self):
        """True when the hub is "down" (the connection is closed without an answer); otherwise waits out the delay."""
        if time.time() < NET["down_until"]:
            self.close_connection = True
            return True
        if NET["delay"] > 0:
            time.sleep(NET["delay"])
        return False

    def log_message(self, fmt, *a):
        LOG.write("%s %s\n" % (self.command, self.path)); LOG.flush()

    def send_json(self, obj, status=200):
        global LOST_RECEIPT
        if 200 <= status < 300 and self.command in ("POST", "PUT", "PATCH", "DELETE") and self.path.startswith("/api/v1/"):
            with FAULT_LOCK:
                if LOST_RECEIPT:
                    LOST_RECEIPT = False
                    status, obj = 502, {"error": "操作回执丢失，请核对执行结果", "code": "lost_receipt",
                                        "delivered": "unknown", "retryable": False}
        if status >= 400 and isinstance(obj, dict):
            obj = dict(obj)
            obj.setdefault("code", {400: "invalid", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                                    405: "method_not_allowed", 409: "conflict", 502: "upstream_error",
                                    503: "node_offline"}.get(status, "internal"))
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.send_json({"error": message or self.responses.get(code, ("请求失败",))[0]}, code)

    def token_refused(self):
        """MOCK_DEVICE_TOKEN=<token>: /api/ takes only that token, in Authorization or ?token=, and answers anything else
        401 invalid token as the hub does (#1498: the live screen's page got the app's token encoded twice)."""
        want = os.environ.get("MOCK_DEVICE_TOKEN")
        u = urlparse(self.path)
        if not want or not u.path.startswith("/api/"): return False
        got = self.headers.get("Authorization", "").removeprefix("Bearer ").strip() or (parse_qs(u.query).get("token") or [""])[0]
        if got == want: return False
        self.send_json({"error": "invalid token"}, 401)
        return True

    def do_GET(self):
        u = urlparse(self.path); p = u.path; q = parse_qs(u.query)
        HITS["GET " + p] = HITS.get("GET " + p, 0) + 1
        if self.token_refused(): return
        if net_control(p, q): return self.send_json({"ok": True, **NET})
        if p == "/mock/git-pull" and os.environ.get("MOCK_GIT_PULL"):
            if "mode" in q:
                GIT_PULL_STATE.update(behind=28, mode=q["mode"][0], pulls=0)
            return self.send_json(GIT_PULL_STATE)
        if p == "/mock/screen-password":  # MOCK_SCREEN=fake: the Mac's password changed; who signed in how; what was typed
            if "p" in q: FAKE_SCREEN["password"] = q["p"][0]
            if "clear" in q: FAKE_SCREEN.update(typed="", clicks=[], clipboard="")
            if "clip" in q: fake_screen_clip(q["clip"][0])  # the Mac copied this
            return self.send_json({"signins": FAKE_SCREEN["signins"], "typed": FAKE_SCREEN["typed"], "clicks": FAKE_SCREEN["clicks"],
                                   "pointer": FAKE_SCREEN["pointer"], "clipboard": FAKE_SCREEN["clipboard"], "frames": FAKE_SCREEN["frames"]})
        if p == "/mock/churn":
            CHURN["rounds"] = 0
            threading.Thread(target=churn, args=(int(q.get("n", ["20"])[0]), int(q.get("ms", ["300"])[0]),
                                                 int(q.get("steps", ["1"])[0]), q.get("final", ["0"])[0] == "1",
                                                 q.get("inbox", ["0"])[0] == "1", q.get("waiting", ["0"])[0] == "1",
                                                 q.get("real", ["0"])[0] == "1"), daemon=True).start()
            return self.send_json({"ok": True})
        if p == "/mock/churned": return self.send_json(CHURN)
        if p == "/mock/lark_churn":
            LARK_CHURN["rounds"] = 0
            threading.Thread(target=lark_churn, args=(q.get("feed", ["f3"])[0], int(q.get("n", ["16"])[0]), int(q.get("ms", ["500"])[0]),
                                                      q.get("new", ["0"])[0] == "1", q.get("inbox", ["0"])[0] == "1"), daemon=True).start()
            return self.send_json({"ok": True})
        if p == "/mock/lark_churned": return self.send_json(LARK_CHURN)
        if p == "/mock/truth": return self.send_json(truth())
        if p == "/mock/bump": return self.send_json(bump(q.get("what", ["last"])[0], q.get("session", [None])[0]))
        if p == "/mock/mark": return self.send_json({"ok": True})  # a test's marker in the request log (explore)
        if p == "/mock/say":  # ChatFollowTests: a reply arrives in every open conversation (?text=…, ?user=… a message before it)
            # &steps=50&ms=80: the hub's own pace (a delta every 80 ms, node/assistant.go).
            args = (SAY_PRESETS.get(q.get("preset", [""])[0]) or q.get("text", ["好了。"])[0], q["user"][0] if "user" in q else None, q.get("stream", ["0"])[0] == "1",
                    int(q.get("steps", ["10"])[0]), int(q.get("ms", ["300"])[0]), int(q.get("late", ["0"])[0]))
            threading.Thread(target=say, args=args, daemon=True).start()
            return self.send_json({"ok": True})
        if MOCK_LARK and (p.startswith("/api/v1/lark/") or p == "/mock/lark") and fs_get(self, p, q): return  # area: feishu chat page
        if not p.startswith("/mock/") and self.bad_network(): return
        if p == "/api/v1/ws":
            return self.websocket()
        if plugins_route(self, p, None): return
        if voice_route(self, p, q): return
        if pins_route(self, p): return
        if chat_pins_route(self, p, parse_qs(urlparse(self.path).query)): return
        if history_route(self, p, parse_qs(urlparse(self.path).query)): return
        if p == "/mock/ports": return self.send_json({"connects": PORT_LOG})
        if MOCK_WEB and (p.startswith("/screen/") or p.startswith("/assets/")): return self.web_file(p)
        if p.startswith("/api/v1/machines/") and "/ports/" in p:
            parts = p.split("/")  # ['', 'api', 'v1', 'machines', mid, 'ports', port, ('connect')]
            port = int(parts[6]) if parts[6].isdigit() else 0
            if len(parts) == 8 and parts[7] == "connect": return self.port_connect(parts[4], port)
            return self.send_json({"port": port, "listening": port_listening(port), "http": port_listening(port)})
        if p == "/api/v1/health":
            return self.send_json({"ok": True, "version": "mock", "channel": "release", "build": 202611021500, "protocol": 1,
                                   "min_app_build": 0, "features": features(), **identity(), **hub_name_field()})
        if p == "/api/v1/endpoints": return self.send_json({**identity(), **hub_name_field(), "endpoints": list(ENDPOINTS)})
        if p == "/api/v1/hub/update":
            return self.send_json(hub_update_state()) if HUB_UPDATE_MODE else self.send_json({"error": "not found"}, 404)
        if p == "/api/v1/hub/update/history": return self.send_json({"history": hub_update_history()})
        if p == "/api/v1/skills": return self.send_json({"machine_id": "macbook", "machine": "MacBook", "skills": MOCK_SKILLS})
        if p == "/api/v1/machines": return self.send_json({"machines": out_machines()})
        if p.startswith("/api/v1/machines/") and p.endswith("/browser/cookies") and MOCK_BROWSER:  # sign-ins in ego (#1304)
            # MOCK_COOKIES_FAIL=1: the first read fails as a node says ego's script failed (#1926); 再试一次 then works.
            if os.environ.get("MOCK_COOKIES_FAIL") and not COOKIES_FAILED[0]:
                COOKIES_FAILED[0] = True
                return self.send_json({"error": "读不到这台 Mac 上 ego 的登录，点「再试一次」；还不行就在那台 Mac 上重新打开 ego lite"}, 502)
            return self.send_json(*cookie_call("GET", q, None))
        if p.startswith("/api/v1/machines/") and p.endswith("/browser"):  # the plugin ego (MOCK_BROWSER)
            machine = next((m for m in MACHINES if m["id"] == p.split("/")[4]), None)
            if machine is None or "browser" not in machine:
                return self.send_json({"error": "浏览器插件没打开，或这台不是 Mac"}, 404)
            return self.send_json(browser_now(machine))
        if p.startswith("/api/v1/machines/") and p.endswith("/computer/apps"):  # the apps always allowed (#1507)
            return self.send_json({"apps": COMPUTER_APPS.get(p.split("/")[4], [])})
        if p.startswith("/api/v1/machines/") and p.endswith("/computer/clipboard") and os.environ.get("MOCK_SCREEN") == "fake":
            return self.send_json({"text": FAKE_SCREEN["clipboard"]})  # the Mac's clipboard through its node (#1343)
        if p.startswith("/api/v1/machines/") and p.endswith("/computer"):  # the plugin cua (MOCK_COMPUTER)
            machine = next((m for m in MACHINES if m["id"] == p.split("/")[4]), None)
            if machine is None or "computer" not in machine:
                return self.send_json({"error": "操控电脑的插件没打开，或这台不是 Mac"}, 404)
            return self.send_json(computer_now(machine))
        if p == "/api/v1/metrics":
            return self.send_json({"machines": [machine_metrics(m["id"], 3600, 60) for m in MACHINES if kept(m["id"])], "step": 60})
        if p.startswith("/api/v1/machines/") and p.endswith("/metrics"):
            r = q.get("range", ["1h"])[0]
            secs, step = {"1h": (3600, 10), "6h": (6 * 3600, 60), "24h": (86400, 240)}.get(r, (3600, 10))
            return self.send_json({"metrics": machine_metrics(p.split("/")[4], secs, step), "range": r, "step": step})
        if p == "/api/v1/sessions": return self.send_json({"sessions": out_by_machine(all_sessions())})
        if tasks_area(self, "GET", p, None): return
        if p == "/api/v1/todos": return self.send_json({"todos": sorted_todos()})
        if p.startswith("/api/v1/todos/") and p.count("/") == 4:
            tid = p.split("/")[4]
            t = next((x for x in TODOS if x["id"] == tid), None)
            if not t: return self.send_json({"error": "待办不存在"}, 404)
            return self.send_json({"todo": format_todo(t)})
        if p == "/api/v1/interactions": return self.send_json({"interactions": out_by_machine(mock_interactions())})
        if p == "/api/v1/fleet":
            return self.send_json({"fleet": mock_fleet() if MOCK_FLEET else {"phase": "", "needsYou": 0, "working": 0, "unread": 0, "items": []}})
        if p == "/api/v1/interactions/history": return self.send_json({"interactions": out_by_machine(INTERACTION_HISTORY)})
        if p == "/mock/resolved": return self.send_json({"resolved": RESOLVED})
        if p == "/mock/phone":
            with FAULT_LOCK:
                return self.send_json({"registrations": [x["registration"] for x in PHONES.values()], "results": TOOL_RESULTS})
        if p == "/mock/tool_call": return self.send_json(mock_tool_call(q.get("name", [""])[0], q.get("args", ["{}"])[0]))
        if p == "/mock/fleet": return self.send_json(*set_fleet_mode(q.get("mode", [""])[0]))
        if p == "/mock/notify": return self.send_json(*mock_notify(q.get("interaction", [""])[0]))
        if p == "/mock/renew": return self.send_json(*renew_requests(int(q.get("minutes", ["30"])[0] or 30)))
        if p == "/api/v1/auth/tokens": return self.send_json({"tokens": TOKENS, "current": "dev_phone"})
        if p == "/mock/sent": return self.send_json({"sent": SENT})
        if p == "/mock/lark_reads": return self.send_json({"reads": LARK_READS})
        if p == "/mock/mail_sent": return self.send_json({"sent": MAIL_SENT})
        if p == "/mock/mail_flags": return self.send_json({"flags": MAIL_FLAGS})
        if p == "/mock/hits": return self.send_json({"hits": HITS})
        if p == "/mock/mesh":  # the mesh fields (MOCK_HUB_NAME…); ?peers=<JSON array> replaces the peers
            if "peers" in q:
                try: MESH["peers"] = mesh_peers(q["peers"][0], HUB_ID)
                except ValueError as e: return self.send_json({"error": str(e)}, 400)
            return self.send_json(mesh_state())
        if p == "/mock/hub_update":  # HubNoticeUITests: ?mode=<a MOCK_HUB_UPDATE mode>, from the start
            set_hub_update_mode((q.get("mode") or [""])[0])
            return self.send_json({"ok": True})
        if p == "/mock/paging":
            PAGING["on"] = q.get("on", ["0"])[0] == "1"
            return self.send_json({"ok": True, **PAGING})
        if p == "/mock/replay":
            n = int((parse_qs(urlparse(self.path).query).get("n") or ["1"])[0])
            threading.Thread(target=replay_next, args=(n,), daemon=True).start()
            return self.send_json({"left": len(REPLAY["left"])})
        if p == "/mock/reset":  # MachinePagesTests: each test starts from the same machines
            COOKIES_FAILED[0] = False  # MOCK_COOKIES_FAIL: the next read fails again
            # A test that died before putting them back: the start-up delay (MOCK_DELAY), no paging.
            NET["delay"], PAGING["on"] = float(os.environ.get("MOCK_DELAY", "0")), False
            for m in MACHINES:
                m["engine"] = "herdr"
                if m["id"] == "lab":
                    for k in ("hostname", "os", "arch", "home", "herdr_version", "claude_version"): m.pop(k, None)
                    m.update(online=False, error="ssh: connect to host lab port 22: Connection refused")
            SESSIONS[:] = [x for x in SESSIONS if not x["session_id"].startswith("d4e6f8a0-")]
            del RECONNECTS[:], STARTED[:], SEEN[:]
            INTERACTIONS.extend(SESSION_CLOSE["interactions"])
            SESSION_CLOSE.update(fail=False, attempts=[], closed=[], interactions=[])
            SESSIONS.extend(SESSION_DELETED); del SESSION_DELETED[:]
            PINS.update(spaces=["macbook/weather"], sessions=[])
            for sid, items in CHURN_ITEMS.items(): ITEMS[sid] = list(items)  # LiveUpdateTests, ChatFollowTests: what churn / say added goes
            if CHURN_INBOX: INBOX[:] = copy.deepcopy(CHURN_INBOX)
            for x in SESSIONS:
                if x["session_id"] in ORIG_STATE:
                    x["state"], x["status"] = ORIG_STATE[x["session_id"]]
            INTERACTIONS[:] = [x for x in INTERACTIONS if not x["id"].startswith(("ix_bump_", "ix_churn"))]
            BUMPED["asks"].clear()
            BUMPED.pop("blocked", None)
            TODOS[:] = copy.deepcopy(TODOS_INIT)
            return self.send_json({"ok": True})
        if p == "/mock/session_close":
            if "fail" in q: SESSION_CLOSE["fail"] = q["fail"][0] == "1"
            return self.send_json({k: SESSION_CLOSE[k] for k in ("fail", "attempts", "closed")})
        if p == "/mock/seen": return self.send_json({"seen": SEEN})
        if p == "/mock/reconnects": return self.send_json({"reconnects": RECONNECTS})
        if p == "/mock/started": return self.send_json({"started": STARTED})
        if p == "/mock/uploads": return self.send_json({"uploads": UPLOADS})
        if p == "/mock/keys": return self.send_json({"keys": KEYS})
        if p == "/mock/queue": return self.send_json(queue_messages(q.get("text", [None])[0], "clear" in q))
        if p == "/mock/queue_edits": return self.send_json({"edits": QUEUE_EDITS})
        if p == "/mock/terminal_input": return self.send_json({"input": TERMINAL_INPUT})
        if p == "/mock/kb_updates": return self.send_json({"updates": KB_UPDATES})
        if p == "/mock/inbox_drafts": return self.send_json({"drafts": INBOX_DRAFTS})
        if p == "/mock/inbox_bulk": return self.send_json({"requests": INBOX_BULK})
        if p.startswith("/api/v1/devices/") and p.endswith("/prefs"): return self.send_json(PREFS)
        if p == "/api/v1/pins": return self.send_json(PINS)
        if p == "/api/v1/mutes": return self.send_json({"spaces": [], "sessions": TREE_MUTED, "allowed": []})
        if p == "/api/v1/assistant": return self.send_json(assistant_state())
        if p == "/api/v1/model-config": return self.send_json(model_configuration())
        if p.startswith("/api/v1/model-config/purposes/"):
            catalog = model_configuration(include_uses=True)
            purpose = next((x for x in catalog["purposes"] if x["id"] == unquote(p.rsplit("/", 1)[1])), None)
            if not purpose: return self.send_json({"error": "模型用途不存在"}, 404)
            return self.send_json({"purpose": purpose, "providers": catalog["providers"]})
        if p == "/api/v1/assistant/tasks": return self.send_json({"tasks": SCHEDULE})
        if p == "/api/v1/assistant/routines": return self.send_json({"routines": schedule_routines()})
        if p == "/api/v1/assistant/followups": return self.send_json({"followups": schedule_followups()})
        if p.startswith("/api/v1/machines/") and p.endswith("/stat"):
            cwd = q.get("cwd", [""])[0]
            paths = q.get("path", []) + [x for x in q.get("paths", [""])[0].split("\n") if x]
            return self.send_json({"stats": [{"path": x, "kind": file_kind(file_path(x, cwd)) if file_path(x, cwd) else "missing"} for x in paths]})
        if p.startswith("/api/v1/machines/") and p.endswith("/file/convert"):  # node file.convert (LibreOffice → PDF)
            src = q.get("path", [""])[0]
            if src.endswith((".pages", ".key")):
                return self.send_json({"error": "LibreOffice is not installed on this machine", "code": "no_converter"}, 404)
            return self.send_json({"path": "/Users/me/Library/Caches/persona/convert/mock.pdf", "size": len(FILES.get("/Users/me/Library/Caches/persona/convert/mock.pdf", b"")), "mime": "application/pdf"})
        if p.startswith("/api/v1/machines/") and p.endswith("/git/blob"):  # node git.blob: a version written into the cache
            blob = COMPARE_BLOBS.get(q.get("path", [""])[0])
            return self.send_json({"path": blob, "size": len(FILES[blob])} if blob and q.get("rev", [""])[0] in ("HEAD", "INDEX") else {"missing": True})
        if p.startswith("/api/v1/machines/") and p.endswith("/file/thumb"):  # node file.thumb: a drawn stand-in for a HEIC
            if not q.get("path", [""])[0].lower().endswith((".heic", ".heif")):
                return self.file_thumb(p, q)  # the rest drawn by Quick Look, as a Mac node does (the Files tab's thumbnails)
            body = _page_png(768, 1024)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if p.startswith("/api/v1/machines/") and p.endswith("/file/download"):
            value, mime = mock_file_bytes(p.split("/")[4], q, text=True)
            if value is None: return self.send_json({"error": "no such file"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(value)))
            self.end_headers()
            self.wfile.write(value)
            return
        if p.startswith("/api/v1/machines/") and p.endswith("/file") and FILES:
            f = file_read(q.get("path", [""])[0], q.get("cwd", [""])[0], int(q.get("offset", ["0"])[0] or 0), q.get("stream", [""])[0] == "1")
            if not f: return self.send_json({"error": "stat %s: no such file or directory" % q.get("path", [""])[0]}, 404)
            return self.send_json(file_streamed(f, q))
        # Open Lark's personal agents (hub agents.go): none here, as on a hub without Open Lark; the web's sidebar hid
        # the section only after these answered, and showed 「个人 Agent 加载失败」 on the 404 instead.
        if p == "/api/v1/agents": return self.send_json({"sources": []})
        if p == "/api/v1/agents/sessions": return self.send_json({"sessions": [], "items": []})
        if p == "/api/v1/agents/prefs": return self.send_json({"pins": [], "view": {}, "sections": [], "assign": {}})
        if p == "/api/v1/personas": return self.send_json({"personas": personas()})
        if p.startswith("/api/v1/personas/"):
            f = persona_file(p[len("/api/v1/personas/"):])
            if not f: return self.send_json({"error": "no such file"}, 404)
            body = open(f, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "application/json" if f.endswith(".json") else "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if p == "/api/v1/assistant/runs":
            ref = parse_qs(urlparse(self.path).query).get("ref", [""])[0]
            return self.send_json({"runs": [r for r in RUNS if not ref or r["ref_id"] == ref]})
        if p == "/api/v1/assistant/memory": return self.send_json({"files": MEMORY, "dir": "/home/me/.jarvis/assistant/memory"})
        if p == "/mock/schedule": return self.send_json({"ran": SCHEDULE_RAN})
        if p == "/mock/schedule/reset":  # back to the starting schedule (captures that ran or cancelled something)
            start = copy.deepcopy(SCHEDULE_START)
            SCHEDULE[:], RUNS[:] = start["schedule"], start["runs"]
            del SCHEDULE_RAN[:]
            return self.send_json({"ok": True})
        if p == "/mock/renamed": return self.send_json({"renamed": RENAMED})
        if p == "/mock/served": return self.send_json({"served": SERVED})
        if p == "/api/v1/inbox": return self.send_json(inbox_list(q))
        if p == "/api/v1/inbox/mutes": return self.send_json({"mutes": MUTES})
        if p == "/api/v1/lark/moments/posts/mp1": return self.send_json(MOMENT_POST)
        if p == "/api/v1/lark/moments/posts/mp1/comments": return self.send_json({"comments": MOMENT_COMMENTS})
        if p.startswith("/api/v1/inbox/"):
            iid = p[len("/api/v1/inbox/"):]
            for x in INBOX:
                if x["id"] == iid: return self.send_json(dict(x, context=x.get("context") or x["preview"]))
        if mail_area(self, "GET", p, q): return
        if p == "/api/v1/mail/accounts": return self.send_json({"accounts": MAIL_ACCOUNTS})
        if p.startswith("/api/v1/mail/messages/") and p.count("/") == 6:  # …/{aid}/{uid}
            uid = int(p.rsplit("/", 1)[1]) if p.rsplit("/", 1)[1].isdigit() else -1
            if uid in MAIL_MESSAGES: return self.send_json({"message": MAIL_MESSAGES[uid]})
            item = next((x for x in INBOX if (x.get("mail") or {}).get("uids") == [uid]), None)
            if item: return self.send_json({"message": {"account_id": item["mail"]["account_id"], "mailbox": "INBOX", "uid": uid,
                "subject": item["title"], "from": item["mail"]["from"], "to": [{"name": "Me", "email": "me@example.com"}],
                "date": item["updated_at"], "text": MAIL_BODIES.get(uid, item["preview"]), "seen": False}})
            return self.send_json({"error": "邮件不存在"}, 404)
        if p == "/api/v1/mail/messages": return self.send_json({"messages": [], "has_more": False})
        if p == "/api/v1/lark/unread-count": return self.send_json({"count": 4})
        if telegram_area(self, "GET", p, b""): return
        if triage_route(self, "GET", p, b""): return
        if wechat_area(self, "GET", p, b""): return
        if github_thread_area(self, "GET", p, b""): return
        if github_area(self, "GET", p, b""): return
        if p == "/api/v1/connectors":  # 设置 › 连接器 › GitHub; MOCK_GITHUB=signed_out: its gh login has expired
            listed = [GITHUB_CONNECTOR, {k: v for k, v in IMESSAGE_CONNECTOR.items() if v is not None}] + ([telegram_connector()] if TELEGRAM_MODE else [])
            listed += [PLUGIN_CONNECTOR] if PLUGIN_CONNECTOR else []
            listed += [wechat_connector()] if WECHAT_MODE else []
            return self.send_json({"connectors": (LEGACY_CONNECTORS if q.get("all") == ["1"] else []) + listed})
        if p == "/api/v1/imessage":  # 设置 › 连接器 › 信息; MOCK_IMESSAGE=denied: no Full Disk Access on the Mac
            return self.send_json(IMESSAGE_STATUS)
        if p == "/api/v1/imessage/chats" or p.startswith("/api/v1/imessage/chats/") and p.endswith("/messages"):
            if IMESSAGE_DENIED:
                return self.send_json({"error": IMESSAGE_STATUS["error"], "code": "no_permission"}, 403)
            if p == "/api/v1/imessage/chats":
                return self.send_json({"chats": IMESSAGE_CHATS})
            cid = p.split("/")[5]
            chat = next((c for c in IMESSAGE_CHATS if c["id"] == cid), None)
            if not chat:
                return self.send_json({"error": "没有这个会话", "code": "no_chat"}, 404)
            msgs = IMESSAGE_MESSAGES.get(cid) or [{"id": cid[-4:], "at": chat["last"], "kind": "message", "text": chat["preview"],
                                                   "from_me": chat.get("from_me", False), "sender": None if chat.get("from_me") else chat["members"][0]}]
            return self.send_json({"chat": chat, "messages": msgs})
        if p == "/api/v1/bots/feishu":  # 设置 › 连接器 › 飞书机器人
            st = dict(FEISHU_BOT, last_event_at=int(time.time()) - 40 if FEISHU_BOT["connected"] else None)
            return self.send_json({k: v for k, v in st.items() if v is not None})
        if p == "/api/v1/lark/raw/accounts":
            return self.send_json({"activeId": "1", "accounts": [{"id": "1", "active": True,
                "signedIn": not bool(os.environ.get("MOCK_LARK_LOGGED_OUT")), "userId": LARK_ACCOUNT_ID}]})
        if p.startswith("/api/v1/lark/raw/messages/"):
            mid = p.rsplit("/", 1)[-1]
            for feed, messages in LARK_MESSAGES.items():
                for message in messages:
                    if message["id"] == mid:
                        return self.send_json({"item": {"id": mid, "feedId": feed,
                            "isMine": message.get("is_mine", False), "localState": message.get("local_state", "synced")}})
            return self.send_json({"error": "消息不存在"}, 404)
        if p == "/api/v1/lark/message-display":
            return self.send_json(LARK_DISPLAY)
        if p == "/api/v1/lark/encryption" and os.environ.get("MOCK_LARK_NATIVE_OLK"):
            unavailable = LARK_NATIVE_OLK.get("unavailable", "")
            if unavailable == "hub":
                return self.send_json({"error": "not found"}, 404)
            if unavailable == "open_lark":
                return self.send_json({"code": "lark_open_lark_upgrade_required", "error": "升级 Open Lark 后可使用加密消息。请在 Hub 连接的 Open Lark 中检查更新，升级后重新检查即可继续。"}, 426)
            if unavailable == "authorization":
                return self.send_json({"code": "OLK_VAULT_NATIVE_NOT_AUTHORIZED", "error": "尚未开启手机加密。请在 Hub 和 Open Lark 的部署配置中开启原生加密授权，再重新检查。"}, 403)
            return self.send_json({"accountId": "123", "configured": True, "locked": LARK_NATIVE_OLK["locked"], "unifiedPassword": False})
        if p == "/test/lark-pins/state" and os.environ.get("MOCK_LARK_PINS"):
            return self.send_json(LARK_PIN_FIXTURE)
        if p == "/api/v1/lark/status":  # 设置 › 连接器 › 飞书
            return self.send_json({"configured": True, "connected": True, "name": "我", "last_event_at": int(time.time()) - 95})
        lark_read = p in ("/api/v1/lark/conversations", "/api/v1/lark/pinned") or (
            p.startswith(("/api/v1/lark/conversations/", "/api/v1/lark/messages/")) and p.endswith(("/messages", "/thread")))
        if lark_read and os.environ.get("MOCK_LARK_LOGGED_OUT"):
            return self.send_json({"error": LARK_LOGGED_OUT, "code": "lark_not_logged_in"}, 502)
        if p == "/api/v1/lark/accounts" and os.environ.get("MOCK_LARK_ACCOUNTS"):
            return self.send_json({"accounts": LARK_ACCOUNTS, "default": 1})
        if p in ("/api/v1/lark/conversations", "/api/v1/lark/pinned") and q.get("ol_account", [""])[0] == "2" and os.environ.get("MOCK_LARK_ACCOUNTS"):
            return self.send_json({"conversations": LARK_CHATS_2 if p.endswith("conversations") else LARK_CHATS_2[:1],
                                   "next_cursor": "", "account_id": "mock-lark-account-2"})
        if p in ("/api/v1/lark/conversations", "/api/v1/lark/pinned"):
            if os.environ.get("MOCK_LARK_PINS"):
                LARK_PIN_FIXTURE["requests"] += 1
                if LARK_PIN_FIXTURE["offline"]:
                    return self.send_json({"error": "synthetic offline"}, 503)
                account = LARK_PIN_FIXTURE["account"]
                if q.get("account_id", [account])[0] != account:
                    return self.send_json({"code": "lark_account_changed", "error": "account changed"}, 409)
                rows = lark_pin_rows()
                if p.endswith("pinned"):
                    rows = rows[:LARK_PIN_FIXTURE["count"]]
                    if LARK_PIN_FIXTURE["reverse"]: rows.reverse()
                    return self.send_json({"conversations": rows, "account_id": account, "next_cursor": ""})
                cursor = int(q.get("cursor", ["0"])[0] or "0")
                limit = int(q.get("limit", ["60"])[0])
                return self.send_json({"conversations": rows[cursor:cursor+limit], "account_id": account,
                                       "next_cursor": str(cursor+limit) if cursor+limit < len(rows) else ""})
            return self.send_json({"conversations": LARK_CHATS if p.endswith("conversations") else [], "next_cursor": "", "account_id": LARK_ACCOUNT_ID})
        if p.startswith("/api/v1/lark/conversations/") and p.endswith("/messages"):
            feed = p.split("/")[5]
            page = lark_window(LARK_MESSAGES.get(feed, []), q)
            if feed in LARK_TOPIC_FEEDS: page["topic"] = True  # its topics, as the hub says
            return self.send_json(page)
        if p.startswith("/api/v1/lark/messages/") and p.endswith("/thread"):
            thread = LARK_THREADS.get(p.split("/")[5], [])
            if thread and thread[0].get("thread_id"):  # a topic: Open Lark puts it first, then the newest `limit` replies
                page = lark_window(thread[1:], q)
                return self.send_json(dict(page, messages=thread[:1] + page["messages"]))
            return self.send_json(lark_window(thread, q))
        if p.startswith("/api/v1/lark/media/") and p.rsplit("/", 1)[-1] in LARK_UPLOAD_BYTES:
            body, mime = LARK_UPLOAD_BYTES[p.rsplit("/", 1)[-1]]
            self.send_response(200); self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            return
        if p == "/api/v1/lark/raw/documents/read": return self.send_json(LARK_DOCUMENT)
        if p.startswith("/api/v1/lark/media/") and p.split("/")[5] in LARK_MEDIA:
            key = p.split("/")[5]
            body = fs_media(key) if key.startswith("emoji-") else base64.b64decode(mock_png(*LARK_MEDIA[key]))
            self.send_response(200); self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            return
        if p.startswith("/api/v1/lark/conversations/") and p.endswith("/members"):  # the @ picker
            arg = lambda k: (q.get(k) or [""])[0]
            limit = int(arg("limit") or 0)
            limit = 50 if limit <= 0 else min(limit, 200)
            return self.send_json({"members": lark_members(p.split("/")[5], arg("q").strip(), limit)})
        if p == "/api/v1/lark/labels": return self.send_json({"labels": []})
        if p == "/api/v1/lark/flags": return self.send_json({"conversations": [], "messages": []})
        if p == "/api/v1/lark/emojis": return self.send_json({"emojis": LARK_EMOJIS})
        if p == "/api/v1/lark/reactions/quick": return self.send_json({"keys": LARK_QUICK})
        if p.startswith("/api/v1/machines/") and not machine_online(p.split("/")[4]) and p.split("/")[5] in ("launchers", "dirs"):
            return self.send_json({"error": "%s: machine is offline" % p.split("/")[4]}, 503)
        if p.startswith("/api/v1/machines/") and p.endswith("/dirs"):
            listing, problem = mock_dirs(p.split("/")[4], (q.get("path") or [""])[0])
            if problem:
                return self.send_json({"code": "internal", "error": problem}, 502)
            return self.send_json(listing)
        if p == "/api/v1/launchers": return self.send_json({"launchers": [dict(l) for l in LAUNCHERS]})
        if p == "/api/v1/launchers/presets": return self.send_json({"presets": LAUNCHER_PRESETS})
        if p.startswith("/api/v1/launchers/") and p.endswith("/quota"):
            n = p.split("/")[4]
            q = LAUNCHER_QUOTAS.get(n)
            return self.send_json({"machine": "macbook", "checked_at": ago(minutes=0), **({"quota": q} if q else
                {"error": "没有额度插件认识这个网关", "unsupported": True})})
        if p.startswith("/api/v1/launchers/"):
            n = p.split("/")[4]
            l = next((x for x in LAUNCHERS if x["name"] == n), None)
            if l: return self.send_json({"launcher": l})
        if p.startswith("/api/v1/model-config/providers/") and p.endswith("/models"):  # 模型配置's model list (#943)
            pid = unquote(p.split("/")[5])
            if not pid.startswith("launcher.") or pid[len("launcher."):] not in {l["name"] for l in LAUNCHERS} | {"claude"}:
                return self.send_json({"error": "这个供应商没有可列的模型"}, 404)
            time.sleep(float(os.environ.get("MOCK_MODELS_SECONDS", "0.8")))
            return self.send_json(dict(LAUNCHER_MODELS["claude"], machine="macbook"))
        if p.startswith("/api/v1/machines/") and "/launchers/" in p and p.endswith("/models"):  # 新建 Agent's model picker
            time.sleep(float(os.environ.get("MOCK_MODELS_SECONDS", "0.8")))
            return self.send_json(LAUNCHER_MODELS.get(unquote(p.split("/")[6]), {"agent": "traex", "models": []}))
        if p.startswith("/api/v1/machines/") and p.endswith("/launchers"):
            return self.send_json({"launchers": [{"name": "claude", "model": "opus"}, {"name": "sonnetcc", "model": "sonnet"},
                                                 {"name": "codex", "model": "gpt-5.5", "agent": "codex", "agent_type": "codex"}]})  # Codex: 从手机新建
        if p.startswith("/api/v1/machines/") and p.endswith("/claude-settings"):
            return self.send_json({"settings": CLAUDE_SETTINGS.setdefault(p.split("/")[4], _claude_settings())})
        if p.startswith("/api/v1/machines/") and p.endswith("/claude-dirs"):
            return self.send_json(_claude_dirs_state(p.split("/")[4]))
        if p.startswith("/api/v1/machines/") and p.endswith("/codex-settings"):
            return self.send_json({"settings": CODEX_SETTINGS.setdefault(p.split("/")[4], _codex_settings())})
        if p.startswith("/api/v1/sessions/") and p.endswith("/items"):
            sid = unquote(p.split("/")[5])  # a subagent's is "<session>@<agent>" (the web app sends %40)
            items = find_items(sid)
            last = items[-1]["seq"] if items else 0
            if "after_seq" in q:
                a = int(q["after_seq"][0] or 0)
                LOG.write("  items after_seq=%d\n" % a); LOG.flush()
                return self.send_json({"items": [x for x in items if x["seq"] > a], "more_after": False, **span(items, a, max(a, last))})
            if "through_seq" in q:  # opening a fold
                frm, thru = int(q.get("from_seq", ["0"])[0]), int(q["through_seq"][0])
                inside = [x for x in items if frm <= x["seq"] <= thru]
                out = {"items": inside[:1000], "more": len(inside) > 1000}
                served(sid, "range", out)
                return self.send_json(out)
            b = q.get("before_seq", [""])[0]
            if b: items = [x for x in items if x["seq"] < int(b)]
            more = False
            if PAGING["on"]:
                items, more = last_turns(items, int(q.get("turns", ["2"])[0] or 2))
            out = {"items": fold_work(items) if q.get("fold_work") == ["1"] else items, "has_more": more,
                   **span(items, None, int(b) - 1 if b else last)}
            served(sid, "page", out)
            return self.send_json(out)
        if p.startswith("/api/v1/sessions/") and "/items/" in p and p.endswith("/image"):  # a lazy image, a fold's
            sid, iid = unquote(p.split("/")[5]), unquote(p.split("/")[7])
            img = next((x.get("image") for x in find_items(sid) if x["id"] == iid and x.get("image")), None)
            if not img: return self.send_json({"error": "not found"}, 404)
            body = base64.b64decode(img.get("data") or "")
            self.send_response(200)
            self.send_header("Content-Type", img.get("mime") or "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        if p.startswith("/api/v1/sessions/") and "/items/" in p and p.endswith("/full"):
            item = FULL.get(unquote(p.split("/")[7]))
            return self.send_json(item) if item else self.send_json({"error": "not found"}, 404)
        if p.startswith("/api/v1/sessions/") and p.endswith("/info"):  # the chat's 开发信息 card
            s = next((s for s in all_sessions() if s["session_id"] == p.split("/")[5]), {})
            codex = s.get("agent") == "codex"
            return self.send_json({"session_id": s.get("session_id", ""), "cwd": s.get("cwd"),
                                   "model": "gpt-5.5" if codex else "claude-opus-5",
                                   "launcher": s.get("launcher"), "git_branch": "main", "version": "0.153.0" if codex else "2.1.320",
                                   "permission_mode": s.get("permission_mode"), "effort": s.get("effort"),
                                   "context_tokens": 48200, "output_tokens": 12800, "compactions": 0, "turns": 6,
                                   "started_at": ago(minutes=40), "last_activity": ago()})
        if p.startswith("/api/v1/sessions/") and p.endswith("/screen"):
            fail = os.environ.get("MOCK_SCREEN_FAIL_AFTER")
            if fail:
                SCREEN_FIRST[:] = SCREEN_FIRST or [datetime.now(timezone.utc)]
                t = (datetime.now(timezone.utc) - SCREEN_FIRST[0]).total_seconds()
                after, _, back = fail.partition(":")
                if t > float(after) and not (back and t > float(after) + float(back)):
                    return self.send_json({"error": "node macbook: not connected"}, 503)
            return self.send_json({"text": TERMINAL, "status": "idle"})
        if p.startswith("/api/v1/kb/"):  # the knowledge base (Jarvis › 知识库)
            parts = p.split("/")[4:]
            kind = parts[0]
            if len(parts) == 1:
                tag = (q.get("tag") or [""])[0]
                items = [e for e in KB.get(kind, []) if not tag or tag in (e.get("tags") or [])]
                return self.send_json({"items": items, "tags": kb_tags(kind)})
            if kind == "moments" and len(parts) == 2:  # one archived 公司圈 post
                feed = os.environ.get("MOCK_MOMENTS_FEED", "")  # the feed's name as the archive keeps it ("": none, 公司圈)
                return self.send_json({"post": {"id": parts[1], **({"feed": feed} if feed else {})}, "markdown": "# " + (feed or "公司圈") + " · 帖子\n\n王五 · 2026-10-30 10:00 · 评论 2\n\n有人在用天气小组件吗？中号的降雨条看不太清\n\n## 评论（2）\n\n- 赵六: 同感，颜色太浅\n- 我: 在改了"})
            if kind == "chats" and len(parts) == 4 and parts[2] == "days":
                days = sorted(KB_DAYS.get(parts[1], {}))
                if parts[3] not in days: return self.send_json({"error": "not found"}, 404)
                i = days.index(parts[3])
                return self.send_json({"day": parts[3], "messages": [{"n": n, "text": t} for d, n, t in kb_messages(parts[1]) if d == parts[3]],
                                       "prev": days[i - 1] if i else "", "next": days[i + 1] if i + 1 < len(days) else ""})
            e = next((e for e in KB.get(kind, []) if e["id"] == parts[1]), None)
            if e is None: return self.send_json({"error": "not found"}, 404)
            # Like the hub's Detail, meta is always there (the entry's own fields unless KB_DETAIL has more).
            d = dict({"kind": kind, "id": e["id"], "path": "/home/me/.jarvis/data/%s/%s" % (kind, e["id"]), "meta": e,
                      "summary": e.get("one_line")}, **KB_DETAIL.get((kind, e["id"]), {}))
            out = {"detail": d}
            word = (q.get("q") or [""])[0]
            if word:
                ms = [{"path": "%s/%s/summary.md" % (kind, e["id"]), "n": i + 1, "line": l.strip()}
                      for i, l in enumerate((d.get("summary") or "").split("\n")) if l.strip() and kb_match(l, word)]
                msgs = kb_messages(e["id"]) if kind == "chats" else []
                for j in range(len(msgs) - 1, -1, -1):
                    day, n, t = msgs[j]
                    if kb_match(t, word):
                        ms.append({"path": "chats/%s/messages/%s.md" % (e["id"], day), "n": n, "line": t, "day": day,
                                   "before": [m[2] for m in msgs[max(0, j - 2):j] if m[0] == day],
                                   "after": [m[2] for m in msgs[j + 1:j + 3] if m[0] == day]})
                out["matches"] = ms
            if kind == "projects":
                dirs = [x.split(":", 1)[1] for x in (d.get("meta") or {}).get("dirs", [])]
                out["agents"] = [x for x in SESSIONS if x.get("cwd") in dirs]
            return self.send_json(out)
        if p == "/api/v1/kb-search":
            word = (q.get("q") or [""])[0].lower()
            if (q.get("results") or [""])[0] == "1":
                res = []
                for k, l in KB.items():
                    for e in l:
                        found = [{"path": "%s/%s/messages/%s.md" % (k, e["id"], d), "n": n, "line": t}
                                 for d, n, t in reversed(kb_messages(e["id"])) if kb_match(t, word)] if k == "chats" else []
                        named = kb_match(e["name"], word) or kb_match(e.get("one_line") or "", word)
                        if found or named:
                            res.append({"entry": e, "count": len(found), "hits": found[:3], "in_name": kb_match(e["name"], word)})
                return self.send_json({"results": res})
            hits = [{"path": "%s/%s/summary.md" % (k, e["id"]), "line": "- " + e["name"] + "：" + (e.get("one_line") or "")}
                    for k, l in KB.items() for e in l if word and (word in e["name"].lower() or word in (e.get("one_line") or "").lower())]
            return self.send_json({"hits": hits})
        if p.startswith("/api/v1/machines/") and p.endswith("/file/thumb"): return self.file_thumb(p, q)
        files = mock_files(p, q)
        if files: return self.send_json(file_streamed(files[0], q) if p.endswith("/file") else files[0], files[1])
        LOG.write("  MISSING GET %s\n" % p); LOG.flush()
        self.send_json({"error": "not found"}, 404)

    def file_thumb(self, p, q):
        """GET …/file/thumb (hub feature file_thumb): drawn by Quick Look (qlmanage) like a Mac node, PNG; 404
        no_thumbnail for text, folders, and where there is no qlmanage."""
        body, _ = mock_file_bytes(p.split("/")[4], q)
        name = os.path.basename(q.get("path", [""])[0]) or "file"
        size = max(32, min(1024, int((q.get("size") or ["256"])[0] or 256)))
        if body is None or not shutil.which("qlmanage"):
            return self.send_json({"error": "no thumbnail", "code": "no_thumbnail"}, 404)
        with tempfile.TemporaryDirectory(prefix="mock-thumb-") as tmp:
            src = os.path.join(tmp, name)
            with open(src, "wb") as f: f.write(body)
            try:
                subprocess.run(["qlmanage", "-t", "-s", str(size), "-o", tmp, src], capture_output=True, timeout=12)
            except subprocess.TimeoutExpired:
                pass
            out = src + ".png"
            if not os.path.exists(out): return self.send_json({"error": "no thumbnail", "code": "no_thumbnail"}, 404)
            png = open(out, "rb").read()
        tag = '"mock-%d-%d"' % (len(body), size)  # the node's is revision-size
        if self.headers.get("If-None-Match") == tag:
            self.send_response(304)
            self.send_header("ETag", tag)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("ETag", tag)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(png)))
        self.end_headers()
        self.wfile.write(png)

    def upload(self):
        """POST /api/v1/machines/{mid}/files?name=…: the body read slowly enough to watch the progress bar
        (MOCK_UPLOAD_KBPS, default 2048); MOCK_UPLOAD_OLD_NODE=1 answers like a node from before uploads."""
        q = parse_qs(urlparse(self.path).query)
        name = (q.get("name") or ["file"])[0]
        n = int(self.headers.get("Content-Length") or 0)
        if n > 200 << 20:
            return self.send_json({"error": "文件超过 200 MB", "code": "too_large", "limit": 200 << 20}, 413)
        if os.environ.get("MOCK_UPLOAD_OLD_NODE"):
            self.body()
            return self.send_json({"error": "MacBook 上的 jarvisd 太旧，不能接收文件，需要重新部署", "code": "node_outdated"}, 409)
        kbps = int(os.environ.get("MOCK_UPLOAD_KBPS", "2048"))
        left = n
        video = name.lower().rsplit(".", 1)[-1] in ("mov", "mp4", "m4v")
        body = []
        while left > 0:
            got = self.rfile.read(min(left, 64 << 10))
            if not got: return
            left -= len(got)
            if video: body.append(got)
            time.sleep(len(got) / 1024 / kbps)
        stem, dot, ext = name.rpartition(".")
        if not stem: stem, dot, ext = ext, "", ""
        path = "/tmp/%s-%s%s%s" % (stem, datetime.now().strftime("%Y%m%d-%H%M%S"), dot, ext)
        if video: FILES[path] = b"".join(body)  # downloadable again, like a node's temp file (#981)
        UPLOADS.append({"name": name, "size": n, "path": path})
        return self.send_json({"path": path, "name": path.rsplit("/", 1)[1], "size": n})

    def do_POST(self):
        if self.token_refused(): return
        if self.command == "POST" and urlparse(self.path).path.startswith("/api/v1/machines/") and urlparse(self.path).path.endswith("/files"):
            return self.upload()
        self.last_body = self.body()
        p = urlparse(self.path).path
        if pins_route(self, p): return
        if chat_pins_route(self, p, parse_qs(urlparse(self.path).query)): return
        if history_route(self, p, parse_qs(urlparse(self.path).query)): return
        if plugins_route(self, p, self.last_body): return
        if p.startswith("/api/v1/machines/") and p.endswith("/computer/clipboard") and os.environ.get("MOCK_SCREEN") == "fake":
            FAKE_SCREEN["clipboard"] = json.loads(self.last_body or b"{}").get("text", "")  # pbcopy on the Mac (#1343)
            return self.send_json({"ok": True})
        if p == "/test/lark-pins/state" and os.environ.get("MOCK_LARK_PINS"):
            req = json.loads(self.last_body or b"{}")
            for key in ("count", "account", "offline", "reverse", "unread", "newest"):
                if key in req: LARK_PIN_FIXTURE[key] = req[key]
            for send, _ in list(LIVE):
                try: send({"type": "lark", "feed_ids": ["f2"]})
                except Exception: pass
            return self.send_json(LARK_PIN_FIXTURE)
        if p == "/mock/trainer/recall" and os.environ.get("MOCK_LARK_TRAINER"):
            req = json.loads(self.last_body or b"{}")
            if type(req.get("recalled")) is not bool:
                return self.send_json({"error": "invalid recall"}, 400)
            LARK_MESSAGES["f2"][0]["recalled"] = req["recalled"]
            for message in LARK_MESSAGES["f2"]:
                if message.get("reply_to", {}).get("id") == LARK_MESSAGES["f2"][0]["id"]:
                    message["reply_to"]["recalled"] = req["recalled"]
            for send, _ in list(LIVE):
                try: send({"type": "lark", "feed_ids": ["f2"]})
                except Exception: pass
            return self.send_json({"ok": True})
        if p == "/api/v1/lark/message-display" and self.command == "POST":
            req = json.loads(self.last_body or b"{}")
            key = req.get("key")
            if key not in ("anti_recall", "show_edit_history") or type(req.get("value")) is not bool or type(req.get("expected")) is not bool:
                return self.send_json({"error": "invalid settings"}, 400)
            if req.get("account_id") != LARK_DISPLAY["account_id"] or req["expected"] != LARK_DISPLAY[key]:
                return self.send_json({"error": "设置已变化"}, 409)
            LARK_DISPLAY[key] = req["value"]
            for send, _ in list(LIVE):
                # Exercise settings coalesced with a conversation change, not just an empty event.
                try: send({"type": "lark", "feed_ids": ["f2"], "settings_changed": True})
                except Exception: pass
            return self.send_json(LARK_DISPLAY)
        if p == "/api/v1/auth/tokens" and self.command == "POST":  # pairing trades its token for a device token
            req = json.loads(self.last_body or b"{}")
            kind = req.get("kind") if req.get("kind") in ("phone", "watch") else "other"
            t = {"id": "dev_mock_%d" % (len(TOKENS) + 1), "name": req.get("name") or "设备", "kind": kind,
                 "role": "answer" if kind == "watch" else "full", "created_at": ago(), "last_seen": ago()}
            TOKENS.append(t)
            return self.send_json({"id": t["id"], "token": "mock", "role": t["role"], "name": t["name"]})
        if p == "/mock/fault" and self.command == "POST":
            try:
                body = json.loads(self.last_body or b"{}")
                if not isinstance(body, dict) or not isinstance(body.get("fault"), str) or not isinstance(body.get("enabled", True), bool):
                    raise ValueError("需要 fault 字符串及可选的 enabled 布尔值")
                fault(body["fault"], body.get("enabled", True))
            except (ValueError, RuntimeError) as e:
                return self.send_json({"error": str(e), "code": "invalid"}, 400)
            except (OSError, subprocess.SubprocessError):
                return self.send_json({"error": "无法生成 TLS 证书", "code": "internal"}, 500)
            return self.send_json({"ok": True})
        if self.bad_network(): return
        if os.environ.get("MOCK_GIT_PULL") and p.endswith("/git/pull") and self.command == "POST":
            body = json.loads(self.last_body or b"{}")
            status, code = mock_files(p[:-4] + "status", {"cwd": [body.get("cwd", "")]})
            if code != 200 or not status.get("is_repo"):
                return self.send_json({"error": "不是 Git 仓库"}, 502)
            GIT_PULL_STATE["pulls"] += 1
            time.sleep(1)
            if GIT_PULL_STATE["mode"] == "error":
                return self.send_json({"error": "工作区有未提交的改动，请先在电脑上提交或 stash 后再拉取"}, 502)
            updated = GIT_PULL_STATE["behind"] > 0
            GIT_PULL_STATE["behind"] = 0
            status, code = mock_files(p[:-4] + "status", {"cwd": [body.get("cwd", "")]})
            return self.send_json({"status": status, "updated": updated}, code)
        if p.startswith("/api/v1/hub/update") and HUB_UPDATE_MODE:
            s, body = hub_update_state(), json.loads(self.last_body or b"{}")
            if p == "/api/v1/hub/update/settings" and self.command == "PUT":
                if "auto" in body: s.update(auto=bool(body["auto"]), auto_notice=False)
                if body.get("auto_notice_seen"): s["auto_notice"] = False
            elif p == "/api/v1/hub/update" and self.command == "POST":
                if not s["can_update"]: return self.send_json({"error": "这个 hub 不能自己更新：" + s.get("why_not", "")}, 409)
                s.update(state="restarting" if body.get("now") else "waiting_idle")
            return self.send_json(s)
        if telegram_area(self, self.command, p, self.last_body): return
        if triage_route(self, self.command, p, self.last_body): return
        if wechat_area(self, self.command, p, self.last_body): return
        if github_thread_area(self, self.command, p, self.last_body): return
        if github_area(self, self.command, p, self.last_body): return
        if plugin_connector_area(self, self.command, p, self.last_body): return
        if mail_area(self, self.command, p, parse_qs(urlparse(self.path).query)): return
        if MOCK_LARK and fs_post(self, p, parse_qs(urlparse(self.path).query), self.last_body): return  # area: feishu chat page
        if tasks_area(self, self.command, p, self.last_body): return
        if main_actions_area(self, self.command, p, self.last_body): return
        if p == "/api/v1/todos" and self.command == "POST":
            if is_read_only(self): return self.send_json({"error": "只读角色不能修改待办"}, 403)
            body = json.loads(self.last_body or b"{}")
            title = (body.get("title") or "").strip()
            if not title: return self.send_json({"error": "title 不能为空"}, 400)
            now_str = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            new_todo = {
                "id": "todo_" + uuid.uuid4().hex[:8],
                "title": title,
                "notes": body.get("notes") or "",
                "done_at": None,
                "created_at": now_str,
                "updated_at": now_str,
                "agents": [],
            }
            TODOS.insert(0, new_todo)
            push_todos()
            return self.send_json({"todo": new_todo})
        if p.startswith("/api/v1/todos/") and "/spaces/" in p:
            if os.environ.get("MOCK_LEGACY_HUB") or os.environ.get("MOCK_NO_SPACES"):
                return self.send_json({"error": "Not Found", "code": "not_found", "retryable": False}, 404)
            if is_read_only(self): return self.send_json({"error": "只读角色不能修改待办"}, 403)
            prefix = "/api/v1/todos/"
            rest = p[len(prefix):]
            parts = rest.split("/spaces/")
            if len(parts) == 2:
                tid = parts[0]
                tail = parts[1].split("/", 1)
                if len(tail) == 2:
                    mid = tail[0]
                    space = unquote(tail[1])
                    t = next((x for x in TODOS if x["id"] == tid), None)
                    if not t: return self.send_json({"error": "待办不存在"}, 404)
                    now_str = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                    via_key = f"{mid}/{space}"
                    if self.command == "PUT":
                        if t.get("done_at"): return self.send_json({"error": "待办已完成"}, 409)
                        for other in TODOS:
                            if other["id"] != tid:
                                other_spaces = [sp for sp in other.get("spaces", []) if sp["machine_id"] == mid and sp["space"] == space]
                                if other_spaces:
                                    other["spaces"] = [sp for sp in other.get("spaces", []) if not (sp["machine_id"] == mid and sp["space"] == space)]
                                    other["agents"] = [a for a in other.get("agents", []) if not (a.get("source") == "space" and a.get("via") == via_key)]
                                    other["updated_at"] = now_str
                        sp_entry = next((sp for sp in t.setdefault("spaces", []) if sp["machine_id"] == mid and sp["space"] == space), None)
                        if not sp_entry:
                            t["spaces"].append({
                                "machine_id": mid,
                                "space": space,
                                "linked_at": now_str,
                            })
                        linked_count = 0
                        for s_obj in SESSIONS:
                            s_space = s_obj.get("space_name") or s_obj.get("space_id")
                            if s_obj["machine_id"] == mid and s_space == space and s_obj.get("state") != "offline":
                                sid = s_obj["session_id"]
                                for other in TODOS:
                                    if other["id"] != tid:
                                        for a in other.get("agents", []):
                                            if a["machine_id"] == mid and a["session_id"] == sid and not a.get("released_at"):
                                                a["released_at"] = now_str
                                                other["updated_at"] = now_str
                                target = next((a for a in t.setdefault("agents", []) if a["machine_id"] == mid and a["session_id"] == sid), None)
                                if target:
                                    if target.get("released_at") or target.get("dismissed_at") or target.get("source") != "space":
                                        linked_count += 1
                                    target["released_at"] = None
                                    target.pop("dismissed_at", None)
                                    target["linked_at"] = now_str
                                    target["source"] = "space"
                                    target["via"] = via_key
                                else:
                                    t["agents"].append({
                                        "machine_id": mid,
                                        "session_id": sid,
                                        "linked_at": now_str,
                                        "released_at": None,
                                        "title": s_obj.get("title", ""),
                                        "cwd": s_obj.get("cwd", ""),
                                        "agent": s_obj.get("agent", "claude"),
                                        "start_error": "",
                                        "source": "space",
                                        "via": via_key,
                                    })
                                    linked_count += 1
                        t["updated_at"] = now_str
                        push_machine(mid)
                        push_todos()
                        return self.send_json({"ok": True, "linked": linked_count})
                    elif self.command == "DELETE":
                        t["spaces"] = [sp for sp in t.get("spaces", []) if not (sp["machine_id"] == mid and sp["space"] == space)]
                        t["agents"] = [a for a in t.get("agents", []) if not (a.get("source") == "space" and a.get("via") == via_key)]
                        t["updated_at"] = now_str
                        push_machine(mid)
                        push_todos()
                        return self.send_json({"ok": True})
        if p.startswith("/api/v1/todos/") and "/agents/" in p:
            if is_read_only(self): return self.send_json({"error": "只读角色不能修改待办"}, 403)
            parts = p.split("/")  # ['', 'api', 'v1', 'todos', id, 'agents', mid, sid]
            if len(parts) >= 8:
                tid, mid, sid = parts[4], parts[6], parts[7]
                t = next((x for x in TODOS if x["id"] == tid), None)
                if not t: return self.send_json({"error": "待办不存在"}, 404)
                if self.command == "PUT":
                    if t.get("done_at"): return self.send_json({"error": "待办已完成"}, 409)
                    now_str = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                    for other in TODOS:
                        if other["id"] != tid:
                            for a in other.get("agents", []):
                                if a["machine_id"] == mid and a["session_id"] == sid and not a.get("released_at"):
                                    a["released_at"] = now_str
                                    other["updated_at"] = now_str
                    target = next((a for a in t.get("agents", []) if a["machine_id"] == mid and a["session_id"] == sid), None)
                    s_obj = next((x for x in SESSIONS + ASSISTANT if x["machine_id"] == mid and x["session_id"] == sid), None)
                    s_title = s_obj.get("title", "") if s_obj else ""
                    s_cwd = s_obj.get("cwd", "") if s_obj else ""
                    s_agent = s_obj.get("agent", "claude") if s_obj else "claude"
                    if target:
                        target["released_at"] = None
                        target.pop("dismissed_at", None)
                        target["linked_at"] = now_str
                        target["source"] = "manual"
                        target["via"] = ""
                        if s_title: target["title"] = s_title
                        if s_cwd: target["cwd"] = s_cwd
                        if s_agent: target["agent"] = s_agent
                    else:
                        t.setdefault("agents", []).append({
                            "machine_id": mid, "session_id": sid, "linked_at": now_str, "released_at": None,
                            "title": s_title, "cwd": s_cwd, "agent": s_agent, "start_error": "",
                            "source": "manual", "via": "",
                        })
                    t["updated_at"] = now_str
                    push_machine(mid)
                    push_todos()
                    return self.send_json({"ok": True})
                elif self.command == "DELETE":
                    agent = next((a for a in t.get("agents", []) if a["machine_id"] == mid and a["session_id"] == sid and not a.get("dismissed_at")), None)
                    if agent:
                        now_str = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                        agent["released_at"] = now_str
                        agent["dismissed_at"] = now_str
                        t["updated_at"] = now_str
                        push_machine(mid)
                        push_todos()
                    return self.send_json({"ok": True})
        if p.startswith("/api/v1/todos/") and p.count("/") == 4:
            if is_read_only(self): return self.send_json({"error": "只读角色不能修改待办"}, 403)
            tid = p.split("/")[4]
            t = next((x for x in TODOS if x["id"] == tid), None)
            if not t: return self.send_json({"error": "待办不存在"}, 404)
            if self.command == "PATCH":
                body = json.loads(self.last_body or b"{}")
                now_str = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                aff = set(a["machine_id"] for a in t.get("agents", []) if not a.get("released_at"))
                if "title" in body:
                    title = (body["title"] or "").strip()
                    if not title: return self.send_json({"error": "title 不能为空"}, 400)
                    t["title"] = title
                if "notes" in body:
                    t["notes"] = body["notes"] or ""
                if "done" in body:
                    if body["done"]:
                        if not t.get("done_at"):
                            t["done_at"] = now_str
                            t.pop("done_by", None); t.pop("done_reason", None)
                    else:
                        if t.get("done_at"): t["reopened_at"] = now_str
                        t["done_at"] = None
                        t.pop("done_by", None); t.pop("done_reason", None)
                t["updated_at"] = now_str
                for mid in aff: push_machine(mid)
                push_todos()
                return self.send_json({"todo": format_todo(t)})
            elif self.command == "DELETE":
                aff = set(a["machine_id"] for a in t.get("agents", []) if not a.get("released_at"))
                TODOS.remove(t)
                for mid in aff: push_machine(mid)
                push_todos()
                return self.send_json({"ok": True})
        if self.command == "POST" and p.startswith("/api/v1/inbox/") and p.endswith("/draft"):
            return self.send_json(*inbox_draft(unquote(p[len("/api/v1/inbox/"):-len("/draft")]), json.loads(self.last_body or b"{}")))
        if p.startswith("/api/v1/model-config/purposes/") and self.command == "PATCH":
            pid, body = unquote(p.rsplit("/", 1)[1]), json.loads(self.last_body or b"{}")
            with MODEL_CONFIG_LOCK:
                catalog = model_configuration(include_uses=True)
                purpose = next((x for x in catalog["purposes"] if x["id"] == pid), None)
                if purpose is None: return self.send_json({"error": "模型用途不存在"}, 404)
                if purpose["category_id"] != pid:
                    return self.send_json({"error": "用途模型只读，请修改所属分类的模型配置"}, 400)
                if os.environ.get("MOCK_MODEL_CONFLICT") or body.get("revision") != purpose["revision"]:
                    return self.send_json({"error": "配置已在别处修改"}, 409)
                binding = dict(purpose["override"])
                if "provider" in body and body["provider"] != binding.get("provider"):
                    binding.pop("model", None)
                    binding.pop("effort", None)
                for field in purpose["fields"]:
                    if field not in body: continue
                    if body[field] is None: binding.pop(field, None)
                    else: binding[field] = body[field]
                MODEL_BINDINGS[pid] = {"revision": purpose["revision"] + 1, "override": binding}
                catalog = model_configuration()
                purpose = next(x for x in catalog["purposes"] if x["id"] == pid)
                return self.send_json({"purpose": purpose, "providers": catalog["providers"]})
        if p.startswith("/api/v1/machines/") and p.endswith("/open") and "/ports/" in p:
            port = int(p.split("/")[6])
            if not port_listening(port): return self.send_json({"error": "nothing is listening on port %d" % port}, 404)
            return self.send_json({"port": port, "listening": True, "http": True})
        if self.command == "PUT" and p == "/api/v1/connectors/github/settings":  # GitHub's inbox options
            body = json.loads(self.last_body or b"{}")
            o = body.get("options") or {}
            if o.get("ci") not in (None, "off", "default_branch", "mine", "all") or any("/" not in r for r in o.get("muted_repos") or []):
                return self.send_json({"error": "bad options"}, 400)
            GITHUB_CONNECTOR.setdefault("options", {}).update({k: v for k, v in o.items() if v is not None})
            return self.send_json(GITHUB_CONNECTOR)
        if self.command == "PUT" and p == "/api/v1/imessage/settings":  # 交给 Jarvis on / off
            body = json.loads(self.last_body or b"{}")
            if not isinstance(body.get("ai"), bool): return self.send_json({"error": "ai: true or false"}, 400)
            IMESSAGE_STATUS["ai"] = body["ai"]
            return self.send_json(IMESSAGE_STATUS)
        if self.command == "DELETE" and p == "/api/v1/imessage/data":  # what the hub kept, once 交给 Jarvis is off
            if IMESSAGE_STATUS.get("ai"): return self.send_json({"error": "先关掉「交给 Jarvis」再删除", "code": "ai_on"}, 409)
            return self.send_json({"chats": 6, "people": 9, "inbox": 1})
        if p.startswith("/api/v1/machines/") and p.endswith("/browser/cookies") and MOCK_BROWSER:  # sign-ins in ego (#1304)
            return self.send_json(*cookie_call(self.command, parse_qs(urlparse(self.path).query), self.last_body))
        if p.startswith("/api/v1/machines/") and (p.endswith("/browser") or "/browser/" in p):  # the plugin ego (MOCK_BROWSER)
            machine = next((m for m in MACHINES if m["id"] == p.split("/")[4]), None)
            if machine is None or "browser" not in machine:
                return self.send_json({"error": "浏览器插件没打开，或这台不是 Mac"}, 404)
            if self.command == "PUT":
                machine["browser"] = {**machine["browser"], "enabled": bool(json.loads(self.last_body or b"{}").get("enabled"))}
                for send, _ in list(LIVE):
                    try: send({"type": "machines", "machines": out_machines()})
                    except Exception: pass
            elif self.command == "POST":
                action = p.rsplit("/", 1)[1]
                if action == "cancel":
                    if machine["id"] in BROWSER_JOBS: BROWSER_JOBS[machine["id"]]["cancelled"] = True
                elif action in ("install", "open"):
                    BROWSER_JOBS[machine["id"]] = {"kind": action, "at": time.time(), "started": ago()}
                else:
                    return self.send_json({"error": "unknown action"}, 404)
            return self.send_json(browser_now(machine))
        if self.command == "POST" and p.startswith("/api/v1/machines/") and "/computer/" in p:  # 安装 / 去授权 / 取消
            machine = next((m for m in MACHINES if m["id"] == p.split("/")[4]), None)
            action = p.rsplit("/", 1)[1]
            if machine is None or not machine.get("computer", {}).get("enabled"):
                return self.send_json({"error": "操控电脑没有对这台打开"}, 404)
            if action == "cancel":
                if machine["id"] in COMPUTER_JOBS: COMPUTER_JOBS[machine["id"]]["cancelled"] = True
            elif action in ("install", "grant"):
                COMPUTER_JOBS[machine["id"]] = {"kind": action, "at": time.time(), "started": ago()}
            elif action == "lock":  # 锁上 (#1507 a-2): locked until unlocked on the screen (GET /mock/unlock)
                machine["computer"] = {**COMPUTER_STATES["locked"], "enabled": True}
            elif action == "unlocking":
                pass
            else:
                return self.send_json({"error": "unknown action"}, 404)
            return self.send_json(computer_now(machine))
        if self.command == "DELETE" and p.startswith("/api/v1/machines/") and "/computer/apps/" in p:  # taken back (#1507)
            mid, bundle = p.split("/")[4], unquote(p.rsplit("/", 1)[1])
            COMPUTER_APPS[mid] = [a for a in COMPUTER_APPS.get(mid, []) if a["bundle_id"] != bundle]
            return self.send_json({"apps": COMPUTER_APPS[mid]})
        if self.command == "PUT" and p.startswith("/api/v1/machines/") and p.endswith("/computer"):  # the plugin cua
            machine = next((m for m in MACHINES if m["id"] == p.split("/")[4]), None)
            if machine is None or "computer" not in machine:
                return self.send_json({"error": "操控电脑的插件没打开，或这台不是 Mac"}, 404)
            body = json.loads(self.last_body or b"{}")
            if "enabled" in body:
                machine["computer"] = {**computer_of(machine["id"], bool(body["enabled"])), "no_auto_lock": machine["computer"].get("no_auto_lock", False)}
            if "no_auto_lock" in body:  # 「插件开着时不自动锁屏」 (#1507 b2)
                machine["computer"] = {**machine["computer"], "no_auto_lock": bool(body["no_auto_lock"]) and machine["computer"].get("enabled", False)}
            for send, _ in list(LIVE):
                try: send({"type": "machines", "machines": out_machines()})
                except Exception: pass
            return self.send_json(machine["computer"])
        if self.command == "PUT" and p.startswith("/api/v1/machines/") and p.endswith("/engine"):
            mid = p.split("/")[4]
            machine = next((m for m in MACHINES if m["id"] == mid), None)
            if machine is None: return self.send_json({"error": "找不到机器"}, 404)
            body = json.loads(self.last_body or b"{}")
            engine = body.get("engine")
            if engine not in ("herdr", "herdr-core", "orca") and not any(
                    e["id"] == engine and e["available"] for e in machine["engines"]):
                return self.send_json({"error": "未知引擎"}, 400)
            if os.environ.get("MOCK_ENGINE_ERROR"): return self.send_json({"error": "暂时无法保存"}, 503)
            machine["engine"] = engine
            for send, _ in list(LIVE):
                try: send({"type": "machines", "machines": out_machines()})
                except Exception: pass
            return self.send_json(out_machine(machine))
        if self.command == "PUT" and p.startswith("/api/v1/kb/"):  # 打标: kept over the automatic tagging
            if os.environ.get("MOCK_KB_SAVE_FAIL") == "1": return self.send_json({"error": "知识库暂时写不进去"}, 502)
            kind, eid = p.split("/")[4:6]
            body = json.loads(self.last_body or b"{}")
            e = next((e for e in KB.get(kind, []) if e["id"] == eid), None)
            if e is None: return self.send_json({"error": "not found"}, 404)
            for k in ("importance", "relevance", "tags"):
                if k in body: e[k] = body[k]
            if kind == "projects" and ("status" in body or "project_kind" in body):
                pk, st = (e.get("extra") or "short · active").split(" · ")
                e["extra"] = "%s · %s" % (body.get("project_kind") or pk, body.get("status") or st)
            meta = KB_DETAIL.get((kind, eid), {}).get("meta")
            if meta is not None:
                meta.update({k: e[k] for k in ("importance", "relevance", "tags") if k in e})
                if kind == "projects": meta["kind"], meta["status"] = e["extra"].split(" · ")
            KB_UPDATES.append({"kind": kind, "id": eid, **body})
            return self.send_json({"ok": True})
        if os.environ.get("MOCK_LARK_NATIVE_OLK") and (p == "/test/lark-encryption/reset" or p == "/api/v1/lark/encryption/unlock" or p.endswith(("/encryption/covers", "/encryption/prepare", "/encrypted-messages"))):
            body = json.loads(self.last_body or b"{}")
            if p == "/test/lark-encryption/reset":
                LARK_NATIVE_OLK.update(locked=body.get("locked", True), fail_once=body.get("fail_once", False), unavailable=body.get("unavailable", ""), prepared={}, sent={})
                LARK_MESSAGES["f2"] = [m for m in LARK_MESSAGES["f2"] if not m.get("client_id")]
                return self.send_json({"ok": True})
            if p == "/api/v1/lark/encryption/unlock":
                if body.get("password") != "synthetic-password":
                    return self.send_json({"error": "密码不正确，请重试", "code": "OLK_VAULT_INVALID_PASSWORD"}, 401)
                LARK_NATIVE_OLK["locked"] = False
                return self.send_json({"accountId": "123", "configured": True, "locked": False, "unifiedPassword": False})
            if p.endswith("/encryption/covers"):
                return self.send_json({"lines": ["下周再聊", "午饭后再确认", "我看看"]})
            if p.endswith("/encryption/prepare"):
                if LARK_NATIVE_OLK["locked"]:
                    return self.send_json({"error": "请先解锁密钥库", "code": "OLK_VAULT_LOCKED"}, 409)
                key = body["cover"] + "".join(chr(0xe0100 + b - 16) for b in ("OLK3." + str(len(LARK_NATIVE_OLK["prepared"]))).encode())
                LARK_NATIVE_OLK["prepared"][key] = body
                return self.send_json({"accountId": "123", "feedId": p.split("/")[5], "messages": [{"text": key}]})
            if p.endswith("/encrypted-messages"):
                key, cid, feed = body.get("ciphertext"), body.get("client_id"), p.split("/")[5]
                if cid in LARK_NATIVE_OLK["sent"]:
                    return self.send_json({"message_id": LARK_NATIVE_OLK["sent"][cid]})
                if LARK_NATIVE_OLK.pop("fail_once", False):
                    return self.send_json({"error": "请求过于频繁，请稍后重试"}, 429)
                original = LARK_NATIVE_OLK["prepared"].get(key)
                if not original: return self.send_json({"error": "not prepared"}, 400)
                msgs = LARK_MESSAGES.setdefault(feed, [])
                pos = str(max([int(m["position"]) for m in msgs] or [0]) + 1)
                message = _lm(pos, "我", original["text"], mine=True, mins=0)
                message.update(client_id=cid, local_state="synced", olk={"version": 1, "state": "decrypted",
                    "publicParts": [{"kind": "text", "text": original["cover"]}],
                    "bodyParts": [{"kind": "text", "text": original["text"]}]})
                msgs.append(message)
                LARK_NATIVE_OLK["sent"][cid] = message["id"]
                return self.send_json({"message_id": message["id"]})
        if p.startswith("/api/v1/lark/conversations/") and p.endswith(("/images", "/files")):
            image = p.endswith("/images")
            body = json.loads(self.last_body or b"{}") if image else {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            key = body.get("client_id", "")
            if key in LARK_UPLOADS:
                return self.send_json({"message_id": LARK_UPLOADS[key]})
            time.sleep(float(os.environ.get("MOCK_LARK_SEND_SECONDS", "2")))
            LARK_UPLOAD_ATTEMPTS[key] = LARK_UPLOAD_ATTEMPTS.get(key, 0) + 1
            if body.get("name") == "retry-once.txt" and LARK_UPLOAD_ATTEMPTS[key] == 1:
                return self.send_json({"error": "请求过于频繁，请稍后重试"}, 429)
            feed = p.split("/")[5]
            msgs = LARK_MESSAGES.setdefault(feed, [])
            pos = str(max([int(m["position"]) for m in msgs] or [0]) + 1)
            m = _lm(pos, "我", body.get("name", "附件"), mine=True, mins=0)
            m["type"] = "IMAGE" if image else "FILE"
            m["client_id"], m["local_state"] = key, "synced"
            if body.get("name") == "idless-receipt.txt":
                m.pop("client_id", None)
            m["created_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            media_key = "upload-" + key
            LARK_UPLOAD_BYTES[media_key] = (base64.b64decode(body["data"]) if image else self.last_body, body.get("mime", "application/octet-stream"))
            m["parts"] = [{"kind": "image" if image else "file", "text": body.get("name", "附件"),
                           "url": "/api/v1/lark/media/" + media_key, "metadata": {"size": len(self.last_body), **({"width": 1024, "height": 1024} if image else {})}}]
            msgs.append(m)
            LARK_UPLOADS[key] = m["id"]
            if body.get("name") == "lost-receipt.txt":
                return self.send_json([])  # Accepted, but the client cannot decode the response as a receipt.
            if body.get("name") == "idless-receipt.txt":
                return self.send_json({"message_id": ""})
            return self.send_json({"message_id": m["id"]})
        if p.startswith("/api/v1/lark/conversations/") and p.endswith("/messages"):  # 飞书发消息: Open Lark takes a moment
            body, feed = json.loads(self.last_body or b"{}"), p.split("/")[5]
            if lark_check_mentions(body): return self.send_json({"error": lark_check_mentions(body)}, 400)
            time.sleep(float(os.environ.get("MOCK_LARK_SEND_SECONDS", "2")))
            if "#fail" in body.get("text", ""):
                return self.send_json({"error": "open-lark: send timed out"}, 502)
            msgs = LARK_MESSAGES.setdefault(feed, [])
            pos = str(max([int(m["position"]) for m in msgs] or [0]) + 1)
            m = _lm(pos, "我", body.get("text", ""), mine=True, mins=0)
            if body.get("mentions"): m["parts"] = lark_mention_parts(m["text"], body["mentions"])
            m["created_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")  # now, not the mock's start
            msgs.append(m)
            return self.send_json({"ok": True, "message_id": m["id"]})
        if p.startswith("/api/v1/lark/conversations/") and p.endswith("/read-states"):  # 飞书已读回执 of my messages
            ids = json.loads(self.last_body or b"{}").get("message_ids") or []
            if len(ids) > 100: return self.send_json({"error": "at most 100 message_ids"}, 400)
            return self.send_json({"states": lark_read_states(p.split("/")[5], ids)})
        if p.startswith("/api/v1/lark/messages/") and p.endswith("/replies"):  # 飞书回复: in the thread or quoted in the chat
            body, mid = json.loads(self.last_body or b"{}"), p.split("/")[5]
            if lark_check_mentions(body): return self.send_json({"error": lark_check_mentions(body)}, 400)
            time.sleep(float(os.environ.get("MOCK_LARK_SEND_SECONDS", "2")))
            if "#fail" in body.get("text", ""):
                return self.send_json({"error": "open-lark: reply timed out"}, 502)
            now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            feed, target = next(((f, m) for f, ms in LARK_MESSAGES.items() for m in ms if m["id"] == mid), (None, None))
            if body.get("thread"):
                replies = LARK_THREADS.setdefault(mid, [])
                pos = str(max([int(m["position"]) for m in replies] or [0]) + 1)
                m = _lm(pos, "我", body.get("text", ""), mine=True, mins=0)
                m.update(id="%s-%s" % (mid, pos), created_at=now)
                replies.append(m)
                if target is not None:
                    target["reply_count"] = target.get("reply_count", 0) + 1
                    target["thread_reply_count"] = target.get("thread_reply_count", 0) + 1
            elif feed is not None:
                msgs = LARK_MESSAGES[feed]
                pos = str(max(int(x["position"]) for x in msgs) + 1)
                m = _lm(pos, "我", body.get("text", ""), mine=True, mins=0)
                m.update(created_at=now, reply_to={"id": mid, "sender_name": target["sender_name"], "text": target["text"]})
                msgs.append(m)
            else:
                return self.send_json({"error": "no such message"}, 404)
            if body.get("mentions"): m["parts"] = lark_mention_parts(m["text"], body["mentions"])
            return self.send_json({"ok": True, "message_id": m["id"]})
        if p == "/api/v1/assistant/conversations" and self.command == "POST":
            # As the hub does (#511, hub/assistant.go startAssistant, node/assistant.go assistantSend): the session the
            # hub returns, the machine's list pushed, and no transcript yet: the node answers a starting session's items
            # with none, and its watch sends the first line once claude has written it (MOCK_ASSISTANT_TRANSCRIPT_SECONDS
            # later, default 1). MOCK_ASSISTANT_START_SECONDS: the request itself takes that long (the hub prepares the
            # directory, the model config and the live snapshot first); meanwhile the app shows 正在准备.
            time.sleep(float(os.environ.get("MOCK_ASSISTANT_START_SECONDS", "0")))
            body = json.loads(self.last_body or b"{}")
            prompt = body.get("prompt", "")
            SENT.append({"text": prompt, "images": body.get("images"), **({"launcher": body["launcher"]} if body.get("launcher") else {})})
            now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            sid = str(uuid.uuid4())
            session = assistant_sess(sid, "", 0, "")  # what the hub returns: no title, model or transcript rev yet
            for k in ("model", "rev", "seen_at", "agent"): session.pop(k)  # the hub sends agent only when not Claude Code
            session.update(status="working", state="working", updated_at=now, launcher=body.get("launcher") or "claude",
                           permission_mode=body.get("permission_mode") or "", effort=body.get("effort") or "")
            session["main"] = bool(body.get("main"))
            ASSISTANT.append(session)
            push_machine("server")

            def written():
                first = [it("user", "text", 0, text=prompt, ts=now)]
                ITEMS[sid] = first
                for send, subscribed in list(LIVE):
                    if sid in subscribed:
                        try: send({"type": "items", "machine_id": "server", "session_id": sid, "items": first, **span(first, 0)})
                        except Exception: pass
            threading.Timer(float(os.environ.get("MOCK_ASSISTANT_TRANSCRIPT_SECONDS", "1")), written).start()
            return self.send_json({"session": session})
        if p.endswith("/messages") and not os.environ.get("MOCK_SEND_REFUSE"):  # sent messages, once per client_msg_id
            body = json.loads(self.last_body or b"{}")
            # MOCK_SEND_DELAY_MS: the hub takes this long to hand a message to the agent (one starting up takes seconds).
            if os.environ.get("MOCK_SEND_DELAY_MS"): time.sleep(int(os.environ["MOCK_SEND_DELAY_MS"]) / 1000)
            # MOCK_SEND_FAIL=1: it does not get there (502).
            if os.environ.get("MOCK_SEND_FAIL"): return self.send_json({"error": "node unreachable"}, 502)
            if os.environ.get("MOCK_ECHO_SENT") and not body.get("todo_id"):
                echo_sent(p.split("/"), body)
            todo_id = body.get("todo_id")
            if todo_id:
                if is_read_only(self): return self.send_json({"error": "只读角色不能修改待办"}, 403)
                t = next((x for x in TODOS if x["id"] == todo_id), None)
                if not t: return self.send_json({"error": "待办不存在"}, 404)
                if t.get("done_at"): return self.send_json({"error": "待办已完成"}, 409)
                parts = p.split("/")  # ['', 'api', 'v1', 'sessions', mid, sid, 'messages']
                if len(parts) >= 7:
                    mid, sid = parts[4], parts[5]
                    now_str = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                    for other in TODOS:
                        if other["id"] != todo_id:
                            for a in other.get("agents", []):
                                if a["machine_id"] == mid and a["session_id"] == sid and not a.get("released_at"):
                                    a["released_at"] = now_str
                                    other["updated_at"] = now_str
                    target = next((a for a in t.get("agents", []) if a["machine_id"] == mid and a["session_id"] == sid), None)
                    s_obj = next((x for x in SESSIONS + ASSISTANT if x["machine_id"] == mid and x["session_id"] == sid), None)
                    s_title = s_obj.get("title", "") if s_obj else ""
                    s_cwd = s_obj.get("cwd", "") if s_obj else ""
                    s_agent = s_obj.get("agent", "claude") if s_obj else "claude"
                    if target:
                        target["released_at"] = None
                        target["linked_at"] = now_str
                        if s_title: target["title"] = s_title
                        if s_cwd: target["cwd"] = s_cwd
                        if s_agent: target["agent"] = s_agent
                    else:
                        t.setdefault("agents", []).append({
                            "machine_id": mid, "session_id": sid, "linked_at": now_str, "released_at": None,
                            "title": s_title, "cwd": s_cwd, "agent": s_agent, "start_error": "",
                        })
                    t["updated_at"] = now_str
                    push_machine(mid)
                    push_todos()
            if not any(m.get("client_msg_id") and m.get("client_msg_id") == body.get("client_msg_id") for m in SENT):
                SENT.append(body)
            return self.send_json({"ok": True})
        if p == "/api/v1/inbox/refresh": return self.send_json(inbox_list(parse_qs(urlparse(self.path).query)))
        if p == "/api/v1/inbox/done" and self.command == "POST":  # 全部标为已处理 / 撤销
            body = json.loads(self.last_body or b"{}")
            if body.get("done") is None: return self.send_json({"error": "done and items are required"}, 400)
            res = inbox_bulk(body)
            for send, _ in list(LIVE):
                try: send({"type": "inbox"})
                except Exception: pass
            return self.send_json(res)
        if p == "/api/v1/inbox/mutes" and self.command == "POST":
            body = json.loads(self.last_body or b"{}")
            mute, settled = mute_item(body.get("item_id"), body.get("tag"))
            if not mute: return self.send_json({"error": "这一条没有可静音的" + str(body.get("tag"))}, 400)
            return self.send_json({"mute": mute, "settled": settled})
        if p.startswith("/api/v1/inbox/mutes/") and self.command == "DELETE":
            mid = p.rsplit("/", 1)[1]
            MUTES[:] = [m for m in MUTES if m["id"] != mid]
            return self.send_json({"ok": True})
        if p.startswith("/api/v1/lark/conversations/") and p.endswith("/read"):  # 可见即读: the positions a page saw
            body = json.loads(self.last_body or b"{}")
            if not body.get("position"): return self.send_json({"error": "position is required"}, 400)
            LARK_READS.append(dict(body, feed=p.split("/")[5]))
            return self.send_json({"ok": True})
        if p == "/api/v1/mail/send":
            body = json.loads(self.last_body or b"{}")
            if not body.get("to"): return self.send_json({"error": "no recipients"}, 400)
            if not isinstance(body.get("references", ""), str):  # mail.SendRequest takes References as one string
                return self.send_json({"error": "json: cannot unmarshal array into Go struct field SendRequest.references of type string"}, 400)
            MAIL_SENT.append(body)
            return self.send_json({"ok": True})
        if p.startswith("/api/v1/mail/messages/") and p.endswith("/flags"):
            parts = p.split("/")
            body = json.loads(self.last_body or b"{}")
            MAIL_FLAGS.append(dict(body, account_id=parts[5], uid=int(parts[6]) if parts[6].isdigit() else parts[6]))
            for x in INBOX:
                if (x.get("mail") or {}).get("account_id") == parts[5] and str(((x.get("mail") or {}).get("uids") or [None])[-1]) == parts[6] \
                        and body.get("seen") is not None:
                    x["read"] = bool(body["seen"])
            return self.send_json({"ok": True})
        if p == "/api/v1/translate/mail":
            body = json.loads(self.last_body or b"{}")
            t = MAIL_TRANSLATIONS.get(body.get("uid"))
            return self.send_json(t) if t else self.send_json({"error": "no translation"}, 502)
        if p == "/api/v1/translate":  # marks the texts, enough to see where they show
            body = json.loads(self.last_body or b"{}")
            return self.send_json({"texts": ["【译】" + t for t in body.get("texts", [])]})
        if p.startswith("/api/v1/inbox/") and p.endswith("/doc/status"):
            iid, ch = p[len("/api/v1/inbox/"):-len("/doc/status")], json.loads(self.last_body or b"{}")
            for x in INBOX:
                for r in (x.get("doc") or {}).get("rows") or []:
                    for st in r.get("status") or []:
                        if x["id"] == iid and r["ref"] == ch.get("ref") and st["field"] == ch.get("field"):
                            st["value"] = ch.get("value")
                            return self.send_json(x)
            return self.send_json({"error": "no such row"}, 400)
        if p.startswith("/api/v1/inbox/") and p.endswith("/draft"):  # AI 草拟回复
            return self.send_json({"text": "看过了，退避时间没问题，可以合。"})
        if p.startswith("/api/v1/inbox/") and p.endswith("/reply"):
            iid, body = p[len("/api/v1/inbox/"):-len("/reply")], json.loads(self.last_body or b"{}")
            SENT.append(dict(body, inbox=iid))
            for x in INBOX:
                if x["id"] == iid:
                    for ch in body.get("changes") or []:
                        for r in (x.get("doc") or {}).get("rows") or []:
                            for st in r.get("status") or []:
                                if r["ref"] == ch["ref"] and st["field"] == ch["field"]: st["value"] = ch["value"]
                    x["done_at"], x["done_by"] = ago(minutes=0), "replied"
                    return self.send_json(x)
        if p == "/api/v1/assistant/tasks" and self.command == "POST":
            t = save_task({"id": "task_" + uuid.uuid4().hex[:8], "created_at": ago()}, json.loads(self.last_body or b"{}"))
            SCHEDULE.append(t)
            return self.send_json({"task": t})
        if p == "/api/v1/assistant/routines" and self.command == "PUT":  # the Android app saves all its routines at once
            saved, error = put_routines(json.loads(self.last_body or b"{}"))
            if error: return self.send_json({"error": error}, 400)
            return self.send_json({"routines": saved})
        # 立即运行 behaves like the hub, whichever list it comes from: an unknown id is a 404, every run lands in the
        # history (manual), a one-off is done (it leaves the list), a repeating task's run updates its last status and
        # conversation but not last_run, and the first run of one that has no conversation starts its own.
        if p.startswith(("/api/v1/assistant/tasks/", "/api/v1/assistant/routines/", "/api/v1/assistant/followups/")) \
                and p.endswith("/run"):
            tid = p.split("/")[5]
            t = next((t for t in SCHEDULE if t["id"] == tid), None)
            if t is None: return self.send_json({"error": "这个定时任务已经不在了"}, 404)
            SCHEDULE_RAN.append(tid)
            once = t.get("repeat") == "once"
            if once: SCHEDULE[:] = [x for x in SCHEDULE if x["id"] != tid]
            elif not t.get("session_id") and not t.get("run_session_id"):  # the run starts the task's own conversation
                t.update({"run_machine_id": "server", "run_session_id": ASK2, "run_launcher": "claude"})
            session = t.get("session_id") or t.get("run_session_id") or (ASK1 if once else ASK2)
            machine = (t.get("machine_id") if t.get("session_id") else t.get("run_machine_id")) or "server"
            record_run("followup" if once else "routine", tid, task_label(t), session, due=t.get("at") if once else None,
                       machine=machine)
            if not once:
                t.update(last_status="ok", last_session_id=session)
                t.pop("last_error", None)
            return self.send_json({"session_id": session, "machine_id": machine})
        if p.startswith("/api/v1/assistant/tasks/") and p.endswith("/fresh"):  # 下次开新对话
            t = next((t for t in SCHEDULE if t["id"] == p.split("/")[5]), None)
            if t is None: return self.send_json({"error": "这个定时任务已经不在了"}, 404)
            for k in ("run_machine_id", "run_session_id", "run_launcher"): t.pop(k, None)
            return self.send_json({"task": t})
        if p == "/api/v1/launchers" and self.command == "POST":  # 新增供应商 (from a plugin's preset: the rest filled in)
            b = json.loads(self.last_body or b"{}")
            name = (b.get("name") or "").strip()
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_-]*$", name) or name in ("claude", "presets"):
                return self.send_json({"error": "名字只能用字母、数字、_ 和 -，以字母或 _ 开头（不能叫 claude）"}, 400)
            if any(l["name"] == name for l in LAUNCHERS): return self.send_json({"error": "已经有叫 %s 的启动器" % name}, 409)
            if b.get("preset"):
                pr = next((x for x in LAUNCHER_PRESETS if x["id"] == b["preset"]), None)
                if pr is None: return self.send_json({"error": "没有这个供应商预设（提供它的插件停用或卸载了？）"}, 400)
                for k in ("kind", "api", "base_url", "small_model"): b[k] = b.get(k) or pr.get(k, "")
                b["model"] = b.get("model") or pr.get("model") or (pr.get("models") or [{}])[0].get("id", "")
            if not b.get("base_url") or not b.get("model"): return self.send_json({"error": "要填 Base URL 和模型"}, 400)
            l = {"name": name, "source": "jarvis", "base_url": b["base_url"], "model": b["model"], "has_key": bool(b.get("api_key"))}
            for k in ("kind", "api", "small_model", "args"):
                if b.get(k): l[k] = b[k]
            LAUNCHERS.insert(0, l)
            return self.send_json({"launcher": l})
        if p.startswith("/api/v1/launchers/") and (self.command == "DELETE" or p.endswith("/restore")):  # hide / bring back
            l = next((l for l in LAUNCHERS if l["name"] == p.split("/")[4]), None)
            if l is None: return self.send_json({"error": "没有这个启动器"}, 404)
            if l["source"] == "jarvis" and self.command == "DELETE": LAUNCHERS.remove(l)  # a Jarvis one is deleted
            else: l["hidden"] = self.command == "DELETE"
            return self.send_json({"ok": True})
        if p.startswith("/api/v1/assistant/followups/") and self.command == "DELETE":  # the Android app's 取消
            fid = p.split("/")[5]
            if not any(t["id"] == fid for t in SCHEDULE): return self.send_json({"error": "这个定时任务已经不在了"}, 404)
            SCHEDULE[:] = [t for t in SCHEDULE if t["id"] != fid]
            return self.send_json({"ok": True})
        if p.startswith("/api/v1/assistant/tasks/"):
            tid = p.split("/")[5]
            i = next((i for i, t in enumerate(SCHEDULE) if t["id"] == tid), None)
            if i is None: return self.send_json({"error": "这个定时任务已经不在了"}, 404)
            if self.command == "DELETE":
                del SCHEDULE[i]
                return self.send_json({"ok": True})
            SCHEDULE[i] = save_task(SCHEDULE[i], json.loads(self.last_body or b"{}"))
            return self.send_json({"task": SCHEDULE[i]})
        if p.startswith("/api/v1/sessions/") and self.command == "DELETE" and len(p.split("/")) == 6:
            # 删除对话 (docs/protocol.md): out of the lists; refused while it runs, as the hub's deleted_sessions.go.
            if is_read_only(self): return self.send_json({"error": "read-only role cannot delete conversations"}, 403)
            mid, sid = p.split("/")[4:6]
            s = next((s for s in SESSIONS if s["machine_id"] == mid and s["session_id"] == sid), None)
            if s is None: return self.send_json({"error": "没有这个会话"}, 404)
            if s.get("assistant"): return self.send_json({"error": "助手的对话用归档"}, 400)
            if s.get("starting") or s.get("status") in ("working", "blocked"):
                return self.send_json({"error": "这个 Agent 还在运行，先关闭再删除"}, 409)
            SESSIONS.remove(s)
            SESSION_DELETED.append(s)
            push_machine(mid)
            return self.send_json({"ok": True})
        if p.startswith("/api/v1/sessions/") and p.endswith("/close") and self.command == "POST":
            if is_read_only(self): return self.send_json({"error": "只读角色不能关闭 Agent"}, 403)
            mid, sid = p.split("/")[4:6]
            key = mid + "/" + sid
            SESSION_CLOSE["attempts"].append(key)
            if SESSION_CLOSE["fail"]: return self.send_json({"error": "节点离线，停止失败，标签已保留"}, 503)
            s = next((s for s in SESSIONS if s["machine_id"] == mid and s["session_id"] == sid), None)
            if s is None: return self.send_json({"error": "没有这个 Agent"}, 404)
            s.update(state="offline", status="offline")
            SESSION_CLOSE["closed"].append(key)
            ended = [x for x in INTERACTIONS if x["machine_id"] == mid and x["session_id"] == sid]
            SESSION_CLOSE["interactions"].extend(ended)
            for ix in ended:
                INTERACTIONS.remove(ix)
                for send, _ in list(LIVE):
                    try: send({"type": "interaction_resolved", "id": ix["id"]})
                    except Exception: pass
            push_machine(mid)
            return self.send_json({"ok": True})
        if p.startswith("/api/v1/sessions/") and p.endswith("/rename"):  # the hub keeps an assistant conversation's title
            body = json.loads(self.last_body or b"{}")
            sid = p.split("/")[5]
            RENAMED.append({"session_id": sid, **body})
            for s in ASSISTANT + SESSIONS:
                if s["session_id"] == sid and body.get("title"): s["title"] = body["title"]
            return self.send_json({"ok": True})
        if p.startswith("/api/v1/sessions/") and p.endswith("/seen"):
            mark_seen(p.split("/")[5])
            return self.send_json({"ok": True})
        if p == "/api/v1/pins" and self.command == "PUT":  # the hub keeps them (the reply is what it kept)
            body = json.loads(self.last_body or b"{}")
            PINS.update(spaces=list(body.get("spaces") or []), sessions=list(body.get("sessions") or []))
            return self.send_json(PINS)
        if p == "/api/v1/assistant" and self.command == "PUT":  # 设置 › 助手: only the fields sent change
            body = json.loads(self.last_body or b"{}")
            if body.get("machine_id"):
                if not any(m["id"] == body["machine_id"] for m in MACHINES):
                    return self.send_json({"error": "unknown machine"}, 400)
                ASSISTANT_CONFIG["machine_id"] = body["machine_id"]
            for key in ("launcher", "timezone"):
                if body.get(key):
                    ASSISTANT_CONFIG[key] = body[key]
            if body.get("notes") is not None:
                ASSISTANT_CONFIG["notes"] = body["notes"]
            if body.get("main"):
                ASSISTANT_CONFIG["main"] = "" if body["main"] == "-" else body["main"]
            if isinstance(body.get("main_tasks_quiet"), bool):
                ASSISTANT_CONFIG["main_tasks_quiet"] = body["main_tasks_quiet"]
            return self.send_json(assistant_state())
        if p.startswith("/api/v1/assistant/memory/") and self.command in ("PUT", "DELETE"):
            name = unquote(p.rsplit("/", 1)[1])
            if self.command == "PUT":
                content = json.loads(self.last_body or b"{}").get("content", "")
                MEMORY[:] = [f for f in MEMORY if f["name"] != name] + [{"name": name, "content": content, "updated_at": ago()}]
            else:  # like the hub, deleting a memory also drops its line from the index
                MEMORY[:] = [f for f in MEMORY if f["name"] != name]
                for f in MEMORY:
                    if f["name"] == "MEMORY.md":
                        f["content"] = "\n".join(line for line in f["content"].split("\n") if "(%s)" % name not in line)
            return self.send_json({"ok": True})
        if p.startswith("/api/v1/machines/") and p.endswith("/deploy"):  # 重新部署: deploying for 3 s, then the hub's build
            mid = p.split("/")[4]
            m = next((m for m in MACHINES if m["id"] == mid), None)
            if not m or not m.get("node_mismatch"):
                return self.send_json({"error": "这台电脑已经是 hub 这一版"}, 409)
            m["deploying"] = True
            def done(m=m):
                time.sleep(3)
                m.pop("deploying", None)
                # MOCK_DEPLOY_ERROR=<why>: the deploy fails; the card shows 上次部署没成 with the reason and keeps 重新部署.
                if os.environ.get("MOCK_DEPLOY_ERROR"): m["deploy_error"] = os.environ["MOCK_DEPLOY_ERROR"]
                else: m.pop("node_mismatch", None); m.pop("deploy_error", None)
                for send, _ in list(LIVE):
                    try: send({"type": "machines", "machines": out_machines()})
                    except Exception: pass
            threading.Thread(target=done, daemon=True).start()
            for send, _ in list(LIVE):
                try: send({"type": "machines", "machines": out_machines()})
                except Exception: pass
            return self.send_json({"ok": True})
        if p.startswith("/api/v1/machines/") and p.endswith("/reconnect"):
            mid = p.split("/")[4]
            RECONNECTS.append(mid)
            for m in MACHINES:
                if m["id"] == mid and not m.get("online"):  # the ssh comes back
                    m.update(online=True, error=None, hostname="lab", os="linux", arch="amd64", home="/home/me",
                             herdr_version="0.9.5", claude_version="2.1.320", last_seen=ago())
            return self.send_json({"ok": True})
        if p == "/api/v1/sessions" and self.command == "POST":  # 新建会话
            body = json.loads(self.last_body or b"{}")
            todo_id = body.get("todo_id")
            if todo_id:
                if is_read_only(self): return self.send_json({"error": "只读角色不能修改待办"}, 403)
                t = next((x for x in TODOS if x["id"] == todo_id), None)
                if not t: return self.send_json({"error": "待办不存在"}, 404)
                if t.get("done_at"): return self.send_json({"error": "待办已完成"}, 409)
            STARTED.append(body)
            if not machine_online(body.get("machine_id", "")):
                return self.send_json({"error": "machine is offline"}, 503)
            if body.get("cwd", "").endswith("/broken"):  # a launcher that never gets ready
                return self.send_json({"error": "claude did not become ready within 1m0s\nzsh: command not found: claude"}, 502)
            codex = body.get("launcher") == "codex"  # the node starts Codex with its first message and answers with its thread
            if codex and (body.get("async") or not (body.get("prompt") or "").strip()):
                return self.send_json({"error": "新建 Codex 会话要连第一条消息一起发：Codex 收到第一条消息才建会话。", "code": "codex_needs_prompt"}, 400)
            n = len(STARTED)
            START_IDS[0] += 1
            s = sess(body["machine_id"], "d4e6f8a0-0000-4000-8000-%012d" % START_IDS[0], (body.get("prompt") or "新会话").split("\n")[0], body.get("cwd", ""),
                     "working", "working", body.get("cwd", "").rsplit("/", 1)[-1] or "new", 9, body.get("tab_name") or "agent-%d" % n, n, 0, "",
                     agent="codex" if codex else "claude")
            s["launcher"] = body.get("launcher") or "claude"
            if body.get("model"): s["model"] = body["model"]  # picked in 新建 Agent
            if codex:  # the node answers once the first message is in the thread's rollout
                ITEMS[s["session_id"]] = [it("user", "text", 0, text=body["prompt"])]
            if body.get("async"):  # answered at once, claude still starting (node/starting.go); MOCK_START_SECONDS later it is up
                s.update(status="idle", state="idle", starting=True, title=body.get("name_hint") or s["title"])
                def started(s=s):
                    s.pop("starting", None)
                    # MOCK_START_ERROR=<why>: claude never gets ready; the chat says 没有启动起来 and sends get the error.
                    if os.environ.get("MOCK_START_ERROR"): s.update(status="offline", state="offline", start_error=os.environ["MOCK_START_ERROR"])
                threading.Timer(float(os.environ.get("MOCK_START_SECONDS", "6")), started).start()
            SESSIONS.append(s)
            if todo_id:
                now_str = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                t = next((x for x in TODOS if x["id"] == todo_id), None)
                if t:
                    t.setdefault("agents", []).append({
                        "machine_id": s["machine_id"], "session_id": s["session_id"], "linked_at": now_str, "released_at": None,
                        "title": s["title"], "cwd": s["cwd"], "agent": s["agent"], "start_error": "",
                    })
                    t["updated_at"] = now_str
                    push_machine(s["machine_id"])
                    push_todos()
            return self.send_json({"session": decorated_session(s)})
        if p.startswith("/api/v1/auth/tokens/") and self.command == "DELETE":
            for t in TOKENS:
                if t["id"] == p.split("/")[-1]:
                    t["revoked_at"] = ago()
            return self.send_json({"ok": True})
        if p == "/api/v1/bots/feishu" and self.command == "PUT":
            body = json.loads(self.last_body or b"{}")
            for k in ("enabled", "features", "domain"):
                if k in body: FEISHU_BOT[k] = body[k]
            if body.get("app_id"):
                FEISHU_BOT.update(app_id=body["app_id"], has_secret=True, connected=True, bot_name="Jarvis")
            if not FEISHU_BOT["enabled"]: FEISHU_BOT["connected"] = False
            elif FEISHU_BOT["has_secret"]: FEISHU_BOT["connected"] = True
            return self.send_json({k: v for k, v in FEISHU_BOT.items() if v is not None})
        if p == "/api/v1/bots/feishu/pair":
            FEISHU_BOT["pairing"] = {"code": "482913", "expires_at": int(time.time()) + 600}
            return self.send_json({k: v for k, v in FEISHU_BOT.items() if v is not None})
        if p == "/api/v1/bots/feishu/owner" and self.command == "DELETE":
            FEISHU_BOT.update(owner=None, agents=[], target="", pairing=None)
            return self.send_json({k: v for k, v in FEISHU_BOT.items() if v is not None})
        if p == "/api/v1/bots/feishu/test": return self.send_json({"ok": True})
        if p.startswith("/api/v1/interactions/") and p.endswith("/resolve"):  # notification buttons (UI test reads it back)
            RESOLVED.append({"id": p.split("/")[4], "resolution": json.loads(self.last_body or b"{}")})
            if os.environ.get("MOCK_CODEX") and p.split("/")[4] == "cxa_orders_curl" and \
                    sum(r["id"] == "cxa_orders_curl" for r in RESOLVED) == 1:
                return self.send_json({"error": "电脑上 Codex 的输入框里有没发出去的内容：「先看下慢查询日志」。这次什么都没输入，免得和它拼在一起：在电脑上发出去或清空后再答。",
                                       "code": "input_draft", "delivered": "none"}, 409)
            if os.environ.get("MOCK_PROMPT_CHANGED") and p.split("/")[4].startswith("scr_"):
                return self.send_json({"error": "终端上的对话框已经变了（可能在电脑上答过了），这次什么都没按：看看新的再答。",
                                       "code": "prompt_changed", "delivered": "none"}, 409)
            resolve_mock_interaction(p.split("/")[4], json.loads(self.last_body or b"{}"))
            push_fleet()
            return self.send_json({"ok": True})
        if p.startswith("/api/v1/machines/") and p.endswith("/claude-dirs/blocked") and self.command == "PUT":
            body, mid = json.loads(self.last_body or b"{}"), p.split("/")[4]
            pats = []
            for x in body.get("blocked") or []:
                x = x.strip().rstrip("/")
                if x and x not in ("~", "/") and x not in pats:
                    if not (x.startswith("/") or x.startswith("~/")):
                        return self.send_json({"error": "bad pattern %r: a path or glob starting with / or ~/" % x}, 400)
                    pats.append(x)
            CLAUDE_DIRS_BLOCKED[mid] = pats
            return self.send_json(_claude_dirs_state(mid))
        if p.startswith("/api/v1/machines/") and (p.endswith("/claude-settings") or p.endswith("/codex-settings")) and self.command == "PUT":
            body, mid = json.loads(self.last_body or b"{}"), p.split("/")[4]
            if not machine_online(mid):
                return self.send_json({"error": "machine is offline"}, 503)
            store, make = (CODEX_SETTINGS, _codex_settings) if p.endswith("/codex-settings") else (CLAUDE_SETTINGS, _claude_settings)
            for st in store.setdefault(mid, make()):
                if st["key"] == body.get("key"):
                    st["value"] = body.get("value")
            return self.send_json({"settings": store[mid]})
        if p.startswith("/api/v1/devices/") and p.endswith("/prefs"):  # 设置 › 通知
            body = json.loads(self.last_body or b"{}")
            PREFS.update({k: v for k, v in body.items() if k in ("input", "done", "live_activity", "lock_details")})
            PREFS["island"].update({k: v for k, v in (body.get("island") or {}).items() if k in ("preset", "left", "right", "machine")})
            return self.send_json(PREFS)
        if p.startswith("/api/v1/sessions/") and p.endswith("/messages") and os.environ.get("MOCK_SEND_REFUSE"):
            # MOCK_SEND_REFUSE=input_draft|dialog_open: the computer refuses sends (SendSafety); clear_draft then succeeds
            body = json.loads(self.last_body or b"{}")
            SENT.append(body)
            if body.get("clear_draft"):
                return self.send_json({"ok": True})
            if os.environ["MOCK_SEND_REFUSE"] == "dialog_open":
                return self.send_json({"error": "电脑上的终端正开着一个对话框（确认、选择列表等），这条消息没有发出去：先回答或关掉它再发。",
                                       "code": "dialog_open", "delivered": "none"}, 409)
            return self.send_json({"error": "电脑上的输入框里有没发出去的内容：「顺便把 README 也更新一下」。这条消息没有发出去，免得拼在一起。",
                                   "code": "input_draft", "delivered": "none", "draft": "顺便把 README 也更新一下",
                                   "clearable": "顺便把 README 也更新一下"}, 409)
        if p.startswith("/api/v1/sessions/") and p.endswith("/screen/before"):  # the terminal's scrollback, one page
            # As the node does (screenBefore): the page right before the anchor (the first lines the app shows), found
            # by content; an anchor that is not in the history is the screen, so the page is the history's end.
            body = json.loads(self.last_body or b"{}")
            want = int(body.get("lines") or 200)
            anchor = [a.rstrip() for a in (body.get("anchor") or [])][:3]
            plain = [re.sub(r"\x1b\[[0-9;:]*m", "", l).rstrip() for l in SCROLLBACK]
            end = len(SCROLLBACK)
            if anchor and any(anchor):
                for i in range(len(plain) - len(anchor), -1, -1):
                    if plain[i:i + len(anchor)] == anchor:
                        end = i
                        break
            start = max(0, end - want)
            page = SCROLLBACK[start:end]
            if body.get("format") != "ansi":
                page = [re.sub(r"\x1b\[[0-9;:]*m", "", l) for l in page]
            return self.send_json({"text": "\r\n".join(page), "has_more": start > 0,
                                   "at_limit": start == 0 and len(SCROLLBACK) >= 400})
        if p.startswith("/api/v1/sessions/") and p.endswith("/keys"):
            KEYS.append(json.loads(self.last_body or b"{}"))
            return self.send_json({"ok": True})
        if p.startswith("/api/v1/sessions/") and p.endswith("/attach"):  # 实时接入 a Codex app-server thread
            for s in all_sessions():
                if s["session_id"] == unquote(p.split("/")[5]):
                    caps = s.get("capabilities") or {}
                    if not s.get("source_kind") or not caps.get("attach"):
                        return self.send_json({"error": "这个会话不能实时接入", "code": "codex_read_only", "delivered": "none"}, 403)
                    s["attached"] = True
                    s["capabilities"] = dict(caps, approve=True)  # joining lets the phone answer its approvals
                    return self.send_json({"ok": True})
            return self.send_json({"error": "session not found"}, 404)
        if p.startswith("/api/v1/sessions/") and p.endswith("/queue"):  # node editQueue: pull every queued message back, re-queue `keep`
            body = json.loads(self.last_body or b"{}")
            QUEUE_EDITS.append(body)
            s = next((x for x in all_sessions() if x["session_id"] == p.split("/")[5]), None)
            pulled = list((s or {}).get("queued") or [])
            if not pulled: return self.send_json({"error": "nothing is queued"}, 502)
            s["queued"] = [pulled[k] for k in body.get("keep") or [] if 0 <= k < len(pulled)]
            push_machine(s["machine_id"])
            return self.send_json({"queue": pulled})
        if p.startswith("/api/v1/sessions/") and p.endswith("/modes"):  # permission mode / effort chips
            body = json.loads(self.last_body or b"{}")
            for s in all_sessions():
                if s["session_id"] == p.split("/")[5]:
                    s.update({k: v for k, v in body.items() if k in ("permission_mode", "effort") and v})
            return self.send_json({"ok": True})
        self.send_json({"ok": True})

    do_PUT = do_POST
    do_DELETE = do_POST
    do_PATCH = do_POST

    def web_file(self, p):
        """MOCK_WEB=<web/dist>: the built web client's files, and its index.html for /screen/<machine> (#1184)."""
        root = os.path.realpath(MOCK_WEB)
        f = os.path.realpath(os.path.join(root, p.lstrip("/"))) if p.startswith("/assets/") else os.path.join(root, "index.html")
        if not f.startswith(root + os.sep) or not os.path.isfile(f): return self.send_json({"error": "not found"}, 404)
        body = open(f, "rb").read()
        kind = {".js": "text/javascript", ".css": "text/css", ".html": "text/html; charset=utf-8", ".woff2": "font/woff2",
                ".svg": "image/svg+xml"}.get(os.path.splitext(f)[1], "application/octet-stream")
        self.send_response(200); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    # ---------- minimal WebSocket ----------
    def port_connect(self, mid, port):
        """…/ports/{port}/connect: the WebSocket's binary messages are one TCP connection to the port (docs/ports.md)."""
        import socket
        listed = any(pp.get("port") == port for x in all_sessions() for pp in (x.get("ports") or []))
        # The live screen (#1184): macOS's Screen Sharing on this Mac's own 5900, for a Mac the plugin cua is on for.
        machine = next((m for m in MACHINES if m["id"] == mid), {})
        listed = listed or (port == 5900 and (machine.get("computer", {}).get("enabled") or machine.get("browser", {}).get("enabled")))  # cua or ego (#1507)
        if not listed: return self.send_json({"error": "port %d is not an agent's and was not opened" % port}, 403)
        try:
            to = FAKE_SCREEN["port"] if port == 5900 and FAKE_SCREEN["port"] else port
            tcp = socket.create_connection(("127.0.0.1", to), timeout=3)
            tcp.settimeout(None)
        except OSError:
            return self.send_json({"error": "nothing is listening on port %d" % port}, 404)
        PORT_LOG.append({"machine_id": mid, "port": port})
        key = self.headers.get("Sec-WebSocket-Key", "")
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket"); self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept); self.end_headers(); self.wfile.flush()
        lock = threading.Lock()

        def frame(op, data):
            n = len(data)
            hdr = bytes([0x80 | op]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536 else bytes([127]) + struct.pack(">Q", n))
            with lock:
                self.wfile.write(hdr + data); self.wfile.flush()

        def machine_to_phone():
            try:
                while True:
                    b = tcp.recv(32768)
                    if not b: break
                    frame(0x2, b)
            except OSError:
                pass
            try: frame(0x8, struct.pack(">H", 1000))
            except OSError: pass

        threading.Thread(target=machine_to_phone, daemon=True).start()
        r = self.rfile
        try:
            while True:
                h = r.read(2)
                if len(h) < 2: break
                op = h[0] & 0x0F; n = h[1] & 0x7F
                if n == 126: n = struct.unpack(">H", r.read(2))[0]
                elif n == 127: n = struct.unpack(">Q", r.read(8))[0]
                mask = r.read(4) if h[1] & 0x80 else b"\0\0\0\0"
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(r.read(n)))
                if op == 8: break
                if op == 9:
                    frame(0xA, payload); continue
                if op in (0, 1, 2): tcp.sendall(payload)
        except OSError:
            pass
        finally:
            try: tcp.shutdown(socket.SHUT_RDWR)
            except OSError: pass
            tcp.close()
        self.close_connection = True

    def websocket(self):
        # An app that asks for sessions_delta (?features=) gets each machine's list once, then deltas, like the hub
        # (hub/sessions_push.go); MOCK_WHOLE_LISTS=1 is an older hub that ignores the question.
        asked = parse_qs(urlparse(self.path).query).get("features", [""])[0].split(",")
        delta = "sessions_delta" in asked and not os.environ.get("MOCK_WHOLE_LISTS")
        restart_backlog()  # MOCK_RESTART: a connection during the restart waits in the socket's backlog
        have = {}  # machine -> {session id: its JSON}: what this app has
        key = self.headers.get("Sec-WebSocket-Key", "")
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket"); self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept); self.end_headers(); self.wfile.flush()
        lock = threading.Lock()

        def send(obj):
            if obj.get("error") and "code" not in obj:
                obj = {**obj, "code": "terminal_busy" if obj.get("state") == "busy" else "internal"}
            with lock:
                if delta and obj.get("type") == "sessions":
                    obj = sessions_for_delta_app(obj, have)
                    if obj is None: return
                data = json.dumps(obj, ensure_ascii=False).encode()
                n = len(data)
                hdr = bytes([0x81]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536 else bytes([127]) + struct.pack(">Q", n))
                self.wfile.write(hdr + data); self.wfile.flush()

        SOCKETS.add(self.connection)
        subscribed = set()
        LIVE.append((send, subscribed))
        send({"type": "hello", "server_version": "mock", "client_id": uuid.uuid4().hex[:8], "channel": "release",
              "build": 202611021500, "protocol": 1, "min_app_build": 0,
              **identity(), "endpoints": list(ENDPOINTS), **mesh_hello(),
              "features": features() + (["sessions_delta"] if delta else []), **restart_hello(self.path)})
        restart_replay(send, self.path)  # a resumed hello: what this socket missed, right after it

        def close_going_away(reason=b"hub restarting"):
            body = struct.pack(">H", 1001) + reason
            with lock:
                self.wfile.write(bytes([0x88, len(body)]) + body); self.wfile.flush()
            self.connection.shutdown(socket.SHUT_RDWR)

        client = {"send": send, "features": set(), "close": close_going_away}
        heartbeat = {"interval": 20, "pong_timeout": 15}
        hb_condition = threading.Condition()
        hb_state = {"next": None, "pending": None, "sent": 0, "closed": False}

        def heartbeats():
            # Legacy clients keep the original passive mock behavior.
            try:
                with hb_condition:
                    while not hb_state["closed"]:
                        if hb_state["next"] is None:
                            hb_condition.wait()
                            continue
                        deadline = (hb_state["sent"] + heartbeat["pong_timeout"]
                                    if hb_state["pending"] is not None else hb_state["next"])
                        remaining = deadline - time.monotonic()
                        if remaining > 0:
                            hb_condition.wait(remaining)
                            continue
                        if hb_state["pending"] is not None:
                            self.connection.shutdown(socket.SHUT_RDWR)
                            return
                        ping = os.urandom(8)
                        hb_state.update(pending=ping, sent=time.monotonic())
                        with lock:
                            self.wfile.write(bytes([0x89, len(ping)]) + ping)
                            self.wfile.flush()
                        hb_state["next"] = hb_state["sent"] + heartbeat["interval"]
            except OSError:
                pass

        threading.Thread(target=heartbeats, daemon=True).start()
        with FAULT_LOCK:
            CLIENTS[self.connection] = client
        drive = {}  # the terminal this connection drives: cols, rows, typed, prompt row
        send({"type": "machines", "machines": out_machines()})
        by = {}
        for s in out_by_machine(all_sessions()): by.setdefault(s["machine_id"], []).append(s)
        for m, ss in by.items(): send({"type": "sessions", "machine_id": m, "sessions": ss})
        # The pending interactions, as the real hub does on connect (what GET /api/v1/interactions serves: answered ones
        # are gone, so they do not come back with the next connection).
        for ix in out_by_machine(mock_interactions()): send({"type": "interaction", "interaction": ix})
        if MOCK_FLEET: send({"type": "fleet", "fleet": mock_fleet()})
        r = self.rfile
        try:
            while True:
                h = r.read(2)
                if len(h) < 2: break
                op = h[0] & 0x0F; n = h[1] & 0x7F
                if n == 126: n = struct.unpack(">H", r.read(2))[0]
                elif n == 127: n = struct.unpack(">Q", r.read(8))[0]
                mask = r.read(4) if h[1] & 0x80 else b"\0\0\0\0"
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(r.read(n)))
                if op == 8: break
                if op == 9:  # a pong carries the ping's payload back (URLSession ignores an empty one)
                    if NET["delay"] > 0: time.sleep(NET["delay"])
                    with lock: self.wfile.write(bytes([0x8A, len(payload)]) + payload); self.wfile.flush()
                    continue
                if op == 10:
                    with hb_condition:
                        if payload == hb_state["pending"]:
                            hb_state["pending"] = None
                            hb_condition.notify()
                    continue
                if op != 1: continue
                msg = json.loads(payload or b"{}")
                LOG.write("  WS %s\n" % msg.get("type")); LOG.flush()
                if msg.get("type") == "client_hello":
                    declared, requested = msg.get("features", []), msg.get("heartbeat")
                    if not isinstance(declared, list) or not all(isinstance(f, str) for f in declared):
                        continue
                    if requested is not None:
                        if not isinstance(requested, dict) or any(type(requested[k]) is not int
                                                                 for k in ("interval", "pong_timeout") if k in requested):
                            continue
                        with hb_condition:
                            heartbeat.update(interval=max(10, min(900, requested.get("interval", heartbeat["interval"]))),
                                             pong_timeout=max(5, min(60, requested.get("pong_timeout", heartbeat["pong_timeout"]))))
                            hb_state["next"] = time.monotonic() + heartbeat["interval"]
                            hb_condition.notify()
                    with FAULT_LOCK:
                        client["features"] = set(declared)
                    send({"type": "client_hello_ack", "heartbeat": dict(heartbeat)})
                    continue
                if msg.get("type") == "ping":
                    if isinstance(msg.get("id"), str):
                        if NET["delay"] > 0: time.sleep(NET["delay"])
                        send({"type": "pong", "id": msg["id"]})
                    continue
                if msg.get("type") == "register_phone":
                    with FAULT_LOCK:
                        PHONES[self.connection] = {"send": send, "registration": msg}
                    continue
                if msg.get("type") == "tool_result":
                    with FAULT_LOCK:
                        TOOL_RESULTS.append(msg)
                    continue
                if msg.get("type") == "seen":
                    mark_seen(msg.get("session_id"))
                    continue
                if msg.get("type") == "terminal_input" and drive:
                    TERMINAL_INPUT.append(msg)
                    ctl = msg.get("control")
                    for ch in msg.get("text", ""):
                        if ch == "\x7f": drive["typed"] = drive["typed"][:-1]
                        elif ch == "\r": drive["typed"] = ""
                        elif ch >= " ": drive["typed"] += ch
                    if ctl: drive.update(cols=ctl["cols"], rows=ctl["rows"])
                    drive["send"](full=bool(ctl))
                    continue
                if msg.get("type") == "terminal_subscribe" and TERMINAL_STREAM and TERMINAL_CONTROL and msg.get("control"):
                    sid, mid, ctl = msg.get("session_id"), msg.get("machine_id"), msg["control"]
                    if os.environ.get("MOCK_TERMINAL_BUSY") and not msg.get("takeover"):
                        send({"type": "terminal_control", "machine_id": mid, "session_id": sid, "state": "busy",
                              "error": "电脑上另一个程序正在使用这个终端"})
                        continue
                    drive.update(cols=ctl["cols"], rows=ctl["rows"], typed=drive.get("typed", ""), seq=0, tick=0)

                    def frame(full=False, sid=sid, mid=mid):
                        lines, at = (scrolling_screen if TERMINAL_SCROLL else phone_screen)(drive["cols"], drive["rows"], drive["typed"], drive["tick"])
                        E = "\x1b["
                        body = E + "2J" + "".join(E + "%d;1H" % (i + 1) + l for i, l in enumerate(lines)) if full else \
                            "".join(E + "%d;1H" % (i + 1) + l + E + "K" for i, l in enumerate(lines)) if TERMINAL_SCROLL else \
                            E + "%d;1H" % (at + 1) + lines[at] + E + "K" + "".join(E + "%d;1H" % (i + 1) + l + E + "K" for i, l in enumerate(lines) if "Brewing" in l)
                        col = 3 + sum(cell_width(c) for c in drive["typed"])
                        data = E + "?2026h" + E + "?25l" + body + E + "%d;%dH" % (at + 1, col) + E + "?25h" + E + "?2026l"
                        drive["seq"] += 1
                        send({"type": "terminal", "machine_id": mid, "session_id": sid, "epoch": "mock-ctl", "seq": drive["seq"],
                              "full": full, "cols": drive["cols"], "rows": drive["rows"], "data": base64.b64encode(data.encode()).decode()})
                    drive["send"] = frame
                    frame(full=True)
                    send({"type": "terminal_control", "machine_id": mid, "session_id": sid, "state": "active",
                          "cols": ctl["cols"], "rows": ctl["rows"]})

                    def ticks(mine=frame):
                        import time
                        while drive.get("send") is mine:
                            time.sleep(float(os.environ.get("MOCK_TERMINAL_INTERVAL", "1")))
                            if drive.get("send") is not mine: break
                            drive["tick"] += 1
                            mine()
                    threading.Thread(target=ticks, daemon=True).start()
                    continue
                if msg.get("type") == "unsubscribe":
                    subscribed.discard(msg.get("session_id"))
                    continue
                if msg.get("type") == "terminal_unsubscribe":
                    if drive: TERMINAL_INPUT.append(msg)  # letting go (the UI test looks for it)
                    drive.clear()
                    continue
                if msg.get("type") == "terminal_subscribe" and TERMINAL_STREAM:
                    sid, mid = msg.get("session_id"), msg.get("machine_id")
                    drive.clear()  # watching now: a subscription replaces the one that drove it (its ticks stop)

                    def term(sid=sid, mid=mid, after=msg.get("after_seq") or 0, epoch=msg.get("epoch")):
                        import time
                        frames = terminal_frames()
                        start = after if epoch == "mock" else 0
                        for f in frames[start:]:
                            send({"type": "terminal", "machine_id": mid, "session_id": sid, "epoch": "mock", **f})
                            time.sleep(float(os.environ.get("MOCK_TERMINAL_INTERVAL", "1")))
                    threading.Thread(target=term, daemon=True).start()
                    continue
                if msg.get("type") == "subscribe":
                    sid, mid = msg.get("session_id"), msg.get("machine_id")
                    subscribed.add(sid)
                    items = find_items(sid)
                    since = msg.get("since_seq") or 0
                    if GAP and sid == SESSIONS[0]["session_id"] and not GAP_STATE["started"]:
                        # The backlog below holds the head; then 6 more items are written, only the last 2 get pushed.
                        GAP_STATE["started"] = True

                        def later_push(sid=sid, mid=mid):
                            import time
                            time.sleep(2)
                            full = ITEMS[sid]
                            lost, tail = full[-6:-2], full[-2:]
                            GAP_STATE["grown"] = True
                            LOG.write("  GAP: pushing %d items from seq %d, %d left out\n" % (len(tail), lost[-1]["seq"], len(lost))); LOG.flush()
                            send({"type": "items", "machine_id": mid, "session_id": sid, "items": tail, **span(tail, lost[-1]["seq"])})
                        threading.Thread(target=later_push, daemon=True).start()
                    if ASSISTANT_RUN and sid == ASK1 and not ASSISTANT_RUN_STATE["started"]:
                        ASSISTANT_RUN_STATE["started"] = True
                        threading.Thread(target=assistant_run, args=(sid, mid), daemon=True).start()
                    if STREAM and sid == SESSIONS[0]["session_id"] and not STREAM_STATE["started"]:
                        STREAM_STATE["started"] = True

                        def stream(sid=sid, mid=mid):
                            import time
                            for n in range(12):
                                time.sleep(2)
                                before = ITEMS[sid][-1]["seq"]
                                new = ([it("assistant", "thinking", 0, text="再检查一遍第 %d 处。" % n)] if n % 3 == 0 else
                                       tool("Read", {"file_path": "/Users/me/code/weather/WeatherWidget/Step%d.swift" % n}, "struct Step%d {}" % n, 0) if n % 3 == 1 else
                                       [it("assistant", "text", 0, text="第 %d 步做完了，接着看下一处。" % n)])
                                ITEMS[sid] = ITEMS[sid] + new
                                LOG.write("  STREAM: push %d items after seq %d\n" % (len(new), before)); LOG.flush()
                                # To every socket that has it open now: the app reconnects soon after launch, and the
                                # first socket going away used to end the stream after one push.
                                for out, subs in list(LIVE):
                                    if sid in subs:
                                        try:
                                            out({"type": "items", "machine_id": mid, "session_id": sid, "items": new, **span(new, before)})
                                        except Exception:
                                            pass
                        threading.Thread(target=stream, daemon=True).start()
                    if since:
                        newer = [x for x in items if x["seq"] > since]
                        send({"type": "items", "machine_id": mid, "session_id": sid, "items": newer, "backlog": True,
                              **span(items, since, max(since, items[-1]["seq"] if items else 0))})
                    else:
                        page, more = last_turns(items, 2) if PAGING["on"] else (items, False)
                        out = {"type": "items", "machine_id": mid, "session_id": sid, "backlog": True, "has_more": more, **span(items),
                               "items": fold_work(page) if msg.get("fold_work") else page}
                        served(sid, "backlog", out)
                        send(out)
        except Exception as e:
            LOG.write("  WS closed %r\n" % e); LOG.flush()
        SOCKETS.discard(self.connection)
        with hb_condition:
            hb_state["closed"] = True
            hb_condition.notify()
        with FAULT_LOCK:
            CLIENTS.pop(self.connection, None)
            PHONES.pop(self.connection, None)
        LIVE[:] = [x for x in LIVE if x[0] is not send]
        self.close_connection = True


# ---------- MOCK_CHANNELS: 设置 › 插件 › 渠道 (docs/channels.md) ----------
# MOCK_CHANNELS=1 lists the channels: the apps, the Feishu bot and WeChat bound, /agent off (hub.json's), a third-party
# chat app's plugin channel waiting to be bound with a token, one broken, and one in a market not installed. Their
# settings, binding (WeChat's QR code, the Feishu bot's pairing code, a token) and test messages live in memory. The
# main conversation's first message came from WeChat (client_msg_id wechat-…) and conversations carry `channels`.
CHANNELS_MODE = os.environ.get("MOCK_CHANNELS", "")
_TEXT_CAPS = {"images_in": True, "voice_in": True, "format": "plain", "max_text": 3500, "asks": "text", "push": True, "typing": True}


def _plugin_features(on):
    return [{"id": "asks", "title": "提问和批准", "description": "它在驱动的对话（发到的对话、在等回答的）要你回答或批准时，发到这里", "on": on.get("asks", True)},
            {"id": "all_asks", "title": "所有 Agent 的提问", "description": "各台电脑上所有 Agent 的提问和批准都发到这里", "on": on.get("all_asks", False)},
            {"id": "pushes", "title": "推送也发到这里", "description": "通知推到手机的同时发一份；定时任务那段对话的回答也发", "on": on.get("pushes", False)},
            {"id": "sync", "title": "同步主对话", "description": "主对话里不是从这里发起的一轮结束时，把回答发过来", "on": on.get("sync", False)}]


CHANNELS = {
    "app": {"id": "app", "name": "Persona", "kind": "app", "source": "builtin", "installed": True, "enabled": True, "state": "connected",
            "bind": "none", "read_only": True, "description": "Persona 自己的各端：在哪一端说的话都进同一段对话，提问和批准在卡片上原地作答",
            "surfaces": ["iPhone", "Mac", "Apple Watch", "Android", "网页", "Siri"],
            "capabilities": {"images_in": True, "files_in": True, "voice_in": True, "format": "markdown", "asks": "buttons", "push": True,
                             "typing": True, "progress": True}},
    "feishu": {"id": "feishu", "name": "飞书机器人", "kind": "im", "source": "builtin", "installed": True, "enabled": True, "state": "connected",
               "account": {"name": "示例用户"}, "bind": "fields", "last_event_at": ago(minutes=12),
               "description": "私聊飞书自建应用的机器人：消息进主对话，回答、进度和提问都是卡片",
               "capabilities": {"images_in": True, "files_in": True, "voice_in": True, "format": "markdown", "max_text": 6000, "asks": "buttons",
                                "push": True, "progress": True, "threads": True},
               "target": {"kind": "main"},
               "features": [{"id": "main", "title": "和 Persona 对话", "description": "消息发进主对话；/new 开新对话、/list 选最近的对话、/main 回主对话", "on": True},
                            {"id": "cards", "title": "提问和批准", "description": "飞书在驱动的对话要回答 / 批准时发卡片", "on": True},
                            {"id": "all_cards", "title": "所有 Agent 的提问", "description": "各台电脑上所有 Agent 的提问和批准都发卡片", "on": False},
                            {"id": "pushes", "title": "推送也发到飞书", "description": "推到手机的同时发一份；定时任务那段对话的回答也发", "on": True},
                            {"id": "sync", "title": "同步主对话", "description": "主对话里不是从飞书发起的一轮结束时，把回答发到飞书", "on": False},
                            {"id": "agents", "title": "驱动 Agent", "description": "/agents 列出各台电脑上的 Agent，选一个之后的消息发给它", "on": False}]},
    "wechat": {"id": "wechat", "name": "微信", "kind": "im", "source": "plugin", "plugin": "wechat", "installed": True, "enabled": True,
               "state": "connected", "account": {"name": "微信用户 a1b2c3"}, "bind": "qr", "last_event_at": ago(minutes=3),
               "description": "在个人微信里私聊机器人：扫码绑定，消息进主对话，回答以纯文字发回", "capabilities": dict(_TEXT_CAPS),
               "target": {"kind": "main"}, "features": _plugin_features({})},
    "lark_agent": {"id": "lark_agent", "name": "飞书 /agent", "kind": "mention", "source": "builtin", "installed": True, "enabled": False,
                   "state": "disabled", "bind": "config", "read_only": True, "capabilities": {"format": "markdown", "asks": "none"},
                   "description": "在飞书任何会话、文档评论里自己发「/agent …」，Agent 处理完以你的名义回复（hub.json 的 lark_agent）"},
    "examplechat": {"id": "examplechat", "name": "Example Chat", "kind": "im", "source": "plugin", "plugin": "example-chat", "installed": True,
                    "enabled": True, "state": "not_connected", "error": "还没绑定：填机器人的令牌", "bind": "fields",
                    "description": "示例聊天软件的机器人（第三方插件）", "capabilities": dict(_TEXT_CAPS, format="markdown", max_text=4000),
                    "target": {"kind": "main"}, "features": _plugin_features({})},
    "examplebroken": {"id": "examplebroken", "name": "Example Team", "kind": "im", "source": "plugin", "plugin": "example-team", "installed": True,
                      "enabled": True, "state": "error", "error": "令牌失效了，重新绑定", "bind": "fields", "account": {"name": "示例团队"},
                      "description": "示例团队聊天的机器人", "capabilities": dict(_TEXT_CAPS, format="markdown"),
                      "target": {"kind": "main"}, "features": _plugin_features({})},
    "examplemarket": {"id": "examplemarket", "name": "Example Rooms", "kind": "im", "source": "market", "plugin": "example-rooms",
                      "market": "example", "installed": False, "enabled": False, "state": "not_installed", "bind": "none",
                      "description": "在示例聊天室里和 Persona 对话", "capabilities": {}},
}
CHANNEL_BIND = {"polls": 0}
CHANNEL_TESTS = []  # ids test messages went to (GET /mock/channels)

if CHANNELS_MODE:
    ITEMS[ASK1][0]["client_msg_id"] = "wechat-message:1"
    for _s in ASSISTANT:
        if _s["session_id"] == ASK1:
            _s["channels"] = ["wechat", "feishu"]
        elif _s["session_id"] == ASK3:
            _s["channels"] = ["feishu"]


def _channel_detail(c):
    d = dict(c)
    d["waiting"] = {"answers": 1 if c["id"] == "wechat" else 0, "asks": 0}
    if c["id"] in ("wechat", "feishu"):
        d["conversations"] = [{"machine_id": "server", "session_id": ASK1, "title": "今天要处理的事", "at": ago(minutes=3)},
                              {"machine_id": "server", "session_id": ASK3, "title": "帮我约周五和韩梅梅吃饭", "at": ago(hours=28)}]
    d["settings_url"] = {"feishu": "settings/connectors/feishu-bot", "lark_agent": "settings/model-config"}.get(c["id"]) or (
        "settings/plugins/" + c["plugin"] if c.get("source") == "plugin" else None)
    return {k: v for k, v in d.items() if v is not None}


def channels_route(handler, p, body):
    """MOCK_CHANNELS: GET /api/v1/channels, one channel's page, its settings, binding and test. False otherwise."""
    if not CHANNELS_MODE or not (p.startswith("/api/v1/channels") or p == "/mock/channels"):
        return False
    method = handler.command
    if p == "/mock/channels":
        return handler.send_json({"tests": CHANNEL_TESTS}) or True
    if p == "/api/v1/channels" and method == "GET":
        order = {"app": 0}
        rank = lambda c: order.get(c["id"], 1 if c["state"] == "connected" else 3 if c["state"] == "not_installed" else 2)
        return handler.send_json({"channels": sorted(CHANNELS.values(), key=rank)}) or True
    parts = p.split("/")  # ['', 'api', 'v1', 'channels', id, ...]
    c = CHANNELS.get(parts[4]) if len(parts) > 4 else None
    if c is None:
        return handler.send_json({"error": "no such channel", "code": "not_found"}, 404) or True
    rest, req = parts[5:], json.loads(body or b"{}") if body else {}
    if rest == [] and method == "GET":
        return handler.send_json(_channel_detail(c)) or True
    if c.get("read_only") or c["source"] == "market":
        return handler.send_json({"error": c["name"] + " 不在这里设置", "code": "read_only"}, 409) or True
    if rest == [] and method == "PUT":
        if "enabled" in req:
            c["enabled"] = bool(req["enabled"])
            c["state"] = "disabled" if not c["enabled"] else ("connected" if c.get("account") else "not_connected")
        if req.get("target"):
            t = req["target"]
            if t.get("kind") == "conversation" and not t.get("session_id"):
                return handler.send_json({"error": "target conversation needs machine_id and session_id", "code": "invalid"}, 400) or True
            title = next((s["title"] for s in ASSISTANT if s["session_id"] == t.get("session_id")), None)
            c["target"] = {k: v for k, v in {"kind": t.get("kind"), "machine_id": t.get("machine_id"), "session_id": t.get("session_id"),
                                             "title": title}.items() if v}
        for fid, on in (req.get("features") or {}).items():
            for f in c.get("features", []):
                if f["id"] == fid:
                    f["on"] = bool(on)
        return handler.send_json(_channel_detail(c)) or True
    if rest == ["bind"] and method == "POST":
        step = req.get("step") or ""
        if c["id"] == "wechat":
            qr = {"step": "qr", "kind": "qr", "url": WECHAT_QR_URL, "interval": 1, "qr": {"size": len(WECHAT_QR_ROWS), "rows": WECHAT_QR_ROWS},
                  "hint": "用微信扫一扫这个二维码，在手机上确认后这里会自动继续。在同一部手机上：先保存二维码，再在微信里扫一扫、从相册选它。"}
            CHANNEL_BIND["polls"] = CHANNEL_BIND["polls"] + 1 if step == "qr" else 0
            if step == "qr" and CHANNEL_BIND["polls"] >= 6 and not os.environ.get("MOCK_WECHAT_WAIT"):
                c.update(state="connected", account={"name": "微信用户 a1b2c3"})
                return handler.send_json({"done": True, "account": "微信用户 a1b2c3"}) or True
            return handler.send_json(qr) or True
        if c["id"] == "feishu":
            CHANNEL_BIND["polls"] = CHANNEL_BIND["polls"] + 1 if step == "pair" else 0
            if step == "pair" and CHANNEL_BIND["polls"] >= 6 and not os.environ.get("MOCK_WECHAT_WAIT"):
                c.update(state="connected", account={"name": "示例用户"})
                return handler.send_json({"done": True, "account": "示例用户"}) or True
            return handler.send_json({"step": "pair", "kind": "pair_code", "user_code": "482913", "interval": 3,
                                      "hint": "在飞书里私聊机器人，把这 6 位数字发给它（10 分钟内有效）"}) or True
        fields = [{"name": "token", "label": "机器人令牌", "secret": True, "placeholder": "在 Example Chat 的开发者设置里生成"}]
        if step == "token":
            if (req.get("values") or {}).get("token") != "example-token":
                return handler.send_json({"step": "token", "fields": fields, "error": "令牌不对"}) or True
            c.update(state="connected", account={"name": "示例机器人"})
            c.pop("error", None)
            return handler.send_json({"done": True, "account": "示例机器人"}) or True
        return handler.send_json({"step": "token", "fields": fields, "hint": "令牌在 Example Chat 的开发者设置里生成（示例：example-token）"}) or True
    if rest == ["binding"] and method == "DELETE":
        c.pop("account", None)
        c["state"] = "not_connected"
        return handler.send_json(_channel_detail(c)) or True
    if rest == ["test"] and method == "POST":
        if c["state"] != "connected":
            return handler.send_json({"error": c["name"] + " 还没连上"}, 502) or True
        CHANNEL_TESTS.append(c["id"])
        return handler.send_json({"ok": True}) or True
    return handler.send_json({"error": "not found"}, 404) or True


_plugins_route_without_channels = plugins_route


def plugins_route(handler, p, body):
    return channels_route(handler, p, body) or _plugins_route_without_channels(handler, p, body)


_features_without_channels = features


def features():
    return _features_without_channels() + (["channels"] if CHANNELS_MODE else [])


MOCK_HELP.append("MOCK_CHANNELS=1  设置 › 插件 › 渠道：App、飞书机器人和微信已连接、飞书 /agent 只读、一个待绑定（令牌 example-token）、一个出错、一个在市场里；主对话第一条来自微信")




# ---------- area: Feishu through the Open Lark plugin (#1530) ----------
# The plugin adds `lark` (the 消息 page, the chats, the native readers of documents and 公司圈 posts, /api/v1/lark/…) and
# `lark_moments` (公司圈) to the features, its `lark_attachments` / `lark_native_encryption` with them. MOCK_NO_LARK=1: a
# hub without the plugin: none of those features, /api/v1/lark/… 404 and no 飞书 connector.
NO_LARK = os.environ.get("MOCK_NO_LARK") == "1"
LARK_PLUGIN_FEATURES = ("lark", "lark_moments", "lark_attachments", "lark_native_encryption")

_features_without_lark = features


def features():
    f = _features_without_lark()
    if NO_LARK:
        return [x for x in f if x not in LARK_PLUGIN_FEATURES]
    return f + [x for x in ("lark", "lark_moments") if x not in f]


if NO_LARK:
    LEGACY_CONNECTORS[:] = [c for c in LEGACY_CONNECTORS if c["id"] != "lark"]
    _get_with_lark, _post_with_lark = H.do_GET, H.do_POST

    def _no_lark(handler, rest):
        if urlparse(handler.path).path.startswith("/api/v1/lark/"):
            return handler.send_json({"error": "not found"}, 404)
        return rest(handler)

    H.do_GET = lambda self: _no_lark(self, _get_with_lark)
    H.do_POST = H.do_PUT = H.do_DELETE = H.do_PATCH = lambda self: _no_lark(self, _post_with_lark)

if os.environ.get("MOCK_MOMENTS_FEED"):  # the project's posts say which feed they are from
    for _d in KB_DETAIL.values():
        for _m in _d.get("moments") or []:
            _m["feed"] = os.environ["MOCK_MOMENTS_FEED"]
MOCK_HELP.append("MOCK_MOMENTS_FEED=<名字>  知识库的公司圈帖子带 feed（项目的「相关<名字>」和存档帖子页的标题用它；不设时叫「公司圈」）")
MOCK_HELP.append("MOCK_NO_LARK=1  没装 Open Lark 插件的 hub：features 里没有 lark / lark_moments / lark_attachments，/api/v1/lark/… 404，连接器里没有飞书")
MOCK_HELP.append("MOCK_INBOX_TRIAGE=<状态>[:<条数>[:<来源名，逗号隔开>[:<原因>]]]  收件箱列表带 triage（新条目在等分拣，#1773）：unconfigured / paused / error / timeout / behind / ok；不设时没有 triage（老 hub）")

# ---------- area: commenting in the Feishu document reader (#1290) ----------
# MOCK_DOC_COMMENTS=1: the plugin says `lark_doc_comments`; GET /api/v1/lark/raw/documents/comments has three made-up
# threads for every document (a passage, the whole document, a resolved one), and the plugin's write routes change
# them: POST /api/v1/lark/documents/comments (the whole document, or a passage with `quote`), …/comments/{thread}/replies,
# …/comments/{thread}/resolve, GET /api/v1/lark/documents/people?q= for @. GET /mock/doc-comments lists what was written.
DOC_COMMENTS = os.environ.get("MOCK_DOC_COMMENTS") == "1"
DOC_WRITES = []


def _doc_reply(rid, name, text, minutes, mention=None, mentions=()):
    """A reply as Open Lark gives it: text, with each @ a mention segment of its own."""
    content = [{"kind": "text", "text": text}]
    if mention:
        content = [{"kind": "mention", "text": "@" + mention}, {"kind": "text", "text": " " + text}]
    for m in mentions:  # what was written: the text holds `@name` for each one mentioned
        token, out = "@" + m.get("name", ""), []
        for seg in content:
            parts = seg["text"].split(token) if seg["kind"] == "text" and token != "@" else [seg["text"]]
            for i, part in enumerate(parts):
                if i: out.append({"kind": "mention", "text": token})
                if part or len(parts) == 1: out.append(dict(seg, text=part))
        content = out
    return {"id": rid, "author": {"id": "u-" + rid, "name": name}, "content": content, "createdAt": ago(minutes=minutes)}


DOC_THREADS = [
    {"id": "c1", "whole": False, "resolved": False, "quote": "这一版统一了圆角和描边", "anchorBlockId": "b2", "createdAt": ago(hours=5),
     "replies": [_doc_reply("r1", "韩梅梅", "圆角统一成 12 还是 14？两种都试过吗", 300),
                 _doc_reply("r2", "李雷", "试过，14 在小尺寸下太圆了", 280, mention="韩梅梅")]},
    {"id": "c2", "whole": True, "resolved": False, "quote": "", "createdAt": ago(hours=3),
     "replies": [_doc_reply("r3", "王五", "深色模式的截图能补一张吗", 180)]},
    {"id": "c3", "whole": False, "resolved": True, "quote": "待确认", "anchorBlockId": "b3", "createdAt": ago(days=1),
     "replies": [_doc_reply("r4", "赵六", "图标导出尺寸已经确认", 1500)]},
]
DOC_PEOPLE = [{"user_id": "ou_mock_hmm", "name": "韩梅梅"}, {"user_id": "ou_mock_ll", "name": "李雷"},
              {"user_id": "ou_mock_ww", "name": "王五"}, {"user_id": "ou_mock_zl", "name": "赵六"}]

if DOC_COMMENTS:
    _features_before_doc_comments = features

    def features():
        return _features_before_doc_comments() + ["lark_doc_comments"]

    _get_before_doc_comments, _post_before_doc_comments = H.do_GET, H.do_POST

    def _doc_get(handler):
        u = urlparse(handler.path)
        q = parse_qs(u.query)
        if u.path == "/api/v1/lark/raw/documents/comments":
            return handler.send_json({"threads": DOC_THREADS})
        if u.path == "/api/v1/lark/raw/documents/read" and (q.get("format") or [""])[0] == "markdown":
            # The reader asks for Markdown first: the made-up document as Open Lark exports it.
            return handler.send_json({"type": "docx", "token": "AbC123", "title": LARK_DOCUMENT["title"], "url": (q.get("url") or [""])[0],
                                      "authority": {"copy": True, "print": True, "export": True},
                                      "markdown": "# 新版图标评审\n\n这一版统一了圆角和描边，深色模式单独调了对比度。\n\n## 待确认\n\n- 圆角统一成 12 还是 14\n- 小尺寸下描边是否加粗\n"})
        if u.path == "/api/v1/lark/documents/people":
            want = (q.get("q") or [""])[0]
            return handler.send_json({"members": [p for p in DOC_PEOPLE if want in p["name"]]})
        if u.path == "/mock/doc-comments":
            return handler.send_json({"writes": DOC_WRITES})
        return _get_before_doc_comments(handler)

    def _doc_post(handler):
        p = urlparse(handler.path).path
        if not p.startswith("/api/v1/lark/documents/comments"):
            return _post_before_doc_comments(handler)
        try:
            b = json.loads(handler.body() or b"{}")
        except ValueError:
            return handler.send_json({"error": "bad json"}, 400)
        parts = p.split("/")
        DOC_WRITES.append({"path": p, "body": b})
        text = (b.get("content") or "").strip()
        if p == "/api/v1/lark/documents/comments":
            if not text:
                return handler.send_json({"error": "content is required"}, 400)
            t = {"id": "c%d" % (len(DOC_THREADS) + 1), "whole": not b.get("quote"), "resolved": False, "quote": b.get("quote") or "",
                 "anchorBlockId": b.get("block_id"), "createdAt": ago(),
                 "replies": [_doc_reply("n%d" % len(DOC_WRITES), "我", text, 0, mentions=b.get("mentions") or [])]}
            DOC_THREADS.insert(0, t)
            return handler.send_json({"ok": True, "threads": DOC_THREADS, **({"anchored": True} if b.get("quote") else {})})
        thread = next((t for t in DOC_THREADS if len(parts) > 6 and t["id"] == unquote(parts[6])), None)
        if thread is None:
            return handler.send_json({"error": "no such comment"}, 404)
        if p.endswith("/replies"):
            if not text:
                return handler.send_json({"error": "content is required"}, 400)
            thread["replies"].append(_doc_reply("n%d" % len(DOC_WRITES), "我", text, 0, mentions=b.get("mentions") or []))
            return handler.send_json({"ok": True, "threads": DOC_THREADS})
        if p.endswith("/resolve"):
            thread["resolved"] = bool(b.get("resolved"))
            return handler.send_json({"ok": True, "threads": DOC_THREADS})
        return handler.send_json({"error": "not found"}, 404)

    H.do_GET = _doc_get
    H.do_POST = _doc_post
# ---------- area: hub restarts the app does not notice (docs/hub-restart.md, #1634) ----------
# MOCK_RESTART=1: hello carries event_stream / event_seq / resumed and the numbered broadcasts are kept, like the hub's
# event log; GET /mock/restart?gap_ms=1500&missed=todos,inbox says hub_restarting and closes every socket with 1001,
# connections in the next gap_ms wait (the socket's backlog), the `missed` broadcasts are numbered while nobody is
# connected and replayed after a resumed hello; &drop_post=1: the next write with an op id is done but its answer
# lost (the old process went). Writes with X-Jarvis-Op-Id are done once: a repeat gets the first answer.
# GET /mock/restart (no gap_ms): what happened (restarts, connects and whether they resumed, op ids, GET hits).
RESTART_MODE = os.environ.get("MOCK_RESTART") == "1"
RESTART = {"stream": "mock-" + uuid.uuid4().hex[:8], "seq": 0, "log": [], "gap_until": 0.0, "drop_post": False,
           "restarts": 0, "connects": [], "ops": {}, "op_posts": []}
RESTART_LOCK = threading.Lock()


def restart_backlog():
    if not RESTART_MODE: return
    wait = RESTART["gap_until"] - time.time()
    if wait > 0: time.sleep(wait)


def restart_hello(path):
    if not RESTART_MODE: return {}
    q = parse_qs(urlparse(path).query)
    stream, seq = q.get("event_stream", [""])[0], q.get("event_seq", [""])[0]
    with RESTART_LOCK:
        resumed = stream == RESTART["stream"] and seq.isdigit() and int(seq) <= RESTART["seq"]
        RESTART["connects"].append({"at": time.time(), "asked": bool(stream), "resumed": resumed, "from": int(seq) if seq.isdigit() else None})
        return {"event_stream": RESTART["stream"], "event_seq": RESTART["seq"], "resumed": resumed}


def restart_replay(send, path):
    if not RESTART_MODE: return
    with RESTART_LOCK:
        last = RESTART["connects"][-1] if RESTART["connects"] else {}
        missed = [e for e in RESTART["log"] if last.get("resumed") and e["event_seq"] > last["from"]]
    for e in missed: send(dict(e))


def restart_broadcast(kind):
    with RESTART_LOCK:
        RESTART["seq"] += 1
        event = {"type": kind, "event_seq": RESTART["seq"]}
        RESTART["log"].append(event)
    for send, _ in list(LIVE):
        try: send(dict(event))
        except Exception: pass


def restart_now(gap_ms, missed, drop_post):
    with FAULT_LOCK:
        clients = list(CLIENTS.values())
    for c in clients:
        try: c["send"]({"type": "hub_restarting", "back_in_ms": 3000})
        except Exception: pass
    time.sleep(0.05)
    with RESTART_LOCK:
        RESTART["gap_until"] = time.time() + gap_ms / 1000
        RESTART["restarts"] += 1
        RESTART["drop_post"] = drop_post
    for c in clients:
        try: c["close"]()
        except Exception: pass
    for kind in missed: restart_broadcast(kind)  # nobody is connected: only the log has them


if RESTART_MODE:
    _get_before_restart, _post_before_restart = H.do_GET, H.do_POST

    def _restart_get(handler):
        u = urlparse(handler.path)
        if u.path != "/mock/restart":
            return _get_before_restart(handler)
        q = parse_qs(u.query)
        if "gap_ms" in q:
            missed = [k for k in q.get("missed", [""])[0].split(",") if k]
            restart_now(int(q["gap_ms"][0]), missed, q.get("drop_post", [""])[0] == "1")
        elif "event" in q:
            restart_broadcast(q["event"][0])
        with RESTART_LOCK:
            state = {k: RESTART[k] for k in ("stream", "seq", "restarts", "connects", "op_posts")}
        return handler.send_json({**state, "hits": HITS})

    def _restart_post(handler):
        op = (handler.headers.get("X-Jarvis-Op-Id") or "").lower()
        if not op:
            return _post_before_restart(handler)
        path = urlparse(handler.path).path
        with RESTART_LOCK:
            RESTART["op_posts"].append({"op": op, "path": path})
            first = RESTART["ops"].get(op)
        if first is not None:  # done once already: its first answer, nothing done again
            handler.body()
            body = json.dumps(first["body"], ensure_ascii=False).encode()
            handler.send_response(first["status"]); handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(body))); handler.end_headers(); handler.wfile.write(body)
            return
        sent = {}
        original = handler.send_json

        def keep(obj, status=200):
            sent.update(body=obj, status=status)
            with RESTART_LOCK:
                RESTART["ops"][op] = {"body": obj, "status": status}
                drop = RESTART["drop_post"]
                RESTART["drop_post"] = False
            if drop:  # done, but the answer went with the old process
                handler.close_connection = True
                handler.connection.shutdown(socket.SHUT_RDWR)
                return
            original(obj, status)

        handler.send_json = keep
        try:
            return _post_before_restart(handler)
        finally:
            handler.send_json = original

    H.do_GET, H.do_POST = _restart_get, _restart_post
MOCK_HELP.append("MOCK_RESTART=1  hub 无感重启（#1634）：hello 带 event_stream / event_seq / resumed；GET /mock/restart?gap_ms=1500&missed=todos,inbox[&drop_post=1] 模拟一次计划内重启（hub_restarting + 1001，期间的连接排队，漏掉的广播在续传时补发），?event=todos 发一条带序号的广播，不带参数看连接 / 续传 / op id / GET 次数")

MOCK_HELP.append("MOCK_DOC_COMMENTS=1  飞书文档阅读页能写评论（#1290）：features 带 lark_doc_comments，每篇文档三条编造的评论，回复 / 新评论 / 解决 / 重新打开 / @人都改它们；GET /mock/doc-comments 看写了什么")


# ---------- area: an inbox item's page drawn by a plugin (docs/plugins.md「收件箱条目」, #1681) ----------
# MOCK_INBOX_ITEM_UI=1 (with MOCK_PLUGINS=1): a plugin example-chat draws the page of Feishu's items (inbox_item for
# connector lark), from the item it is told of (context.item): the people, the time it spans, the thing it continues
# and its messages, a reply (files the item as replied) and 在会话里看 (persona://inbox/<item>/source: the apps open the
# item's own chat). 已处理 stays the app's own. Items of another source are refused (403), an unknown one is 404, like
# the hub; it fails (502) on groups' items. The hub's own detail stays for other sources.
INBOX_ITEM_UI = [{"plugin": "example-chat", "plugin_name": "Example 飞书事件", "id": "event", "title": "事件", "placement": "inbox_item",
                  "size": "full", "connector": "lark"}] if os.environ.get("MOCK_INBOX_ITEM_UI") == "1" else []
# The made-up meta of a few items (the plugin's own record: who said what, in order).
_EVENT_META = {
    "lark:f1:100": {"continues": "上周的发布排期", "messages": [
        ("韩梅梅", 40, "周五的发布能赶上吗？"), ("韩梅梅", 39, "下午我要和客户确认时间"),
        ("你", 30, "我先看下 release 分支还剩什么"), ("韩梅梅", 18, "好，三点前给我个准话就行")]},
    "lark:f2:200": {"messages": [("李雷", 90, "新版图标放在这里了"), ("王芳", 70, "圆角是不是大了一点"), ("李雷", 55, "@你 下午评审前看一眼？")]},
}


def inbox_item_ui(ui, req):
    """POST /api/v1/plugins/example-chat/-/ui/<ui>: (status, body) as the hub answers for an inbox_item."""
    iid = (req.get("context") or {}).get("item", "")
    it = next((x for x in INBOX if x["id"] == iid), None)
    if ui != "event" or not it:
        return 404, {"error": "收件箱里没有这一条", "code": "not_found"}
    if it.get("source") != "lark":
        return 403, {"error": "这一条不是这个插件的连接器收进来的", "code": "forbidden"}
    if it.get("kind") == "group":  # the plugin fails on these: the apps draw the item's own body, and say so
        return 502, {"error": "插件画的界面这个 hub 画不了：section 0 item 0 (link): link needs title and an https url", "code": "plugin_failed"}
    action = req.get("action") or ""
    if action == "reply":
        if not ((req.get("values") or {}).get("reply") or "").strip():
            return 200, {"toast": "先写点什么"}
        it["done_at"], it["done_by"] = ago(), "replied"
        return 200, {"toast": "已回复"}
    if action == "open":
        return 200, {"open_url": "persona://inbox/%s/source" % iid}
    meta = _EVENT_META.get(iid) or {"messages": [(it.get("sender") or it["title"], 30, it.get("preview", ""))]}
    msgs = meta["messages"]
    people = list(dict.fromkeys(m[0] for m in msgs))
    first, last = ago(minutes=msgs[0][1]), ago(minutes=msgs[-1][1])
    clock = lambda iso: datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%H:%M")
    facts = [{"type": "row", "title": "涉及的人", "value": "、".join(people)},
             {"type": "row", "title": "时间", "value": "%s–%s · %d 分钟" % (clock(first), clock(last), msgs[0][1] - msgs[-1][1])}]
    if meta.get("continues"):
        facts.append({"type": "row", "title": "接着《%s》" % meta["continues"], "subtitle": "上一件已处理的事", "badge": {"text": "已处理"}})
    chain = [{"type": "row", "title": who, "subtitle": text, "value": clock(ago(minutes=m)),
              **({"badge": {"text": "最新", "tone": "caution"}} if i == len(msgs) - 1 else {})} for i, (who, m, text) in enumerate(msgs)]
    actions = [{"type": "field", "name": "reply", "label": "回复", "kind": "text", "placeholder": "回复 %s" % msgs[-1][0]},
               {"type": "button", "title": "回复", "action": {"id": "reply", "submit": True}},
               {"type": "button", "title": "在会话里看", "action": {"id": "open"}}]
    return 200, {"view": {"sections": [{"items": facts}, {"title": "消息 · %d 条" % len(msgs), "items": chain}, {"items": actions}]}}


_features_without_inbox_item_ui = features


def features():
    f = _features_without_inbox_item_ui()
    return f + (["plugin_ui_slots"] if INBOX_ITEM_UI and "plugin_ui_slots" not in f else [])


MOCK_HELP.append("MOCK_INBOX_ITEM_UI=1  （和 MOCK_PLUGINS=1 一起）收件箱里飞书的条目由插件 example-chat 画详情正文（inbox_item）：涉及的人、时间、接着哪件、消息链、回复、在会话里看（persona://inbox/<条目>/source）；群聊的条目插件出错")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="用于客户端测试的 mock hub")
    parser.add_argument("--tls-port", type=int, help="额外的 TLS 监听端口；0 表示自动分配")
    parser.epilog, parser.formatter_class = "环境变量：\n  " + "\n  ".join(MOCK_HELP), argparse.RawDescriptionHelpFormatter
    args = parser.parse_args()
    if args.tls_port is not None and not 0 <= args.tls_port <= 65535:
        parser.error("--tls-port 必须在 0–65535 之间")
    servers = []
    try:
        context, fp = tls_context() if args.tls_port is not None else (None, "")
        loopback = socket.inet_ntoa(bytes((127, 0, 0, 1)))
        srv = ThreadingHTTPServer((loopback, PORT), H)
        servers.append(srv)
        srv.daemon_threads = True
        PORT = srv.server_port
        ENDPOINTS.append(endpoint(loopback, PORT, "http", "lan"))
        if context is not None:
            secure = ThreadingHTTPServer((loopback, args.tls_port), H)
            servers.append(secure)
            secure.daemon_threads = True
            secure.socket = context.wrap_socket(secure.socket, server_side=True)
            TLS.update(port=secure.server_port, fp=fp, server=secure)
            ENDPOINTS.insert(0, endpoint(loopback, secure.server_port, "https", "lan"))
            threading.Thread(target=secure.serve_forever, daemon=True).start()
            print("TLS 端口=%d fp=%s" % (secure.server_port, fp), flush=True)
        if os.environ.get("MOCK_ENDPOINTS"):
            # Documentation addresses nobody can reach, for Android 设置 › 连接诊断 (failed probes, disabling).
            port, scheme = (TLS["port"], "https") if TLS["port"] else (PORT, "http")
            ENDPOINTS.insert(0, endpoint("[2001:db8::10]", port, scheme, "ipv6"))
            ENDPOINTS.insert(1, endpoint("hub.example.com", port, scheme, "name"))
        def stop(signum, frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, stop)
        print("mock hub on %s:%d" % (loopback, PORT), flush=True)
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        print("mock hub 启动失败：%s" % e, file=sys.stderr)
        sys.exit(1)
    finally:
        for server in servers:
            server.server_close()
