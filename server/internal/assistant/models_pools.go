package assistant

import (
	"context"
	"errors"
	"slices"
	"strings"

	"github.com/nwverse/persona/server/internal/assistantwire"
	"github.com/nwverse/persona/server/internal/i18n"
	"github.com/nwverse/persona/server/internal/proto"
)

// Uses on execution pools (#18453, docs/assistant/model-config.md "Uses on pools"): a use's record names a pool
// (ModelBinding.Pool) instead of a provider, model and effort, and the pool is read each time the use runs, so an
// edit of the pool reaches every use that names it. A use under a category that names nothing follows its category,
// pool or not. What a use may run on is checked in one place, poolFits: when a use picks a pool, when a pool a use
// names is edited, and when the use runs. A pool says what runs, never how a use runs it: the permission mode and
// the Claude profile stay the use's.

// bindingPool is the pool a record's binding b runs on: its Pool when it names no provider, model or effort; ""
// when it names no pool, or names one of those beside it (an older app's or a model profile's direct pick, which
// wins).
func bindingPool(b ModelBinding) string {
	if b.Provider != "" || b.Model != "" || b.Effort != "" {
		return ""
	}
	return b.Pool
}

// poolOnlyUse: a built-in use under a category that had no record of its own before pools. It names a pool or
// follows its category, never a provider (pools only, #18453).
func poolOnlyUse(id string) bool {
	if directModelRecord(id) {
		return false
	}
	i := slices.IndexFunc(modelPurposes, func(p ModelPurpose) bool { return p.ID == id })
	return i >= 0 && modelPurposes[i].Parent != ""
}

// poolUnusableError is a use whose pool cannot be read: gone (a pool a use names is never deleted or rolled away, so
// only a store from elsewhere gets here) or offering nothing the use could run on. Settings shows it as the use's
// status instead of failing the whole page.
type poolUnusableError struct{ err error }

func (e poolUnusableError) Error() string { return e.err.Error() }
func (e poolUnusableError) Unwrap() error { return e.err }

// poolUnusable says whether err is a use's pool offering nothing it may run on: the use's status, not a failure of
// whatever reads the configuration (Settings, a provider's delete or hide).
func poolUnusable(err error) bool { return errors.As(err, new(poolUnusableError)) }

// poolInUseError refuses to delete or roll away a pool that uses name: they would have nothing to run on.
type poolInUseError struct {
	pool proto.ExecutionPoolID
	uses []string // their names
}

func (e poolInUseError) Error() string {
	return "execution pool " + e.pool.String() + " is in use by " + strings.Join(e.uses, ", ")
}

// runPoolModel is what p runs on while its record (own) names pool: the pool's first candidate p takes now. When
// none does (a key gone, a launcher removed since the pool was picked) the use does not run, saying why, rather than
// run on something the pool does not list or a rule forbids.
func (s *Service) runPoolModel(ctx context.Context, p ModelPurpose, base, own ModelBinding, pool string) (ModelBinding, error) {
	ep, ok := s.lookupEffectivePool(ctx, pool)
	if !ok {
		return ModelBinding{Pool: pool}, poolUnusableError{i18n.Err("assistant-models.err_pool_missing", i18n.Args{"pool": pool})}
	}
	b, err := s.poolModel(ctx, p, base, own, ep.config, nil)
	if err != nil {
		return ModelBinding{Pool: pool}, poolUnusableError{err}
	}
	return b, nil
}

// poolModel is what p runs on when its record own names pool cfg: the first of cfg's candidates p takes, on the
// first provider of it p takes (poolProviderIDs). providers set: checked as a pick and a pool edit are (poolFits), p
// as modelPurpose shows it; nil: as a run is.
func (s *Service) poolModel(ctx context.Context, p ModelPurpose, base, own ModelBinding, cfg proto.ExecutionPoolConfig, providers []ModelProvider) (ModelBinding, error) {
	if cfg.Kind == proto.ExecutionPoolNode && cfg.MemberMode == proto.PoolMembersExplicit && p.Kind == "launcher" && p.MachineID != "" && !slices.Contains(cfg.Machines, p.MachineID) {
		// The use runs on its own computer (the main chat's, say): a pool of other computers cannot serve it.
		return ModelBinding{}, i18n.Err("assistant-models.err_pool_machine", i18n.Args{"pool": cfg.ID.String(), "machine": p.MachineID})
	}
	var last error
	for _, c := range poolCandidates(cfg) {
		for _, provider := range s.poolProviderIDs(ctx, cfg.Kind, c) {
			b := poolBinding(p, base, own, cfg, c, provider)
			if last = s.poolFits(ctx, p, b, providers); last == nil {
				return b, nil
			}
		}
	}
	if last == nil {
		last = i18n.Err("assistant-models.err_provider_missing")
	}
	return ModelBinding{}, i18n.Err("assistant-models.err_pool_no_fit", i18n.Args{"pool": cfg.ID.String(), "error": i18n.Localize(last, s.requestCtxLang(ctx))})
}

// poolBinding is candidate c of pool cfg on provider as p runs it: the candidate's model and effort, p's own
// permission mode (else what it inherits, on the same provider) and Claude profile. A candidate's permission mode is
// the pool's for the tasks it starts, never a use's: the Inbox AI twin, say, never takes a candidate's bypass mode.
func poolBinding(p ModelPurpose, base, own ModelBinding, cfg proto.ExecutionPoolConfig, c proto.ExecutionPoolCandidate, provider string) ModelBinding {
	b := ModelBinding{
		Provider:       provider,
		Model:          strings.TrimSpace(c.Spec.Model),
		Effort:         strings.TrimSpace(c.Spec.Effort),
		PermissionMode: own.PermissionMode,
		ConfigDir:      own.ConfigDir,
		Pool:           cfg.ID.String(),
	}
	if b.PermissionMode == "" && provider == base.Provider {
		b.PermissionMode = base.PermissionMode
	}
	if b.ConfigDir == "" {
		b.ConfigDir = base.ConfigDir
	}
	return purposeDefaults(p, b)
}

