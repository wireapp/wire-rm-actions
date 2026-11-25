#!/usr/bin/env bash
# The draft GitHub Release of a release candidate (ADR-0021 sections 3 and 4): created at
# preparation with every artifact as an asset, resolved and downloaded at publication, then
# published LAST, which creates the tag. Three modes, selected by MODE:
#
#   create   refuse when a release (draft or published) already has the tag, then create the
#            draft on TARGET with TITLE, BODY_FILE and ASSETS, and resolve its id (drafts are
#            absent from /releases/tags/{tag}: list and filter, retried, the list being
#            eventually consistent; more than one match is a conflict);
#   resolve  find the draft (RELEASE_ID, else the only draft with the tag), check it is a
#            draft with the expected tag and target, check the tag state, and download its
#            assets into ASSET_DIR (DOWNLOAD); the sha256 checks are release-manifest verify.
#            IF_PUBLISHED=resume (default) also accepts the release once published (a step
#            after the publication, such as its declaration, rerun);
#   publish  the same checks, replace REPLACE_ASSETS on the draft, decide make_latest and
#            publish the draft (draft=false), which creates the tag on its target commit.
#
# The tag state: absent, or present at the target commit (a publication completed earlier);
# present at another commit fails.
#
# A published release fails resolve and publish (IF_PUBLISHED=fail, the default): a workflow
# run for a version already out stops before it redoes anything. A workflow that replays the
# steps after the tag asks for it with IF_PUBLISHED=resume: resolve and publish then accept the
# release once it is published, provided its tag exists at the commit it targets (and at
# EXPECTED_COMMIT when given). resolve downloads its assets as for a draft; publish changes
# nothing, after checking each REPLACE_ASSETS file against the published asset (the manifest
# without its `publication` block, any other file byte for byte), and fails on a difference.
#
# Inputs (environment): GH_TOKEN, REPO (owner/name, default $GITHUB_REPOSITORY), MODE,
# VERSION, TAG_PREFIX (default v);
# create: TARGET (full commit sha), TITLE (default the tag), BODY_FILE, PRERELEASE (auto: the
#   version has a pre-release suffix), ASSETS (paths, one per line), CREATE_ATTEMPTS (5),
#   CREATE_DELAY (3 seconds);
# resolve, publish: RELEASE_ID, EXPECTED_COMMIT, IF_PUBLISHED (fail, resume);
# resolve: ASSET_DIR (default $RUNNER_TEMP/release-assets), DOWNLOAD (none, manifest,
#   manifest-files, all), MANIFEST_NAME (release-manifest.json), ASSETS (more asset names);
# publish: REPLACE_ASSETS (<path> or <name>=<path>, one per line), MAKE_LATEST (auto, true,
#   false, legacy), SOURCE_REF, LATEST_BRANCHES (regex, default ^dev$).
#
# Outputs (stdout and $GITHUB_OUTPUT): id, tag, url; create: published-url; resolve:
# target-commitish, prerelease, draft, tag-exists, asset-dir, manifest, body-file; resolve,
# publish: already-published, released-at (the publication date YYYY-MM-DD, empty for a draft);
# publish: make-latest (unchanged on a published release).
set -euo pipefail
export LC_ALL=C
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

MODE="${MODE:-}"
REPO="${REPO:-${GITHUB_REPOSITORY:-}}"
VERSION="${VERSION:-}"
TAG_PREFIX="${TAG_PREFIX-v}"
RELEASE_ID="${RELEASE_ID:-}"
EXPECTED_COMMIT="${EXPECTED_COMMIT:-}"
MANIFEST_NAME="${MANIFEST_NAME:-release-manifest.json}"
IF_PUBLISHED="${IF_PUBLISHED:-fail}"
SERVER_URL="${GITHUB_SERVER_URL:-https://github.com}"

# A release asset name: one plain file name, never a path.
plain_name() {
  [[ "$1" =~ ^[A-Za-z0-9._+-]+$ && "$1" != . && "$1" != .. ]]
}

# The releases with the tag, drafts included, as a JSON array.
releases_for_tag() {
  gh api --paginate "repos/${REPO}/releases?per_page=100" \
    | jq -cs --arg tag "$1" '[(add // [])[] | select(.tag_name == $tag)]'
}

