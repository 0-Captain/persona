package node

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"path"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/nwverse/persona/server/internal/assistantskills"
	"github.com/nwverse/persona/server/internal/proto"
)

// The assistant's skills call HTTP APIs as the user through commands (`<command> METHOD PATH [BODY]`, the
// command gates the hub hands over: plugins' assistant.gate, docs/plugins.md「助手」) and through lark-cli. Every Bash
// call of the assistant passes a PreToolUse hook that reads the command (docs/assistant.md):
//
//   - only gated calls (and a few output filters): each call goes by its gate's rules (the first match: allow, confirm
//     on the phone first with method, path and body on the card, or deny; none matching is confirmed); lark-cli's
//     by its own risk level (larkcligate.go).
//   - anything naming a gate's secret, a process's environ, curl / wget at a gate's API, or curl flags that would
//     print or redirect the credentials: denied.
//   - anything else: no decision, the usual permission flow (the phone asks about the whole command).

// larkCall is one gated command's or lark-cli's invocation read off a Bash command.
type larkCall struct {
	Gate   int    // the command gate (index in the config's Gates); -1 for lark-cli
	Method string // HTTP method; "CLI" for a lark-cli command (larkcligate.go)
	Path   string // without /agent/v1 and the query string; a lark-cli command's words joined by "/"
	Query  string
	Body   string // JSON text, a file's content (@file, cut), or "上传文件 X"

	CLI  bool     // lark-cli
	Risk string   // lark-cli's own risk level for a "CLI" call: read | write | high-risk-write ("" unknown)
	Args []string // lark-cli's arguments, for the phone card
}

// larkVerdict: what the gate makes of a whole Bash command.
type larkVerdict struct {
	calls    []larkCall
	deny     string // why the command is refused
	other    bool   // something besides gated calls and filters: the usual permission flow decides
	unsure   bool   // command substitution / unknown variables: fine for writes (the user sees them), not for reads
	unparsed bool   // the command could not be split into its parts at all
	cliWrite bool   // a lark-cli call that is not a known read, even in a command the gate cannot follow
}

var (
	larkFilters = map[string]bool{"jq": true, "head": true, "tail": true, "grep": true, "egrep": true, "wc": true, "sort": true, "uniq": true, "cut": true, "tr": true, "column": true,
		// and commands that only print
		"echo": true, "printf": true, "true": true, "date": true, "which": true, "type": true, "cd": true}
	// curl flags a gated command passes on that cannot leak the token or reach another host, with whether they take a value.
	gateCurlFlags = map[string]bool{"--url-query": true, "-G": false, "--get": false, "--data-urlencode": true, "-d": true, "--data": true,
		"--data-raw": true, "-o": true, "--output": true, "-i": false, "--include": false, "-m": true, "--max-time": true, "-s": false,
		"-S": false, "-f": false, "--compressed": false, "-H": true, "--header": true, "--upload": true, "-X": true, "--request": true}
)

