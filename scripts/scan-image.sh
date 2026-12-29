#!/usr/bin/env bash
# Scan a pushed image by digest with Trivy, before promote-image gives it its
# release tag: known vulnerabilities and secrets, on every platform. The image is
# read from the registry, never from the local builder: what is scanned is what
# ships. Writes a CycloneDX SBOM per platform.
#
# Environment:
#   REPOSITORY      image repository, e.g. quay.io/wire/my-component (required)
#   DIGEST          sha256 digest of the image, or of the index of a
#                   multi-platform one (required)
#   SEVERITY        severities that fail the scan, comma-separated (default
#                   HIGH,CRITICAL)
#   IGNORE_UNFIXED  true (default): a vulnerability no version fixes yet does
#                   not fail the scan; false: it does
#   IGNORE_FILE     Trivy ignore file listing the accepted findings; empty: none
#                   is accepted
#   OUTPUT_DIR      directory receiving the SBOMs (default a new temporary one)
# The registry login is done beforehand (docker login).
#
# Needs docker with buildx, jq and trivy on PATH. Prints findings=, platforms= and
# artifacts-json= (the SBOMs as release-manifest takes them), and appends them to
# $GITHUB_OUTPUT when set, with sbom-files (the paths of the SBOMs, one per line).
# Exits 1 on a finding, or when a platform could not be scanned.
set -euo pipefail
export LC_ALL=C
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

repository=${REPOSITORY:-}
digest=${DIGEST:-}
severity=${SEVERITY:-HIGH,CRITICAL}
ignore_unfixed=${IGNORE_UNFIXED:-true}
ignore_file=${IGNORE_FILE:-}
output_dir=${OUTPUT_DIR:-}

level='(UNKNOWN|LOW|MEDIUM|HIGH|CRITICAL)'
[[ $repository =~ ^[a-z0-9.-]+(:[0-9]+)?(/[a-z0-9._-]+)+$ ]] || die "REPOSITORY '$repository' is not an image repository"
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || die "DIGEST '$digest' is not a sha256 digest"
[[ $severity =~ ^$level(,$level)*$ ]] || die "SEVERITY '$severity' is not a comma-separated list of UNKNOWN, LOW, MEDIUM, HIGH, CRITICAL"
[[ $ignore_unfixed == true || $ignore_unfixed == false ]] || die "IGNORE_UNFIXED must be true or false (got: '$ignore_unfixed')"
[[ -z $ignore_file || -f $ignore_file ]] || die "IGNORE_FILE '$ignore_file' does not exist"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
[[ -n $output_dir ]] || output_dir=$(mktemp -d)
mkdir -p "$output_dir"

image="$repository@$digest"
docker buildx imagetools inspect --raw "$image" >"$work/manifest.json" || die "could not read $image from the registry"

# One line per platform: its digest and its name. The attestations BuildKit adds
# to an index are not images; anything else that is not an image fails, rather
# than being left out. A single image has no platform in its manifest: its name
# comes from the scan.
jq -r --arg digest "$digest" '
  if .manifests then
    .manifests[]
    | select((.platform.os == "unknown" and .annotations["vnd.docker.reference.type"] == "attestation-manifest") | not)
    | if .mediaType | IN("application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json")
      then "\(.digest) \(.platform | [.os, .architecture, .variant, .["os.version"]] | map(select(. != null)) | join("/"))"
      else error("\(.digest) is not an image: \(.mediaType)") end
  else "\($digest) " end' "$work/manifest.json" >"$work/platforms" || die "could not list the platforms of $image"
[[ -s $work/platforms ]] || die "$image holds no image"

# The flags below and nothing else: no variable of the job, no trivy.yaml,
# .trivyignore or trivy-secret.yaml of the checkout changes the scan.
unset "${!TRIVY_@}"
options=(--quiet --config "" --cache-dir "${RUNNER_TEMP:-$work}/wire-trivy-cache")
scan=(--image-src remote --disable-telemetry --skip-version-check
  --scanners "vuln,secret" --image-config-scanners secret --secret-config ""
  --severity "$severity" "--ignore-unfixed=$ignore_unfixed" --ignorefile "$ignore_file"
  --list-all-pkgs --format json --exit-code 10)

