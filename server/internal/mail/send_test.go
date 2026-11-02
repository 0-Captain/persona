package mail

import (
	"bytes"
	"context"
	"crypto/tls"
	"io"
	"net"
	"net/mail"
	"strconv"
	"strings"
	"sync"
	"testing"

	gomessage "github.com/emersion/go-message"
	gomail "github.com/emersion/go-message/mail"
	"github.com/emersion/go-sasl"
	"github.com/emersion/go-smtp"
)

func TestRenderMessageChineseSubject(t *testing.T) {
	req := SendRequest{
		To:      []Address{{Name: "李四", Email: "li@example.com"}},
		Cc:      []Address{{Email: "cc@example.com"}},
		Subject: "关于下周的会议",
		Text:    "你好，这是正文。",
	}
	raw, err := RenderMessage(req, Address{Name: "张三", Email: "me@example.com"})
	if err != nil {
		t.Fatalf("RenderMessage: %v", err)
	}

	s := string(raw)
	if strings.Contains(s, "Subject: 关于") {
		t.Error("subject was written as raw UTF-8 instead of encoded-words")
	}
	if !strings.Contains(s, "Subject: =?utf-8?") {
		t.Errorf("subject is not RFC 2047 encoded:\n%s", s)
	}
	if !strings.Contains(s, "From: =?utf-8?") {
		t.Errorf("from display name is not RFC 2047 encoded:\n%s", s)
	}
	// Every line must be CRLF terminated for SMTP.
	if strings.Contains(strings.ReplaceAll(s, "\r\n", ""), "\n") {
		t.Error("message contains a bare LF")
	}

	r, err := gomail.CreateReader(bytes.NewReader(raw))
	if err != nil {
		t.Fatalf("CreateReader: %v", err)
	}
	defer r.Close()

	subject, err := r.Header.Subject()
	if err != nil {
		t.Fatalf("Subject: %v", err)
	}
	if subject != req.Subject {
		t.Errorf("decoded subject = %q, want %q", subject, req.Subject)
	}
	from, err := r.Header.AddressList("From")
	if err != nil || len(from) != 1 {
		t.Fatalf("From = %v, %v", from, err)
	}
	if from[0].Name != "张三" || from[0].Address != "me@example.com" {
		t.Errorf("from = %+v", from[0])
	}
	to, err := r.Header.AddressList("To")
	if err != nil || len(to) != 1 || to[0].Name != "李四" {
		t.Fatalf("to = %v, %v", to, err)
	}
	cc, err := r.Header.AddressList("Cc")
	if err != nil || len(cc) != 1 || cc[0].Address != "cc@example.com" {
		t.Fatalf("cc = %v, %v", cc, err)
	}
	if id, err := r.Header.MessageID(); err != nil || id == "" {
		t.Errorf("message id = %q, %v", id, err)
	}

	var text string
	for {
		p, err := r.NextPart()
		if err == io.EOF {
			break
		}
		if err != nil {
			t.Fatalf("NextPart: %v", err)
		}
		b, _ := io.ReadAll(p.Body)
		if h, ok := p.Header.(*gomail.InlineHeader); ok {
			if ct, _, _ := h.ContentType(); strings.HasPrefix(ct, "text/plain") {
				text = string(b)
			}
		}
	}
	if text != req.Text {
		t.Errorf("text = %q, want %q", text, req.Text)
	}
}

func TestRenderMessageHTMLAlternativeAndThreading(t *testing.T) {
	req := SendRequest{
		To:        []Address{{Email: "li@example.com"}},
		Subject:   "Re: hi",
		Text:      "plain",
		HTML:      "<p>html</p>",
		InReplyTo: "<parent@example.com>",
	}
	raw, err := RenderMessage(req, Address{Email: "me@example.com"})
	if err != nil {
		t.Fatalf("RenderMessage: %v", err)
	}

	r, err := gomail.CreateReader(bytes.NewReader(raw))
	if err != nil {
		t.Fatalf("CreateReader: %v", err)
	}
	defer r.Close()

	inReplyTo, err := r.Header.MsgIDList("In-Reply-To")
	if err != nil || len(inReplyTo) != 1 || inReplyTo[0] != "parent@example.com" {
		t.Fatalf("In-Reply-To = %v, %v", inReplyTo, err)
	}
	refs, err := r.Header.MsgIDList("References")
	if err != nil || len(refs) != 1 || refs[0] != "parent@example.com" {
		t.Fatalf("References = %v, %v", refs, err)
	}

	var parts []string
	for {
		p, err := r.NextPart()
		if err == io.EOF {
			break
		}
		if err != nil {
			t.Fatalf("NextPart: %v", err)
		}
		h, ok := p.Header.(*gomail.InlineHeader)
		if !ok {
			continue
		}
		ct, _, _ := h.ContentType()
		b, _ := io.ReadAll(p.Body)
		parts = append(parts, ct+"="+string(b))
	}
	if len(parts) != 2 {
		t.Fatalf("parts = %v, want text/plain and text/html", parts)
	}
	if parts[0] != "text/plain=plain" || parts[1] != "text/html=<p>html</p>" {
		t.Fatalf("parts = %v", parts)
	}
}