assets_of() {
  gh api --paginate "repos/${REPO}/releases/$1/assets?per_page=100" | jq -cs 'add // []'
}

# The commit a tag points to (annotated tags dereferenced), empty when the tag does not exist.
tag_commit() {
  local tag="$1" object type sha
  # The || return 1 is not optional: the callers run this in a command substitution on the
  # left of an ||, where errexit does not reach it, and an API error would read as no tag.
  object="$(gh api "repos/${REPO}/git/matching-refs/tags/${tag}" \
    | jq -c --arg ref "refs/tags/${tag}" '[.[] | select(.ref == $ref) | .object] | first')" || return 1
  [[ "$object" != null ]] || return 0
  type="$(jq -r '.type' <<<"$object")"
  sha="$(jq -r '.sha' <<<"$object")"
  while [[ "$type" == tag ]]; do
    object="$(gh api "repos/${REPO}/git/tags/${sha}" | jq -c '.object')" || return 1
    type="$(jq -r '.type' <<<"$object")"
    sha="$(jq -r '.sha' <<<"$object")"
  done
  printf '%s\n' "$sha"
}

# check_tag_state <tag> <commit>: prints true when the tag exists (at the commit), false when
# it does not; fails when it exists at another commit.
check_tag_state() {
  local tag="$1" commit="$2" existing
  existing="$(tag_commit "$tag")" || die "could not read the tag ${tag} of ${REPO}"
  if [[ -z "$existing" ]]; then
    echo "Tag ${tag} does not exist yet: it is created when the release is published." >&2
    echo false
  elif [[ "$existing" == "$commit" ]]; then
    echo "Tag ${tag} already exists at the expected commit ${commit}." >&2
    echo true
  else
    die "tag ${tag} already exists at ${existing}, expected ${commit}: refusing to publish"
  fi
}

# The draft of the tag, or with IF_PUBLISHED=resume the release published from it, checked:
# prints the release JSON.
resolve_draft() {
  local tag="$1" id="$RELEASE_ID" matches drafts published data commit
  if [[ -z "$id" ]]; then
    # GitHub permits several drafts sharing a tag_name: exactly one must match.
    matches="$(releases_for_tag "$tag")" || die "could not list the releases of ${REPO}"
    drafts="$(jq '[.[] | select(.draft == true)] | length' <<<"$matches")"
    published="$(jq '[.[] | select(.draft != true)] | length' <<<"$matches")"
    if [[ "$drafts" -eq 1 && "$published" -eq 0 ]]; then
      id="$(jq -r '[.[] | select(.draft == true)][0].id' <<<"$matches")"
    elif [[ "$drafts" -eq 0 && "$published" -eq 1 && "$IF_PUBLISHED" == resume ]]; then
      id="$(jq -r '[.[] | select(.draft != true)][0].id' <<<"$matches")"
    elif [[ "$drafts" -gt 0 && "$published" -gt 0 ]]; then
      die "tag ${tag} has a published release and ${drafts} draft(s): refusing to guess"
    else
      die "expected exactly one draft release for tag ${tag}, found ${drafts}"
    fi
  fi
  data="$(gh api "repos/${REPO}/releases/${id}")" || die "could not read release ${id} of ${REPO}"
  if [[ "$(jq -r '.draft' <<<"$data")" != true && "$IF_PUBLISHED" != resume ]]; then
    die "release ${id} (tag $(jq -r '.tag_name' <<<"$data")) is not a draft: refusing to publish"
  fi
  [[ "$(jq -r '.tag_name' <<<"$data")" == "$tag" ]] \
    || die "release ${id} has tag_name '$(jq -r '.tag_name' <<<"$data")', expected '${tag}'"
  if [[ -n "$EXPECTED_COMMIT" && "$(jq -r '.target_commitish' <<<"$data")" != "$EXPECTED_COMMIT" ]]; then
    die "release ${id} targets '$(jq -r '.target_commitish' <<<"$data")', expected '${EXPECTED_COMMIT}'"
  fi
  if [[ "$(jq -r '.draft' <<<"$data")" != true ]]; then
    # Published: the tag must be there, at the commit the release targets.
    commit="$(jq -r '.target_commitish' <<<"$data")"
    [[ "$(check_tag_state "$tag" "$commit")" == true ]] \
      || die "release ${id} is published but its tag ${tag} does not exist: refusing to resume"
    echo "Release ${id} (tag ${tag}) is already published at ${commit}: resuming after the publication." >&2
  fi
  printf '%s\n' "$data"
}

