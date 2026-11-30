"""scripts/publish-chart-s3.sh against a fake aws and a fake helm first on PATH.

The fake aws serves s3://<bucket>/<key> from $FAKE_S3/<bucket>/<key>, so a test
builds the repository as files and reads back what the script uploaded."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/publish-chart-s3.sh"

# Records each call, then answers like the AWS CLI would. FAKE_DENY is a key
# answered with a 403, FAKE_LOCATION the region of the bucket ("None" for
# us-east-1), FAKE_LOCATION_FAIL=1 a refused get-bucket-location. Like the real
# CLI, an AWS_REGION set but empty is taken as a region (an invalid endpoint),
# and a call without any region fails.
FAKE_AWS = r"""#!/usr/bin/env bash
set -euo pipefail
echo "aws $* | region=${AWS_REGION:-} default=${AWS_DEFAULT_REGION:-}" >>"$CALL_LOG"
if [[ " $* " != *" --region "* ]]; then
  if [[ -n ${AWS_REGION+set} && -z $AWS_REGION ]]; then
    echo "aws: [ERROR]: Invalid endpoint: https://s3..amazonaws.com" >&2
    exit 255
  fi
  if [[ -z ${AWS_REGION:-} && -z ${AWS_DEFAULT_REGION:-} ]]; then
    echo "aws: [ERROR]: You must specify a region." >&2
    exit 255
  fi
fi
if [[ "$1 $2" == "s3api get-bucket-location" ]]; then
  [[ " $* " == *" --region us-east-1 "* ]] || { echo "fake aws: get-bucket-location without --region us-east-1" >&2; exit 2; }
  [[ ${FAKE_LOCATION_FAIL:-} != 1 ]] || { echo "An error occurred (AccessDenied)" >&2; exit 254; }
  echo "${FAKE_LOCATION:-eu-west-1}"
  exit 0
fi
[[ "$1 $2" == "s3 cp" ]] || { echo "fake aws: unexpected call: $*" >&2; exit 2; }
shift 2
args=()
while (($#)); do
  case $1 in
  --only-show-errors) shift ;;
  --content-type) echo "content-type $2" >>"$CALL_LOG.uploads"; shift 2 ;;
  -*) echo "fake aws: unexpected option $1" >&2; exit 2 ;;
  *) args+=("$1"); shift ;;
  esac