func TestRenderMessageReferencesChain(t *testing.T) {
	raw, err := RenderMessage(SendRequest{
		To:         []Address{{Email: "a@example.com"}},
		Subject:    "x",
		Text:       "y",
		InReplyTo:  "<b@example.com>",
		References: "<a@example.com> <b@example.com>",
	}, Address{Email: "me@example.com"})
	if err != nil {
		t.Fatalf("RenderMessage: %v", err)
	}
	r, err := gomail.CreateReader(bytes.NewReader(raw))
	if err != nil {
		t.Fatalf("CreateReader: %v", err)
	}
	defer r.Close()
	refs, _ := r.Header.MsgIDList("References")
	if strings.Join(refs, ",") != "a@example.com,b@example.com" {
		t.Fatalf("References = %v", refs)
	}
}

func TestRenderMessageRequiresRecipients(t *testing.T) {
	if _, err := RenderMessage(SendRequest{Subject: "x", Text: "y"}, Address{Email: "me@example.com"}); err == nil {
		t.Fatal("expected an error without recipients")
	}
}

// testCertPEM and testKeyPEM are a throwaway self-signed certificate for
// localhost, used only to exercise implicit TLS against a test server.
var testCertPEM = `-----BEGIN CERTIFICATE-----
MIIDCzCCAfOgAwIBAgIUdmodiUhtqkMs/to39DLAVOp43I4wDQYJKoZIhvcNAQEL
BQAwFDESMBAGA1UEAwwJbG9jYWxob3N0MCAXDTI2MTAyNDExMTc1NVoYDzIxMjYw
OTMwMTExNzU1WjAUMRIwEAYDVQQDDAlsb2NhbGhvc3QwggEiMA0GCSqGSIb3DQEB
AQUAA4IBDwAwggEKAoIBAQDLkquUIWzapyIeMLlCrZHPskK7Kw+MgwOVJF1quu4e
5+U5WWlHTbDy3A6XizuliGFiYTsQMwCx+/svdEo86CvxTPt9T4V2dnzQGT+N2JBA
4NJN2rAO/YaK9GdQn3Pqh4OatWEhbmwWYlOTfmwx9QsA0kL8luLm3dQ6k5yPwdpn
2vTi+PbDcebjAb2NdqNj2LR/Z2xGuKx0NxMSNmawUbBUKOtT0LU8ku99d1TOBIeG
HmEhlCBq+wMkhoQfIl5Wiiij/ydDo/ZzVTOvsBHibsWZ6rsoJgkkvlXdJuU2tsn6
Ti+HGYznZfLHifNqVJGQkbdALNYMe0LzpTzB1j7VFxchAgMBAAGjUzBRMB0GA1Ud
DgQWBBQquu96FPu8sKfMbc9c+GjQ0a0g7jAfBgNVHSMEGDAWgBQquu96FPu8sKfM
bc9c+GjQ0a0g7jAPBgNVHRMBAf8EBTADAQH/MA0GCSqGSIb3DQEBCwUAA4IBAQA7
X1i7kG42z8VICOFsPppf76Ch4bUBJjBJzTinyGPbYQn+3qDmf54IkhocdNiZvfse
ahN83evdtXLqZGWc7pQ2UVglMDksPiUpnrezJRlrgAYOXWRiUwhKlhQ3CQqW5swP
2DGoJO3+D6ECZUF6tgJ2+U40C2DSMyVIVdjqlHQxazop2GEP8QInWFFxIpxfTjKz
HqsvR6tDqBsntoDbSx9TQ11sTZw8faMqbBi0ALKakTQ2wUHaUP/c9bjaepXjlzPK
G2jbTA1/P4Lj5MgWIHEk/Vv6RN/fGMVewFnsuuydd6oGepaXVyzLyS6ACfynJFmq
s/9+wwy4lvR20BYAkDVT
-----END CERTIFICATE-----
`

