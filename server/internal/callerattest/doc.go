// Package callerattest is how a node knows which session made a tool call it forwards: the closed set of caller
// attestations every context shares (#20717). Nothing decides on it yet; the manager records it for later policy work
// (#19440).
//
//persona:layer core shared
package callerattest
