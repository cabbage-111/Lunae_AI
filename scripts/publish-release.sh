#!/usr/bin/env bash
# Build macOS artifacts and publish them to GitHub Releases with per-arch
# update manifests, so both Apple Silicon and Intel clients update correctly.
#
# electron-builder always writes `latest-mac.yml`, so two arch builds would
# overwrite each other in the release. This script renames each arch manifest
# to the file the app actually asks for:
#   arm64 -> latest-arm64-mac.yml
#   x64   -> latest-x64-mac.yml
# and keeps `latest-mac.yml` as a compatibility copy for older clients.
#
# Usage:
#   GH_TOKEN=<token with repo scope> bash scripts/publish-release.sh
#   bash scripts/publish-release.sh --arm64-only
#   bash scripts/publish-release.sh --skip-build      # reuse existing release/
#   bash scripts/publish-release.sh --draft           # not visible to updater
#
# The version comes from package.json. Bump it first:
#   npm version patch --no-git-tag-version

set -euo pipefail

REPO="cabbage-111/Lunae_AI"
ASSET_DIR="gh-release-assets"
SKIP_BUILD=0
DRAFT=0
WITH_WIN=0
ARCHS=(arm64 x64)

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

HOST_OS="$(uname -s)"

is_windows() {
  case "$HOST_OS" in
    MINGW* | MSYS* | CYGWIN*) return 0 ;;
    *) return 1 ;;
  esac
}

die() {
  echo "error: $*" >&2
  exit 1
}

warn() {
  echo "warning: $*" >&2
}

usage() {
  cat <<'EOF'
Build macOS (and optionally Windows) artifacts and publish them to GitHub
Releases with per-arch macOS update manifests.

Usage:
  GH_TOKEN=<token with repo scope> bash scripts/publish-release.sh
  bash scripts/publish-release.sh --arm64-only
  bash scripts/publish-release.sh --x64-only
  bash scripts/publish-release.sh --skip-build      # reuse existing release/
  bash scripts/publish-release.sh --draft           # not visible to updater
  bash scripts/publish-release.sh --win             # run on Windows: adds the NSIS installer

Windows artifacts can also be built separately (`npm run build:win`) and picked
up later with `--skip-build`: they are staged from release/win-x64 or from the
root of release/.

The version comes from package.json. Bump it first:
  npm version patch --no-git-tag-version
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --skip-build) SKIP_BUILD=1 ;;
    --draft) DRAFT=1 ;;
    --win) WITH_WIN=1 ;;
    --arm64-only) ARCHS=(arm64) ;;
    --x64-only) ARCHS=(x64) ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      die "unknown option: $1 (try --help)"
      ;;
  esac
  shift
done

arch_out_dir() {
  case "$1" in
    arm64) echo "release/mac-arm64" ;;
    x64) echo "release/mac-intel" ;;
    *) die "unknown arch: $1" ;;
  esac
}

arch_manifest() {
  case "$1" in
    arm64) echo "latest-arm64-mac.yml" ;;
    x64) echo "latest-x64-mac.yml" ;;
    *) die "unknown arch: $1" ;;
  esac
}

command -v node >/dev/null 2>&1 || die "node is required"
command -v gh >/dev/null 2>&1 || die "gh (GitHub CLI) is required"

VERSION="$(node -p "require('./package.json').version")"
[ -n "$VERSION" ] || die "cannot read version from package.json"
TAG="v${VERSION}"

if [ -z "${GH_TOKEN:-}" ]; then
  gh auth status >/dev/null 2>&1 ||
    die "no credentials: export GH_TOKEN=<token with repo scope>, or run 'gh auth login'"
fi

echo "==> repo:    $REPO"
echo "==> version: $VERSION ($TAG)"
echo "==> archs:   ${ARCHS[*]}"

if [ "$SKIP_BUILD" -eq 0 ]; then
  if is_windows; then
    echo "==> prebuild (Windows variant)"
    npm run prebuild:win
  else
    echo "==> prebuild (deps + compile + vite build)"
    npm run prebuild
  fi

  if ! is_windows; then
    for arch in "${ARCHS[@]}"; do
      out="$(arch_out_dir "$arch")"
      echo "==> electron-builder --mac --$arch -> $out"
      rm -rf "$out"
      npx electron-builder --mac "--$arch" --publish never \
        -c.directories.output="$out"
    done
  fi

  if [ "$WITH_WIN" -eq 1 ]; then
    is_windows ||
      die "--win must run on Windows: NSIS and the native modules cannot be cross-built reliably from macOS"
    echo "==> electron-builder --win --x64 -> release/win-x64"
    rm -rf release/win-x64
    npx electron-builder --win --x64 --publish never \
      -c.directories.output=release/win-x64
  fi