var testKeyPEM = `-----BEGIN PRIVATE KEY-----
MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQDLkquUIWzapyIe
MLlCrZHPskK7Kw+MgwOVJF1quu4e5+U5WWlHTbDy3A6XizuliGFiYTsQMwCx+/sv
dEo86CvxTPt9T4V2dnzQGT+N2JBA4NJN2rAO/YaK9GdQn3Pqh4OatWEhbmwWYlOT
fmwx9QsA0kL8luLm3dQ6k5yPwdpn2vTi+PbDcebjAb2NdqNj2LR/Z2xGuKx0NxMS
NmawUbBUKOtT0LU8ku99d1TOBIeGHmEhlCBq+wMkhoQfIl5Wiiij/ydDo/ZzVTOv
sBHibsWZ6rsoJgkkvlXdJuU2tsn6Ti+HGYznZfLHifNqVJGQkbdALNYMe0LzpTzB
1j7VFxchAgMBAAECggEAAtzrwzIe5XqUIhHv+hBGOKI+emLENcb+KvfbZTnOqWI8
JNzFPHSrElhOT3rsnmLrETLSPYOlHOuw/DltxZpji1HIh+oxU6GeFuBjBp37BeGP
jZsfrp9JyAygwxdR/lR0cS2fuYRTunMcrypoD8INKwBaAzLFS0dHgcEjkplApsUc
7OSR+5wiGBCOeZ3cqp0lfNljyVVZU9AN/xDkyCFScG1Umnd0SYMGX2uLDIAPkmkz
OFaXmKFMI8mUpoAL2oUPn60q8m5a4M3RvIoOo9n/ONLFf2xdUDKLCQy3jpp/sRXM
02kmqPfAhR1PVoTONXvchWQT+Y1HhAF4UUTdD25G8QKBgQD0L0IwcwORNJdBIzEn
QnmPwrSIFdatAN2qGc97EQhm0qThgj/+uqryzmG8k3gtH7X2baiNE2HJ+NhJKoSX
SPLkPVSqS2UMc0grfMyLODY39nAzce2siM6GJoSMYV8+0i/51SPMdCuGA3RIZKpt
lbjeiKdlUnA0sh0xKjQZsvaqcQKBgQDVbFm13AVbgt8PpQszMU66XAplwIeLjHL2
0NF6+FQv3cItQOkE+00RjERr96Yua0Mt2OVcmSAVXoRtuhPhP13oCOnQ4BEjWK+B
X1WQB5gYwVJFafsfDXkK73xaKvXvpQn52cEZJC4ntl2nUe/cwqtuzl+d3CdDb4VI
O2MSzoivsQKBgD2NTBn6ZAPORfJddJ542zup0Ogc2Shy921RZEOZX4zLvFQ8CPWl
CEJ8U5a9daWqQKwFqF8na5cF6z9GQHYCJXfzHcxvhOFGjgKoSsctPD2PGWleZpL/
SU/3laHtSZ0ETqOjXorDHdWCOWWmOm+1NgyiVc/sn+womcMy6D8yJYuBAoGAFxG7
MLkzqwyeZ+aDK2ltBR/lz9Hb1O29j4hK3GvzTak+z/1wMqWnUvpCexkt0V6uyEnl
oPi8SxMIZYPzmilrUSWFgJp3v8ZaUjWn3gW0Hxjmd7JY/qZKKzBv1J9ILjs8tNEg
2kLa6lgAD5H/x3ETbsrH8xxU8ikf0wr4TpQcmkECgYEAzXy0oFPtxPJ4+TpsYDLI
SCbO0Z2zCBWULtlDAs9K0CzGz7vpCZfa96IbHdVg2Kun49iohLQANVMEuYXadBJT
WKfvZ52SqN8+fPFOjPxBpelEWTUdaYM4CX6RpQnCCq6mKyt+/lrImbRmeiDs8WFY
fpMIsJ0xEpVV0lxYmQo3YMk=
-----END PRIVATE KEY-----
`

// fakeSMTPServer records the delivered message.
type fakeSMTPServer struct {
	addr    string
	mu      sync.Mutex
	from    string
	rcpts   []string
	data    []byte
	user    string
	pass    string
	backend *smtp.Server
	// XOAUTH2: the access token accepted, who authenticated with it, and an error to refuse with instead.
	token    string
	authUser string
	authErr  *smtp.SMTPError
}

type fakeSession struct {
	srv  *fakeSMTPServer
	from string
}

