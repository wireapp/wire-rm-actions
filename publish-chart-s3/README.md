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
**publish-chart-s3** ·
[publish-extra-chart](../publish-extra-chart/README.md) ·
[wire-builds-bump](../wire-builds-bump/README.md) ·
[secrets-scan](../secrets-scan/README.md) ·
[scan-image](../scan-image/README.md)

# publish-chart-s3

> Interim: push a packaged chart to an S3 Helm repository, for the
> deployments that still read one, never overwriting a published version.

## Definition

`publish-chart-s3` pushes the packaged chart a release already published to
`oci://quay.io/wire/charts/<channel>/<name>` ([publish-chart](../publish-chart/README.md))
to an S3 Helm repository as well, with the AWS CLI and `helm repo index`,
without any Helm plugin. Some deployments
still read `s3://public.wire.com/<repository>`; the
action keeps them fed until they read the OCI charts, and is removed then.

The same package already under that version is a no-op, another content a
failure: a version in the repository always means the same bytes.

## Technical reference

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `chart-file` | yes | | Path of the packaged chart, `<name>-<version>.tgz` (the name and version of its `Chart.yaml`). |
| `s3-repository` | yes | | Repository name, e.g. `charts-develop`, `charts-master`, `charts-extra`. |
| `s3-url` | no | `s3://public.wire.com/<s3-repository>` | Repository URL. |
| `aws-access-key-id` | yes | | AWS access key id with write access to the bucket. |
| `aws-secret-access-key` | yes | | AWS secret access key. |
| `aws-region` | no | `""` | AWS region of the bucket; empty asks S3 for it (`s3:GetBucketLocation`). |

### Outputs

| Output | Example | Description |
|---|---|---|
| `name` | `my-component` | Chart name. |
| `version` | `2.0.17` | Chart version. |
| `repository` | `s3://public.wire.com/charts-master` | The repository URL. |
| `status` | `pushed` | `pushed`, or `present` when the same package was already there. |

### Requirements

- Helm 3.8 or later, Helm 4 included (`azure/setup-helm`), on `PATH`.
- The AWS CLI v2 on `PATH`: preinstalled on the GitHub-hosted Ubuntu runners.
- AWS credentials allowed `s3:GetObject` and `s3:PutObject` on the repository,
  and `s3:GetBucketLocation` on the bucket when `aws-region` is empty.
- An existing repository: `index.yaml` at the repository URL.

### Behaviour

1. Checks the inputs, reads the name and version of the package, and refuses
   a file not named `<name>-<version>.tgz`.
2. Finds the region of the bucket when `aws-region` is empty.
3. Downloads `index.yaml`; a missing index fails the step (not a Helm
   repository: a wrong URL, most likely).
4. If `<name>-<version>.tgz` is already in the repository: downloads it and
   compares the sha256. Another content fails the step. The same package is
   `present` when the index lists it, and is indexed again otherwise. Only a
   404 means absent: any other error fails the step.
5. Otherwise merges the package into the index with `helm repo index --merge`
   (relative URL, as `helm s3 push --relative` wrote), checks that the entry
   is there, uploads the package, then the index.

## Example

After the publication of a release, the chart being the asset of the draft
release. Replace `<sha>` with the commit of a release tag
([Pin a release](../README.md#pin-a-release)).

```yaml
      - uses: wireapp/wire-rm-actions/publish-chart-s3@<sha> # vX.Y.Z
        with:
          chart-file: ${{ steps.manifest.outputs.chart-path }}
          s3-repository: ${{ steps.manifest.outputs.kind == 'ga' && 'charts-master' || 'charts-develop' }}
          aws-access-key-id: ${{ secrets.AWS_ACCESS_KEY_ID }}
          aws-secret-access-key: ${{ secrets.AWS_SECRET_ACCESS_KEY }}
          aws-region: ${{ secrets.AWS_REGION }}
```

## Design notes

**Interim by design.** The OCI chart is the reference; this push only feeds
the readers that have not moved yet. It runs last, after the publication and
the declaration to the release managers, so that a failure here never blocks
a release.

**Never overwrite.** `--force` would let a rerun silently replace a published
chart; the sha256 comparison makes a rerun safe and a conflicting content
loud.

**One copy.** Components each carried their own script for this;
this action replaces them.

**No plugin.** It used helm-s3 until 0.2.0. Helm 4 verifies the signature of
a plugin before installing it, and helm-s3, installed from its git
repository, has none: the install failed unless `--verify=false`, that is an
unverified binary in the job that holds the bucket keys. The AWS CLI on the
runner and `helm repo index` do the same job with nothing to install, on
Helm 3 and 4. The `helm-s3-version` input is gone; a caller still passing it
gets a warning, not a failure.

**Concurrent pushes.** Two pushes to the same repository at the same moment
can each write an index without the other's entry, as with helm-s3. The
package itself stays in the bucket, and a rerun of the push that lost its
entry puts it back in the index.
