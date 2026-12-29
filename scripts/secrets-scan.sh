#!/usr/bin/env bash
# Search the git history for secrets with gitleaks: the commits an event brings
# (a pull request, a merge group, a push) or the whole history. Every commit is
# read, not the final files: a secret that a later commit removes is still
# published with the branch.
#
# Environment:
#   COMMITS         new (default) or all
#   BASE_SHA        new: the commit the event starts from (base of the pull
#                   request or of the merge group, previous tip of a push).
#                   Empty for an event without one (schedule, dispatch): the
#                   whole history is read
#   HEAD_SHA        new: the last commit of the event (default HEAD)
#   REF_NAME        new: the branch or tag of the event
#   DEFAULT_BRANCH  new: what a new branch, a tag or a force-pushed branch is
#                   compared to, their previous tip being unknown
#   CONFIG          gitleaks configuration; empty: .gitleaks.toml at the root
#                   when there is one, else the default rules
#
# Runs at the root of a checkout that holds the full history (fetch-depth: 0).
# Needs git 2.41, jq and gitleaks on PATH. The secrets are never printed. Prints
# commits= (commits read) and findings=, and appends them to $GITHUB_OUTPUT when
# set. Exits 1 when a secret is found, or when the search could not finish.
set -euo pipefail
export LC_ALL=C
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

commits=${COMMITS:-new}
base=${BASE_SHA:-}
head=${HEAD_SHA:-HEAD}
ref_name=${REF_NAME:-}
default_branch=${DEFAULT_BRANCH:-}
config=${CONFIG:-}

[[ $commits == new || $commits == all ]] || die "commits must be new or all (got: '$commits')"
[[ -z $base || $base =~ ^[0-9a-f]{40}$ ]] || die "BASE_SHA '$base' is not a full commit SHA"
[[ $head == HEAD || $head =~ ^[0-9a-f]{40}$ ]] || die "HEAD_SHA '$head' is not a full commit SHA"
[[ -z $config || -f $config ]] || die "config '$config' does not exist"
shallow=$(git rev-parse --is-shallow-repository) || die "no git checkout here: run actions/checkout first"
[[ $shallow == false ]] || die "the checkout does not hold the full history: set fetch-depth: 0 on actions/checkout"

has_commit() {
  git cat-file -e "$1^{commit}" 2>/dev/null
}

trunk="refs/remotes/origin/$default_branch"
range=(--all)
what="the whole history"
if [[ $commits == new && -n $base ]]; then
  has_commit "$head" || die "commit $head is not in the checkout"
  if has_commit "$base"; then
    range=("$base..$head")
    what="$base..$head"
  elif [[ -n $default_branch && $ref_name != "$default_branch" ]] && has_commit "$trunk"; then
    # The previous tip is unknown: a new branch, a tag, a forced push.
    range=("$head" --not "$trunk")
    what="the commits of $ref_name that $default_branch does not have"
  fi
fi

count=$(git rev-list --count "${range[@]}") || die "git could not list $what"
if ((count == 0)); then
  echo "No commit to read in $what"
  emit commits 0
  emit findings 0
  exit 0
fi
echo "Reading $what: $count commit(s)"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# --remerge-diff adds what a merge commit changes itself, a conflict resolution
# for instance: git log leaves it out by default.
args=(git --no-banner --redact --ignore-gitleaks-allow --log-level error
  --exit-code 10 --report-format json --report-path "$work/report.json"
  --log-opts "--remerge-diff ${range[*]}")
[[ -z $config ]] || args+=(--config "$config")
# Attributes from the empty tree: git shows no content for a path marked -diff in
# .gitattributes, and gitleaks would read nothing there.
GIT_ATTR_SOURCE=$(git hash-object -t tree /dev/null)
export GIT_ATTR_SOURCE
git --attr-source="$GIT_ATTR_SOURCE" rev-parse 2>/dev/null || die "git 2.41 or later is needed: an older one leaves these files out without a word"
unset GITLEAKS_CONFIG GITLEAKS_CONFIG_TOML
status=0
gitleaks "${args[@]}" . 2>"$work/errors" || status=$?

# gitleaks exits 0 with "no leaks found" when the git command under it fails:
# any error it logs means that the search did not finish.
if [[ -s $work/errors ]]; then
  cat "$work/errors" >&2
  die "gitleaks could not read $what (exit $status): the search did not finish"
fi
findings=$(jq length "$work/report.json") || die "gitleaks wrote no report (exit $status)"
[[ $status:$findings == 0:0 || ($status == 10 && $findings != 0) ]] ||
  die "gitleaks exited $status with $findings secret(s) in its report"

emit commits "$count"
emit findings "$findings"
if [[ $status == 0 ]]; then
  echo "No secret found"
  exit 0
fi

jq -r "$jq_text"' .[] |
  "- \(.RuleID | clean) in \(.File | clean):\(.StartLine), commit \(.Commit)",
  "  fingerprint: \(.Fingerprint | clean)"' "$work/report.json"
summary "### Secrets found in the history" "" "| Rule | File | Commit |" "|---|---|---|" \
  "$(jq -r "$jq_text"' .[] | "| `\(.RuleID | cell)` | `\(.File | cell):\(.StartLine)` | `\(.Commit[0:12])` |"' "$work/report.json")" "" \
  "Revoke them first: a commit that removes a secret does not take it out of the history."
annotate error "Secrets in the history" "$findings secret(s) in $count commit(s), listed in the log and the job summary: revoke them first, removing the line is not enough"
exit 1
