// Package msgorigin is where one message delivered into a session came from: the closed set of origins every context
// shares (#21045), with the one rule every reader keeps: only the owner's own verified input is the owner's.
//
//persona:layer core shared
package msgorigin