// classifyLark reads a Bash command against the command gates (curl / wget aimed at one's API is refused); cwd
// resolves @file bodies, risk tells lark-cli's reads from its writes (nil without lark-cli: its commands are all
// confirmed).
func classifyLark(cmd string, gates []proto.CommandGate, cwd string, risk larkRisk) larkVerdict {
	var v larkVerdict
	for _, g := range gates {
		for _, name := range g.Secret {
			if name != "" && strings.Contains(cmd, name) {
				v.deny = "不要读取、打印或直接使用 " + name + "：" + g.Title + "一律用 " + g.Command + "，它自己带凭据。"
				return v
			}
		}
	}
	if strings.Contains(cmd, "/proc/") && strings.Contains(cmd, "environ") {
		v.deny = "不要读取进程的环境变量（/proc/*/environ）：里面有凭据。"
		return v
	}
	if strings.Contains(cmd, ".lark-cli/") || strings.HasSuffix(cmd, ".lark-cli") {
		v.deny = "不要读或改 lark-cli 的配置和凭据（~/.lark-cli）：飞书用 lark-cli 命令，它自己带登录。"
		return v
	}
	segs, ok := shellSegments(cmd)
	if !ok {
		v.other, v.unparsed = true, true
		return v
	}
	vars := map[string]string{}
	for _, s := range segs {
		if s.subst {
			v.unsure = true
		}
		words := s.words
		// Leading assignments: alone they set a variable for later words; before ol only the account / timeout.
		var env []string
		for len(words) > 0 && isAssignment(words[0]) {
			env = append(env, words[0])
			words = words[1:]
		}
		if len(words) == 0 {
			for _, a := range env {
				k, val, _ := strings.Cut(a, "=")
				vars[k] = val
			}
			continue
		}
		// `timeout 20 ol …` (the prompt asks for timeouts), `command -v ol`.
		if len(words) > 2 && words[0] == "timeout" && regexp.MustCompile(`^[0-9.]+[smh]?$`).MatchString(words[1]) {
			words = words[2:]
		}
		if len(words) > 1 && words[0] == "command" && (words[1] == "-v" || words[1] == "-V") {
			words = []string{"which"}
		}
		name := words[0]
		gate := -1
		if (name == "bash" || name == "sh") && len(words) > 1 {
			if i := gateOf(gates, words[1]); i >= 0 {
				gate, words = i, words[1:]
			}
		}
		if gate < 0 {
			gate = gateOf(gates, name)
		}
		switch {
		case isLarkCLI(name):
			if len(env) > 0 {
				v.other = true
			}
			c, deny, ok := parseLarkCLI(words[1:], risk)
			if deny != "" {
				v.deny = deny
				return v
			}
			if !ok {
				v.other, v.cliWrite = true, true
				continue
			}
			if s.redirect != "" && !safeRedirect(s.redirect) {
				v.other = true
			}
			if !c.cliRead() {
				v.cliWrite = true
			}
			v.calls = append(v.calls, c)
		case gate >= 0:
			g := gates[gate]
			for _, a := range env {
				if k, _, _ := strings.Cut(a, "="); !slices.Contains(g.AllowedEnv, k) {
					v.other = true
				}
			}
			c, deny, ok := parseGateCall(g, words[1:], vars, cwd)
			if deny != "" {
				v.deny = deny
				return v
			}
			if !ok {
				v.other = true
				continue
			}
			c.Gate = gate
			if s.redirect != "" && !safeRedirect(s.redirect) {
				v.other = true
			}
			v.calls = append(v.calls, c)
		case name == "curl" || name == "wget" || name == "http" || name == "xh":
			if g, ok := gateAimed(gates, s.text); ok {
				v.deny = "不要直接 curl " + g.Title + " 的接口：用 " + g.Command + "，写操作要先在手机上确认。"
				return v
			}
			v.other = true
		case larkFilters[name] && len(env) == 0 && (s.redirect == "" || safeRedirect(s.redirect)):
		default:
			v.other = true
			if larkCLIRe.MatchString(s.text) {
				v.cliWrite = true // lark-cli inside a loop, a subshell, xargs…: its risk is unknown
			}
		}
	}
	if len(v.calls) == 0 {
		v.other = true
	}
	return v
}

