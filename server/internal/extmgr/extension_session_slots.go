package extmgr

import (
	"cmp"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"net/http"
	"sync"
	"time"

	"github.com/nwverse/persona/sdk/go/wire"
	"github.com/nwverse/persona/server/internal/buswire"
	"github.com/nwverse/persona/server/internal/extension"
	"github.com/nwverse/persona/server/internal/extwire"
	"github.com/nwverse/persona/server/internal/i18n"
	"github.com/nwverse/persona/server/internal/identity"
	"github.com/nwverse/persona/server/internal/proto"
)

// The session slots (UI version 14, #21056; docs/extensions/extensions.md "Session slots"): a session_section is drawn
// on an Agent session's page for that session (UIParams.session), and a session_badge puts a short text on a session's
// row and header. The apps ask for the badges of one list on screen at once (POST /api/v1/extensions/-/session-badges);
// the manager asks each session_badge contribution once for that batch (ui.session_badges), each within
// sessionBadgeCallTimeout and all of them within sessionBadgesTimeout, keeps each answer sessionBadgeKeep, leaves out
// what a slow or failing extension did not say, and does not ask one that failed again for sessionBadgeBackoff. Both
// slots read a session as the apps get it (Options.SessionsAsShown), and neither is ever given one hidden from
// extensions (sessionShownToExtensions): those are dropped before any extension is asked, and a section for one
// answers 404 as for a session that does not exist.

const (
	sessionBadgeCallTimeout = 800 * time.Millisecond
	sessionBadgesTimeout    = time.Second
	sessionBadgeKeep        = 30 * time.Second
	// sessionBadgeBackoff is how long a contribution whose call failed is not asked (sessionBadgeCache.fail).
	sessionBadgeBackoff = 30 * time.Second
	// sessionBadgeKept is how many answers the cache holds before it drops the expired ones.
	sessionBadgeKept = 4096
)

var (
	// errNoSession: a session section without its session, for one the manager does not know, or for one hidden
	// from extensions (the two are not told apart).
	errNoSession = i18n.Err("hub-extension_ui.no_session")
	// errUseSessionBadges: a session_badge asked for as a page; its badges come from …/-/session-badges.
	errUseSessionBadges = i18n.Err("hub-extension_ui.use_session_badges")
	// errTooManySessions: a batch of more than extension.SessionBadgesMost sessions.
	errTooManySessions = i18n.Err("hub-extension_ui.too_many_sessions", i18n.Args{"max": extension.SessionBadgesMost})
)

// sessionShownToExtensions says whether an extension may be told of session s, a row as the apps get it
// (Options.SessionsAsShown; docs/extensions/extensions.md "Never shown to extensions"): an Agent session, never an
// assistant or guest conversation (Assistant), a space's (the health space's or any other's, by its own space or its
// directory, as the hub's spaceSession has it), one in a folder set to Hide, or one marked deleted.
func sessionShownToExtensions(s *proto.Session) bool {
	return !s.Assistant && s.Space == "" && !identity.InSpace(s.Cwd) && !s.HiddenByDirectory() && !s.IsDeleted()
}

// uiSessionOf is what the session slots are told of s.
func uiSessionOf(machine string, s *proto.Session) extension.UISession {
	return extension.UISession{MachineID: machine, SessionID: s.SessionID, Title: s.Title, Agent: cmp.Or(s.Agent, "claude"),
		Cwd: s.Cwd, State: cmp.Or(s.State, proto.StateUnknown)}
}

// sessionsAsShown are computer machine's sessions ids names that extensions may be told of, by id: read as the apps
// get them (Options.SessionsAsShown), never from the devices' own rows, which lack the marks that hide a session
// (none without the port).
func (h *Manager) sessionsAsShown(ctx context.Context, machine string, ids []string) map[string]extension.UISession {
	out := map[string]extension.UISession{}
	if h.opts.SessionsAsShown == nil || len(ids) == 0 {
		return out
	}
	asked := make(map[string]bool, len(ids))
	for _, id := range ids {
		asked[id] = true
	}
	rows := h.opts.SessionsAsShown(ctx, machine, ids)
	for i := range rows {
		if s := &rows[i]; asked[s.SessionID] && sessionShownToExtensions(s) {
			out[s.SessionID] = uiSessionOf(machine, s)
		}
	}
	return out
}

