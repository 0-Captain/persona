package devices

import (
	"bytes"
	"encoding/json"
	"strings"

	"github.com/nwverse/persona/server/internal/channel"
	"github.com/nwverse/persona/server/internal/devicewire"
	"github.com/nwverse/persona/server/internal/msgorigin"
	"github.com/nwverse/persona/server/internal/msgorigin/msgoriginadapt"
	"github.com/nwverse/persona/server/internal/proto"
)

// originManager is the Manager this manager's message_origin stamps name (#21045).
const originManager = "devices"

// messageOriginParams settles message_origin on a session.send or session.send_once the hub relays (device.call),
// beside owner_input (owner_input.go) and from the same verified provenance (#21045, docs/assistant/assistant.md
// "Message origin"). Only the hub's verified client operation (trustedHumanInput) makes it the owner's: owner_voice
// when its client_msg_id carries the voice channel's mark, else owner_device, whatever the params said. Otherwise what
// the caller put there (a manager's stamp) is read as a peer's, so an owner origin is unknown. A send nobody stamped is
// agents_api when a client of the hub that is not a person's verified full device made it (a link, a token, an
// extension through POST /api/v1/sessions/{mid}/{sid}/messages), else a manager's (an older one, a module): its
// message source's kind, else unknown. Informative only: nothing routes or authorizes by it.
func messageOriginParams(p devicewire.NodeCall, params json.RawMessage) (json.RawMessage, error) {
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(params, &fields); err != nil {
		return nil, err
	}
	if fields == nil {
		fields = make(map[string]json.RawMessage)
	}
	// Every key encoding/json would read as message_origin goes, not only the exact one (#9607's rule for owner_input).
	var claimed json.RawMessage
	for k, v := range fields {
		if strings.EqualFold(k, proto.ParamMessageOrigin) {
			if k == proto.ParamMessageOrigin || claimed == nil {
				claimed = v
			}
			delete(fields, k)
		}
	}
	var origin proto.MessageOrigin
	switch {
	case trustedHumanInput(p):
		var id struct {
			ClientMsgID string `json:"client_msg_id"`
		}
		_ = json.Unmarshal(params, &id) // no id: not the voice conversation's
		o := msgorigin.OriginOwnerDevice()
		if channel.FromClientMsgID(id.ClientMsgID, []string{voiceChannel}) != "" {
			o = msgorigin.OriginOwnerVoice()
		}
		origin = msgoriginadapt.Stamp(o)
		origin.Manager = originManager
	case len(claimed) > 0 && string(claimed) != "null":
		_ = json.Unmarshal(claimed, &origin) // what does not decode is no origin: unknown below
		origin.Origin = msgoriginadapt.Stamp(msgoriginadapt.FromPeer(origin.Origin)).Origin
	case p.Caller != nil && p.Caller.Kind != "system":
		// A client of the hub that is not a person's verified full device: a link, a token, an extension.
		origin = msgoriginadapt.Stamp(msgorigin.OriginAgentsAPI())
		origin.Manager = originManager
	default:
		// A manager that named none (an older one, a module): its message source's kind, else unknown.
		var src struct {
			Source *proto.MessageSource `json:"message_source"`
		}
		_ = json.Unmarshal(params, &src) // a source that does not decode is none: unknown
		origin = msgoriginadapt.Stamp(msgoriginadapt.FromSource(src.Source))
		origin.Manager = originManager
	}
	raw, err := json.Marshal(origin)
	if err != nil {
		return nil, err
	}
	fields[proto.ParamMessageOrigin] = raw
	// Without HTML escaping, so the text the node reads keeps its bytes as they came (<persona-context …>).
	var out bytes.Buffer
	enc := json.NewEncoder(&out)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(fields); err != nil {
		return nil, err
	}
	return bytes.TrimSuffix(out.Bytes(), []byte("\n")), nil
}

// voiceChannel is the voice conversation's channel id (channel.Reserved): the client_msg_id mark of what it sends.
const voiceChannel = "voice"