func isAssignment(w string) bool {
	k, _, ok := strings.Cut(w, "=")
	return ok && k != "" && regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`).MatchString(k)
}

// safeRedirect: output into /tmp, or stderr folded or dropped.
func safeRedirect(r string) bool {
	for _, t := range strings.Fields(r) {
		t = strings.TrimLeft(t, "0123456789&>")
		if t == "" || t == "/dev/null" || strings.HasPrefix(t, "/tmp/") {
			continue
		}
		return false
	}
	return true
}

// gateOf is the gate whose command or script name is, -1 for none.
func gateOf(gates []proto.CommandGate, name string) int {
	for i, g := range gates {
		if g.Command != "" && name == g.Command || g.Script != "" && (name == g.Script || strings.HasSuffix(name, "/"+g.Script)) {
			return i
		}
	}
	return -1
}

// gateAimed: text reaches a gate's API (its base's host, or its path prefix).
func gateAimed(gates []proto.CommandGate, text string) (proto.CommandGate, bool) {
	for _, g := range gates {
		if h := larkHost(g.Env[g.BaseEnv]); h != "" && strings.Contains(text, h) || g.PathPrefix != "" && strings.Contains(text, g.PathPrefix) {
			return g, true
		}
	}
	return proto.CommandGate{}, false
}

// parseGateCall reads `METHOD PATH [BODY] [curl flags]` after a gated command.
func parseGateCall(g proto.CommandGate, args []string, vars map[string]string, cwd string) (larkCall, string, bool) {
	expand := func(s string) (string, bool) {
		if !strings.Contains(s, "$") {
			return s, true
		}
		out := regexp.MustCompile(`\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?`).ReplaceAllStringFunc(s, func(m string) string {
			k := strings.Trim(m, "${}")
			if val, ok := vars[k]; ok {
				return val
			}
			return m
		})
		return out, !strings.Contains(out, "$")
	}
	if len(args) < 2 || !httpMethod.MatchString(strings.ToUpper(args[0])) && !strings.Contains(args[0], "$") {
		return larkCall{}, "", false // a subcommand of its own (ol events …): not a call the rules know
	}
	method, ok1 := expand(strings.ToUpper(args[0]))
	path, ok2 := expand(args[1])
	if !ok1 || !ok2 {
		return larkCall{}, "", false
	}
	c := larkCall{Method: method}
	if g.PathPrefix != "" {
		path = strings.TrimPrefix(path, g.PathPrefix)
	}
	if !strings.HasPrefix(path, "/") {
		path = "/" + path
	}
	c.Path, c.Query, _ = strings.Cut(path, "?")
	rest := args[2:]
	if len(rest) > 0 && (strings.HasPrefix(rest[0], "{") || strings.HasPrefix(rest[0], "[")) {
		c.Body, rest = rest[0], rest[1:]
	} else if len(rest) > 0 && strings.HasPrefix(rest[0], "@") {
		c.Body, rest = readBodyFile(rest[0][1:], cwd), rest[1:]
	}
	for i := 0; i < len(rest); i++ {
		f := rest[i]
		switch f {
		case "-v", "--verbose", "--trace", "--trace-ascii", "--trace-time", "-K", "--config", "--libcurl", "-w", "--write-out", "-D", "--dump-header":
			return larkCall{}, "不要给 " + g.Command + " 加会打印请求头（含凭据）或改写请求的 curl 参数（" + f + "）。", false
		}
		name, val, inline := strings.Cut(f, "=")
		if strings.HasPrefix(f, "-X") && len(f) > 2 { // -XPOST
			name, val, inline = "-X", f[2:], true
		}
		takes, known := gateCurlFlags[name]
		if !known {
			return larkCall{}, "", false // a positional word would be another URL curl sends the token to
		}
		if takes && !inline {
			if i+1 >= len(rest) {
				return larkCall{}, "", false
			}
			i++
			val = rest[i]
		}
		switch name {
		case "-X", "--request":
			c.Method = strings.ToUpper(val) // curl takes the last -X
		case "-H", "--header":
			if h, _, _ := strings.Cut(val, ":"); !slices.Contains(g.Headers, strings.ToLower(strings.TrimSpace(h))) {
				return larkCall{}, "", false
			}
		case "--upload":
			c.Body = "上传文件 " + val
		case "-d", "--data", "--data-raw", "--data-urlencode":
			if c.Body == "" {
				c.Body = val
			}
		}
	}
	return c, "", true
}

func readBodyFile(p, cwd string) string {
	if !filepath.IsAbs(p) {
		p = filepath.Join(cwd, p)
	}
	b, err := os.ReadFile(p)
	if err != nil {
		return "（读不到 " + p + "）"
	}
	if len(b) > 4000 {
		b = append(b[:4000], "…"...)
	}
	return string(b)
}

var httpMethod = regexp.MustCompile(`^(GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS)$`)

// larkDecision is the gate's call on one call: its command gate's rules (the user's first, the hub put them there),
// or for a lark-cli command the configured rules and then lark-cli's own risk level (a rule for one:
// `{"method":"CLI","path":"im/+messages-send","action":"allow"}`).
func larkDecision(cfg proto.AssistantLark, c larkCall) string {
	if c.CLI && c.Method == "CLI" {
		if action, ok := matchLark(cfg.Rules, c); ok {
			return action
		}
		if c.Risk == "read" {
			return "allow"
		}
		return "confirm"
	}
	if c.CLI { // lark-cli api METHOD PATH: the configured rules, then reads go
		if action, ok := matchLark(cfg.Rules, c); ok {
			return action
		}
		if c.Method == "GET" || c.Method == "HEAD" {
			return "allow"
		}
		return "confirm"
	}
	if c.Gate < 0 || c.Gate >= len(cfg.Gates) {
		return "confirm"
	}
	return decideLark(cfg.Gates[c.Gate].Rules, c)
}

// decideLark: the action for a call, from the rules in order (the first match); none matching is confirmed.

func decideLark(rules []proto.LarkRule, c larkCall) string {
	if action, ok := matchLark(rules, c); ok {
		return action
	}
	return "confirm"
}

// matchLark is the first rule that matches the call.
func matchLark(rules []proto.LarkRule, c larkCall) (string, bool) {
	for _, r := range rules {
		if (r.Method == "*" || strings.EqualFold(r.Method, c.Method)) && pathMatches(r.Path, c.Path) && bodyMatches(r.Body, c.Body) {
			return r.Action, true
		}
	}
	return "", false
}

func pathMatches(pattern, path string) bool {
	p := strings.Split(strings.Trim(pattern, "/"), "/")
	s := strings.Split(strings.Trim(path, "/"), "/")
	for i, seg := range p {
		if seg == "**" {
			return true
		}
		if i >= len(s) || (seg != "*" && seg != s[i]) {
			return false
		}
	}
	return len(p) == len(s)
}

func bodyMatches(want map[string]any, body string) bool {
	if len(want) == 0 {
		return true
	}
	var got map[string]any
	if json.Unmarshal([]byte(body), &got) != nil {
		return false
	}
	for k, v := range want {
		if fmt.Sprint(got[k]) != fmt.Sprint(v) {
			return false
		}
	}
	return true
}

// larkPattern: the call's route with its ids blanked, what 本会话总是允许 remembers.
func larkPattern(c larkCall) string {
	segs := strings.Split(strings.Trim(c.Path, "/"), "/")
	for i, s := range segs {
		if regexp.MustCompile(`[0-9]`).MatchString(s) || len(s) > 24 {
			segs[i] = "*"
		}
	}
	return c.Method + " /" + strings.Join(segs, "/")
}

var larkActions = []struct {
	re   *regexp.Regexp
	what string
}{
	// lark-cli commands (larkcligate.go): "CLI /<domain>/<command>"
	{regexp.MustCompile(`^CLI /im/\+messages-send`), "发消息"},
	{regexp.MustCompile(`^CLI /im/\+messages-reply`), "回复消息"},
	{regexp.MustCompile(`^CLI /im/reactions/`), "表情回复"},
	{regexp.MustCompile(`^CLI /im/messages/delete`), "撤回消息"},
	{regexp.MustCompile(`^CLI /im/(messages/(forward|merge_forward)|threads/forward)`), "转发消息"},
	{regexp.MustCompile(`^CLI /im/messages/urgent`), "加急"},
	{regexp.MustCompile(`^CLI /im/`), "改群 / 会话"},
	{regexp.MustCompile(`^CLI /(markdown|slides|whiteboard|mindnotes)`), "写文档"},
	{regexp.MustCompile(`^CLI /task`), "改待办"},
	{regexp.MustCompile(`^CLI /approval`), "处理审批"},
	{regexp.MustCompile(`^CLI /calendar`), "建 / 改日程"},
	{regexp.MustCompile(`^CLI /(docs|sheets|wiki|drive|base)`), "写文档"},
	{regexp.MustCompile(`^CLI /mail`), "发 / 改邮件"},
}

// larkSummary is the phone card's text: what each write does, then its method, path and body.
func larkSummary(gates []proto.CommandGate, calls []larkCall) string {
	var b strings.Builder
	for i, c := range calls {
		if i > 0 {
			b.WriteString("\n\n")
		}
		what := "写操作"
		for _, a := range larkActions {
			if a.re.MatchString(c.Method + " " + c.Path) {
				what = a.what
				break
			}
		}
		if c.Gate >= 0 && c.Gate < len(gates) {
			for _, a := range gates[c.Gate].Actions {
				if re, err := regexp.Compile(a.Pattern); err == nil && re.MatchString(c.Method+" "+c.Path) {
					what = a.What
					break
				}
			}
		}
		if c.CLI {
			b.WriteString(larkCLIActor(c.Args) + "在飞书上" + what + larkRiskNote(c) + "\n" + prettyBody("lark-cli "+shellJoin(c.Args)))
			continue
		}
		b.WriteString("以你的身份在" + callTitle(gates, c) + "上" + what + "\n" + c.Method + " " + c.Path)
		if c.Query != "" {
			b.WriteString("?" + c.Query)
		}
		if body := prettyBody(c.Body); body != "" {
			b.WriteString("\n" + body)
		}
	}
	return b.String()
}

func prettyBody(body string) string {
	var v any
	if json.Unmarshal([]byte(body), &v) == nil {
		if b, err := json.MarshalIndent(v, "", "  "); err == nil {
			body = string(b)
		}
	}
	if r := []rune(body); len(r) > 2000 {
		body = string(r[:2000]) + "…"
	}
	return body
}

// larkGate decides an assistant Bash call (see the top of the file); nil leaves it to the usual permission flow.
func (n *Node) larkGate(ctx context.Context, in hookInput, ix proto.Interaction) (any, error) {
	var a struct {
		Command string `json:"command"`
	}
	if json.Unmarshal(in.ToolInput, &a) != nil || a.Command == "" {
		return nil, nil
	}
	decision, reason, err := n.larkCheck(ctx, in.SessionID, in.Cwd, a.Command, ix)
	if err != nil || decision == "" {
		return nil, err
	}
	return preToolDecision(decision, reason), nil
}

// larkCheck is the gate itself, for any agent: "allow" / "deny" with the reason to give the model, or "" when the
// command is not the gate's to decide (the usual permission flow). Writes are confirmed on the phone here, so a
// "deny" may carry the user's own words. Claude reaches it through the Bash PreToolUse hook (larkGate), Codex through
// the app-server's command approvals (assistant_codex.go).
func (n *Node) larkCheck(ctx context.Context, session, cwd, command string, ix proto.Interaction) (string, string, error) {
	cfg := n.assistantLark(ctx)
	v := classifyLark(command, cfg.Gates, cwd, n.larkCLIRisk(cfg))
	if v.deny != "" {
		return "deny", v.deny, nil
	}
	if v.other {
		// A command the gate cannot follow (loops, $(…), scripts) that still calls a gated command with a write: the
		// phone confirms it here, whole, whatever the permission mode (bypassPermissions would otherwise run it unasked).
		g, write := gateWrite(cfg.Gates, command)
		if write || v.cliWrite || v.unparsed && larkCLIRe.MatchString(command) {
			title := "飞书" // lark-cli's
			if write {
				title = g.Title
			}
			ix.Kind, ix.ToolName = proto.IxPermission, title
			ix.Summary = "以你的身份在" + title + "上写（命令较复杂，整条显示）\n" + prettyBody(command)
			return n.confirmLark(ctx, session, ix, nil)
		}
		return "", "", nil
	}
	var ask []larkCall
	for _, c := range v.calls {
		switch larkDecision(cfg, c) {
		case "deny":
			return "deny", "这个操作按配置不允许（" + c.Method + " " + c.Path + "）。", nil
		case "allow":
		default:
			if !n.larkAlways(session, larkPattern(c)) {
				ask = append(ask, c)
			}
		}
	}
	if len(ask) == 0 {
		if v.unsure {
			return "", "", nil // reads, but $(…) could run anything: the usual flow asks about the whole command
		}
		return "allow", "读操作", nil
	}
	ix.Kind, ix.ToolName, ix.Summary = proto.IxPermission, callTitle(cfg.Gates, ask[0]), larkSummary(cfg.Gates, ask)
	return n.confirmLark(ctx, session, ix, ask)
}

// gateWrite: a gated command (or its script) called with a method that is not a read, anywhere in a command.
func gateWrite(gates []proto.CommandGate, command string) (proto.CommandGate, bool) {
	for _, g := range gates {
		var names []string
		if g.Command != "" {
			names = append(names, regexp.QuoteMeta(g.Command))
		}
		if g.Script != "" {
			names = append(names, `\S*/`+regexp.QuoteMeta(path.Base(g.Script)))
		}
		if len(names) == 0 {
			continue
		}
		re := regexp.MustCompile("(?i)(^|[\\s;&|(`])(" + strings.Join(names, "|") + ")\\s+(POST|PUT|PATCH|DELETE|\"?\\$)")
		if re.MatchString(command) {
			return g, true
		}
	}
	return proto.CommandGate{}, false
}

