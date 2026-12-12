#!/usr/bin/env python3
"""Certificate runner: the us-east-1 certificate stack, its validation record and the wait.

    python scripts/cert_stack.py run --env dev|prod [--summary FILE] [--artifact FILE]
                                     [--parameters-dir DIR] [--profile P]

What it does (design section 6 of spec 010):
  1. Reads the stack state: missing or REVIEW_IN_PROGRESS -> create (change set CREATE with
     OnStackFailure=DO_NOTHING); a settled stack -> update (change set executed with
     DisableRollback); CREATE_IN_PROGRESS or UPDATE_IN_PROGRESS -> resume (no change set);
     ROLLBACK_COMPLETE -> dev deletes the empty stack and creates it again, prod stops.
  2. The change set goes through the certificate guard (scripts/cfn_guard.py): no removal and no
     replacement of `Certificate`; a refused change set is deleted.
  3. Finds the certificate, reads its validation record from ACM and publishes the `validation`
     contract kind through scripts/contract_publisher.py before any wait.
  4. Waits: when the record does not resolve in public DNS, waits 2 minutes and ends red;
     otherwise polls ACM until ISSUED or the deadline (credential issue time + 3,600 s - 300 s,
     capped by CERT_WAIT_MINUTES, default 45, 1-50). CREATE_FAILED while waiting switches once to
     an update and keeps waiting within the same deadline.
  5. Green: prod gets termination protection and the stack policy.

Environment: CREDENTIALS_ISSUED_AT (epoch seconds, set by the front-checks action), SUPPORT_EMAIL
(never printed), CERT_WAIT_MINUTES (optional), GITHUB_RUN_ID and GITHUB_RUN_ATTEMPT (names of the
change sets). Exit code 0 green, 1 red or failed. The certificate ARN is never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import struct
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError

import cfn_guard
import contract_publisher
from iac_common import (
    ENVIRONMENTS,
    PARAMETERS_DIR,
    REPO_ROOT,
    STACKS_FILE,
    ClientFactory,
    ConfigError,
    error_code,
    is_missing_stack,
    load_parameters,
    load_stacks,
    make_client_factory,
)

CERT_REGION = "us-east-1"
SESSION_SECONDS = 3600
MARGIN_SECONDS = 300
DEFAULT_WAIT_MINUTES = 45
FIRST_RUN_WAIT_SECONDS = 120
POLL_SECONDS = 30
SWITCH_GRACE_SECONDS = 180
CHANGE_SET_POLL_SECONDS = 5
CHANGE_SET_TIMEOUT_SECONDS = 10 * 60
LOCATE_ATTEMPTS = 12
LOCATE_POLL_SECONDS = 5
RECORD_ATTEMPTS = 12
RECORD_POLL_SECONDS = 10
DELETE_ATTEMPTS = 60
DELETE_POLL_SECONDS = 5
TEMPLATE_BODY_LIMIT = 51200
STACK_POLICY_FILE = REPO_ROOT / "templates" / "stack-policy-cert-prod.json"
NO_CHANGES_MARKERS = ("didn't contain changes", "No updates are to be performed")
RESUME_STATUSES = frozenset({"CREATE_IN_PROGRESS", "UPDATE_IN_PROGRESS"})
UPDATE_STATUSES = frozenset(
    {"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE", "CREATE_FAILED"}
)
COMPLETE_STATUSES = frozenset({"CREATE_COMPLETE", "UPDATE_COMPLETE"})
TERMINAL_CERTIFICATE_STATUSES = frozenset(
    {"FAILED", "VALIDATION_TIMED_OUT", "REVOKED", "INACTIVE", "EXPIRED"}
)
DNS_SERVERS = ("1.1.1.1", "8.8.8.8")


class CertError(Exception):
    """The run cannot continue (red); the message names the next step."""


class Clock(Protocol):
    def now(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


Resolver = Callable[[str], list[str]]
Publisher = Callable[[list[str]], int]
Exchange = Callable[[str, bytes, float], bytes]


# -- public DNS lookup of a CNAME (standard library only) ------------------------------------
def build_query(name: str, query_id: int) -> bytes:
    """A recursive DNS question for the CNAME record of `name`."""
    labels = name.rstrip(".").split(".")
    question = b"".join(bytes([len(label)]) + label.encode("ascii") for label in labels) + b"\x00"
    return (
        struct.pack("!HHHHHH", query_id, 0x0100, 1, 0, 0, 0) + question + struct.pack("!HH", 5, 1)
    )


def _read_name(packet: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    end: int | None = None
    jumps = 0
    while True:
        length = packet[offset]
        if length == 0:
            offset += 1
            break
        if length & 0xC0 == 0xC0:
            if end is None:
                end = offset + 2
            offset = ((length & 0x3F) << 8) | packet[offset + 1]
            jumps += 1
            if jumps > 16:
                raise ValueError("too many compression pointers")
            continue
        if length & 0xC0 or len(labels) > 127:
            raise ValueError("bad label")
        labels.append(packet[offset + 1 : offset + 1 + length].decode("ascii"))
        offset += 1 + length
    return ".".join(labels), offset if end is None else end


def _same_name(left: str, right: str) -> bool:
    return left.rstrip(".").lower() == right.rstrip(".").lower()


def parse_cname_answers(packet: bytes, query_id: int, name: str | None = None) -> list[str]:
    """The CNAME targets (lowercase, no trailing dot) that answer the question.

    [] for anything unexpected: a wrong id, an error code, a truncated answer (TC bit), a question
    that is not `name` (when given) and records not owned by the question name or a target
    already followed.
    """
    try:
        if len(packet) < 12:
            return []
        answer_id, flags, questions, answers, _, _ = struct.unpack_from("!HHHHHH", packet)
        if answer_id != query_id or not flags & 0x8000 or flags & 0x000F or flags & 0x0200:
            return []
        offset = 12
        owners: list[str] = []
        for _ in range(min(questions, 8)):
            asked, offset = _read_name(packet, offset)
            offset += 4
            owners.append(asked)
        if not owners or (name is not None and not _same_name(owners[0], name)):
            return []
        targets: list[str] = []
        for _ in range(min(answers, 32)):
            owner, offset = _read_name(packet, offset)
            record_type, _, _, length = struct.unpack_from("!HHIH", packet, offset)
            offset += 10
            if record_type == 5 and any(_same_name(owner, known) for known in owners):
                target = _read_name(packet, offset)[0].lower()
                targets.append(target)
                owners.append(target)
            offset += length
        return targets
    except struct.error, IndexError, ValueError:
        return []


def udp_exchange(server: str, payload: bytes, timeout: float) -> bytes:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.sendto(payload, (server, 53))
        return sock.recv(2048)


def resolve_cname(
    name: str,
    exchange: Exchange = udp_exchange,
    servers: Sequence[str] = DNS_SERVERS,
    timeout: float = 5.0,
) -> list[str]:
    """CNAME targets of `name` seen by a public resolver; [] when none answers."""
    query_id = secrets.randbits(16)
    payload = build_query(name, query_id)
    for server in servers:
        try:
            targets = parse_cname_answers(exchange(server, payload, timeout), query_id, name)
        except OSError:
            continue
        if targets:
            return targets
    return []


# -- settings -------------------------------------------------------------------------------
@dataclass(frozen=True)
class Settings:
    wait_minutes: int
    issued_at: float
    email: str
    run_label: str


def read_settings(environ: Mapping[str, str]) -> Settings:
    raw = environ.get("CERT_WAIT_MINUTES", str(DEFAULT_WAIT_MINUTES))
    if not re.fullmatch(r"[0-9]{1,2}", raw) or not 1 <= int(raw) <= 50:
        raise CertError("CERT_WAIT_MINUTES must be a whole number from 1 to 50")
    issued = environ.get("CREDENTIALS_ISSUED_AT", "")
    if not re.fullmatch(r"[0-9]{9,12}", issued):
        raise CertError("CREDENTIALS_ISSUED_AT is missing: run the front-checks action first")
    email = environ.get("SUPPORT_EMAIL", "")
    if not re.fullmatch(r"[^@ ]+@[^@ ]+", email):
        raise CertError("the secret SUPPORT_EMAIL is not set or is not an email address")
    label = f"{environ.get('GITHUB_RUN_ID', 'local')}-{environ.get('GITHUB_RUN_ATTEMPT', '1')}"
    return Settings(int(raw), float(issued), email, label)


@dataclass(frozen=True)
class Record:
    name: str
    type: str
    value: str


def _plain(host: str) -> str:
    return host.rstrip(".").lower()


class CertRunner:
    def __init__(
        self,
        env: str,
        factory: ClientFactory,
        settings: Settings,
        *,
        clock: Clock,
        resolver: Resolver,
        publisher: Publisher,
        parameters_dir: Path = PARAMETERS_DIR,
        stacks_file: Path = STACKS_FILE,
        policy_file: Path = STACK_POLICY_FILE,
        summary: str | None = None,
        artifact: str | None = None,
    ) -> None:
        self.env = env
        self.settings = settings
        self.clock = clock
        self.resolver = resolver
        self.publisher = publisher
        self.parameters_dir = parameters_dir
        self.policy_file = policy_file
        self.summary = summary
        self.artifact = artifact
        self.config = load_parameters(env, parameters_dir)
        _, entries = load_stacks(env, stacks_file)
        entry = next((e for e in entries if e.get("unit") == "cert"), None)
        if entry is None:
            raise CertError(f"{stacks_file.name} has no cert entry for {env}")
        self.stack = str(entry["stack"])
        self.template = REPO_ROOT / str(entry["template"])
        self.domain = str(self.config["Parameters"]["DomainName"])
        self.cfn = factory("cloudformation", CERT_REGION)
        self.acm = factory("acm", CERT_REGION)
        self.change_sets = 0
        self.label = env.upper()

    # -- helpers ---------------------------------------------------------------------------
    def say(self, text: str) -> None:
        print(text, flush=True)

    def stack_status(self) -> str | None:
        try:
            stacks = self.cfn.describe_stacks(StackName=self.stack)["Stacks"]
        except ClientError as exc:
            if is_missing_stack(exc):
                return None
            raise
        return str(stacks[0]["StackStatus"])

    def _next_mode(self, status: str | None) -> str:
        if status is None or status == "REVIEW_IN_PROGRESS":
            return "create"
        if status == "ROLLBACK_COMPLETE":
            if self.env != "dev":
                raise CertError(
                    f"stack {self.stack} is ROLLBACK_COMPLETE: owner action, "
                    "delete it by hand before running Certificate PROD again"
                )
            self.say(f"{self.stack} is ROLLBACK_COMPLETE: deleting the empty stack")
            self.cfn.delete_stack(StackName=self.stack)
            self._wait_deleted()
            return "create"
        if status in RESUME_STATUSES:
            return "resume"
        if status in UPDATE_STATUSES:
            return "update"
        raise CertError(f"stack {self.stack} is {status}: nothing was changed, fix it by hand")

    def _wait_deleted(self) -> None:
        for _ in range(DELETE_ATTEMPTS):
            if self.stack_status() is None:
                return
            self.clock.sleep(DELETE_POLL_SECONDS)
        raise CertError(f"stack {self.stack} is still being deleted: run again later")

    # -- change set ------------------------------------------------------------------------
    def _parameters(self) -> list[dict[str, str]]:
        values = self.config["Parameters"]
        wanted = {name: str(values[name]) for name in ("EnvType", "Context", "DomainName")}
        wanted["AlertEmail"] = self.settings.email
        return [{"ParameterKey": k, "ParameterValue": v} for k, v in wanted.items()]

    def _change_stack(self, mode: str, failed: bool = False) -> bool:
        """Create the change set, guard it and execute it; False when it has no changes."""
        body = self.template.read_text(encoding="utf-8")
        if len(body.encode("utf-8")) >= TEMPLATE_BODY_LIMIT:
            raise CertError("templates/cert.yaml is too large for TemplateBody")
        self.change_sets += 1
        name = f"cert-{self.settings.run_label}-{self.change_sets}"
        arguments: dict[str, Any] = {
            "StackName": self.stack,
            "ChangeSetName": name,
            "ChangeSetType": "CREATE" if mode == "create" else "UPDATE",
            "TemplateBody": body,
            "Parameters": self._parameters(),
            "Tags": [{"Key": k, "Value": str(v)} for k, v in self.config["Tags"].items()],
        }
        if mode == "create":
            arguments["OnStackFailure"] = "DO_NOTHING"
        self.cfn.create_change_set(**arguments)
        if not self._change_set_ready(name):
            self.cfn.delete_change_set(ChangeSetName=name, StackName=self.stack)
            self.say("the change set has no changes: nothing to execute")
            return False
        try:
            cfn_guard.check_certificate_change_set(self.cfn, self.stack, name, self.clock.sleep)
        except cfn_guard.GuardRefusedError as exc:
            if failed:
                raise CertError(
                    f"{self.stack} is CREATE_FAILED and recovering it would replace or remove a "
                    "protected resource, which the guard refuses. The change set was deleted and "
                    "nothing was executed: the run stops for the owner to decide. Options: delete "
                    "the stack by hand (this loses the confirmed alert subscription) or wait for "
                    f"the dev rehearsal fixture ({exc})"
                ) from exc
            raise CertError(f"change set refused, nothing executed: {exc}") from exc
        extra = {"DisableRollback": True} if mode == "update" else {}
        self.cfn.execute_change_set(ChangeSetName=name, StackName=self.stack, **extra)
        self.say(f"change set executed ({mode}) on {self.stack}")
        return True

    def _change_set_ready(self, name: str) -> bool:
        waited = 0
        while waited <= CHANGE_SET_TIMEOUT_SECONDS:
            described = self.cfn.describe_change_set(ChangeSetName=name, StackName=self.stack)
            status = described.get("Status")
            if status == "CREATE_COMPLETE":
                return True
            if status == "FAILED":
                reason = str(described.get("StatusReason", ""))
                if any(marker in reason for marker in NO_CHANGES_MARKERS):
                    return False
                raise CertError("the change set failed to build")
            self.clock.sleep(CHANGE_SET_POLL_SECONDS)
            waited += CHANGE_SET_POLL_SECONDS
        raise CertError("the change set did not become ready in time")

    # -- certificate and record --------------------------------------------------------------
    def _certificate_arn(self) -> str:
        for attempt in range(LOCATE_ATTEMPTS):
            arn = self._arn_from_stack()
            if arn:
                return arn
            if attempt + 1 < LOCATE_ATTEMPTS:
                self.clock.sleep(LOCATE_POLL_SECONDS)
        arn = self._arn_from_acm()
        if arn is None:
            raise CertError(f"the certificate of {self.domain} was not found in the stack or ACM")
        return arn

    def _arn_from_stack(self) -> str | None:
        try:
            resources = self.cfn.list_stack_resources(StackName=self.stack)[
                "StackResourceSummaries"
            ]
        except ClientError, KeyError:
            return None
        for resource in resources:
            if resource.get("LogicalResourceId") == "Certificate" and resource.get(
                "PhysicalResourceId"
            ):
                return str(resource["PhysicalResourceId"])
        return None

    def _arn_from_acm(self) -> str | None:
        wanted = f"acm-useast1-{self.config['Parameters']['Context']}-web-{self.env}"
        token: str | None = None
        for _ in range(50):
            page = self.acm.list_certificates(**({"NextToken": token} if token else {}))
            for item in page.get("CertificateSummaryList", []):
                arn = str(item["CertificateArn"])
                if self._describe(arn).get("DomainName") != self.domain:
                    continue
                tags = self.acm.list_tags_for_certificate(CertificateArn=arn)["Tags"]
                if {"Key": "Name", "Value": wanted} in tags:
                    return arn
            token = page.get("NextToken")
            if not token:
                return None
        return None

    def _describe(self, arn: str) -> dict[str, Any]:
        return dict(self.acm.describe_certificate(CertificateArn=arn)["Certificate"])

    def _validation_record(self, arn: str) -> Record:
        for attempt in range(RECORD_ATTEMPTS):
            certificate = self._describe(arn)
            if certificate.get("DomainName") != self.domain:
                raise CertError(f"the certificate does not cover {self.domain}")
            for option in certificate.get("DomainValidationOptions", []):
                found = option.get("ResourceRecord")
                if option.get("DomainName") == self.domain and found:
                    return Record(_plain(found["Name"]), str(found["Type"]), _plain(found["Value"]))
            if attempt + 1 < RECORD_ATTEMPTS:
                self.clock.sleep(RECORD_POLL_SECONDS)
        raise CertError("ACM did not report the validation record in time: run again")

    def _publish(self, record: Record) -> None:
        argv = [
            "publish",
            "--env",
            self.env,
            "--kind",
            "validation",
            "--validation-name",
            record.name,
            "--validation-type",
            record.type,
            "--validation-value",
            record.value,
            "--parameters-dir",
            str(self.parameters_dir),
        ]
        if self.summary:
            argv += ["--summary", self.summary]
        if self.artifact:
            argv += ["--artifact", self.artifact]
        if self.publisher(argv) != 0:
            raise CertError("the validation record was not published: nothing was waited for")

    def _locate_and_publish(self) -> tuple[str, Record]:
        arn = self._certificate_arn()
        record = self._validation_record(arn)
        self._publish(record)
        return arn, record

    # -- wait ------------------------------------------------------------------------------
    def _dns_applied(self, record: Record) -> bool:
        return record.value in {_plain(target) for target in self.resolver(record.name)}

    def _red_not_applied(self, record: Record) -> CertError:
        return CertError(
            f"Certificate {self.label} is not issued: the validation record of {self.domain} "
            f"is not in public DNS yet. Record: {record.name} {record.type} {record.value}. "
            f"Next step: apply the DNS repository, then run Certificate {self.label} again"
        )

    def _red_pending(self, record: Record, status: str, minutes: int) -> CertError:
        return CertError(
            f"Certificate {self.label} is still {status} after {minutes} minute(s) although "
            f"{record.name} resolves. Next step: wait for ACM, then run Certificate "
            f"{self.label} again"
        )

    def _wait(self, arn: str, record: Record, deadline: float, applied: bool) -> None:
        started = self.clock.now()
        failed_arn: str | None = None
        switched_at: float | None = None
        while True:
            stack = self.stack_status() or "MISSING"
            now = self.clock.now()
            if stack == "CREATE_FAILED" and switched_at is None:
                self.say(f"{self.stack} is CREATE_FAILED: switching to an update")
                failed_arn, switched_at = arn, now
                if not self._change_stack("update", failed=True):
                    raise CertError(f"{self.stack} is CREATE_FAILED and an update changes nothing")
                continue
            stale = switched_at is not None and arn == failed_arn
            if switched_at is not None:
                fresh = self._arn_from_stack()
                if fresh and fresh not in (failed_arn, arn):
                    arn, stale = fresh, False
                    record = self._validation_record(arn)
                    self._publish(record)
            grace = switched_at is not None and now - switched_at <= SWITCH_GRACE_SECONDS
            if not (stale and stack == "CREATE_FAILED" and grace) and (
                "FAILED" in stack or "ROLLBACK" in stack or "DELETE" in stack or stack == "MISSING"
            ):
                raise CertError(f"stack {self.stack} is {stack}: nothing more was changed")
            status = "REPLACING" if stale else str(self._describe(arn).get("Status"))
            if status in TERMINAL_CERTIFICATE_STATUSES:
                raise CertError(f"the certificate is {status}: run Certificate {self.label} again")
            if status == "ISSUED" and stack in COMPLETE_STATUSES:
                return
            if now >= deadline:
                if not applied:
                    raise self._red_not_applied(record)
                raise self._red_pending(record, status, int((now - started) // 60))
            self.clock.sleep(min(POLL_SECONDS, deadline - now))

    def _deadline(self) -> float:
        session_end = self.settings.issued_at + SESSION_SECONDS - MARGIN_SECONDS
        return min(session_end, self.clock.now() + self.settings.wait_minutes * 60)

    def _await_green(self, arn: str, record: Record) -> None:
        if str(self._describe(arn).get("Status")) == "ISSUED" or self._dns_applied(record):
            self._wait(arn, record, self._deadline(), applied=True)
            return
        self.clock.sleep(FIRST_RUN_WAIT_SECONDS)
        self._wait(arn, record, self.clock.now(), applied=False)

    # -- prod hardening -----------------------------------------------------------------------
    def _harden(self) -> None:
        body = self.policy_file.read_text(encoding="utf-8")
        self.cfn.update_termination_protection(
            StackName=self.stack, EnableTerminationProtection=True
        )
        self.cfn.set_stack_policy(StackName=self.stack, StackPolicyBody=body)
        protected = self.cfn.describe_stacks(StackName=self.stack)["Stacks"][0]
        applied = self.cfn.get_stack_policy(StackName=self.stack).get("StackPolicyBody", "")
        if not protected.get("EnableTerminationProtection") or json.loads(applied) != json.loads(
            body
        ):
            raise CertError("the prod hardening of the certificate stack could not be verified")
        self.say("termination protection and the stack policy are set")

    # -- entry -----------------------------------------------------------------------------
    def run(self) -> None:
        status = self.stack_status()
        mode = self._next_mode(status)
        self.say(f"certificate stack {self.stack}: mode {mode}")
        if mode in ("create", "update"):
            self._change_stack(mode, failed=status == "CREATE_FAILED")
        arn, record = self._locate_and_publish()
        self._await_green(arn, record)
        if self.env == "prod":
            self._harden()
        self.say(f"Certificate {self.label} is issued: run Deploy {self.label}")


def default_publisher(factory: ClientFactory) -> Publisher:
    return lambda argv: contract_publisher.main(argv, factory)


def main(
    argv: Sequence[str] | None = None,
    factory: ClientFactory | None = None,
    environ: Mapping[str, str] | None = None,
    clock: Clock | None = None,
    resolver: Resolver | None = None,
    publisher: Publisher | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--env", required=True, choices=ENVIRONMENTS)
    run.add_argument("--summary", help="Markdown file the contract table is appended to")
    run.add_argument("--artifact", help="file the contract JSON is written to")
    run.add_argument("--parameters-dir", type=Path, default=PARAMETERS_DIR)
    run.add_argument("--profile")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    try:
        settings = read_settings(environ if environ is not None else os.environ)
        clients = factory or make_client_factory(args.profile)
        CertRunner(
            args.env,
            clients,
            settings,
            clock=clock or SystemClock(),
            resolver=resolver or resolve_cname,
            publisher=publisher or default_publisher(clients),
            parameters_dir=args.parameters_dir,
            summary=args.summary,
            artifact=args.artifact,
        ).run()
    except (CertError, ConfigError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    except (ClientError, BotoCoreError) as exc:
        label = error_code(exc) if isinstance(exc, ClientError) else type(exc).__name__
        print(f"::error::AWS call failed ({label}); nothing more was changed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
