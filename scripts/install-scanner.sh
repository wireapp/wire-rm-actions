#!/usr/bin/env bash
# Install one scanner, gitleaks or trivy, for this job: the release archive of
# TOOL_VERSION for this runner, checked against the sha256 given, unpacked into
# DEST. A sha256 mismatch fails before anything is unpacked. A copy already on
# PATH is not used, unlike crane: two versions of a scanner do not find the same
# things, and a gate must not depend on what the runner happens to hold.
#
# Environment:
#   TOOL           gitleaks or trivy (required)
#   TOOL_VERSION   release tag, vX.Y.Z (required)
#   TOOL_SHA256    sha256 of the release archive for this runner's OS and
#                  architecture (required)
#   DEST           directory receiving the binary (required)
#   TOOL_BASE_URL  where the archives are (default: the GitHub releases of the
#                  tool; a file:// URL in the tests)
set -euo pipefail
export LC_ALL=C
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

TOOL=${TOOL:-}
TOOL_VERSION=${TOOL_VERSION:-}
TOOL_SHA256=${TOOL_SHA256:-}
DEST=${DEST:-}

case "$TOOL" in
  gitleaks) repository=gitleaks/gitleaks ;;
  trivy) repository=aquasecurity/trivy ;;
  *) die "TOOL must be gitleaks or trivy (got: '$TOOL')" ;;
esac
[[ $TOOL_VERSION =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "$TOOL-version must be vX.Y.Z (got: '$TOOL_VERSION')"
[[ $TOOL_SHA256 =~ ^[0-9a-f]{64}$ ]] || die "$TOOL-sha256 must be the 64-character hex sha256 of the release archive (got: '$TOOL_SHA256')"
[[ -n $DEST ]] || die "DEST is required"

platform="$(uname -s)/$(uname -m)"
case "$TOOL:$platform" in
  gitleaks:Linux/x86_64) suffix=linux_x64 ;;
  gitleaks:Linux/aarch64) suffix=linux_arm64 ;;
  gitleaks:Darwin/x86_64) suffix=darwin_x64 ;;
  gitleaks:Darwin/arm64) suffix=darwin_arm64 ;;
  trivy:Linux/x86_64) suffix=Linux-64bit ;;
  trivy:Linux/aarch64) suffix=Linux-ARM64 ;;
  trivy:Darwin/x86_64) suffix=macOS-64bit ;;
  trivy:Darwin/arm64) suffix=macOS-ARM64 ;;
  *) die "unsupported runner $platform" ;;
esac

base=${TOOL_BASE_URL:-https://github.com/${repository}/releases/download}
archive="${TOOL}_${TOOL_VERSION#v}_${suffix}.tar.gz"
url="${base%/}/${TOOL_VERSION}/${archive}"
proto='=https'
[[ $base == file://* ]] && proto='=file'

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

echo "$TOOL $TOOL_VERSION for $platform from $url"
curl --fail --silent --show-error --location --proto "$proto" --tlsv1.2 --retry 3 \
  -o "$tmp/$archive" "$url" || die "could not download $url"
got=$(sha256_of "$tmp/$archive")
[[ $got == "$TOOL_SHA256" ]] || die "$archive: sha256 $got, expected $TOOL_SHA256 ($TOOL-sha256 must match $TOOL-version and this runner's OS and architecture)"
tar -xzf "$tmp/$archive" -C "$tmp" "$TOOL" || die "$archive holds no $TOOL binary"
mkdir -p "$DEST"
chmod 0755 "$tmp/$TOOL"
mv -f "$tmp/$TOOL" "$DEST/$TOOL"
echo "$TOOL $TOOL_VERSION installed in $DEST (sha256 of the archive checked)"
