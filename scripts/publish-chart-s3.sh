#!/usr/bin/env bash
# Push a packaged chart (<name>-<version>.tgz) to an S3 Helm repository with
# the AWS CLI and `helm repo index`, without any Helm plugin: the package goes
# next to index.yaml under a relative URL, as `helm s3 push --relative` did.
# The same package already under that version is a no-op, another content a
# failure. Works with Helm 3 and Helm 4.
#
# Environment:
#   CHART_FILE        path of the packaged chart
#   S3_REPOSITORY     repository name (charts-develop, charts-extra, ...)
#   S3_URL            repository URL; default s3://public.wire.com/<S3_REPOSITORY>
#   AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY   read by the AWS CLI
#   AWS_REGION        region of the bucket; empty asks S3 for it
#
# Outputs: name, version, status (pushed | present), repository (the S3 URL).
set -euo pipefail
export LC_ALL=C
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

CHART_FILE="${CHART_FILE:-}"
S3_REPOSITORY="${S3_REPOSITORY:-}"
S3_URL="${S3_URL:-}"

[[ -f $CHART_FILE ]] || die "chart-file '$CHART_FILE' not found"
[[ $S3_REPOSITORY =~ ^[a-z0-9][a-z0-9-]*$ ]] || die "s3-repository must be a lowercase repository name (got: '$S3_REPOSITORY')"
[[ -n $S3_URL ]] || S3_URL="s3://public.wire.com/${S3_REPOSITORY}"
[[ $S3_URL =~ ^s3://[a-z0-9][a-z0-9.-]*[a-z0-9](/.*)?$ ]] || die "s3-url must be s3://<bucket>[/<prefix>] (got: '$S3_URL')"
[[ -n ${AWS_ACCESS_KEY_ID:-} && -n ${AWS_SECRET_ACCESS_KEY:-} ]] || die "AWS credentials are required"
S3_URL="${S3_URL%/}"
bucket="${S3_URL#s3://}"
bucket="${bucket%%/*}"

chart_field() {
  helm show chart "$CHART_FILE" | sed -n "s/^$1: *//p" | head -n1
}
name="$(chart_field name)"
version="$(chart_field version)"
[[ -n $name && -n $version ]] || die "cannot read the name and version of $CHART_FILE"
file="$(basename "$CHART_FILE")"
[[ $file == "${name}-${version}.tgz" ]] || die "$file should be named ${name}-${version}.tgz"
expected_sha256="$(sha256_of "$CHART_FILE")"

# helm-s3 found the region of the bucket by itself; the AWS CLI needs it. The
# action passes an empty aws-region as AWS_REGION="", which the CLI takes as a
# region (endpoint https://s3..amazonaws.com): unset it, and ask us-east-1,
# which answers GetBucketLocation for a bucket of any region. An empty
# LocationConstraint means us-east-1.
if [[ -z ${AWS_REGION:-} ]]; then
  unset AWS_REGION AWS_DEFAULT_REGION
  location="$(aws s3api get-bucket-location --region us-east-1 --bucket "$bucket" --query LocationConstraint --output text)" \
    || die "cannot read the region of the bucket $bucket: set aws-region"
  [[ -z $location || $location == None || $location == null ]] && location=us-east-1
  AWS_REGION="$location"
fi
export AWS_REGION AWS_DEFAULT_REGION="$AWS_REGION"

emit name "$name"
emit version "$version"
emit repository "$S3_URL"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# Copy one object to a local file: 0 when copied, 2 when the object does not
# exist (a 404), 1 on any other error. An access or network error must never
# read as "absent" and send a rerun into a push over an existing version.
fetch() {
  local err
  if err="$(aws s3 cp --only-show-errors "$1" "$2" 2>&1)"; then
    return 0
  fi
  if [[ $err == *"(404)"* || $err == *"NoSuchKey"* ]]; then
    return 2
  fi
  echo "$err" >&2
  return 1
}

# The repository must exist: helm-s3 needed `helm s3 init` too, and creating
# an index here would hide a wrong URL.
rc=0
fetch "${S3_URL}/index.yaml" "$work/index.yaml" || rc=$?
case $rc in
0) ;;
2) die "no index.yaml at ${S3_URL}: not a Helm repository (wrong s3-url or s3-repository?)" ;;
*) die "cannot read ${S3_URL}/index.yaml" ;;
esac

in_index() {
  grep -qF -- "- ${file}" "$1"
}

upload_package=true
rc=0
fetch "${S3_URL}/${file}" "$work/existing.tgz" || rc=$?
case $rc in
0)
  existing_sha256="$(sha256_of "$work/existing.tgz")"
  [[ $existing_sha256 == "$expected_sha256" ]] \
    || die "${name} ${version} already exists in ${S3_REPOSITORY} with sha256 ${existing_sha256}, expected ${expected_sha256}: refusing to overwrite"
  if in_index "$work/index.yaml"; then
    echo "${name} ${version} is already in ${S3_REPOSITORY} with the same sha256: nothing to push."
    emit status present
    summary "Chart \`${name} ${version}\` already in \`${S3_URL}\`."
    exit 0
  fi
  # The package is there but the index lost its entry (two pushes at once):
  # put the entry back.
  echo "${file} is in ${S3_REPOSITORY} with the same sha256 but missing from the index: indexing it again."
  upload_package=false
  ;;
2) ;;
*) die "cannot check whether ${S3_URL}/${file} exists" ;;
esac

# The package first, the index last: a reader never sees an entry whose file
# is missing. `helm repo index` without --url writes the relative URL
# <name>-<version>.tgz, and --merge keeps every other entry of the index.
mkdir "$work/chart"
cp "$CHART_FILE" "$work/chart/$file"
helm repo index "$work/chart" --merge "$work/index.yaml"
# `helm repo index` skips a package it cannot load without failing.
in_index "$work/chart/index.yaml" \
  || die "helm repo index did not add ${file} to the index: is it a valid chart package?"
if $upload_package; then
  aws s3 cp --only-show-errors "$work/chart/$file" "${S3_URL}/${file}"
fi
aws s3 cp --only-show-errors --content-type application/x-yaml "$work/chart/index.yaml" "${S3_URL}/index.yaml"

echo "Pushed ${file} to ${S3_REPOSITORY} (${S3_URL})."
emit status pushed
summary "Chart \`${name} ${version}\` pushed to \`${S3_URL}\`."
