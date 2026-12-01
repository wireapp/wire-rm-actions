# wire-rm-actions 0.2.0

The second release of the shared actions, from the first weeks of use by the
components. The existing inputs are unchanged and the new ones are optional: a
workflow pinned at 0.1.0 keeps working when it moves to 0.2.0, with two
exceptions, in build-image and in publish-chart-s3 (see Upgrade). You also get
clearer messages, a few fixes and a new action for extra charts.

## What changes

- **notify-rm** tells a refused credential (HTTP 401) from a refused
  declaration (HTTP 403) and quotes the reason the release manager gives, as a
  titled annotation on the run. A 401 with a reason is a policy refusal of a
  bound repository, not a missing binding.
- **changelog** reads `feat!:` and `feat(scope)!:` as breaking changes.
- **build-image** builds an image that expires without provenance and SBOM
  attestations: Quay never expires an index whose attestation manifests carry
  no expiry, so dev images never expired. Asking for an expiry together with an
  explicit provenance or SBOM now fails before the build.
- **publish-chart** creates the destination of `helm pull`, so the presence
  check works again, and stops when that check fails for another reason than
  an absent version: a network error or a 5xx no longer pushes over a
  published version. It builds the dependencies of an `apiVersion: v1` chart
  (`requirements.yaml`) and skips the build when they are all in `charts/`.
- **publish-chart-s3** pushes with the AWS CLI and `helm repo index`, without
  the helm-s3 plugin, which Helm 4 refuses to install unverified. It works
  with Helm 3 and Helm 4 and installs nothing. The `helm-s3-version` input is
  gone, and an empty `aws-region` now asks S3 for the region of the bucket.
- **publish-extra-chart**, new: pushes a chart that repackages an upstream
  release, with its own `appVersion`, where publish-chart keeps `appVersion`
  equal to the version. **notify-rm** takes the same value as `app-version`,
  so the release manager records the upstream release.
- **release-manifest** writes the manifest of a chart-only component
  (`chart-only: true`), such as a chart that repackages an upstream release.
- **release-manifest** `complete` keeps the first `publication` block when the
  manifest is completed again with the same digests, so a replayed
  publication declares the release as first published.
- **publish-chart** pulls the chart back after a `chart-file` push: it must
  have the sha256 of the file and the digest the push printed.
- **draft-release** fails on a release already published, as before, and
  accepts it when the workflow says `if-published: resume`: same tag, same
  commit, same manifest and documents, nothing uploaded or patched. The
  steps after the tag can then run again. It also tells `draft` (`true` or
  `false`) and `released-at` (the publication date, from `resolve` and from
  `publish`), so a replayed step declares the release with its date.
- **draft-release** quotes the reason GitHub gives when it refuses a
  publication, a tag ruleset for instance, instead of the bare HTTP status.
- **wire-builds-bump**, a new action, points the wire-builds entries of a
  component at a published version in one commit through the contents API:
  a no-op when already there, read again and applied again when another
  commit landed, and refused when an entry is above the version
  (`allow-downgrade: true` for a rollback). Several charts move together.
- **notify-rm** names a version locked in the release manager (HTTP 409): the
  same record again is accepted, a different one for a locked version is not.
- A `templates/` folder with `repair-publication.yml`, a workflow a component
  copies to replay the steps after the tag (declaration, S3 chart,
  wire-builds) from the assets of a published release, under the
  `release-publication` environment and the publication concurrency group.
- **version** reads an anchor tag `vX.Y.Z-0`: it names the next release of a
  branch where no release tag leads to it. Dev builds are `X.Y.Z-<ts>.g<sha7>`
  until then, and release mode gives `X.Y.Z` or `X.Y.Z-<channel>.1`. When a GA
  and a pre-release of a later version sit on the same commit, a dev build now
  starts from the pre-release, as release mode does.
- The reusable workflow **dev-build** takes the release manager URLs as the
  secrets `RM_STAGING_URL` and `RM_PROD_URL` of its caller (`secrets:`), which
  the runner masks in the log. The variables of the same name still work.
- This repository declares its own releases to the release managers, as
  component `rm-actions`, once the release is published.
- This repository releases itself the way it asks components to: the three
  publication files, a prepare-release and a publish-release workflow, and
  [docs/releasing.md](https://github.com/wireapp/wire-rm-actions/blob/dev/docs/releasing.md) as the written contract.

## Upgrade

A rerun of a publication workflow for a version already out now stops at
`draft-release` `resolve`, as in 0.1.0. To replay the steps after the tag,
copy `templates/repair-publication.yml` into the component, or pass
`if-published: resume` in a workflow meant for that.

Replace the pinned commit of `v0.1.0` with the one of `v0.2.0` in every
`uses: wireapp/wire-rm-actions/...` line and in the reusable workflow
reference. Dependabot proposes it.

A workflow that passes `expires-after` to build-image together with an
explicit `provenance` or `sbom` now fails before the build: drop the
attestation inputs on expiring dev images.

A workflow that calls publish-chart-s3 without `aws-region` needs
`s3:GetBucketLocation` on the bucket for its AWS credentials, or the region
in `aws-region`: helm-s3 found the region by itself, the AWS CLI does not. The
AWS CLI v2 must be on `PATH`, as it is on the GitHub-hosted Ubuntu runners.
Drop `helm-s3-version` where it is passed: it only raises a warning now.
