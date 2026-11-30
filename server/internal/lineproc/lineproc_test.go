package lineproc

import (
	"context"
	"runtime"
	"strings"
	"testing"
)

func TestStartReadsLinesAndIncludesStderrOnFailure(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("uses POSIX sh")
	}
	sc, wait, err := Start(context.Background(), "sh", "-c", "printf 'one\\ntwo\\n'")
	if err != nil {
		t.Fatal(err)
	}
	var lines []string
	for sc.Scan() {
		lines = append(lines, sc.Text())
	}
	if err := sc.Err(); err != nil {
		t.Fatal(err)
	}
	if err := wait(); err != nil {
		t.Fatal(err)
	}
	if strings.Join(lines, ",") != "one,two" {
		t.Fatalf("got %v", lines)
	}

	sc, wait, err = Start(context.Background(), "sh", "-c", "echo boom >&2; exit 2")
	if err != nil {
		t.Fatal(err)
	}
	for sc.Scan() {
	}
	if err := wait(); err == nil || !strings.Contains(err.Error(), "boom") {
		t.Fatalf("wait err = %v, want stderr context", err)
	}
}