fi

echo "==> staging release assets"
rm -rf "$ASSET_DIR"
mkdir -p "$ASSET_DIR"

stage_dir() {
  local dir="$1"
  local skip_manifest="${2:-}"
  [ -d "$dir" ] || die "missing build output: $dir"

  local file base
  while IFS= read -r -d '' file; do
    base="$(basename "$file")"
    if [ -n "$skip_manifest" ] && [ "$base" = "$skip_manifest" ]; then
      continue
    fi
    cp -f "$file" "$ASSET_DIR/$base"
  done < <(find "$dir" -maxdepth 1 -type f -print0)
}

stage_arch() {
  local arch="$1"
  local dir manifest
  dir="$(arch_out_dir "$arch")"
  manifest="$(arch_manifest "$arch")"

  [ -f "$dir/latest-mac.yml" ] ||
    die "missing $dir/latest-mac.yml (did the build finish?)"

  stage_dir "$dir" "latest-mac.yml"
  cp -f "$dir/latest-mac.yml" "$ASSET_DIR/$manifest"

  local built
  built="$(sed -n 's/^version:[[:space:]]*//p' "$dir/latest-mac.yml" | head -1)"
  [ "$built" = "$VERSION" ] ||
    warn "$manifest says version $built, package.json says $VERSION"

  echo "    $arch -> $manifest"
}

if ! is_windows; then
  for arch in "${ARCHS[@]}"; do
    stage_arch "$arch"
  done

  # Older clients (and anything reading the default channel) fall back to
  # latest-mac.yml. Point it at the first arch we built.
  compat_arch="${ARCHS[0]}"
  cp -f "$ASSET_DIR/$(arch_manifest "$compat_arch")" "$ASSET_DIR/latest-mac.yml"
  echo "    compatibility latest-mac.yml -> $compat_arch"
fi

# Windows: prefer the dedicated output dir, otherwise pick up artifacts that
# `npm run build:win` left at the root of release/.
stage_windows() {
  if [ -d release/win-x64 ]; then
    stage_dir release/win-x64
    echo "    win-x64 assets included"
    return 0
  fi

  local found=0 file
  for file in release/*.exe release/*.exe.blockmap release/latest.yml; do
    [ -f "$file" ] || continue
    cp -f "$file" "$ASSET_DIR/$(basename "$file")"
    found=1
  done
  if [ "$found" -eq 1 ]; then
    echo "    windows assets included (from release/)"
  fi
}
stage_windows

if [ -d release/linux-x64 ]; then
  stage_dir release/linux-x64
  echo "    linux-x64 assets included"
fi

echo "==> verifying manifests reference existing files"
for manifest in "$ASSET_DIR"/latest*.yml; do
  [ -f "$manifest" ] || continue
  while IFS= read -r url; do
    name="${url##*/}"
    [ -f "$ASSET_DIR/$name" ] || warn "$(basename "$manifest") references missing asset: $name"
  done < <(sed -n 's/^[[:space:]]*- url:[[:space:]]*//p' "$manifest")
done

assets=("$ASSET_DIR"/*)
[ "${#assets[@]}" -gt 0 ] || die "no assets staged"

echo "==> publishing $TAG"
# Upload as a draft first: a draft is invisible to the updater's release feed,
# so no client can see a half-uploaded release with a manifest but no binaries.
if gh release view "$TAG" --repo "$REPO" >/dev/null 2>&1; then
  gh release upload "$TAG" "${assets[@]}" --repo "$REPO" --clobber
else
  gh release create "$TAG" --repo "$REPO" --draft \
    --title "$TAG" --notes "LunaeAI $TAG"
  gh release upload "$TAG" "${assets[@]}" --repo "$REPO" --clobber
fi

if [ "$DRAFT" -eq 1 ]; then
  echo "    kept as draft: publish it from the GitHub UI when you are ready."
else
  gh release edit "$TAG" --repo "$REPO" --draft=false
fi

echo
echo "==> done: https://github.com/$REPO/releases/tag/$TAG"
echo "    clients on an older version will see the update on next launch."
if ! is_windows; then
  for arch in "${ARCHS[@]}"; do
    echo "    $(arch_manifest "$arch"): https://github.com/$REPO/releases/download/$TAG/$(arch_manifest "$arch")"
  done
fi
