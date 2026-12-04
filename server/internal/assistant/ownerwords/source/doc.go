// Package source is owner_messages (#22324): the owner's own messages over a fixed window, from the Persona
// conversations and every reachable computer's Agent sessions, each with its source and why that is known. The rule
// for a line's source is source.go; the reading, from the nodes through the host, is reader.go; the search of a
// computer's own disk for a sender it no longer lists is disk.go. The assistant wires it up in owner_messages_wire.go
// (docs/assistant/assistant.md "What the owner said (`owner_messages`)").
//
//persona:layer application
package source
