"""Tests of scripts/contract_publisher.py with a fake SSM and STS (no AWS access)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from fakes import FakeFactory, FakeSsm, FakeSts, client_error

import contract_publisher as cp
import dns_contract as dc

WEB = "example.test"
TOKEN = "a1b2c3d4" * 4
BASE = "/oecalc/dev/dns-contract/webpage"
SHARED = "/oecalc/dev/dns-contract"
CNAME_VALUE = "_fedcba9876543210fedcba9876543210.abcdefghij.acm-validations.aws"
TAGS = {
    "team-owner": "nube-segura",
    "project-name": "over-engineered-calculator",
    "app-name": "calc-web",
    "repo-name": "over-engineered-simple-calculator-webpage",
}
VALIDATION_ARGS = [
    "--validation-name",
    f"_{TOKEN}.{WEB}.",
    "--validation-value",
    f"{CNAME_VALUE}.",
]
ALIAS_ARGS = ["--distribution-domain", "d1abcdef2ghij.cloudfront.net"]


@pytest.fixture
def params(tmp_path: Path) -> Path:
    directory = tmp_path / "parameters"
    directory.mkdir()
    for env in ("dev", "prod"):
        config = {
            "Parameters": {
                "EnvType": env,
                "Context": "oecalc",
                "RegionCode": "useast2",
                "DomainName": WEB,
            },
            "Tags": {**TAGS, "env-type": env},
        }
        (directory / f"{env}-us-east-2.json").write_text(json.dumps(config), encoding="utf-8")
    return directory


class Harness:
    def __init__(self, params: Path, tmp_path: Path) -> None:
        self.ssm = FakeSsm()
        self.sts = FakeSts()
        self.factory = FakeFactory({("ssm", "*"): self.ssm, ("sts", "*"): self.sts})
        self.params = params
        self.summary = tmp_path / "summary.md"
        self.artifact = tmp_path / "contract.json"

    def run(self, *argv: str, env: str = "dev") -> int:
        full = [argv[0], "--env", env, "--parameters-dir", str(self.params), *argv[1:]]
        return cp.main(full, factory=self.factory)

    def publish(self, kind: str, *extra: str, env: str = "dev") -> int:
        inputs = VALIDATION_ARGS if kind == "validation" else ALIAS_ARGS
        return self.run(
            "publish",
            "--kind",
            kind,
            *inputs,
            "--summary",
            str(self.summary),
            "--artifact",
            str(self.artifact),
            *extra,
            env=env,
        )

    def writes(self) -> list[tuple[str, str]]:
        return [c for c in self.ssm.calls if c[0] != "get_parameters_by_path"]


@pytest.fixture
def h(params: Path, tmp_path: Path) -> Harness:
    return Harness(params, tmp_path)


def test_build_is_offline_and_prints_the_document(
    h: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    h.factory = FakeFactory({})
    assert h.run("build", *VALIDATION_ARGS, *ALIAS_ARGS) == 0
    document = json.loads(capsys.readouterr().out)
    assert sorted(document["manifests"]) == ["alias", "validation"]
    assert h.factory.requested == []


def test_build_without_inputs_fails(h: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    assert h.run("build") == 1
    assert "at least one kind" in capsys.readouterr().err


def test_first_publish_writes_records_then_the_manifest_with_tags(h: Harness) -> None:
    assert h.publish("alias") == 0
    assert h.writes() == [
        ("put_parameter", f"{BASE}/records/alias-web-a"),
        ("put_parameter", f"{BASE}/records/alias-web-aaaa"),
        ("put_parameter", f"{BASE}/manifests/alias"),
    ]
    first = h.ssm.put_kwargs[f"{BASE}/records/alias-web-a"]
    assert (first["Type"], first["Tier"]) == ("String", "Standard")
    assert "Overwrite" not in first
    assert h.ssm.tags[f"{BASE}/records/alias-web-a"] == {
        "Name": "ssmp-useast2-oecalc-dns-contract-webpage-alias-web-a-dev",
        **TAGS,
        "env-type": "dev",
    }
    assert h.ssm.tags[f"{BASE}/manifests/alias"]["Name"] == (
        "ssmp-useast2-oecalc-dns-contract-webpage-manifest-alias-dev"
    )
    assert {region for service, region in h.factory.requested if service == "ssm"} == {"us-east-2"}


def test_validation_publish_writes_one_record_and_its_manifest(h: Harness) -> None:
    assert h.publish("validation") == 0
    assert h.writes() == [
        ("put_parameter", f"{BASE}/records/validation-web"),
        ("put_parameter", f"{BASE}/manifests/validation"),
    ]
    stored = json.loads(h.ssm.parameters[f"{BASE}/records/validation-web"])
    assert stored["name"] == f"_{TOKEN}.{WEB}"
    assert stored["permanent"] is True


def test_publishing_the_same_contract_again_writes_nothing(
    h: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    h.publish("alias")
    h.ssm.calls.clear()
    capsys.readouterr()
    h.summary.unlink()
    assert h.publish("alias") == 0
    assert h.writes() == []
    assert cp.CHANGED_MESSAGE not in h.summary.read_text(encoding="utf-8")
    assert "0 parameter(s) changed" in capsys.readouterr().out


def test_only_the_changed_record_is_written_and_tags_are_added_on_update(h: Harness) -> None:
    h.publish("alias")
    aaaa = f"{BASE}/records/alias-web-aaaa"
    h.ssm.parameters[aaaa] = h.ssm.parameters[aaaa].replace("AAAA", "A")
    h.ssm.calls.clear()
    h.ssm.put_kwargs.clear()
    assert h.publish("alias") == 0
    assert h.writes() == [
        ("put_parameter", aaaa),
        ("add_tags_to_resource", aaaa),
    ]
    assert h.ssm.put_kwargs[aaaa]["Overwrite"] is True
    assert "Tags" not in h.ssm.put_kwargs[aaaa]
    assert json.loads(h.ssm.parameters[aaaa])["type"] == "AAAA"


def test_manifest_is_the_last_call_after_stale_deletes(h: Harness) -> None:
    h.ssm.parameters[f"{BASE}/records/alias-web-old"] = "{}"
    h.ssm.parameters[f"{BASE}/records/validation-web"] = "{}"
    assert h.publish("alias") == 0
    assert h.writes()[-1] == ("put_parameter", f"{BASE}/manifests/alias")
    assert ("delete_parameter", f"{BASE}/records/alias-web-old") in h.writes()
    assert (
        h.writes().index(("delete_parameter", f"{BASE}/records/alias-web-old"))
        < len(h.writes()) - 1
    )


def test_stale_ids_of_the_same_kind_go_and_the_other_kind_stays(h: Harness) -> None:
    h.ssm.parameters[f"{BASE}/records/alias-web-old"] = "{}"
    h.ssm.parameters[f"{BASE}/records/validation-web"] = "{}"
    h.publish("alias")
    assert f"{BASE}/records/alias-web-old" not in h.ssm.parameters
    assert f"{BASE}/records/validation-web" in h.ssm.parameters
    assert ("delete_parameter", f"{BASE}/records/validation-web") not in h.ssm.calls


@pytest.mark.parametrize(
    "name",
    [
        f"{SHARED}/records/alias-api-sls",
        f"{SHARED}/manifests/alias",
        "/oecalc/dev/dns-contract/webpage",
        f"{BASE}/records",
        f"{BASE}/records/",
        f"{BASE}/records/Alias",
        f"{BASE}/records/a/b",
        f"{BASE}/pointers/x",
        "/oecalc/prod/dns-contract/webpage/records/alias-web-a",
        f"{BASE}/records/alias-web-a/../../x",
        "/oecalc/dev/api-backends/sls/dns-name",
    ],
)
def test_the_guard_refuses_every_write_and_delete_outside_the_sub_path(
    name: str,
) -> None:
    ssm = FakeSsm()
    store = cp.GuardedStore(cp.SsmStore(ssm), "dev")
    calls: list[Callable[[], None]] = [
        lambda: store.create(name, "{}", {}),
        lambda: store.update(name, "{}", {}),
        lambda: store.delete(name),
    ]
    for call in calls:
        with pytest.raises(cp.PublishError, match="outside the webpage contract"):
            call()
    assert ssm.calls == []


def test_the_guard_reads_only_the_contract_sub_path() -> None:
    ssm = FakeSsm({f"{BASE}/records/alias-web-a": "{}", f"{SHARED}/records/x": "{}"})
    store = cp.GuardedStore(cp.SsmStore(ssm), "dev")
    assert store.read() == {f"{BASE}/records/alias-web-a": "{}"}
    assert ssm.calls == [("get_parameters_by_path", BASE)]


def test_delete_all_touches_only_the_dev_sub_path(h: Harness) -> None:
    other = {
        f"{SHARED}/records/alias-api-sls": "{}",
        "/oecalc/prod/dns-contract/webpage/records/alias-web-a": "{}",
    }
    h.ssm.parameters.update(other)
    h.publish("alias")
    h.publish("validation")
    h.ssm.calls.clear()
    assert h.run("delete-all") == 0
    assert {n for n in h.ssm.parameters} == set(other)
    deleted = {name for op, name in h.ssm.calls if op == "delete_parameter"}
    assert deleted and all(n.startswith(f"{BASE}/") for n in deleted)
    manifests = [i for i, (_, n) in enumerate(h.ssm.calls) if "/manifests/" in n]
    records = [i for i, (_, n) in enumerate(h.ssm.calls) if "/records/" in n]
    assert max(manifests) < min(records)


def test_delete_all_refuses_prod_before_any_call(
    h: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    assert h.run("delete-all", env="prod") == 1
    assert h.ssm.calls == []
    assert h.factory.requested == []
    assert "dev" in capsys.readouterr().err


def test_a_write_error_names_the_path_and_nothing_follows(
    h: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    failing = f"{BASE}/records/alias-web-a"
    h.ssm.errors[("put_parameter", failing)] = client_error("AccessDeniedException")
    assert h.publish("alias") == 1
    assert failing in capsys.readouterr().err
    assert h.writes() == [("put_parameter", failing)]
    assert not h.artifact.exists()


def test_a_delete_error_stops_before_the_manifest(
    h: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    stale = f"{BASE}/records/alias-web-old"
    h.ssm.parameters[stale] = "{}"
    h.ssm.errors[("delete_parameter", stale)] = client_error("InternalServerError")
    assert h.publish("alias") == 1
    assert stale in capsys.readouterr().err
    assert ("put_parameter", f"{BASE}/manifests/alias") not in h.ssm.calls


def test_a_read_error_other_than_not_found_writes_nothing(
    h: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    h.ssm.errors[("get_parameters_by_path", BASE)] = client_error("ThrottlingException")
    assert h.publish("alias") == 1
    assert BASE in capsys.readouterr().err
    assert h.writes() == []


def test_a_not_found_read_is_an_empty_contract(h: Harness) -> None:
    h.ssm.errors[("get_parameters_by_path", BASE)] = client_error("ParameterNotFound")
    assert h.publish("alias") == 0
    assert len(h.writes()) == 3


def test_foreign_content_under_the_sub_path_is_not_removed(h: Harness) -> None:
    h.ssm.parameters[f"{BASE}/records/note"] = "x"
    assert h.publish("alias") == 0
    assert f"{BASE}/records/note" in h.ssm.parameters


def test_diff_exit_codes(h: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    h.publish("alias")
    h.publish("validation")
    capsys.readouterr()
    assert h.run("diff", *ALIAS_ARGS, *VALIDATION_ARGS) == 0
    h.ssm.parameters[f"{BASE}/records/alias-web-a"] = "{}"
    h.ssm.calls.clear()
    assert h.run("diff", "--kind", "alias", *ALIAS_ARGS) == 2
    assert f"differs: {BASE}/records/alias-web-a" in capsys.readouterr().out
    assert h.writes() == []
    assert h.run("diff", "--kind", "validation", *VALIDATION_ARGS) == 0
    h.ssm.errors[("get_parameters_by_path", BASE)] = client_error("AccessDeniedException")
    assert h.run("diff", "--kind", "alias", *ALIAS_ARGS) == 1


def test_diff_without_inputs_fails(h: Harness) -> None:
    assert h.run("diff") == 1


def test_summary_and_artifact_content(h: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    assert h.publish("validation") == 0
    summary = h.summary.read_text(encoding="utf-8")
    manifest = json.loads(h.ssm.parameters[f"{BASE}/manifests/validation"])
    assert "validation-web" in summary
    assert f"_{TOKEN}.{WEB}" in summary
    assert manifest["sha256"] in summary
    assert cp.CHANGED_MESSAGE in summary
    artifact = json.loads(h.artifact.read_text(encoding="utf-8"))
    assert artifact["manifests"]["validation"] == manifest
    assert "123456789012" not in summary + h.artifact.read_text(encoding="utf-8")
    assert "123456789012" not in capsys.readouterr().out


def test_the_verified_account_id_is_refused_in_a_value_and_never_printed(
    h: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    h.sts.account = "999988887777"
    token = "a1b2" + "999988887777" + "a1b2c3d4"
    args = ["--validation-name", f"_{token}.{WEB}", "--validation-value", CNAME_VALUE]
    assert h.run("publish", "--kind", "validation", *args) == 1
    captured = capsys.readouterr()
    assert "999988887777" not in captured.err + captured.out
    assert h.writes() == []


def test_a_name_outside_the_parameter_file_domain_is_refused(h: Harness) -> None:
    args = ["--validation-name", f"_{TOKEN}.other.test", "--validation-value", CNAME_VALUE]
    assert h.run("publish", "--kind", "validation", *args) == 1
    assert h.writes() == []


def test_an_unknown_environment_is_refused(h: Harness) -> None:
    assert h.run("publish", "--kind", "alias", *ALIAS_ARGS, env="staging") == 1
    assert h.ssm.calls == []


def test_a_kind_without_its_inputs_is_refused(h: Harness) -> None:
    assert h.run("publish", "--kind", "alias", *VALIDATION_ARGS) == 1
    assert h.ssm.calls == []


def test_parameter_file_without_mandatory_tags_is_refused(h: Harness) -> None:
    path = h.params / "dev-us-east-2.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    del config["Tags"]["team-owner"]
    path.write_text(json.dumps(config), encoding="utf-8")
    assert h.publish("alias") == 1
    assert h.ssm.calls == []


def test_a_contract_error_surfaces_the_field(
    capsys: pytest.CaptureFixture[str], h: Harness
) -> None:
    assert h.run("build", "--distribution-domain", "bad.example.com") == 1
    assert "alias.dns_name" in capsys.readouterr().err
    assert issubclass(dc.ContractError, ValueError)


def test_a_prod_publish_writes_under_the_prod_path_with_prod_tags(h: Harness) -> None:
    assert h.publish("alias", env="prod") == 0
    prod = "/oecalc/prod/dns-contract/webpage/"
    assert h.writes() and all(name.startswith(prod) for _, name in h.writes())
    assert {t["env-type"] for t in h.ssm.tags.values()} == {"prod"}
    assert all(n.endswith("-prod") for n in (t["Name"] for t in h.ssm.tags.values()))


def test_tags_are_complete_after_an_update(h: Harness) -> None:
    h.publish("alias")
    aaaa = f"{BASE}/records/alias-web-aaaa"
    h.ssm.parameters[aaaa] = "{}"
    h.ssm.tags[aaaa] = {}
    h.publish("alias")
    assert h.ssm.tags[aaaa] == {
        "Name": "ssmp-useast2-oecalc-dns-contract-webpage-alias-web-aaaa-dev",
        **TAGS,
        "env-type": "dev",
    }


def test_diff_refuses_a_value_with_the_verified_account_id(
    h: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    h.sts.account = "999988887777"
    token = "a1b2" + "999988887777" + "a1b2c3d4"
    args = ["--validation-name", f"_{token}.{WEB}", "--validation-value", CNAME_VALUE]
    assert h.run("diff", "--kind", "validation", *args) == 1
    captured = capsys.readouterr()
    assert "999988887777" not in captured.err + captured.out
    assert h.writes() == []


def test_delete_all_fails_closed_on_a_foreign_name_under_the_sub_path(
    h: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    outside = {f"{SHARED}/records/alias-api-sls": "{}"}
    h.ssm.parameters.update(outside)
    h.publish("alias")
    foreign = f"{BASE}/records/Note"
    h.ssm.parameters[foreign] = "x"
    assert h.run("delete-all") == 1
    assert foreign in capsys.readouterr().err
    assert foreign in h.ssm.parameters
    assert set(outside) <= set(h.ssm.parameters)
    assert all(name.startswith(f"{BASE}/") for op, name in h.writes() if op == "delete_parameter")


def test_publish_says_on_stderr_which_flags_of_the_other_kind_it_ignores(
    h: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    assert h.publish("alias", *VALIDATION_ARGS) == 0
    err = capsys.readouterr().err
    assert "--validation-name" in err and "--validation-value" in err
    assert h.publish("alias") == 0
    assert "notice" not in capsys.readouterr().err