# api_error <response>: the reason in the body GitHub answers an error with, on one line (gh
# prints only "Validation Failed (HTTP 422)" on stderr; the body is on stdout, which the callers
# capture). Empty when the body says nothing usable.
api_error() {
  jq -r '[.message // empty, (.errors // [] | .[] | (.message // .code // empty))] | join("; ")' <<<"$1" 2>/dev/null \
    | tr -d '[:cntrl:]' | cut -c1-300 || true
}

# The publication date of a release (YYYY-MM-DD), empty for a draft.
released_at() {
  jq -r 'if .draft == true then "" else ((.published_at // "") | split("T")[0] // "") end' <<<"$1"
}

create() {
  local tag="$1" target="${TARGET:-}" title="${TITLE:-}" body="${BODY_FILE:-}"
  local prerelease="${PRERELEASE:-auto}" attempts="${CREATE_ATTEMPTS:-5}" delay="${CREATE_DELAY:-3}"
  local -a files=() args=()
  local line names matches count id url attempt existing

  [[ "$target" =~ ^[0-9a-f]{40}$ ]] || die "target '${target}' is not a full commit sha"
  [[ -n "$title" ]] || title="$tag"
  [[ -z "$body" || -f "$body" ]] || die "body file '${body}' not found"
  case "$prerelease" in
    auto) if [[ "$VERSION" == *-* ]]; then prerelease=true; else prerelease=false; fi ;;
    true | false) ;;
    *) die "prerelease must be auto, true or false (got: '${prerelease}')" ;;
  esac
  while IFS= read -r line; do
    [[ -n "${line//[[:space:]]/}" ]] || continue
    [[ -f "$line" ]] || die "asset '${line}' not found"
    plain_name "$(basename "$line")" || die "asset name '$(basename "$line")' is not a plain file name"
    files+=("$line")
  done <<<"${ASSETS:-}"
  if [[ ${#files[@]} -gt 0 ]]; then
    names="$(for line in "${files[@]}"; do basename "$line"; done | sort | uniq -d)"
    [[ -z "$names" ]] || die "two assets share the name: ${names}"
  fi

  # Repeated right before the creation, to narrow the race window (ci-gate checks it earlier).
  existing="$(releases_for_tag "$tag" | jq -r 'map(.id | tostring) | join(", ")')" \
    || die "could not list the releases of ${REPO}"
  [[ -z "$existing" ]] || die "a draft or published release already exists for tag ${tag} (id(s): ${existing})"

  args=(--repo "$REPO" --target "$target" --title "$title" --draft)
  if [[ -n "$body" ]]; then args+=(--notes-file "$body"); else args+=(--notes ""); fi
  [[ "$prerelease" == false ]] || args+=(--prerelease)
  # tail -n1: only the URL is wanted.
  url="$(gh release create "$tag" ${files[@]+"${files[@]}"} "${args[@]}" | tail -n1)" \
    || die "gh release create ${tag} failed"
  echo "Created draft release: ${url}"

  id=""
  for ((attempt = 1; attempt <= attempts; attempt++)); do
    matches="$(releases_for_tag "$tag")" || die "could not list the releases of ${REPO}"
    count="$(jq 'length' <<<"$matches")"
    if [[ "$count" -eq 1 ]]; then
      id="$(jq -r '.[0].id' <<<"$matches")"
      url="$(jq -r '.[0].html_url // empty' <<<"$matches")"
      break
    fi
    [[ "$count" -le 1 ]] || die "found ${count} releases for ${tag}: refusing to guess which draft to publish"
    echo "the releases list has not caught up with ${tag} yet (attempt ${attempt}/${attempts}), retrying in ${delay}s"
    sleep "$delay"
  done
  [[ -n "$id" ]] || die "${tag} was created but never appeared in the releases list after ${attempts} attempts. The draft exists and must be deleted before preparing this version again."
  [[ -n "$url" ]] || url="${SERVER_URL}/${REPO}/releases"

  emit id "$id"
  emit tag "$tag"
  emit url "$url"
  emit published-url "${SERVER_URL}/${REPO}/releases/tag/${tag}"
  summary "### Draft release ready" "" \
    "[Review the draft ${tag}](${url}): this link works while the release is a draft." "" \
    "Once published it becomes [\`${tag}\`](${SERVER_URL}/${REPO}/releases/tag/${tag}); that URL 404s until then, because the tag does not exist yet."
  if [[ ${#files[@]} -gt 0 ]]; then
    summary "" "| Asset |" "| --- |"
    for line in "${files[@]}"; do summary "| \`$(basename "$line")\` |"; done
  fi
}

download_asset() {
  local assets="$1" name="$2" dir="$3" id
  plain_name "$name" || die "asset name '${name}' is not a plain file name"
  id="$(jq -r --arg name "$name" '.[] | select(.name == $name) | .id' <<<"$assets")"
  [[ -n "$id" ]] || die "asset '${name}' not found on the release"
  # A draft asset's browser_download_url 404s: the asset API with an octet-stream Accept.
  gh api -H "Accept: application/octet-stream" "repos/${REPO}/releases/assets/${id}" >"${dir}/${name}" \
    || die "could not download asset '${name}'"
  echo "Downloaded ${name}"
}

resolve() {
  local tag="$1" data id target assets dir="${ASSET_DIR:-}" download="${DOWNLOAD:-manifest}"
  local manifest="" body_file tag_exists line
  local -a names=()

  case "$download" in none | manifest | manifest-files | all) ;; *)
    die "download must be none, manifest, manifest-files or all (got: '${download}')" ;;
  esac
  plain_name "$MANIFEST_NAME" || die "manifest-name '${MANIFEST_NAME}' is not a plain file name"
  [[ -n "$dir" ]] || dir="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/release-assets"

  data="$(resolve_draft "$tag")"
  id="$(jq -r '.id' <<<"$data")"
  target="$(jq -r '.target_commitish' <<<"$data")"
  echo "Resolved release ${id} (tag ${tag}, target ${target}, draft $(jq -r '.draft' <<<"$data"))"
  tag_exists="$(check_tag_state "$tag" "$target")"

  mkdir -p "$dir"
  body_file="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/draft-release-body.XXXXXX")"
  jq -j '.body // ""' <<<"$data" >"$body_file"

  if [[ "$download" != none || -n "${ASSETS:-}" ]]; then
    assets="$(assets_of "$id")" || die "could not list the assets of release ${id}"
    case "$download" in
      manifest | manifest-files) names+=("$MANIFEST_NAME") ;;
      all) while IFS= read -r line; do names+=("$line"); done < <(jq -r '.[].name' <<<"$assets") ;;
    esac
    if [[ "$download" == manifest || "$download" == manifest-files ]]; then
      download_asset "$assets" "$MANIFEST_NAME" "$dir"
      manifest="${dir}/${MANIFEST_NAME}"
    fi
    if [[ "$download" == manifest-files ]]; then
      # Every file the manifest names: chart packages and release documents.
      jq -e 'type == "object"' "$manifest" >/dev/null 2>&1 || die "${MANIFEST_NAME} is not a JSON object"
      while IFS= read -r line; do
        [[ -n "$line" ]] && names+=("$line")
      done < <(jq -r '[((.artifacts // [])[] | .file? // empty), ((.documents // {})[] | .file? // empty)] | unique | .[]' "$manifest")
    fi
    while IFS= read -r line; do
      line="${line//[[:space:]]/}"
      [[ -n "$line" ]] && names+=("$line")
    done <<<"${ASSETS:-}"
    if [[ ${#names[@]} -gt 0 ]]; then
      while IFS= read -r line; do
        [[ "$line" == "$MANIFEST_NAME" && -n "$manifest" ]] && continue
        download_asset "$assets" "$line" "$dir"
      done < <(printf '%s\n' "${names[@]}" | sort -u)
    fi
    if [[ "$download" == all && -f "${dir}/${MANIFEST_NAME}" ]]; then
      manifest="${dir}/${MANIFEST_NAME}"
    fi
  fi

  emit id "$id"
  emit tag "$tag"
  emit url "$(jq -r '.html_url // ""' <<<"$data")"
  emit target-commitish "$target"
  emit prerelease "$(jq -r '.prerelease' <<<"$data")"
  emit draft "$(jq -r '.draft' <<<"$data")"
  emit released-at "$(released_at "$data")"
  emit tag-exists "$tag_exists"
  emit already-published "$(jq -r 'if .draft then "false" else "true" end' <<<"$data")"
  emit asset-dir "$dir"
  emit manifest "$manifest"
  emit body-file "$body_file"
}

make_latest() {
  local data="$1" value="${MAKE_LATEST:-auto}" source_ref="${SOURCE_REF:-}"
  local branches="${LATEST_BRANCHES-^dev$}" refs ref t newer=""
  case "$value" in
    true | false | legacy) echo "$value"; return ;;
    auto) ;;
    *) die "make-latest must be auto, true, false or legacy (got: '${value}')" ;;
  esac
  # A GA from a latest branch is Latest, unless a newer GA went out while the approval waited.
  if [[ "$(jq -r '.prerelease' <<<"$data")" == true || "$VERSION" == *-* ]]; then
    echo false
    return
  fi
  if [[ -n "$branches" ]]; then
    [[ -n "$source_ref" ]] || die "make-latest auto needs the source-ref of a GA (or an empty latest-branches)"
    if [[ ! "$source_ref" =~ $branches ]]; then
      echo "A GA from ${source_ref}: not the Latest release." >&2
      echo false
      return
    fi
  fi
  refs="$(gh api "repos/${REPO}/git/matching-refs/tags/${TAG_PREFIX}" | jq -r '.[].ref')" \
    || die "could not list the tags of ${REPO}"
  while IFS= read -r ref; do
    t="${ref#refs/tags/}"
    [[ "$t" == "$TAG_PREFIX"* ]] || continue
    t="${t#"$TAG_PREFIX"}"
    [[ "$t" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || continue
    if [[ "$("$here/semver.sh" compare "$t" "$VERSION")" == 1 ]]; then newer="${TAG_PREFIX}${t}"; break; fi
  done <<<"$refs"
  if [[ -n "$newer" ]]; then
    warn "${newer} is already released and newer than ${TAG_PREFIX}${VERSION}: publishing with make_latest=false so the newer release keeps the Latest badge."
    echo false
    return
  fi
  echo true
}

content_type() {
  case "$1" in
    *.json) echo application/json ;;
    *.md) echo text/markdown ;;
    *.tgz | *.tar.gz) echo application/gzip ;;
    *.zip) echo application/zip ;;
    *) echo application/octet-stream ;;
  esac
}

