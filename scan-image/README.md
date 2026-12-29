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
[secrets-scan](../secrets-scan/README.md) ·
**scan-image**

# scan-image

> Scan a candidate image by digest before it gets its release tag. Fails on a
> known vulnerability that has a fix, or on a secret, on any platform. Writes
> an SBOM per platform.

## Definition

A release tag is given once and never moves, so a problem in the image has to be
found before. `scan-image` reads the candidate from the registry by digest,
the one [promote-image](../promote-image/README.md) will tag, and scans each of
its platforms with [Trivy](https://github.com/aquasecurity/trivy): the packages
of the OS and of the application, and the secrets left in the files or in the
configuration of the image. It also writes what each platform holds, as a
CycloneDX SBOM.

## Technical reference

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `repository` | yes | | Image repository, e.g. `quay.io/wire/my-component`. |
| `digest` | yes | | `sha256:…` digest of the candidate, e.g. the `digest` output of [build-image](../build-image/README.md). |
| `severity` | no | `HIGH,CRITICAL` | Severities that fail the scan, for a vulnerability as for a secret: comma-separated, among `UNKNOWN`, `LOW`, `MEDIUM`, `HIGH` and `CRITICAL`. |
| `ignore-unfixed` | no | `true` | `true`: a vulnerability no version fixes yet does not fail the scan. `false`: it does. |
| `ignore-file` | no | `""` | Path of a Trivy ignore file with the accepted findings; empty accepts none. |
| `output-dir` | no | a new temporary directory | Directory for the SBOMs. |
| `username` | no | `""` | Registry user; empty when the job is already logged in ([quay-login](../quay-login/README.md)). |
| `password` | no | `""` | Registry password or token, with `username`. |
| `trivy-version` | no | `v0.77.0` | Release of `trivy` installed for this job; change `trivy-sha256` with it. |
| `trivy-sha256` | no | the Linux x86_64 archive of `v0.77.0` | sha256 of the `trivy_<version>_<OS>-<arch>.tar.gz` archive of that release for the runner: another version or architecture (an arm64 runner) needs its own, from the release's `trivy_<version>_checksums.txt`. |

### Outputs

| Output | Example | Description |
|---|---|---|
| `findings` | `0` | How many findings failed the scan; empty when it could not finish. The same one on two platforms counts once. |
| `platforms` | `linux/amd64,linux/arm64` | The platforms scanned. |
| `sbom-files` | `dist/my-component-linux-amd64.cdx.json` | Paths of the SBOMs, one per line, for `assets` of [draft-release](../draft-release/README.md). |
| `artifacts-json` | `[{"type":"sbom","file":"…","sha256":"…"}]` | The SBOMs for `extra-artifacts-json` of [release-manifest](../release-manifest/README.md). |

### Requirements

- `docker` with buildx, `jq`, `curl` and `tar` (all GitHub-hosted Ubuntu
  runners).
- Read access to the repository: a login done before (`docker login`,
  [quay-login](../quay-login/README.md)) or `username` and `password`.
- Access to `mirror.gcr.io` or `ghcr.io`, where Trivy downloads its
  vulnerability database, and its Java index for an image that holds JAR files.

### Behaviour

1. Downloads `trivy`, checks it against `trivy-sha256` and unpacks it for this
   job only; logs in on stdin when a user is given.
2. Reads the manifest of the digest and lists its platforms. The attestations
   of [build-image](../build-image/README.md) are left out; anything else that
   is not an image fails the step.
3. Scans every platform with the inputs above and nothing else: a `trivy.yaml`
   or a `.trivyignore` of the checkout, or a `TRIVY_*` variable of the job,
   changes nothing.
4. Writes `<name>-<platform>.cdx.json` for each platform: its packages, without
   the vulnerabilities, which change every day.
5. Lists the findings in the log and in the job summary, the worst first, and
   fails when there is one. Fails too when a platform could not be scanned.
6. Logs out when this action logged in, also on failure.

A clean result can also mean that Trivy had nothing to compare. The action
warns when it recognises no package in the image (a lone binary, for instance),
and when the OS of the image is out of support and gets no fix any more.

### Accepting a finding

One per line in the file given as `ignore-file`, with the reason above it. Give
it an end date, so that it comes back:

```
# the base image has no fixed build yet
CVE-2026-1234 exp:2027-03-31
```

## Example

In the preparation of a release, between the candidate image and the draft:

```yaml
      - id: image
        uses: wireapp/wire-rm-actions/build-image@<sha> # vX.Y.Z
        with:
          dockerfile: docker/Dockerfile
          image: quay.io/wire/my-component
          version: ${{ steps.version.outputs.version }}
          tag: ${{ steps.version.outputs.version }}-candidate-${{ github.run_id }}
      - id: scan
        uses: wireapp/wire-rm-actions/scan-image@<sha> # vX.Y.Z
        with:
          repository: ${{ steps.image.outputs.image }}
          digest: ${{ steps.image.outputs.digest }}
```

after [quay-login](../quay-login/README.md) in the same job, or with
`username` and `password` from a robot account. To ship the SBOMs with the
release, give `steps.scan.outputs.artifacts-json` to
[release-manifest](../release-manifest/README.md) (`extra-artifacts-json`) and
`steps.scan.outputs.sbom-files` to [draft-release](../draft-release/README.md)
(a line of `assets`).

## Design notes

**At the end of the preparation.** ADR-0021 puts the blocking checks there, on
the artifacts that will be published. Publication does not scan again: a
vulnerability published in between would stop a release that is already
approved.

**What can be fixed, by default.** A high or critical vulnerability that has a
fix asks for an update, so it stops the release. One without a fix would stop
every release until upstream moves. A component that wants more sets
`severity` and `ignore-unfixed`.

**A pinned binary, not the action of the vendor.** On 19 March 2026, with a
stolen credential, somebody published a malicious Trivy release and moved 76 of
the 77 version tags of `aquasecurity/trivy-action` to malware
([GHSA-69fq-xp46-6x23](https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23)).
An archive checked against its sha256 before it is unpacked cannot change that
way (`scripts/install-scanner.sh`).

**The SBOM is a file of the release.** It is not attached to the image in the
registry. [build-image](../build-image/README.md) attaches the one BuildKit
makes at build time; this one is read from the finished image.
