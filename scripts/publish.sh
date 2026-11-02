#!/bin/bash
# Publish jarvisd for anyone to install (docs/release.md「发布 jarvisd」): build the four binaries with the web client
# inside and without the copied skills (-tags public), check them for private values, then deploy the site/ worker
# with dl/ and install.sh added, at the config's publish.site_url:
#
#   curl -fsSL <publish.site_url>/install.sh | sh
#
#   ./scripts/publish.sh            # build, check, deploy
#   NO_DEPLOY=1 ./scripts/publish.sh  # build and check only (build-publish/site)
#
# Only the newest version is served (dl/ is replaced on every deploy). release.sh runs this after uploading to TestFlight.
set -euo pipefail
cd "$(dirname "$0")/.."
eval "$(python3 scripts/jarvis_config.py env)"
[ -n "$JARVIS_PUBLISH_URL" ] || { echo "publish.site_url is not set in the config (docs/config.md)" >&2; exit 2; }
VERSION="${VERSION:-$(git describe --always --dirty 2>/dev/null || echo dev)-$(date +%Y%m%d%H%M)}"
OUT=build-publish
rm -rf "$OUT"
mkdir -p "$OUT/bin"

# The web client goes into the binary (server/internal/hub/webdist, embedded); the placeholder stays.
WEBDIST=server/internal/hub/webdist
cleanup() { find "$WEBDIST" -mindepth 1 ! -name README.md -exec rm -rf {} + 2>/dev/null || true; }
trap cleanup EXIT
(cd web && { [ -d node_modules ] || npm ci --no-audit --no-fund; } && npm run build) >/dev/null
cleanup
cp -R web/dist/. "$WEBDIST/"

# Public dependency constants are classified by build-info checksums; verify the actual module cache before building.
(cd server && go mod verify)
LDFLAGS="-s -w -X main.version=$VERSION"
for t in linux/amd64 linux/arm64 darwin/arm64 darwin/amd64; do
  (cd server && GOOS=${t%/*} GOARCH=${t#*/} CGO_ENABLED=0 go build -tags public -trimpath -ldflags "$LDFLAGS" \
    -o "../$OUT/bin/jarvisd-${t%/*}-${t#*/}" ./cmd/jarvisd)
done
cleanup
sed "s|@JARVIS_DL@|$JARVIS_PUBLISH_URL/dl|" scripts/install.sh > "$OUT/install.sh"

# Anyone can download these: no private values in them (CLAUDE.md), and no copied skill. install.sh is the repo's
# (scripts/privacy_check.py covers it) plus the site's address, which is public on purpose.
python3 scripts/check_bundle_privacy.py --whole-short "$OUT/bin"
if strings "$OUT/bin/jarvisd-linux-amd64" | grep -q "name: open-lark"; then
  echo "the open-lark skill is in the public build" >&2
  exit 1
fi
host_bin="$OUT/bin/jarvisd-$(uname -s | tr A-Z a-z)-$(uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/')"
[ "$("$host_bin" version)" = "$VERSION" ] || { echo "the built jarvisd does not report $VERSION" >&2; exit 1; }

# 隐私扫描检查未压缩的原始二进制；只把压缩包发布到 Workers，避免单资源超过 25 MiB。
for bin in "$OUT/bin"/jarvisd-*; do
  gzip -n -9 -c "$bin" > "$bin.gz"
done
(cd "$OUT/bin" && shasum -a 256 jarvisd-*.gz > SHA256SUMS && printf '%s\n' "$VERSION" > VERSION)

# The site with dl/ and install.sh added, deployed from a copy (site/ in the tree stays as committed).
rm -rf "$OUT/site"
cp -R site "$OUT/site"
mkdir -p "$OUT/site/public/dl"
cp "$OUT/bin/"*.gz "$OUT/bin/SHA256SUMS" "$OUT/bin/VERSION" "$OUT/site/public/dl/"
cp "$OUT/install.sh" "$OUT/site/public/install.sh"
python3 scripts/check_asset_sizes.py "$OUT/site/public"
if [ -n "${NO_DEPLOY:-}" ]; then
  echo "jarvisd $VERSION built and checked in $OUT (not deployed)."
  exit 0
fi
WRANGLER="${JARVIS_WRANGLER:-}"
# cf's OAuth token lasts about an hour and wrangler does not renew it; any cf call that finds it stale does (twice a
# release failed here with "Authentication error" until `cf auth whoami` ran).
command -v cf >/dev/null && cf auth whoami >/dev/null 2>&1 || true
(cd "$OUT/site" && if [ -n "$WRANGLER" ]; then "$WRANGLER" deploy; else npx wrangler deploy; fi) >"$OUT/deploy.log" 2>&1 \
  || { tail -20 "$OUT/deploy.log" >&2; echo "deploy failed; see $OUT/deploy.log (only run cf auth login for authentication errors)" >&2; exit 1; }

# What is served now is what was built.
served="$(curl -fsSL "$JARVIS_PUBLISH_URL/dl/VERSION" 2>/dev/null || true)"
if [ "$served" != "$VERSION" ]; then
  echo "deployed, but $JARVIS_PUBLISH_URL/dl/VERSION says '${served:-nothing}' (cache?)" >&2
  exit 1
fi
curl -fsSL "$JARVIS_PUBLISH_URL/dl/SHA256SUMS" | cmp -s - "$OUT/bin/SHA256SUMS" || { echo "served SHA256SUMS differs" >&2; exit 1; }
echo "jarvisd $VERSION published: curl -fsSL $JARVIS_PUBLISH_URL/install.sh | sh"
