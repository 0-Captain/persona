// Package lineproc launches line-oriented CLI event streams with bounded stdout scanning and stderr error context.
//
//persona:layer library
package lineproc

import (
	"bufio"
	"bytes"
	"context"
	"fmt"
	"os/exec"
	"strings"
)

const (
	initScanBuf = 64 * 1024
	maxScanBuf  = 1 << 20
)

// Start executes bin with args and returns a stdout line scanner (capped at 1 MiB per line) plus a wait function
// that appends any trimmed stderr output when the command exits non-zero.
func Start(ctx context.Context, bin string, args ...string) (*bufio.Scanner, func() error, error) {
	cmd := exec.CommandContext(ctx, bin, args...)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.StdoutPipe()
	if err != nil {
		return nil, nil, err
	}
	if err := cmd.Start(); err != nil {
		return nil, nil, err
	}
	sc := bufio.NewScanner(out)
	sc.Buffer(make([]byte, 0, initScanBuf), maxScanBuf)
	wait := func() error {
		err := cmd.Wait()
		if msg := strings.TrimSpace(stderr.String()); err != nil && msg != "" {
			return fmt.Errorf("%w: %s", err, msg)
		}
		return err
	}
	return sc, wait, nil
}
