package proto

// FeatureModelUsePools announces model uses on execution pools (#18453): a model_config purpose's binding may name a
// pool ("pool" on PATCH /api/v1/model-config/purposes/{id}), every built-in use has a record of its own that names
// a pool or follows its category, and a pool a use names is not deleted.
const FeatureModelUsePools = "model_use_pools"

func init() {
	Features = append(Features, FeatureModelUsePools)
}
