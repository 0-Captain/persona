package imessagewire

import (
	"encoding/json"
	"testing"
	"time"
)

func TestValidChat(t *testing.T) {
	cases := []struct {
		id   string
		want bool
	}{
		{"imessage-0123456789ab", true},   // exactly 12 lowercase hex characters
		{"imessage-0123456789AB", false},  // uppercase hex is not the reader's id alphabet
		{"imessage-0123456789a", false},   // 11 hex characters
		{"imessage-0123456789abc", false}, // 13 hex characters
		{"other-0123456789ab", false},     // another prefix
		{"", false},                       // empty
		{"imessage-ffffffffffff", true},   // every allowed letter
		{"imessage-0123456789ag", false},  // g is not hex
		{"imessage--0123456789a", false},  // a missing character after the prefix
	}
	for _, tc := range cases {
		if got := ValidChat(tc.id); got != tc.want {
			t.Errorf("ValidChat(%q) = %v, want %v", tc.id, got, tc.want)
		}
	}
}

// fixedUTC is the same instant in every golden: the shapes carry time.Time and the wire format is RFC 3339 UTC.
var fixedUTC = time.Date(2026, 10, 30, 8, 0, 0, 0, time.UTC)

func mustMarshal(t *testing.T, v any) string {
	t.Helper()
	raw, err := json.Marshal(v)
	if err != nil {
		t.Fatalf("marshal %T: %v", v, err)
	}
	return string(raw)
}

func TestReaderJSONGolden(t *testing.T) {
	chatsPage := ChatsPage{
		Chats: []Chat{{
			ID:       "imessage-0123456789ab",
			Name:     "周末徒步",
			Group:    true,
			Members:  []Person{{Handle: "+15550102", Name: "李四"}, {Handle: "+15550100", Name: "张三"}},
			Services: []string{"iMessage", "SMS"},
			Last:     fixedUTC,
			Preview:  "你把+15550102加进了群聊",
			FromMe:   true,
			Unread:   3,
		}},
		More:   true,
		Before: "1793347200.imessage-0123456789ab",
	}
	wantChats := `{"chats":[{"id":"imessage-0123456789ab","name":"周末徒步","group":true,"members":[{"handle":"+15550102","name":"李四"},{"handle":"+15550100","name":"张三"}],"services":["iMessage","SMS"],"last":"2026-10-30T08:00:00Z","preview":"你把+15550102加进了群聊","from_me":true,"unread":3}],"more":true,"before":"1793347200.imessage-0123456789ab"}`
	if got := mustMarshal(t, chatsPage); got != wantChats {
		t.Errorf("ChatsPage JSON:\n got %s\nwant %s", got, wantChats)
	}

	messagesPage := MessagesPage{
		Chat: Chat{
			ID:       "imessage-0123456789ab",
			Name:     "周末徒步",
			Group:    true,
			Members:  []Person{{Handle: "+15550102", Name: "李四"}},
			Services: []string{"iMessage"},
			Last:     fixedUTC,
		},
		Messages: []Message{{
			ID:          "42",
			At:          fixedUTC,
			Kind:        "message",
			FromMe:      true,
			Sender:      &Person{Handle: "+15550102", Name: "李四"},
			Text:        "明天十点见",
			Service:     "iMessage",
			Attachments: []Attachment{{Kind: "image", Name: "photo.jpg", Mime: "image/jpeg", Size: 2048}},
			ReplyTo:     "周五下午三点见",
			Edited:      true,
			Unsent:      true,
			Unread:      true,
			Undecoded:   true,
		}},
		More:   true,
		Before: "1793347200.41",
	}
	wantMessages := `{"chat":{"id":"imessage-0123456789ab","name":"周末徒步","group":true,"members":[{"handle":"+15550102","name":"李四"}],"services":["iMessage"],"last":"2026-10-30T08:00:00Z"},"messages":[{"id":"42","at":"2026-10-30T08:00:00Z","kind":"message","from_me":true,"sender":{"handle":"+15550102","name":"李四"},"text":"明天十点见","service":"iMessage","attachments":[{"kind":"image","name":"photo.jpg","mime":"image/jpeg","size":2048}],"reply_to":"周五下午三点见","edited":true,"unsent":true,"unread":true,"undecoded":true}],"more":true,"before":"1793347200.41"}`
	if got := mustMarshal(t, messagesPage); got != wantMessages {
		t.Errorf("MessagesPage JSON:\n got %s\nwant %s", got, wantMessages)
	}

	readerList := ReaderList{Connectors: []ReaderEntry{{
		ID: ID,
		ReaderStatus: ReaderStatus{
			State: "no_permission",
			Error: "macOS 不让 Persona 读这条数据",
			Guide: []string{"打开系统设置 › 隐私与安全性 › 完全磁盘访问权限", "勾选 Persona"},
			Via:   "ssh",
		},
	}}}
	wantList := `{"connectors":[{"id":"imessage","status":"no_permission","error":"macOS 不让 Persona 读这条数据","guide":["打开系统设置 › 隐私与安全性 › 完全磁盘访问权限","勾选 Persona"],"via":"ssh"}]}`
	if got := mustMarshal(t, readerList); got != wantList {
		t.Errorf("ReaderList JSON:\n got %s\nwant %s", got, wantList)
	}
}

func TestZeroValuesOmitOmitempty(t *testing.T) {
	cases := []struct {
		name string
		v    any
		want string
	}{
		{"Message", Message{}, `{"id":"","at":"0001-01-01T00:00:00Z","kind":""}`},
		{"Chat", Chat{}, `{"id":"","name":"","members":null,"services":null,"last":"0001-01-01T00:00:00Z"}`},
		{"ChatsPage", ChatsPage{}, `{"chats":null}`},
		{"MessagesPage", MessagesPage{}, `{"chat":{"id":"","name":"","members":null,"services":null,"last":"0001-01-01T00:00:00Z"},"messages":null}`},
		{"ReaderEntry", ReaderEntry{}, `{"id":"","status":""}`},
		{"ReaderList", ReaderList{}, `{"connectors":null}`},
		{"Attachment", Attachment{}, `{"kind":""}`},
		{"Person", Person{}, `{"handle":""}`},
	}
	for _, tc := range cases {
		if got := mustMarshal(t, tc.v); got != tc.want {
			t.Errorf("%s zero JSON:\n got %s\nwant %s", tc.name, got, tc.want)
		}
	}
}