// uiSession is session sid of computer machine (its id, or its name as a machine_section takes it) as a
// session_section is drawn for it; false when the computer or the session is unknown, or the session is hidden from
// extensions.
func (h *Manager) uiSession(ctx context.Context, machine, sid string) (*extension.UISession, bool) {
	if machine == "" || sid == "" {
		return nil, false
	}
	m := h.machineByID(machine)
	if m == nil {
		m = h.machineByName(machine)
	}
	if m == nil {
		return nil, false
	}
	s, ok := h.sessionsAsShown(ctx, m.cfg.ID, []string{sid})[sid]
	if !ok {
		return nil, false
	}
	return &s, true
}

// shownSessions are the sessions refs name that extensions may be told of, each once, in the request's order: an
// unknown computer or session, and a hidden one, is left out. Each computer's sessions are read once.
func (h *Manager) shownSessions(ctx context.Context, refs []wire.UISessionRef) []extension.UISession {
	type key struct{ machine, session string }
	wanted := map[string][]string{}
	seen := map[key]bool{}
	var order []key
	var machines []string
	for _, r := range refs {
		k := key{r.MachineID, r.SessionID}
		if k.machine == "" || k.session == "" || seen[k] {
			continue
		}
		seen[k] = true
		if wanted[k.machine] == nil {
			machines = append(machines, k.machine)
		}
		wanted[k.machine] = append(wanted[k.machine], k.session)
		order = append(order, k)
	}
	found := map[key]extension.UISession{}
	for _, machine := range machines {
		if h.machineByID(machine) == nil {
			continue
		}
		for sid, s := range h.sessionsAsShown(ctx, machine, wanted[machine]) {
			found[key{machine, sid}] = s
		}
	}
	out := make([]extension.UISession, 0, len(found))
	for _, k := range order {
		if s, ok := found[k]; ok {
			out = append(out, s)
		}
	}
	return out
}

// sessionBadgeSource is one session_badge contribution of a running extension, and how to ask it.
type sessionBadgeSource struct {
	extension, name, contribution string
	// revision tells one run of the extension from the next (its version): a cached answer is never another's.
	revision string
	ask      func(ctx context.Context, p extension.SessionBadgesParams) (extension.SessionBadgesResult, error)
}

// sessionBadgeSources are the session_badge contributions of the extensions that are on, in the registry's order,
// their names in l.
func (ps *extensions) sessionBadgeSources(l i18n.Lang) []sessionBadgeSource {
	var out []sessionBadgeSource
	if ps == nil {
		return out
	}
	for _, p := range ps.reg.List() {
		if !p.Record.Enabled || p.Problem != "" {
			continue
		}
		hp := ps.get(p.Record.ID)
		if hp == nil || hp.proc == nil {
			continue
		}
		name := p.Manifest.Name
		if snap := ps.reg.Snapshot(p.Record.ID); snap != nil && len(snap.L10n) > 0 {
			name = snap.L10n.Name(l, name)
		}
		proc := hp.proc
		for _, u := range p.Manifest.UIs() {
			if u.Placement != "session_badge" {
				continue
			}
			out = append(out, sessionBadgeSource{extension: p.Record.ID, name: name, contribution: u.ID, revision: p.Record.Version,
				ask: func(ctx context.Context, params extension.SessionBadgesParams) (extension.SessionBadgesResult, error) {
					return buswire.Call(ctx, proc, extwire.UISessionBadgesMethod, params)
				}})
		}
	}
	return out
}

// sessionBadgeCache keeps each contribution's answer about each session for sessionBadgeKeep, while the session reads
// the same (its fingerprint): a badge that says nothing is kept too, so a list drawn again asks no one. A contribution
// whose call failed (an error, no ui.session_badges, too late) is not asked again for sessionBadgeBackoff, so one bad
// extension does not hold every list for sessionBadgeCallTimeout. forget bumps the extension's generation: an answer
// asked for before it is drawn now but never kept, so one already on its way when the extension said ui.invalidate
// does not outlive it.
type sessionBadgeCache struct {
	mu      sync.Mutex
	entries map[sessionBadgeKey]sessionBadgeEntry
	// failed is when each contribution last failed (sessionBadgeBackoff).
	failed map[sessionBadgeSourceKey]time.Time
	// gens counts each extension's forgets, all the forgets of every extension ("").
	gens map[string]uint64
	all  uint64
}

type sessionBadgeKey struct{ extension, contribution, revision, locale, machine, session string }

type sessionBadgeSourceKey struct{ extension, contribution, revision string }

type sessionBadgeEntry struct {
	fingerprint string
	badge       *extension.SessionBadgeAnswer // nil: the extension has no badge for it
	at          time.Time
}

// sessionFingerprint changes whenever what an extension is told of s does.
func sessionFingerprint(s extension.UISession) string {
	sum := sha256.New()
	for _, f := range []string{s.Title, s.Agent, s.Cwd, s.State} {
		sum.Write([]byte(f))
		sum.Write([]byte{0})
	}
	return hex.EncodeToString(sum.Sum(nil)[:12])
}

