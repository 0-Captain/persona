// Package msgoriginadapt converts between msgorigin and the wire: a MessageSource's or a MessageOrigin's name, the
// MessageOrigin a delivery carries, and a log line. Every name it does not know is unknown; what a peer that cannot
// vouch for the owner says is never one of the owner's origins.
//
//persona:layer adapter
package msgoriginadapt