func (s *fakeSession) Reset()        {}
func (s *fakeSession) Logout() error { return nil }
func (s *fakeSession) Mail(from string, opts *smtp.MailOptions) error {
	s.from = from
	return nil
}
func (s *fakeSession) Rcpt(to string, opts *smtp.RcptOptions) error {
	s.srv.mu.Lock()
	s.srv.rcpts = append(s.srv.rcpts, to)
	s.srv.mu.Unlock()
	return nil
}
func (s *fakeSession) Data(r io.Reader) error {
	b, err := io.ReadAll(r)
	if err != nil {
		return err
	}
	s.srv.mu.Lock()
	s.srv.from = s.from
	s.srv.data = b
	s.srv.mu.Unlock()
	return nil
}
func (s *fakeSession) AuthMechanisms() []string { return []string{"PLAIN", "XOAUTH2"} }
func (s *fakeSession) Auth(mech string) (sasl.Server, error) {
	if mech == "XOAUTH2" {
		return xoauth2Server(func(user, token string) error {
			s.srv.mu.Lock()
			defer s.srv.mu.Unlock()
			if s.srv.authErr != nil {
				return s.srv.authErr
			}
			if token != s.srv.token {
				return smtp.ErrAuthFailed
			}
			s.srv.authUser = user
			return nil
		}), nil
	}
	return sasl.NewPlainServer(func(identity, username, password string) error {
		if username != s.srv.user || password != s.srv.pass {
			return smtp.ErrAuthFailed
		}
		return nil
	}), nil
}

func newFakeSMTPServer(t *testing.T) *fakeSMTPServer {
	t.Helper()
	fs := &fakeSMTPServer{user: "me@example.com", pass: "secret"}
	srv := smtp.NewServer(smtp.BackendFunc(func(c *smtp.Conn) (smtp.Session, error) {
		return &fakeSession{srv: fs}, nil
	}))
	srv.Domain = "example.com"
	srv.AllowInsecureAuth = true
	srv.ReadTimeout = 5e9
	srv.WriteTimeout = 5e9
	fs.backend = srv

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	fs.addr = ln.Addr().String()
	go func() { _ = srv.Serve(ln) }()
	t.Cleanup(func() { srv.Close() })
	return fs
}

func TestSendOverSMTP(t *testing.T) {
	srv := newTestIMAP(t)
	fs := newFakeSMTPServer(t)
	s := newServiceWithAccount(t, srv)
	ctx := context.Background()

	host, portStr, _ := net.SplitHostPort(fs.addr)
	port := 0
	for _, ch := range portStr {
		port = port*10 + int(ch-'0')
	}
	a := srv.testAccount()
	a.SMTPHost = host
	a.SMTPPort = port
	a.SMTPSecurity = "none"
	s.mu.Lock()
	s.accts[a.ID] = a
	s.mu.Unlock()

	err := s.Send(ctx, SendRequest{
		AccountID: "acc_test",
		To:        []Address{{Name: "李四", Email: "li@example.com"}},
		Cc:        []Address{{Email: "cc@example.com"}},
		Subject:   "你好",
		Text:      "正文",
	})
	if err != nil {
		t.Fatalf("Send: %v", err)
	}

	fs.mu.Lock()
	defer fs.mu.Unlock()
	if fs.from != "me@example.com" {
		t.Errorf("MAIL FROM = %q", fs.from)
	}
	if strings.Join(fs.rcpts, ",") != "li@example.com,cc@example.com" {
		t.Errorf("RCPT TO = %v", fs.rcpts)
	}
	h, err := mail.ReadMessage(bytes.NewReader(fs.data))
	if err != nil {
		t.Fatalf("read delivered message: %v\n%s", err, fs.data)
	}
	subject, _ := gomailHeaderSubject(fs.data)
	if subject != "你好" {
		t.Errorf("delivered subject = %q", subject)
	}
	_ = h
	// The delivered body is quoted-printable encoded; go-message decodes it.
	entity, _ := gomessage.Read(bytes.NewReader(fs.data))
	decoded := ""
	if entity != nil {
		b, _ := io.ReadAll(entity.Body)
		decoded = string(b)
	}
	if !strings.Contains(decoded, "正文") {
		t.Errorf("delivered body = %q, want it to contain %q", decoded, "正文")
	}

	// The message must also be appended to Sent.
	res, err := s.ListMessages(ctx, ListOptions{AccountID: "acc_test", Mailbox: "Sent"})
	if err != nil {
		t.Fatalf("list Sent: %v", err)
	}
	if len(res.Messages) != 1 {
		t.Fatalf("Sent has %d messages, want 1", len(res.Messages))
	}
	if res.Messages[0].Subject != "你好" {
		t.Errorf("Sent subject = %q", res.Messages[0].Subject)
	}
	if !res.Messages[0].Seen {
		t.Error("appended message should be marked seen")
	}
}

