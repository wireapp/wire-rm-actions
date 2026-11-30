[wire-rm-actions](../README.md)

# Workflow templates

Workflows a component copies into its own `.github/workflows/`, then adapts:
component id, robot account, chart repositories, and the commit SHA of a
release on every `wireapp/wire-rm-actions` action
([Pin a release](../README.md#pin-a-release)). In this repository they call
the actions at `@dev`; `make release-prep` points them at the release.

| Template | What it does |
|---|---|
| [`repair-publication.yml`](repair-publication.yml) | Replays what comes after the tag for a published release (declaration to the release managers, S3 chart, wire-builds bump), from the assets of the GitHub Release, without any build. |

## When to repair, when to rerun

A publication that fails **before** the tag is rerun as is: every step up to
the publication of the draft is idempotent.

A publication that fails **after** the tag is repaired with
`repair-publication.yml`: it asks [draft-release](../draft-release/README.md)
to accept the published release (`if-published: resume`), checks the assets
against the manifest, and replays the steps asked for. It also serves when
one step must be replayed on its own, or when the declaration must go out
again after a fix in the release manager. It needs a typed confirmation
(`v<version>`), a reason, and the approval of the `release-publication`
environment.

A publication workflow leaves `if-published` at `fail`, so a publication run
again for a version already out stops, unless every step after its tag can
run twice. The publication of this repository is such a case: its only step
after the tag is the declaration, so it passes `resume` and a failed
declaration is replayed by running the job again.

## The declaration, sent again

The release manager takes a record identical to the one it holds as a no-op,
and refuses with `409` a different record for a version locked in a published
bundle. So the repair declares the release exactly as published: the manifest
comes from the release asset, with the `publication` block of the first run,
the date is the publication date of the GitHub Release, and the chart digest
is read back from the registry, not pushed again.

## One publication at a time

The publish-release workflow of a component and the repair share one
concurrency group per repository, never cancelled:

```yaml
concurrency:
  group: publish-${{ github.repository }}
  cancel-in-progress: false
```

A group per version (`publish-release-${{ inputs.version }}`) lets two
versions publish at once: both decide `make_latest`, both bump wire-builds.
One group per repository queues them instead.