// callTitle is what the phone card names as the place a call acts on.
func callTitle(gates []proto.CommandGate, c larkCall) string {
	if c.Gate >= 0 && c.Gate < len(gates) && gates[c.Gate].Title != "" {
		return gates[c.Gate].Title
	}
	return "飞书" // lark-cli
}

// confirmLark asks the phone; "本会话总是允许" remembers the calls' routes (not for whole commands).
func (n *Node) confirmLark(ctx context.Context, session string, ix proto.Interaction, ask []larkCall) (string, string, error) {
	res, ok, err := n.ask(ctx, ix)
	if err != nil {
		return "", "", err
	}
	if !ok || res.Allow == nil || !*res.Allow {
		msg := res.Message
		if msg == "" {
			msg = "用户没有同意这个飞书写操作，没有执行。"
		}
		return "deny", msg, nil
	}
	if res.Always {
		for _, c := range ask {
			n.rememberLarkAlways(session, larkPattern(c))
		}
	}
	return "allow", "用户在手机上同意了", nil
}

func preToolDecision(decision, reason string) any {
	return map[string]any{"hookSpecificOutput": map[string]any{
		"hookEventName": "PreToolUse", "permissionDecision": decision, "permissionDecisionReason": reason,
	}}
}

func larkHost(base string) string {
	h := base
	if i := strings.Index(h, "://"); i >= 0 {
		h = h[i+3:]
	}
	h, _, _ = strings.Cut(h, "/")
	return h
}

