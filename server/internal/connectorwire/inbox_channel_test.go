package connectorwire

import (
	"strings"
	"testing"
)

func TestThingChannelUsable(t *testing.T) {
	if got, ok := (&ThingChannel{ID: "room-1", Kind: "group", Name: "  Release room "}).Usable(); !ok || got != (ThingChannel{ID: "room-1", Kind: "group", Name: "Release room"}) {
		t.Fatalf("a channel that holds: %+v %v", got, ok)
	}
	if _, ok := (&ThingChannel{ID: "x", Kind: "a_1"}).Usable(); !ok {
		t.Fatal("a channel without a name does not hold")
	}
	var none *ThingChannel
	for name, c := range map[string]*ThingChannel{
		"nil":              none,
		"no id":            {Kind: "group"},
		"a long id":        {ID: strings.Repeat("x", ChannelIDMost+1), Kind: "group"},
		"a control id":     {ID: "a\nb", Kind: "group"},
		"no kind":          {ID: "x"},
		"an upper kind":    {ID: "x", Kind: "Group"},
		"a digit first":    {ID: "x", Kind: "1group"},
		"a spaced kind":    {ID: "x", Kind: "a group"},
		"a long kind":      {ID: "x", Kind: strings.Repeat("a", 33)},
		"a long name":      {ID: "x", Kind: "group", Name: strings.Repeat("名", ChannelNameMost+1)},
		"a multiline name": {ID: "x", Kind: "group", Name: "a\nb"},
	} {
		if got, ok := c.Usable(); ok {
			t.Errorf("%s holds: %+v", name, got)
		}
	}
	if _, ok := (&ThingChannel{ID: "x", Kind: "group", Name: strings.Repeat("名", ChannelNameMost)}).Usable(); !ok {
		t.Error("a name of the most characters does not hold")
	}
}