replace_assets() {
  local data="$1" id upload line name path assets old
  id="$(jq -r '.id' <<<"$data")"
  upload="$(jq -r '.upload_url // ""' <<<"$data")"
  upload="${upload%%\{*}"
  [[ -n "$upload" ]] || upload="https://uploads.github.com/repos/${REPO}/releases/${id}/assets"
  while IFS= read -r line; do
    [[ -n "${line//[[:space:]]/}" ]] || continue
    if [[ "$line" == *=* ]]; then name="${line%%=*}"; path="${line#*=}"; else path="$line"; name="$(basename "$line")"; fi
    plain_name "$name" || die "asset name '${name}' is not a plain file name"
    [[ -f "$path" ]] || die "asset '${path}' not found"
    assets="$(assets_of "$id")" || die "could not list the assets of release ${id}"
    old="$(jq -r --arg name "$name" '.[] | select(.name == $name) | .id' <<<"$assets")"
    if [[ -n "$old" ]]; then
      gh api --method DELETE "repos/${REPO}/releases/assets/${old}" >/dev/null || die "could not delete asset '${name}'"
    fi
    gh api --method POST -H "Content-Type: $(content_type "$name")" "${upload}?name=${name}" --input "$path" >/dev/null \
      || die "could not upload asset '${name}'"
    echo "Replaced asset ${name} with ${path}"
  done <<<"${REPLACE_ASSETS:-}"
}

