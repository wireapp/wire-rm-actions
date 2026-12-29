[wire-rm-actions](../README.md) ·
[version](../version/README.md) ·
[build-image](../build-image/README.md) ·
[quay-login](../quay-login/README.md) ·
[publish-chart](../publish-chart/README.md) ·
[notify-rm](../notify-rm/README.md) ·
[changelog](../changelog/README.md) ·
[release-declaration](../release-declaration/README.md) ·
[release-documents](../release-documents/README.md) ·
[release-manifest](../release-manifest/README.md) ·
[compatibility](../compatibility/README.md) ·
[release-inputs](../release-inputs/README.md) ·
[release-source](../release-source/README.md) ·
[promote-image](../promote-image/README.md) ·
[ci-gate](../ci-gate/README.md) ·
[draft-release](../draft-release/README.md) ·
[publish-chart-s3](../publish-chart-s3/README.md) ·
[publish-extra-chart](../publish-extra-chart/README.md) ·
[wire-builds-bump](../wire-builds-bump/README.md) ·
**secrets-scan** ·
[scan-image](../scan-image/README.md)

# secrets-scan

> Search the commits of a pull request or of a push for secrets, or the whole
> history of the repository. A secret that a later commit removes is still
> found.

## Definition

A secret pushed to a repository stays in its history, even when the next commit
removes it. `secrets-scan` reads every commit an event brings with
[gitleaks](https://github.com/gitleaks/gitleaks) and fails when one of them
adds a secret. It prints the rule, the file, the line and the commit, never
the secret.

## Technical reference

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `commits` | no | `new` | `new`: the commits the event brings (see below). `all`: always the whole history. |
| `config` | no | `""` | Path of a gitleaks configuration; empty reads `.gitleaks.toml` at the root when there is one, else the default rules of gitleaks. |
| `gitleaks-version` | no | `v8.30.1` | Release of `gitleaks` installed for this job; change `gitleaks-sha256` with it. |
| `gitleaks-sha256` | no | the Linux x86_64 archive of `v8.30.1` | sha256 of the `gitleaks_<version>_<os>_<arch>.tar.gz` archive of that release for the runner: another version or architecture (an arm64 runner) needs its own, from the release's `gitleaks_<version>_checksums.txt`. |

### Outputs

| Output | Example | Description |
|---|---|---|
| `commits` | `12` | How many commits were read. |
| `findings` | `0` | How many secrets were found; empty when the search could not finish. |

### Requirements

- `actions/checkout` with `fetch-depth: 0`: a shallow checkout is refused.
- `git` 2.41 or later, `jq`, `curl` and `tar` (all GitHub-hosted Ubuntu
  runners). No token, and no permission beyond `contents: read`.

### Behaviour

1. Downloads `gitleaks`, checks it against `gitleaks-sha256` and unpacks it for
   this job only.
2. With `commits: new`, picks the commits from the event:

   | Event | Commits read |
   |---|---|
   | pull request, merge group | those its base does not have |
   | push | those added since the previous tip |
   | new branch, tag, forced push | those the default branch does not have |
   | forced push of the default branch, schedule, dispatch | the whole history |

3. Reads what each commit adds, including what a merge commit changes itself
   and the files `.gitattributes` keeps out of diffs. The default rules of
   gitleaks leave out lock files, images, fonts, office documents and vendored
   packages.
4. Fails when a secret is found, with the list in the log and in the job
   summary. Fails too when the search could not finish: gitleaks alone answers
   "no leaks found" when its git command breaks.

### When it finds a secret

Revoke it first. The commit is on GitHub already: removing the line, or even
the commit, does not make the secret safe again.

A finding that is not a secret goes in `.gitleaksignore`, at the root, one per
line, with the reason in a comment above it:

- the fingerprint the log prints, `commit:file:rule:line`, for that commit only;
- `file:rule:line`, for every commit. A pull request that is squashed or
  rebased needs this one: its commits get new names.

`gitleaks:allow` comments in the code are ignored.

## Example

```yaml
name: Secrets scan

on:
  pull_request:
  push:
    branches: [dev]
  schedule:
    - cron: "17 3 * * *"

permissions: {}

jobs:
  secrets-scan:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: wireapp/wire-rm-actions/secrets-scan@<sha> # vX.Y.Z
```

The nightly run reads the whole history: after an update of the action, the new
rules of gitleaks also apply to the old commits. Run it once with
`commits: all` before you make the check required, and deal with what it finds.

## Design notes

**Commits, not files.** A search of the final files passes a pull request that
adds a secret and removes it two commits later, and both commits are published
with the branch.

**Exceptions are reviewed.** `.gitleaksignore` is one file, in the diff of the
pull request. A comment next to the line is easy to miss, so it does not count.

**The same gitleaks everywhere.** Two versions have different rules. The action
always installs the version it is given (`scripts/install-scanner.sh`) and
leaves the one of the runner alone.