// forget drops what the cache keeps of extension id ("" all), of its contribution ("" all of them), and its failures:
// it drew something new (ui.invalidate), restarted or went. What is being asked of it now is not kept when it answers.
func (c *sessionBadgeCache) forget(id, contribution string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if id == "" {
		c.all++
	} else {
		if c.gens == nil {
			c.gens = map[string]uint64{}
		}
		c.gens[id]++
	}
	for k := range c.entries {
		if (id == "" || k.extension == id) && (contribution == "" || k.contribution == contribution) {
			delete(c.entries, k)
		}
	}
	for k := range c.failed {
		if (id == "" || k.extension == id) && (contribution == "" || k.contribution == contribution) {
			delete(c.failed, k)
		}
	}
}

// generation is extension id's generation now: put keeps an answer only while it is the same.
func (c *sessionBadgeCache) generation(id string) uint64 {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.all + c.gens[id]
}

func (c *sessionBadgeCache) get(k sessionBadgeKey, fingerprint string, now time.Time) (sessionBadgeEntry, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	e, ok := c.entries[k]
	if !ok || e.fingerprint != fingerprint || now.Sub(e.at) >= sessionBadgeKeep || now.Before(e.at) {
		return sessionBadgeEntry{}, false
	}
	return e, true
}

// backingOff: source k failed less than sessionBadgeBackoff before now, and is not asked.
func (c *sessionBadgeCache) backingOff(k sessionBadgeSourceKey, now time.Time) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	at, ok := c.failed[k]
	return ok && now.Sub(at) < sessionBadgeBackoff && !now.Before(at)
}

// fail notes that source k failed at now, unless it was forgotten since gen.
func (c *sessionBadgeCache) fail(k sessionBadgeSourceKey, gen uint64, now time.Time) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.all+c.gens[k.extension] != gen {
		return
	}
	if c.failed == nil {
		c.failed = map[sessionBadgeSourceKey]time.Time{}
	}
	if len(c.failed) >= sessionBadgeKept {
		clear(c.failed)
	}
	c.failed[k] = now
}

// put keeps what source k.extension answered while its generation is still gen.
func (c *sessionBadgeCache) put(k sessionBadgeKey, e sessionBadgeEntry, gen uint64, now time.Time) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.all+c.gens[k.extension] != gen {
		return // forgotten while it was asked: the answer may be from before
	}
	delete(c.failed, sessionBadgeSourceKey{k.extension, k.contribution, k.revision})
	if c.entries == nil {
		c.entries = map[sessionBadgeKey]sessionBadgeEntry{}
	}
	if len(c.entries) >= sessionBadgeKept {
		for key, old := range c.entries {
			if now.Sub(old.at) >= sessionBadgeKeep || now.Before(old.at) {
				delete(c.entries, key)
			}
		}
		if len(c.entries) >= sessionBadgeKept {
			clear(c.entries)
		}
	}
	c.entries[k] = e
}

// sessionBadgeAnswer is what one source said of the sessions it was asked about, by session.
type sessionBadgeAnswer struct {
	source int
	badges map[[2]string]extension.SessionBadgeAnswer
}

