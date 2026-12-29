"""scripts/scan-image.sh against a fake docker and a fake trivy first on PATH."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from conftest import outputs

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/scan-image.sh"
REPOSITORY = "quay.io/wire/my-component"
DIGEST = "sha256:" + "a" * 64
AMD64 = "sha256:" + "b" * 64
ARM64 = "sha256:" + "c" * 64
ATTESTATION = "sha256:" + "d" * 64
OCI_IMAGE = "application/vnd.oci.image.manifest.v1+json"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
ENV_KEYS = ("REPOSITORY", "DIGEST", "SEVERITY", "IGNORE_UNFIXED", "IGNORE_FILE", "OUTPUT_DIR", "RUNNER_TEMP")

FAKE_DOCKER = """#!/usr/bin/env bash
[[ "$*" == "buildx imagetools inspect --raw quay.io/wire/my-component@sha256:"* ]] || exit 2
cat "$FAKE_DIR/manifest.json"
"""

# Answers with the report written for the digest, and exits 10 when it holds a finding,
# unless an exit code is written for it. The SBOM it converts to embeds what it was given.
FAKE_TRIVY = """#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$(printf '[%s]' "$@")" >>"$FAKE_DIR/trivy.log"
env | grep '^TRIVY_' >>"$FAKE_DIR/trivy.env" || true
command=$1
last=${!#}
while (($#)); do [[ $1 != --output ]] || output=$2; shift; done
case $command in
image)
  name=${last#*@sha256:}
  if [[ -f $FAKE_DIR/$name.json ]]; then cp "$FAKE_DIR/$name.json" "$output"; fi
  if [[ -f $FAKE_DIR/$name.exit ]]; then exit "$(cat "$FAKE_DIR/$name.exit")"; fi
  jq -e '[.Results[]? | .Vulnerabilities[]?, .Secrets[]?] == []' "$output" >/dev/null || exit 10
  ;;
convert)
  [[ ! -f $FAKE_DIR/convert.fails ]] || exit 1
  jq '{bomFormat: "CycloneDX", from: .}' "$last" >"$output"
  ;;
esac
"""

OPENSSL = {
    "VulnerabilityID": "CVE-2026-0001", "PkgName": "libssl3", "InstalledVersion": "3.0.1", "FixedVersion": "3.0.2",
    "Severity": "HIGH",
}


def _report(
    arch: str = "amd64", packages: int = 2, vulnerabilities: list | None = None, results: list | None = None,
    eosl: bool = False,
) -> dict:
    """What `trivy image --format json` writes, reduced to what the script reads."""
    system = {"Family": "debian", "Name": "13.8", **({"EOSL": True} if eosl else {})}
    os_packages = {
        "Target": f"{REPOSITORY} (debian 13.8)", "Class": "os-pkgs", "Type": "debian",
        "Packages": [{"Name": f"package-{n}"} for n in range(packages)],
        **({"Vulnerabilities": vulnerabilities} if vulnerabilities else {}),
    }
    return {
        "ArtifactName": f"{REPOSITORY}@{DIGEST}",
        "Metadata": {"OS": system, "ImageConfig": {"os": "linux", "architecture": arch}},
        "Results": [os_packages, *(results or [])],
    }


def _platform(digest: str, architecture: str, **more: str) -> dict:
    return {"mediaType": OCI_IMAGE, "digest": digest, "platform": {"architecture": architecture, "os": "linux", **more}}


def _attestation(image: str) -> dict:
    return {
        "mediaType": OCI_IMAGE, "digest": ATTESTATION, "platform": {"architecture": "unknown", "os": "unknown"},
        "annotations": {"vnd.docker.reference.digest": image, "vnd.docker.reference.type": "attestation-manifest"},
    }


INDEX = {
    "schemaVersion": 2, "mediaType": OCI_INDEX,
    "manifests": [_platform(AMD64, "amd64"), _platform(ARM64, "arm64"), _attestation(AMD64), _attestation(ARM64)],
}


class Scan:
    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.fake = tmp_path / "fake"
        self.bin = tmp_path / "bin"
        for path in (self.fake, self.bin):
            path.mkdir()
        for name, text in (("docker", FAKE_DOCKER), ("trivy", FAKE_TRIVY)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.manifest({"schemaVersion": 2, "mediaType": OCI_IMAGE, "config": {}})
        self.report(DIGEST, _report())

    def manifest(self, manifest: dict | None) -> None:
        path = self.fake / "manifest.json"
        path.unlink(missing_ok=True) if manifest is None else path.write_text(json.dumps(manifest))

    def report(self, digest: str, report: dict | None, status: int | None = None) -> None:
        path = self.fake / f"{digest.removeprefix('sha256:')}.json"
        path.unlink(missing_ok=True) if report is None else path.write_text(json.dumps(report))
        if status is not None:
            path.with_suffix(".exit").write_text(str(status))

    def run(self, **env: str) -> subprocess.CompletedProcess:
        clean = {
            k: v for k, v in os.environ.items() if k not in ENV_KEYS and not k.startswith(("GITHUB_", "TRIVY_"))
        }
        for name in ("output", "summary"):
            (self.tmp / name).write_text("")
        return subprocess.run(
            ["bash", str(SCRIPT)], cwd=self.tmp, capture_output=True, text=True,
            env={
                **clean, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "FAKE_DIR": str(self.fake),
                "GITHUB_OUTPUT": str(self.tmp / "output"), "GITHUB_STEP_SUMMARY": str(self.tmp / "summary"),
                "RUNNER_TEMP": str(self.tmp / "runner"), "OUTPUT_DIR": str(self.tmp / "sbom"),
                "REPOSITORY": REPOSITORY, "DIGEST": DIGEST, **env,
            },
        )

    def calls(self, command: str) -> list[list[str]]:
        log = self.fake / "trivy.log"
        calls = [line[1:-1].split("][") for line in log.read_text().splitlines()] if log.exists() else []
        return [call for call in calls if call[0] == command]

    def scanned(self) -> list[str]:
        return [call[-1] for call in self.calls("image")]

    def sbom_files(self) -> list[Path]:
        """The multi-line output, as the runner reads it."""
        found = re.search(r"^sbom-files<<(\w+)\n(.*?)^\1$", (self.tmp / "output").read_text(), re.M | re.S)
        assert found, "no sbom-files output"
        return [Path(line) for line in found[2].splitlines()]

    @property
    def summary(self) -> str:
        return (self.tmp / "summary").read_text()


@pytest.fixture
def scan(tmp_path: Path) -> Scan:
    return Scan(tmp_path)


# --- platforms and SBOMs -------------------------------------------------------------


def test_a_single_image_without_finding(scan: Scan):
    result = scan.run()
    assert result.returncode == 0, result.stderr
    assert scan.scanned() == [f"{REPOSITORY}@{DIGEST}"]
    [sbom] = scan.sbom_files()
    assert sbom == scan.tmp / "sbom/my-component-linux-amd64.cdx.json"
    out = outputs(result)
    assert (out["findings"], out["platforms"]) == ("0", "linux/amd64")
    assert json.loads(out["artifacts-json"]) == [
        {"type": "sbom", "file": sbom.name, "sha256": hashlib.sha256(sbom.read_bytes()).hexdigest()}
    ]
    assert "No HIGH,CRITICAL finding" in result.stdout
    assert "| `linux/amd64` | 2 | 0 |" in scan.summary
    assert "::warning" not in result.stdout


def test_every_platform_of_an_index_and_no_attestation(scan: Scan):
    scan.manifest(INDEX)
    scan.report(AMD64, _report())
    scan.report(ARM64, _report("arm64"))
    result = scan.run()
    assert result.returncode == 0, result.stderr
    assert scan.scanned() == [f"{REPOSITORY}@{AMD64}", f"{REPOSITORY}@{ARM64}"]
    assert outputs(result)["platforms"] == "linux/amd64,linux/arm64"
    names = ["my-component-linux-amd64.cdx.json", "my-component-linux-arm64.cdx.json"]
    assert [path.name for path in scan.sbom_files()] == names
    assert [a["file"] for a in json.loads(outputs(result)["artifacts-json"])] == names


def test_platforms_that_differ_by_their_variant_keep_their_own_sbom(scan: Scan):
    windows = {"mediaType": OCI_IMAGE, "digest": AMD64, "platform": {"os": "windows", "architecture": "amd64", "os.version": "10.0.1"}}
    scan.manifest({**INDEX, "manifests": [_platform(AMD64, "arm", variant="v6"), _platform(ARM64, "arm", variant="v7"), windows]})
    scan.report(AMD64, _report())
    scan.report(ARM64, _report())
    result = scan.run()
    assert result.returncode == 0, result.stderr
    assert outputs(result)["platforms"] == "linux/arm/v6,linux/arm/v7,windows/amd64/10.0.1"
    assert [path.name for path in scan.sbom_files()] == [
        "my-component-linux-arm-v6.cdx.json", "my-component-linux-arm-v7.cdx.json",
        "my-component-windows-amd64-10.0.1.cdx.json",
    ]


def test_the_sbom_holds_the_packages_and_no_finding(scan: Scan):
    secret = {"Target": "/app/env", "Class": "secret", "Secrets": [{"RuleID": "github-pat", "Severity": "CRITICAL", "StartLine": 3}]}
    scan.report(DIGEST, _report(vulnerabilities=[OPENSSL], results=[secret]))
    assert scan.run().returncode == 1
    [sbom] = scan.sbom_files()
    system, app = json.loads(sbom.read_text())["from"]["Results"]
    assert len(system["Packages"]) == 2
    assert "Vulnerabilities" not in system and "Secrets" not in app


# --- findings ------------------------------------------------------------------------


def test_a_finding_on_two_platforms_is_one_finding(scan: Scan):
    scan.manifest(INDEX)
    scan.report(AMD64, _report(vulnerabilities=[OPENSSL]))
    scan.report(ARM64, _report("arm64", vulnerabilities=[OPENSSL]))
    result = scan.run()
    assert result.returncode == 1
    assert outputs(result)["findings"] == "1"
    assert len(scan.sbom_files()) == 2
    assert "- HIGH CVE-2026-0001: libssl3 3.0.1, fixed in 3.0.2 (linux/amd64, linux/arm64)" in result.stdout
    assert "| HIGH | `CVE-2026-0001` | `libssl3 3.0.1, fixed in 3.0.2` | `linux/amd64, linux/arm64` |" in scan.summary
    assert f"::error title=Image scan::1 finding(s) in {REPOSITORY}@{DIGEST}" in result.stdout


def test_the_worst_first_and_where_each_one_is(scan: Scan):
    results = [
        {"Target": "Node.js", "Class": "lang-pkgs", "Vulnerabilities": [
            {"VulnerabilityID": "CVE-2026-0003", "PkgName": "ws", "InstalledVersion": "8.0.0", "Severity": "HIGH",
             "PkgPath": "app/node_modules/ws/package.json"},
            {"VulnerabilityID": "CVE-2026-0004", "PkgName": "ini", "InstalledVersion": "1.0.0", "Severity": "LOW",
             "PkgPath": "app/node_modules/ini/package.json"},
            {"VulnerabilityID": "CVE-2026-0005", "PkgName": "tar", "InstalledVersion": "7.0.0", "Severity": "MEDIUM",
             "PkgPath": "app/node_modules/tar/package.json"},
        ]},
        {"Target": "usr/bin/app", "Class": "lang-pkgs", "Vulnerabilities": [
            {"VulnerabilityID": "CVE-2026-0002", "PkgName": "stdlib", "InstalledVersion": "v1.27.1",
             "FixedVersion": "1.27.2", "Severity": "CRITICAL"},
        ]},
        {"Target": "/app/env", "Class": "secret", "Secrets": [{"RuleID": "github-pat", "Severity": "CRITICAL", "StartLine": 3}]},
        {"Target": f"{REPOSITORY}@{DIGEST}", "Class": "secret", "Secrets": [
            {"RuleID": "aws-access-key-id", "Severity": "CRITICAL", "StartLine": 30},
        ]},
    ]
    scan.report(DIGEST, _report(vulnerabilities=[OPENSSL], results=results))
    result = scan.run()
    assert result.returncode == 1
    assert [line for line in result.stdout.splitlines() if line.startswith("- ")] == [
        "- CRITICAL CVE-2026-0002: stdlib v1.27.1 in usr/bin/app, fixed in 1.27.2 (linux/amd64)",
        "- CRITICAL aws-access-key-id: secret in the image configuration (environment, labels or history) (linux/amd64)",
        "- CRITICAL github-pat: secret in /app/env:3 (linux/amd64)",
        "- HIGH CVE-2026-0001: libssl3 3.0.1, fixed in 3.0.2 (linux/amd64)",
        "- HIGH CVE-2026-0003: ws 8.0.0 in app/node_modules/ws/package.json, no fix yet (linux/amd64)",
        "- MEDIUM CVE-2026-0005: tar 7.0.0 in app/node_modules/tar/package.json, no fix yet (linux/amd64)",
        "- LOW CVE-2026-0004: ini 1.0.0 in app/node_modules/ini/package.json, no fix yet (linux/amd64)",
    ]


def test_a_name_in_the_image_cannot_write_to_the_log_or_the_table(scan: Scan):
    secret = {"Target": "/x\n::error::boom | `y`", "Class": "secret", "Secrets": [{"RuleID": "r", "Severity": "HIGH", "StartLine": 1}]}
    scan.report(DIGEST, _report(results=[secret]))
    result = scan.run()
    assert result.returncode == 1
    assert not re.search(r"^\s*::error::boom", result.stdout, re.MULTILINE)
    assert r"`secret in /x?::error::boom \| ?y?:1`" in scan.summary


# --- what a clean result does not say ------------------------------------------------


def test_warns_when_no_package_is_recognised(scan: Scan):
    scan.report(DIGEST, _report(packages=0))
    result = scan.run()
    assert result.returncode == 0, result.stderr
    assert "::warning title=No package recognised::" in result.stdout


def test_warns_about_an_unsupported_os(scan: Scan):
    scan.report(DIGEST, _report(eosl=True))
    result = scan.run()
    assert result.returncode == 0, result.stderr
    assert "::warning title=Unsupported OS::" in result.stdout


# --- how trivy is called -------------------------------------------------------------


def _option(call: list[str], name: str) -> str:
    return call[call.index(name) + 1]


def test_the_defaults_and_the_inputs(scan: Scan):
    assert scan.run().returncode == 0
    (scan.tmp / "accepted").write_text("CVE-2026-0001\n")
    assert scan.run(SEVERITY="LOW,CRITICAL", IGNORE_UNFIXED="false", IGNORE_FILE="accepted").returncode == 0
    default, given = scan.calls("image")
    assert [_option(default, o) for o in ("--severity", "--ignorefile", "--scanners", "--image-src")] == [
        "HIGH,CRITICAL", "", "vuln,secret", "remote",
    ]
    assert "--ignore-unfixed=true" in default
    assert [_option(given, o) for o in ("--severity", "--ignorefile")] == ["LOW,CRITICAL", "accepted"]
    assert "--ignore-unfixed=false" in given


def test_neither_the_job_nor_the_checkout_changes_the_scan(scan: Scan):
    result = scan.run(TRIVY_SKIP_FILES="/app/env", TRIVY_IGNORE_STATUS="fixed")
    assert result.returncode == 0, result.stderr
    assert (scan.fake / "trivy.env").read_text() == ""
    [call] = scan.calls("image")
    assert [_option(call, o) for o in ("--config", "--secret-config")] == ["", ""]


# --- refused -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"REPOSITORY": f"{REPOSITORY}:1.2.3"}, "is not an image repository"),
        ({"REPOSITORY": ""}, "is not an image repository"),
        ({"DIGEST": "1.2.3"}, "DIGEST '1.2.3' is not a sha256 digest"),
        ({"SEVERITY": "HIGH, CRITICAL"}, "is not a comma-separated list"),
        ({"SEVERITY": "high"}, "is not a comma-separated list"),
        ({"IGNORE_UNFIXED": "yes"}, "IGNORE_UNFIXED must be true or false"),
        ({"IGNORE_FILE": "missing"}, "IGNORE_FILE 'missing' does not exist"),
    ],
)
def test_refuses_bad_inputs_before_any_scan(scan: Scan, env: dict[str, str], message: str):
    result = scan.run(**env)
    assert result.returncode == 1
    assert message in result.stderr
    assert scan.calls("image") == []


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        (None, "could not read"),
        ({**INDEX, "manifests": [_attestation(AMD64)]}, "holds no image"),
        ({**INDEX, "manifests": [{**_platform(AMD64, "amd64"), "mediaType": OCI_INDEX}]}, "could not list the platforms"),
        ({**INDEX, "manifests": [{**_attestation(AMD64), "annotations": {}}]}, "could not scan"),
        ({**INDEX, "manifests": [_platform(DIGEST, "amd64")] * 2}, "holds two images for linux/amd64"),
    ],
    ids=["not in the registry", "attestations only", "index in an index", "unknown platform, no attestation", "one platform twice"],
)
def test_never_passes_over_a_manifest_it_cannot_scan(scan: Scan, manifest: dict | None, message: str):
    scan.manifest(manifest)
    scan.report(ATTESTATION, None, status=1)
    result = scan.run()
    assert result.returncode == 1
    assert message in result.stderr
    assert outputs(result) == {}


@pytest.mark.parametrize(
    ("report", "status", "message"),
    [
        (None, 1, "could not scan"),
        (_report(vulnerabilities=[OPENSSL]), 1, "could not scan"),
        (None, 0, "wrote no report"),
        (_report(vulnerabilities=[OPENSSL]), 0, "exited 0 with 1 finding(s)"),
        (_report(), 10, "exited 10 with 0 finding(s)"),
    ],
    ids=["trivy failed", "trivy failed late", "no report", "finding, exit 0", "no finding, exit 10"],
)
def test_a_scan_that_did_not_finish_never_passes(scan: Scan, report: dict | None, status: int, message: str):
    scan.report(DIGEST, report, status)
    result = scan.run()
    assert result.returncode == 1
    assert message in result.stderr
    assert outputs(result) == {}


def test_a_platform_without_a_report_does_not_borrow_the_one_before(scan: Scan):
    scan.manifest(INDEX)
    scan.report(AMD64, _report())
    scan.report(ARM64, None, status=0)
    result = scan.run()
    assert result.returncode == 1
    assert f"wrote no report for {REPOSITORY}@{ARM64}" in result.stderr


def test_an_sbom_that_cannot_be_written_fails(scan: Scan):
    (scan.fake / "convert.fails").touch()
    result = scan.run()
    assert result.returncode == 1
    assert "could not write the SBOM" in result.stderr
