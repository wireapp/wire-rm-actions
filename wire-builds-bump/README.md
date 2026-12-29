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
**wire-builds-bump** ·
[secrets-scan](../secrets-scan/README.md) ·
[scan-image](../scan-image/README.md)

# wire-builds-bump

> Point the wire-builds entries of a component at a published version, in
> one commit. Already there: nothing to do. Already further: refused. Another
> commit landed meanwhile: read again, apply again.

## Definition

The deployments built from [wire-builds](https://github.com/wireapp/wire-builds)
read `build.json`: one `helmCharts.<chart>` entry per chart (`repo`, `version`,
`meta`) and a top-level `version` that each change bumps. Each component used
to write that bump by hand, with a clone, a `jq` call and a push. This action
does it through the contents API: it sets `version`, `repo` and the `meta`
fields of each chart of the component (one, or the twenty-odd of
wire-server), bumps the pre-release of the top-level version once, and
commits with a compare-and-swap on the blob sha, so a concurrent commit is
never overwritten.

## Technical reference

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `chart` | one of the two | | The `helmCharts` key of the chart. |
| `charts` | one of the two | | More `helmCharts` keys, one per line: every chart of the component published at this version. |
| `version` | yes | | The chart version, the same for every chart. |
| `chart-repo` | no | the current one | The chart repository URL, for every chart; required for a chart not yet in `build.json`. |
| `app-version` | no | `version` | `meta.appVersion`; `-` leaves it out. |
| `commit` | no | `""` | `meta.commit`, the full sha the version was built from; empty leaves it out. |
| `commit-url` | no | `<server>/<source-repository>/commit/<commit>` | `meta.commitURL`. |
| `source-repository` | no | `github.repository` | For the default `commit-url`. |
| `wire-builds-repository`, `branch`, `file` | no | `wireapp/wire-builds`, `dev`, `build.json` | Where the file is. |
| `message` | no | `Bump <chart>[, <chart>...] to <version>` | Commit message. |
| `bump-build-version` | no | `true` | Bumps the last number of the top-level pre-release (`1.0.0-zulu.5897` to `1.0.0-zulu.5898`). |
| `allow-downgrade` | no | `false` | `true` lets the entry move below the version it has (a rollback); `false` fails the step instead. |
| `attempts` | no | `5` | How many times the commit is tried, 5 s apart. |
| `token` | yes | | `contents: write` on wire-builds, e.g. a fine-grained token or a GitHub App token; never the job's own token, which cannot write there. |

### Outputs

| Output | Example | Description |
|---|---|---|
| `status` | `bumped` | `bumped`, or `unchanged` when every entry already had the version, repo and meta fields. |
| `build-version` | `1.0.0-zulu.5898` | The top-level version after the step. |
| `commit` | `3f2a…` | The wire-builds commit; empty when unchanged. |

### Requirements

- `bash`, `jq`, `base64` and `gh` (all GitHub-hosted runners); no checkout.

### Behaviour

1. Checks every input before any call.
2. Reads the file and its blob sha. If every entry already has the version,
   the repo (when given) and every `meta` field given: `status=unchanged`,
   nothing is committed. A rerun after a commit that landed stops here.
   If an entry is above the version (SemVer precedence), the step fails,
   unless `allow-downgrade: true`; a current version that is not SemVer is
   reported and written over.
3. Writes the new file: each entry's fields set, the other `meta` fields
   kept, the top-level version bumped once. Normalized (`jq -S`), the file
   without `.version` and the entries of the charts must equal the one read:
   anything else fails the step before the commit.
4. `PUT /contents` with the blob sha read. A conflict (another commit landed)
   or a transient error: back to point 2, up to `attempts` times.

## Example

After the publication of the chart, in the publication job:

```yaml
      - uses: wireapp/wire-rm-actions/wire-builds-bump@<sha> # vX.Y.Z
        with:
          chart: my-component
          version: ${{ steps.manifest.outputs.version }}
          chart-repo: https://s3-eu-west-1.amazonaws.com/public.wire.com/charts
          commit: ${{ steps.manifest.outputs.source-commit }}
          token: ${{ secrets.WIRE_BUILDS_WRITE_ACCESS_GH_TOKEN }}
```

A component with several charts names them all, so wire-builds moves in one
commit and one build version:

```yaml
      - uses: wireapp/wire-rm-actions/wire-builds-bump@<sha> # vX.Y.Z
        with:
          charts: |
            brig
            galley
            cannon
          version: ${{ steps.manifest.outputs.version }}
          chart-repo: https://s3-eu-west-1.amazonaws.com/public.wire.com/charts
          commit: ${{ steps.manifest.outputs.source-commit }}
          token: ${{ secrets.WIRE_BUILDS_WRITE_ACCESS_GH_TOKEN }}
```

## Design notes

**The contents API, not a clone.** One read, one write, and the blob sha
makes the write a compare-and-swap: no `git push --force`, no rebase, no
window where a concurrent bump is lost. The commit is GitHub's, signed by it.

**A no-op first.** The question asked is "is the entry already there?", not
"did this run push?". So a rerun, a repair or a commit whose answer was lost
all end with `unchanged`, and the build version is never bumped twice for
the same chart version.

**Never backwards by accident.** A publication replayed for an old version
(a repair, a rerun of an old workflow) reaches this step with a version the
file has already left behind. Writing it would move every deployment built
from wire-builds back to that version. So an entry above the version fails
the step, and a rollback says so with `allow-downgrade: true`.

**One commit per component.** wire-server publishes some twenty charts from
one commit. One call per chart would mean twenty commits, twenty build
versions and a window where wire-builds mixes two releases of the same
component. `charts` sets them together, and the build version moves once.

**Checked fields only.** wire-builds feeds every deployment. A bug in this
step must not touch another chart: the normalized comparison refuses any
change outside `.version` and the entries of the charts given.