// poolFits is every rule on what use p may run on b, a pool candidate on one provider: an external adapter never
// serves a use; Claude's desktop app starts Agents' sessions only (models_desktop.go); the In-meeting conversation
// runs on Claude Code's CLI only (models_room.go); a use the hub calls itself is callable (an address, a model, a
// key). With providers (a pick, a pool edit) also what Settings checks for a pick of b (validateModel), which may
// ask a computer; without (a run) nothing that does.
func (s *Service) poolFits(ctx context.Context, p ModelPurpose, b ModelBinding, providers []ModelProvider) error {
	if err := checkExternalPurpose(b); err != nil {
		return err
	}
	if p.ID != "agent.new" && s.desktopAppProvider(ctx, b.Provider) {
		return i18n.Err("assistant-models.err_provider_unsupported")
	}
	if p.ID == purposeMeetingRoom {
		known := providers
		if known == nil {
			known = s.modelProviders(ctx)
		}
		if !s.roomClaudeCode(ctx, p.MachineID, b.Provider, known) {
			return errMeetingRoomClaudeOnly
		}
	}
	if p.Kind == "api" && !s.modelUsable(ctx, b) {
		return i18n.Err("assistant-models.err_not_callable")
	}
	if providers != nil {
		return s.validateModel(ctx, p, b, providers)
	}
	return nil
}

// pickPool is pool named (an id or an alias) as use p's record names it: by id, and only a saved pool, so what the
// use runs on cannot change when the legacy settings a synthesized pool mirrors do (saving the pool keeps it).
func (s *Service) pickPool(ctx context.Context, p ModelPurpose, named string) (proto.ExecutionPoolConfig, error) {
	if p.Kind == "plugin" {
		return proto.ExecutionPoolConfig{}, i18n.Err("assistant-models.err_pool_plugin")
	}
	ep, ok := s.lookupEffectivePool(ctx, named)
	if !ok {
		return proto.ExecutionPoolConfig{}, i18n.Err("assistant-execution.err_pool_not_found")
	}
	if !ep.materialized {
		return proto.ExecutionPoolConfig{}, i18n.Err("assistant-models.err_pool_not_saved", i18n.Args{"pool": ep.config.ID.String()})
	}
	return ep.config, nil
}

// poolNamer is a use whose own record names a pool.
type poolNamer struct {
	id  string
	own ModelBinding
}

// poolNamers are the uses whose own records name a pool, by pool: every built-in use, each scheduled task's own and
// each extension's (a voice plugin's picks its plugin's models, never a pool).
func (s *Service) poolNamers(ctx context.Context) (map[proto.ExecutionPoolID][]poolNamer, error) {
	ids := []string{}
	for _, p := range modelPurposes {
		ids = append(ids, p.ID)
	}
	tasks := s.taskViews(ctx)
	if tasks == nil {
		return nil, i18n.Err("assistant-models.err_read_tasks")
	}
	for _, t := range tasks {
		ids = append(ids, "task."+t.ID)
	}
	for _, x := range s.modelExtensions(ctx) {
		ids = append(ids, assistantwire.ExtensionPurposePrefix+x.StorageKey())
	}
	out := map[proto.ExecutionPoolID][]poolNamer{}
	for _, id := range ids {
		r, err := s.modelRecord(ctx, id)
		if err != nil {
			return nil, err
		}
		if pool := bindingPool(r.Binding); pool != "" {
			out[proto.ExecutionPoolID(pool)] = append(out[proto.ExecutionPoolID(pool)], poolNamer{id: id, own: r.Binding})
		}
	}
	return out, nil
}

// poolInUse is the error for pool that namers name, nil when none does.
func (s *Service) poolInUse(ctx context.Context, pool proto.ExecutionPoolID, namers []poolNamer) error {
	if len(namers) == 0 {
		return nil
	}
	uses := make([]string, 0, len(namers))
	for _, n := range namers {
		name := n.id
		if p, err := s.modelPurposeDef(ctx, n.id); err == nil {
			name = p.Name
		}
		uses = append(uses, name)
	}
	return poolInUseError{pool: pool, uses: uses}
}

// checkPoolUses refuses pool cfg, as it is about to be saved, when a use that names it would have nothing on it to
// run on.
func (s *Service) checkPoolUses(ctx context.Context, cfg proto.ExecutionPoolConfig, namers []poolNamer) error {
	if len(namers) == 0 {
		return nil
	}
	providers := s.modelProviders(ctx)
	for _, n := range namers {
		p, err := s.modelPurpose(ctx, n.id, providers)
		if err != nil {
			return err
		}
		base, _, err := s.modelBaseline(ctx, p)
		if err != nil && !poolUnusable(err) {
			return err
		}
		if _, err := s.poolModel(ctx, p, base, n.own, cfg, providers); err != nil {
			return i18n.Err("assistant-models.err_pool_use_unfit", i18n.Args{"use": p.Name, "error": i18n.Localize(err, s.requestCtxLang(ctx))})
		}
	}
	return nil
}