func TestSendAuthFailure(t *testing.T) {
	srv := newTestIMAP(t)
	fs := newFakeSMTPServer(t)
	s := newServiceWithAccount(t, srv)

	host, portStr, _ := net.SplitHostPort(fs.addr)
	port := 0
	for _, ch := range portStr {
		port = port*10 + int(ch-'0')
	}
	a := srv.testAccount()
	a.SMTPHost = host
	a.SMTPPort = port
	a.SMTPSecurity = "none"
	a.Password = "wrong"
	s.mu.Lock()
	s.accts[a.ID] = a
	s.mu.Unlock()

	err := s.Send(context.Background(), SendRequest{
		AccountID: "acc_test",
		To:        []Address{{Email: "li@example.com"}},
		Subject:   "x",
		Text:      "y",
	})
	if err == nil || !strings.Contains(err.Error(), "auth") {
		t.Fatalf("err = %v, want an auth error", err)
	}
}

func TestSMTPImplicitTLS(t *testing.T) {
	// A TLS listener with a self-signed certificate: the client must connect
	// with implicit TLS on port 465-style settings.
	cert, err := tls.X509KeyPair([]byte(testCertPEM), []byte(testKeyPEM))
	if err != nil {
		t.Fatalf("key pair: %v", err)
	}
	fs := &fakeSMTPServer{user: "me@example.com", pass: "secret"}
	srv := smtp.NewServer(smtp.BackendFunc(func(c *smtp.Conn) (smtp.Session, error) {
		return &fakeSession{srv: fs}, nil
	}))
	srv.Domain = "example.com"
	srv.AllowInsecureAuth = true
	srv.TLSConfig = &tls.Config{Certificates: []tls.Certificate{cert}}
	fs.backend = srv

	ln, err := tls.Listen("tcp", "127.0.0.1:0", &tls.Config{Certificates: []tls.Certificate{cert}})
	if err != nil {
		t.Fatalf("tls listen: %v", err)
	}
	go func() { _ = srv.Serve(ln) }()
	t.Cleanup(func() { srv.Close() })

	host, portStr, _ := net.SplitHostPort(ln.Addr().String())
	port := 0
	for _, ch := range portStr {
		port = port*10 + int(ch-'0')
	}

	srvIMAP := newTestIMAP(t)
	s := newServiceWithAccount(t, srvIMAP)
	a := srvIMAP.testAccount()
	a.SMTPHost = host
	a.SMTPPort = port
	a.SMTPSecurity = "tls"
	s.mu.Lock()
	s.accts[a.ID] = a
	s.mu.Unlock()

	// The self-signed certificate is not trusted, so the expected outcome is a
	// failure that proves the TLS handshake (not plaintext) was attempted.
	err = s.Send(context.Background(), SendRequest{
		AccountID: "acc_test",
		To:        []Address{{Email: "li@example.com"}},
		Subject:   "x",
		Text:      "y",
	})
	if err == nil {
		t.Fatal("Send succeeded against an untrusted certificate")
	}
	fs.mu.Lock()
	delivered := len(fs.data)
	fs.mu.Unlock()
	if delivered != 0 {
		t.Fatal("message was delivered despite the failed handshake")
	}
}

// gomailHeaderSubject decodes the Subject of a raw message.
func gomailHeaderSubject(raw []byte) (string, error) {
	r, err := gomail.CreateReader(bytes.NewReader(raw))
	if err != nil {
		return "", err
	}
	defer r.Close()
	return r.Header.Subject()
}

// silence unused-import churn when only parts of the file compile.
var _ = gomessage.Header{}

// xoauth2Server reads a SASL XOAUTH2 initial response ("user=…^Aauth=Bearer …^A^A") and checks it.
type xoauth2Server func(user, token string) error

func (f xoauth2Server) Next(response []byte) ([]byte, bool, error) {
	var user, token string
	for _, part := range strings.Split(string(response), "\x01") {
		if v, ok := strings.CutPrefix(part, "user="); ok {
			user = v
		}
		if v, ok := strings.CutPrefix(part, "auth=Bearer "); ok {
			token = v
		}
	}
	return nil, true, f(user, token)
}

// useFakeSMTP points the test account's SMTP settings at fs.
func useFakeSMTP(t *testing.T, s *Service, srv *testIMAP, fs *fakeSMTPServer) {
	t.Helper()
	host, portStr, _ := net.SplitHostPort(fs.addr)
	port, err := strconv.Atoi(portStr)
	if err != nil {
		t.Fatalf("smtp port %q: %v", portStr, err)
	}
	a := srv.testAccount()
	a.SMTPHost = host
	a.SMTPPort = port
	a.SMTPSecurity = "none"
	s.mu.Lock()
	s.accts[a.ID] = a
	s.mu.Unlock()
}