# same_asset <assets JSON> <name> <path>: the published asset holds what <path> holds; the
# manifest is compared without its `publication` block, which only records the run.
same_asset() {
  local assets="$1" name="$2" path="$3" dir
  dir="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/draft-release-check.XXXXXX")"
  jq -e --arg name "$name" 'any(.[]; .name == $name)' <<<"$assets" >/dev/null \
    || die "asset '${name}' is not on the published release: refusing to resume"
  download_asset "$assets" "$name" "$dir" >/dev/null
  if [[ "$name" == "$MANIFEST_NAME" ]]; then
    diff <(jq -S 'del(.publication)' "${dir}/${name}") <(jq -S 'del(.publication)' "$path") >/dev/null 2>&1
  else
    [[ "$(sha256_of "${dir}/${name}")" == "$(sha256_of "$path")" ]]
  fi
}

# A rerun after the publication: nothing is written, every replacement must already be there.
resume_published() {
  local tag="$1" data="$2" id assets line name path
  id="$(jq -r '.id' <<<"$data")"
  assets="$(assets_of "$id")" || die "could not list the assets of release ${id}"
  while IFS= read -r line; do
    [[ -n "${line//[[:space:]]/}" ]] || continue
    if [[ "$line" == *=* ]]; then name="${line%%=*}"; path="${line#*=}"; else path="$line"; name="$(basename "$line")"; fi
    plain_name "$name" || die "asset name '${name}' is not a plain file name"
    [[ -f "$path" ]] || die "asset '${path}' not found"
    same_asset "$assets" "$name" "$path" \
      || die "release ${tag} is already published with another ${name}: refusing to resume (publish a new version, or fix the release by hand)"
    echo "Published asset ${name} matches ${path}"
  done <<<"${REPLACE_ASSETS:-}"
  echo "Release ${tag} was already published: nothing changed, the next steps run again."
  summary "### Release already published" "" \
    "[\`${tag}\`]($(jq -r '.html_url // ""' <<<"$data")) was published by an earlier run: its assets were checked, nothing was changed."
  emit id "$id"
  emit tag "$tag"
  emit url "$(jq -r '.html_url // ""' <<<"$data")"
  emit already-published true
  emit make-latest unchanged
  emit released-at "$(released_at "$data")"
}