done
src=${args[0]} dst=${args[1]}
if [[ $src == s3://* ]]; then
  key=${src#s3://}
  if [[ -n ${FAKE_DENY:-} && $key == "$FAKE_DENY" ]]; then
    echo "fatal error: An error occurred (403) when calling the HeadObject operation: Forbidden" >&2
    exit 1
  fi
  [[ -f $FAKE_S3/$key ]] || {
    echo "fatal error: An error occurred (404) when calling the HeadObject operation: Key \"${key#*/}\" does not exist" >&2
    exit 1
  }
  cp "$FAKE_S3/$key" "$dst"
else
  key=${dst#s3://}
  mkdir -p "$(dirname "$FAKE_S3/$key")"
  cp "$src" "$FAKE_S3/$key"
  echo "upload $key" >>"$CALL_LOG.uploads"
fi
"""

# `repo index DIR --merge FILE` appends one entry per package of DIR to FILE,
# as a relative URL; FAKE_INDEX_SKIP=1 skips them, as Helm does with a package
# it cannot load.
FAKE_HELM = r"""#!/usr/bin/env bash
set -euo pipefail
echo "helm $*" >>"$CALL_LOG"
case "$1 ${2:-}" in
"show chart")
  tar -xzOf "$3" "$(tar -tzf "$3" | grep '/Chart.yaml$' | head -n1)"
  ;;
"repo index")
  [[ $4 == --merge ]] || { echo "fake helm: index without --merge" >&2; exit 2; }
  cp "$5" "$3/index.yaml"
  if [[ ${FAKE_INDEX_SKIP:-} != 1 ]]; then
    for tgz in "$3"/*.tgz; do printf '    - %s\n' "$(basename "$tgz")" >>"$3/index.yaml"; done
  fi
  ;;
*)
  echo "fake helm: unexpected call: $*" >&2
  exit 2
  ;;
esac
"""

INDEX = "apiVersion: v1\nentries:\n  other:\n  - urls:\n    - other-0.1.0.tgz\n"


def _chart(tmp_path: Path, name: str, version: str, filename: str | None = None, extra: str = "") -> Path:
    src = tmp_path / "src" / name
    src.mkdir(parents=True, exist_ok=True)
    (src / "Chart.yaml").write_text(f"apiVersion: v2\nname: {name}\nversion: {version}\nappVersion: {version}\n{extra}")
    tgz = tmp_path / (filename or f"{name}-{version}.tgz")
    subprocess.run(["tar", "-czf", str(tgz), "-C", str(src.parent), name], check=True)
    return tgz


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("aws", FAKE_AWS), ("helm", FAKE_HELM)):
        tool = bin_dir / name
        tool.write_text(body)
        tool.chmod(0o755)
    s3 = tmp_path / "s3"
    (s3 / "public.wire.com/charts-develop").mkdir(parents=True)
    (s3 / "public.wire.com/charts-develop/index.yaml").write_text(INDEX)
    output = tmp_path / "github-output"
    output.touch()
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "AWS_"))}
    return {
        **clean,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "CALL_LOG": str(tmp_path / "calls.log"),
        "FAKE_S3": str(s3),
        "GITHUB_OUTPUT": str(output),
        "CHART_FILE": str(_chart(tmp_path, "my-component", "2.0.17-alpha.1")),
        "S3_REPOSITORY": "charts-develop",
        "AWS_ACCESS_KEY_ID": "id",
        "AWS_SECRET_ACCESS_KEY": "secret",
        # What the action passes when aws-region is empty: set, but empty.
        "AWS_REGION": "",
    }


def _run(env: dict[str, str], **extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(SCRIPT)], env={**env, **extra}, capture_output=True, text=True)


def _calls(env: dict[str, str]) -> list[str]:
    log = Path(env["CALL_LOG"])
    return log.read_text().splitlines() if log.exists() else []


def _uploads(env: dict[str, str]) -> list[str]:
    log = Path(env["CALL_LOG"] + ".uploads")
    return log.read_text().splitlines() if log.exists() else []


def _outputs(env: dict[str, str]) -> dict[str, str]:
    lines = Path(env["GITHUB_OUTPUT"]).read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


def _repo(env: dict[str, str], key: str = "public.wire.com/charts-develop") -> Path:
    return Path(env["FAKE_S3"]) / key


def test_pushes_a_new_version_then_the_index(env):
    result = _run(env)
    assert result.returncode == 0, result.stderr
    assert _uploads(env) == [
        "upload public.wire.com/charts-develop/my-component-2.0.17-alpha.1.tgz",
        "content-type application/x-yaml",
        "upload public.wire.com/charts-develop/index.yaml",
    ]
    assert (_repo(env) / "my-component-2.0.17-alpha.1.tgz").read_bytes() == Path(env["CHART_FILE"]).read_bytes()
    assert _outputs(env) == {
        "name": "my-component",
        "version": "2.0.17-alpha.1",
        "repository": "s3://public.wire.com/charts-develop",
        "status": "pushed",
    }


def test_the_index_is_merged_with_a_relative_url(env):
    assert _run(env).returncode == 0
    index = (_repo(env) / "index.yaml").read_text()
    assert index.startswith(INDEX)
    assert index.endswith("    - my-component-2.0.17-alpha.1.tgz\n")
    assert any(call.startswith("helm repo index ") and " --merge " in call and "--url" not in call for call in _calls(env))


def test_needs_no_helm_plugin(env):
    assert _run(env).returncode == 0
    assert not any(call.startswith(("helm plugin", "helm s3", "helm repo add")) for call in _calls(env))


def test_the_same_package_is_a_no_op(env):
    (_repo(env) / "my-component-2.0.17-alpha.1.tgz").write_bytes(Path(env["CHART_FILE"]).read_bytes())
    (_repo(env) / "index.yaml").write_text(INDEX + "    - my-component-2.0.17-alpha.1.tgz\n")
    result = _run(env)
    assert result.returncode == 0, result.stderr
    assert _uploads(env) == []
    assert _outputs(env)["status"] == "present"


def test_a_package_missing_from_the_index_is_indexed_again(env):
    (_repo(env) / "my-component-2.0.17-alpha.1.tgz").write_bytes(Path(env["CHART_FILE"]).read_bytes())
    result = _run(env)
    assert result.returncode == 0, result.stderr
    assert "indexing it again" in result.stdout
    assert _uploads(env) == ["content-type application/x-yaml", "upload public.wire.com/charts-develop/index.yaml"]
    assert (_repo(env) / "index.yaml").read_text().endswith("    - my-component-2.0.17-alpha.1.tgz\n")
    assert _outputs(env)["status"] == "pushed"


def test_another_content_under_the_version_fails(env, tmp_path):
    other = _chart(tmp_path / "other", "my-component", "2.0.17-alpha.1", extra="description: other\n")
    (_repo(env) / "my-component-2.0.17-alpha.1.tgz").write_bytes(other.read_bytes())
    result = _run(env)
    assert result.returncode == 1
    assert "refusing to overwrite" in result.stderr
    assert _uploads(env) == []


def test_an_unreadable_package_is_not_taken_for_absent(env):
    result = _run(env, FAKE_DENY="public.wire.com/charts-develop/my-component-2.0.17-alpha.1.tgz")
    assert result.returncode == 1
    assert "(403)" in result.stderr
    assert "cannot check whether" in result.stderr
    assert _uploads(env) == []


def test_a_missing_index_fails(env):
    (_repo(env) / "index.yaml").unlink()
    result = _run(env)
    assert result.returncode == 1
    assert "not a Helm repository" in result.stderr
    assert _uploads(env) == []


def test_an_unreadable_index_fails(env):
    result = _run(env, FAKE_DENY="public.wire.com/charts-develop/index.yaml")
    assert result.returncode == 1
    assert "cannot read s3://public.wire.com/charts-develop/index.yaml" in result.stderr
    assert _uploads(env) == []


def test_a_package_left_out_of_the_index_is_not_pushed(env):
    result = _run(env, FAKE_INDEX_SKIP="1")
    assert result.returncode == 1
    assert "did not add my-component-2.0.17-alpha.1.tgz" in result.stderr
    assert _uploads(env) == []


def test_the_region_is_read_from_the_bucket(env):
    assert _run(env, FAKE_LOCATION="eu-central-1").returncode == 0
    assert any(
        call.startswith(
            "aws s3api get-bucket-location --region us-east-1 --bucket public.wire.com --query LocationConstraint --output text"
        )
        for call in _calls(env)
    )
    copies = [call for call in _calls(env) if call.startswith("aws s3 cp")]
    assert copies and all(call.endswith("region=eu-central-1 default=eu-central-1") for call in copies)


def test_an_empty_region_input_is_not_taken_for_a_region(env):
    result = _run(env, AWS_DEFAULT_REGION="")
    assert result.returncode == 0, result.stderr
    assert "Invalid endpoint" not in result.stderr
    copies = [call for call in _calls(env) if call.startswith("aws s3 cp")]
    assert copies and all(call.endswith("region=eu-west-1 default=eu-west-1") for call in copies)


def test_an_empty_location_is_us_east_1(env):
    assert _run(env, FAKE_LOCATION="None").returncode == 0
    copies = [call for call in _calls(env) if call.startswith("aws s3 cp")]
    assert copies and all(call.endswith("region=us-east-1 default=us-east-1") for call in copies)


def test_a_given_region_is_used_as_is(env):
    assert _run(env, AWS_REGION="eu-west-3").returncode == 0
    assert not any("get-bucket-location" in call for call in _calls(env))
    copies = [call for call in _calls(env) if call.startswith("aws s3 cp")]
    assert copies and all(call.endswith("region=eu-west-3 default=eu-west-3") for call in copies)


def test_an_unknown_region_fails(env):
    result = _run(env, FAKE_LOCATION_FAIL="1")
    assert result.returncode == 1
    assert "set aws-region" in result.stderr
    assert _uploads(env) == []


def test_an_explicit_url_is_used(env):
    _repo(env, "example-bucket/charts").mkdir(parents=True)
    (_repo(env, "example-bucket/charts") / "index.yaml").write_text(INDEX)
    assert _run(env, S3_REPOSITORY="charts-extra", S3_URL="s3://example-bucket/charts/").returncode == 0
    assert "upload example-bucket/charts/my-component-2.0.17-alpha.1.tgz" in _uploads(env)
    assert _outputs(env)["repository"] == "s3://example-bucket/charts"


def test_a_package_named_unlike_its_chart_fails(env, tmp_path):
    misnamed = _chart(tmp_path / "misnamed", "my-component", "2.0.17-alpha.1", filename="my-component.tgz")
    result = _run(env, CHART_FILE=str(misnamed))
    assert result.returncode == 1
    assert "should be named my-component-2.0.17-alpha.1.tgz" in result.stderr
    assert _uploads(env) == []


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"CHART_FILE": "/nonexistent/my-component-1.0.0.tgz"}, "not found"),
        ({"S3_REPOSITORY": ""}, "s3-repository"),
        ({"S3_REPOSITORY": "Bad_Name"}, "s3-repository"),
        ({"S3_URL": "https://public.wire.com/x"}, "s3-url"),
        ({"S3_URL": "s3://"}, "s3-url"),
        ({"AWS_ACCESS_KEY_ID": ""}, "AWS credentials"),
        ({"AWS_SECRET_ACCESS_KEY": ""}, "AWS credentials"),
    ],
)
def test_invalid_inputs_fail_before_any_call(env, override, message):
    result = _run(env, **override)
    assert result.returncode == 1
    assert message in result.stderr
    assert _calls(env) == []