// collect asks each source about the sessions it has no kept answer for, at once, and answers the badges in the
// sources' order, then the sessions'. A source that fails, answers late or answers something the apps do not draw
// contributes nothing for the sessions it was asked about (logf says why); what it answered in time is kept. A source
// that failed is left out for sessionBadgeBackoff (logged once for it), unless the caller went away first.
func (c *sessionBadgeCache) collect(ctx context.Context, sources []sessionBadgeSource, sessions []extension.UISession, locale string,
	now func() time.Time, logf func(string, ...any)) []wire.SessionBadge {
	if len(sources) == 0 || len(sessions) == 0 {
		return []wire.SessionBadge{}
	}
	caller := ctx
	ctx, cancel := context.WithTimeout(ctx, sessionBadgesTimeout)
	defer cancel()
	prints := make([]string, len(sessions))
	for i, s := range sessions {
		prints[i] = sessionFingerprint(s)
	}
	keyOf := func(src sessionBadgeSource, s extension.UISession) sessionBadgeKey {
		return sessionBadgeKey{src.extension, src.contribution, src.revision, locale, s.MachineID, s.SessionID}
	}
	got := make([]map[[2]string]extension.SessionBadgeAnswer, len(sources))
	answers := make(chan sessionBadgeAnswer, len(sources))
	asking := 0
	at := now()
	for i, src := range sources {
		got[i] = map[[2]string]extension.SessionBadgeAnswer{}
		var misses []extension.UISession
		var missPrints []string
		for j, s := range sessions {
			if e, ok := c.get(keyOf(src, s), prints[j], at); ok {
				if e.badge != nil {
					got[i][[2]string{s.MachineID, s.SessionID}] = *e.badge
				}
				continue
			}
			misses, missPrints = append(misses, s), append(missPrints, prints[j])
		}
		srcKey := sessionBadgeSourceKey{src.extension, src.contribution, src.revision}
		if len(misses) == 0 || c.backingOff(srcKey, at) {
			continue
		}
		gen := c.generation(src.extension)
		asking++
		go func(i int, src sessionBadgeSource, misses []extension.UISession, missPrints []string) {
			answer := sessionBadgeAnswer{source: i, badges: map[[2]string]extension.SessionBadgeAnswer{}}
			defer func() { answers <- answer }()
			cctx, ccancel := context.WithTimeout(ctx, sessionBadgeCallTimeout)
			defer ccancel()
			res, err := src.ask(cctx, extension.SessionBadgesParams{Contribution: src.contribution, Sessions: misses, Locale: locale})
			if err != nil {
				if caller.Err() != nil {
					return // the caller went: not the extension's failure
				}
				c.fail(srcKey, gen, now())
				if logf != nil {
					logf("extension %s: ui.session_badges for %s: %v: no badges for %v", src.extension, src.contribution, err, sessionBadgeBackoff)
				}
				return
			}
			asked := make(map[[2]string]bool, len(misses))
			for _, s := range misses {
				asked[[2]string{s.MachineID, s.SessionID}] = true
			}
			dropped := 0
			for _, b := range res.Badges {
				k := [2]string{b.MachineID, b.SessionID}
				if _, twice := answer.badges[k]; !asked[k] || twice || extension.CheckSessionBadge(b) != nil {
					dropped++
					continue
				}
				answer.badges[k] = b
			}
			if dropped > 0 && logf != nil {
				logf("extension %s: ui.session_badges for %s: %d badges the apps cannot draw (another session's, twice, or too long): left out",
					src.extension, src.contribution, dropped)
			}
			stamp := now()
			for j, s := range misses {
				e := sessionBadgeEntry{fingerprint: missPrints[j], at: stamp}
				if b, ok := answer.badges[[2]string{s.MachineID, s.SessionID}]; ok {
					e.badge = &b
				}
				c.put(keyOf(src, s), e, gen, stamp)
			}
		}(i, src, misses, missPrints)
	}
wait:
	for ; asking > 0; asking-- {
		select {
		case a := <-answers:
			for k, b := range a.badges {
				got[a.source][k] = b
			}
		case <-ctx.Done():
			break wait // the rest are too late: they are not drawn now (each call ends with ctx)
		}
	}
	out := []wire.SessionBadge{}
	for i, src := range sources {
		for _, s := range sessions {
			b, ok := got[i][[2]string{s.MachineID, s.SessionID}]
			if !ok {
				continue
			}
			out = append(out, wire.SessionBadge{Extension: src.extension, ExtensionName: src.name, Contribution: src.contribution,
				MachineID: s.MachineID, SessionID: s.SessionID, Text: b.Text, Tone: b.Tone, Tooltip: b.Tooltip})
		}
	}
	return out
}

// sessionBadgesRoute answers POST /api/v1/extensions/-/session-badges: the badges of the sessions of one list on
// screen, for a full device only (as drawing a slot is); an extension's or a scoped token never reaches it (the hub's
// route_scopes.txt).
func (h *Manager) sessionBadgesRoute(w http.ResponseWriter, r *http.Request) {
	if principalOf(r.Context()).Role != roleFull {
		writeExtensionResponseErr(w, r, http.StatusForbidden, i18n.ErrEnglish("extension-status.read_only_device"))
		return
	}
	var in wire.SessionBadgesRequest
	if !readExtensionJSON(w, r, &in) {
		return
	}
	if len(in.Sessions) > extension.SessionBadgesMost {
		writeExtensionResponseError(w, r, http.StatusBadRequest, "bad_request", errTooManySessions)
		return
	}
	l := h.requestLang(r)
	sessions := h.shownSessions(r.Context(), in.Sessions) // hidden ones go before any extension is asked
	badges := h.extensions.sessionBadges.collect(r.Context(), h.extensions.sessionBadgeSources(l), sessions, string(l), time.Now, h.extensions.logf)
	writeJSON(w, wire.SessionBadges{Badges: badges})
}
