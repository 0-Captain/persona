#!/bin/bash
# Copies Open Lark's agent skill into server/internal/assistantskills/open-lark (the assistant loads it, docs/assistant.md).
#   ./scripts/sync_openlark_skill.sh <open-lark checkout>
# Only SKILL.md, references/ and scripts/ol.sh: the evals and the Node scripts stay out (the hub has no Node).
set -euo pipefail
src=${1:?usage: sync_openlark_skill.sh <open-lark checkout>}
cd "$(dirname "$0")/.."
skill="$src/.agents/skills/open-lark"
[ -f "$skill/SKILL.md" ] && [ -f "$skill/scripts/ol.sh" ] || { echo "no .agents/skills/open-lark in $src" >&2; exit 1; }
dst=server/internal/assistantskills/open-lark
rm -rf "$dst"
mkdir -p "$dst/references" "$dst/scripts"
cp "$skill/SKILL.md" "$dst/"
cp "$skill"/references/*.md "$dst/references/"
cp "$skill/scripts/ol.sh" "$dst/scripts/"
commit=$(git -C "$src" log -1 --format='%H')
day=$(git -C "$src" log -1 --format='%cs')
sed -i.bak -E "s/\`[0-9a-f]{40}\`（[0-9-]+）/\`${commit}\`（${day}）/" server/internal/assistantskills/SOURCE.md
rm -f server/internal/assistantskills/SOURCE.md.bak
echo "RESULT: open-lark skill synced to $commit ($day); review git diff $dst and node/larkgate.go's default rules"