publish() {
  local tag="$1" data id target latest url published detail
  data="$(resolve_draft "$tag")"
  if [[ "$(jq -r '.draft' <<<"$data")" != true ]]; then
    resume_published "$tag" "$data"
    return
  fi
  id="$(jq -r '.id' <<<"$data")"
  target="$(jq -r '.target_commitish' <<<"$data")"
  check_tag_state "$tag" "$target" >/dev/null
  latest="$(make_latest "$data")"
  replace_assets "$data"
  # draft is a boolean (-F), make_latest a string enum (-f). The tag is born here.
  if ! published="$(gh api --method PATCH "repos/${REPO}/releases/${id}" -F draft=false -f "make_latest=${latest}")"; then
    detail="$(api_error "$published")"
    die "could not publish release ${id}${detail:+: ${detail}} (publishing creates the tag ${tag}: a tag ruleset can refuse it)"
  fi
  url="$(jq -r '.html_url // ""' <<<"$published")"
  echo "Published release ${tag} (make_latest=${latest})"
  emit id "$id"
  emit tag "$tag"
  emit url "$url"
  emit already-published false
  emit make-latest "$latest"
  emit released-at "$(released_at "$published")"
}

main() {
  local tag
  [[ "$REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die "REPO '${REPO}' is not owner/name"
  [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]] || die "VERSION '${VERSION}' is not a release version"
  [[ "$TAG_PREFIX" =~ ^[A-Za-z0-9._/-]*$ ]] || die "tag-prefix '${TAG_PREFIX}' has unexpected characters"
  [[ -z "$RELEASE_ID" || "$RELEASE_ID" =~ ^[0-9]+$ ]] || die "release-id '${RELEASE_ID}' is not numeric"
  [[ -z "$EXPECTED_COMMIT" || "$EXPECTED_COMMIT" =~ ^[0-9a-f]{40}$ ]] || die "expected-commit '${EXPECTED_COMMIT}' is not a full commit sha"
  [[ "$IF_PUBLISHED" == fail || "$IF_PUBLISHED" == resume ]] || die "if-published must be fail or resume (got: '${IF_PUBLISHED}')"
  tag="${TAG_PREFIX}${VERSION}"
  case "$MODE" in
    create) create "$tag" ;;
    resolve) resolve "$tag" ;;
    publish) publish "$tag" ;;
    *) die "MODE must be create, resolve or publish (got: '${MODE}')" ;;
  esac
}

main "$@"
