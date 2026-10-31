//go:build !public

package assistantskills

import "embed"

//go:embed all:open-lark
var bundled embed.FS