func (n *Node) larkAlways(session, pattern string) bool {
	n.mu.Lock()
	defer n.mu.Unlock()
	return n.larkAllowed[session+" "+pattern]
}

func (n *Node) rememberLarkAlways(session, pattern string) {
	n.mu.Lock()
	defer n.mu.Unlock()
	if n.larkAllowed == nil {
		n.larkAllowed = map[string]bool{}
	}
	n.larkAllowed[session+" "+pattern] = true
}

// assistantLark asks the hub for Open Lark's base, token and gate rules, at most once a minute (the token may
// rotate); an empty config when the hub has none or is unreachable (no env, ol fails with a clear error).
func (n *Node) assistantLark(ctx context.Context) proto.AssistantLark {
	n.mu.Lock()
	cached, at := n.larkCfg, n.larkCfgAt
	n.mu.Unlock()
	if time.Since(at) < time.Minute || n.peer == nil {
		return cached
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	var cfg proto.AssistantLark
	if err := n.peer.Call(ctx, "assistant.lark", map[string]any{}, &cfg); err != nil {
		n.logger.Printf("assistant: Open Lark config from hub: %v", err) // never the config itself
		return cached
	}
	n.mu.Lock()
	n.larkCfg, n.larkCfgAt = cfg, time.Now()
	n.mu.Unlock()
	return cfg
}

// assistantLarkEnv puts the skills in the assistant's directory (the user's from ~/.jarvis/skills, linked, the
// built-in ones and the plugins', assistantskills) and gives its process what its gated commands need: each gate's
// command on PATH (a wrapper running the skill's script, when the skill is there) and its credentials, only in this
// process's environment. Without a config from the hub the commands say their API is not reachable.
func (n *Node) assistantLarkEnv(cwd string) []string {
	skills := filepath.Join(cwd, ".claude", "skills")
	if err := assistantskills.Sync(skills, assistantskills.UserDir(), n.signedInConnectors(), n.logger.Printf); err != nil {
		n.logger.Printf("assistant: skills: %v", err)
	}
	bin := filepath.Join(n.dir, "assistant-bin")
	_ = os.MkdirAll(bin, 0o755)
	env := []string{"PATH=" + bin + string(os.PathListSeparator) + os.Getenv("PATH"), "JARVIS_ASSISTANT_BIN=" + bin}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	cfg := n.assistantLark(ctx)
	wrote := map[string]bool{}
	for _, g := range cfg.Gates {
		if !safeCommandName(g.Command) || g.Script == "" {
			continue
		}
		script := filepath.Join(skills, filepath.FromSlash(g.Script))
		if !fileExists(script) || !strings.HasPrefix(filepath.Clean(script), filepath.Clean(skills)+string(os.PathSeparator)) {
			continue
		}
		wrapper := "#!/bin/sh\n" + gateWrapperMark + " (" + g.Title + ", node/larkgate.go)\nexec bash " + shellQuote(script) + " \"$@\"\n"
		_ = os.WriteFile(filepath.Join(bin, g.Command), []byte(wrapper), 0o755)
		wrote[g.Command] = true
		keys := make([]string, 0, len(g.Env))
		for k := range g.Env {
			keys = append(keys, k)
		}
		slices.Sort(keys)
		for _, k := range keys {
			if envName.MatchString(k) && !strings.HasPrefix(k, "PERSONA_") && !strings.HasPrefix(k, "JARVIS_") && k != "PATH" {
				env = append(env, k+"="+g.Env[k])
			}
		}
	}
	// A gate gone (the plugin switched off, the skill removed): its command goes too.
	if ents, err := os.ReadDir(bin); err == nil {
		for _, e := range ents {
			if wrote[e.Name()] {
				continue
			}
			p := filepath.Join(bin, e.Name())
			if b, err := os.ReadFile(p); err == nil && (strings.Contains(string(b), gateWrapperMark) || strings.Contains(string(b), "Open Lark's helper")) {
				_ = os.Remove(p)
			}
		}
	}
	n.writeLarkCLIWrapper(bin, cfg.CLI) // lark-cli, when hub.json has lark.cli (larkcligate.go)
	return env
}

const gateWrapperMark = "# a skill's gated command"

var envName = regexp.MustCompile(`^[A-Z_][A-Z0-9_]*$`)

// safeCommandName: a plain file name for a command on PATH.
func safeCommandName(s string) bool {
	return regexp.MustCompile(`^[a-z][a-z0-9_-]{0,31}$`).MatchString(s) && s != "lark-cli"
}