names=()
files=()
artifacts='[]'
no_package=()
end_of_life=()
rows=()
while read -r child name; do
  status=0
  report="$work/report.json"
  rm -f "$report"
  trivy image "${options[@]}" "${scan[@]}" --output "$report" "$repository@$child" || status=$?
  [[ $status == 0 || $status == 10 ]] || die "trivy could not scan $repository@$child ${name:+($name) }(exit $status)"
  count=$(jq '[.Results[]? | .Vulnerabilities[]?, .Secrets[]?] | length' "$report") || die "trivy wrote no report for $repository@$child"
  [[ $status:$count == 0:0 || ($status == 10 && $count != 0) ]] ||
    die "trivy exited $status with $count finding(s) in its report for $repository@$child"
  [[ -n $name ]] || name=$(jq -r '.Metadata.ImageConfig | "\(.os)/\(.architecture)"' "$report")
  name=${name//[^A-Za-z0-9._\/-]/-}
  [[ " ${names[*]-} " != *" $name "* ]] || die "$image holds two images for $name"
  packages=$(jq '[.Results[]?.Packages[]?] | length' "$report")
  names+=("$name")
  rows+=("| \`$name\` | $packages | $count |")
  ((packages > 0)) || no_package+=("$name")
  [[ $(jq -r '.Metadata.OS.EOSL // false' "$report") == false ]] || end_of_life+=("$name")

  # Trivy names the image itself as the place of a secret of its configuration.
  jq -c --arg platform "$name" '.ArtifactName as $image | .Results[]? | .Class as $class | .Target as $target
    | (.Vulnerabilities[]? | {severity: .Severity, id: .VulnerabilityID,
        text: ("\(.PkgName) \(.InstalledVersion)"
          + (if $class == "os-pkgs" then "" else " in \(.PkgPath // $target)" end)
          + (if .FixedVersion then ", fixed in \(.FixedVersion)" else ", no fix yet" end))}),
      (.Secrets[]? | {severity: .Severity, id: .RuleID,
        text: (if $target == $image then "secret in the image configuration (environment, labels or history)"
          else "secret in \($target):\(.StartLine)" end)})
    | . + {platform: $platform}' "$report" >>"$work/findings"

  # The SBOM lists what the image holds: what is known about it changes every day.
  file="${repository##*/}-${name//\//-}.cdx.json"
  jq 'del(.Results[]?.Vulnerabilities, .Results[]?.Secrets)' "$report" >"$work/packages.json"
  trivy convert "${options[@]}" --format cyclonedx --output "$output_dir/$file" "$work/packages.json" ||
    die "trivy could not write the SBOM of $repository@$child"
  files+=("$output_dir/$file")
  echo "$name: $packages package(s) read, $count finding(s), SBOM in $output_dir/$file"
  artifacts=$(jq -c --arg file "$file" --arg sha256 "$(sha256_of "$output_dir/$file")" \
    '. + [{type: "sbom", file: $file, sha256: $sha256}]' <<<"$artifacts")
done <"$work/platforms"

join() {
  local IFS=,
  echo "$*"
}

# The same finding on several platforms is one finding.
jq -s 'group_by([.severity, .id, .text])
  | map({severity: .[0].severity, id: .[0].id, text: .[0].text, platforms: (map(.platform) | unique | join(", "))})
  | sort_by(.severity as $s | ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"] | index($s))' "$work/findings" >"$work/list.json"
findings=$(jq length "$work/list.json")

emit findings "$findings"
emit platforms "$(join "${names[@]}")"
emit artifacts-json "$artifacts"
if [[ -n ${GITHUB_OUTPUT:-} ]]; then
  stop=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
  { echo "sbom-files<<$stop"; printf '%s\n' "${files[@]}"; echo "$stop"; } >>"$GITHUB_OUTPUT"
fi

summary "### Image scan" "" "\`$image\`" "" "| Platform | Packages read | Findings |" "|---|---|---|" "${rows[@]}"
if ((${#no_package[@]})); then
  annotate warning "No package recognised" "Trivy recognises no package in $image ($(join "${no_package[@]}")): this scan says nothing about its vulnerabilities"
fi
if ((${#end_of_life[@]})); then
  annotate warning "Unsupported OS" "the OS of $image ($(join "${end_of_life[@]}")) is out of support: it gets no security update any more, and this scan may miss vulnerabilities"
fi

if ((findings == 0)); then
  echo "No $severity finding in $image"
  exit 0
fi
jq -r "$jq_text"' .[] | "- \(.severity) \(.id | clean): \(.text | clean) (\(.platforms | clean))"' "$work/list.json"
summary "" "| Severity | Finding | Found in | Platforms |" "|---|---|---|---|" \
  "$(jq -r "$jq_text"' .[] | "| \(.severity) | `\(.id | cell)` | `\(.text | cell)` | `\(.platforms | cell)` |"' "$work/list.json")"
annotate error "Image scan" "$findings finding(s) in $image, listed in the log and the job summary: update the base image or the packages, or accept a finding in ignore-file"
exit 1
