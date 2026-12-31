"""deploy/devbox.sh against a fake `aws`: nothing here reaches the network."""

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path("deploy/devbox.sh").resolve()
FAKE_AWS = """#!/usr/bin/env python3
import json, os, pathlib, sys
d = pathlib.Path(os.environ["FAKE_DIR"]); args = sys.argv[1:]; cmd = args[1]
with (d / "calls").open("a") as f: f.write(json.dumps(args) + "\\n")
state = d / "server"
if cmd == "describe-instances" and state.exists(): print("i-1")
elif cmd == "describe-vpcs": print("vpc-1")
elif cmd == "describe-subnets": print("subnet-a\\tsubnet-b")
elif cmd == "describe-security-groups": print("sg-1" if (d / "sg").exists() else "None")
elif cmd == "create-security-group": (d / "sg").touch(); print("sg-1")
elif cmd == "delete-security-group": (d / "sg").unlink()
elif cmd == "get-parameter": print("ami-1")
elif cmd == "get-instance-profile": sys.exit(255)
elif cmd == "terminate-instances": state.unlink()
elif cmd == "run-instances":
    market = "spot" if "--instance-market-options" in args else "on-demand"
    error = json.loads(os.environ.get("FAKE_ERRORS", "{}")).get(market)
    if error: sys.exit(f"An error occurred ({error}) when calling the RunInstances operation: x")
    state.touch(); print("i-1")
"""


@pytest.fixture
def box(tmp_path):
    fakes = tmp_path / "bin"
    fakes.mkdir()
    for name, text in {"aws": FAKE_AWS, "curl": "#!/bin/sh\necho 192.0.2.7\n"}.items():
        (fakes / name).write_text(text)
        (fakes / name).chmod(0o755)

    def run(*args, errors=None, **env):
        full = os.environ | {
            "PATH": f"{fakes}:{os.environ['PATH']}",
            "FAKE_DIR": str(tmp_path),
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "FAKE_ERRORS": json.dumps(errors or {}),
        }
        r = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=full | env)
        log = tmp_path / "calls"
        calls = [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []
        return r, calls

    return run


def launches(calls):
    return [c for c in calls if c[1] == "run-instances"]


def test_up_is_spot_limited_in_time_and_closed_to_others(box):
    r, calls = box("up", DEVBOX_HOURS="2")
    assert r.returncode == 0, r.stderr
    (launch,) = launches(calls)
    assert "--instance-market-options" in launch
    assert launch[launch.index("--instance-initiated-shutdown-behavior") + 1] == "terminate"
    assert "shutdown -P +120" in launch[launch.index("--user-data") + 1]
    assert "lab-expires-at" in str(launch) and "Value=devbox" in str(launch)
    (rule,) = (c for c in calls if c[1] == "authorize-security-group-ingress")
    assert rule[rule.index("--cidr") + 1] == "192.0.2.7/32" and rule[rule.index("--port") + 1] == "22"


def test_no_spot_falls_back_to_on_demand(box):
    r, calls = box("up", errors={"spot": "InsufficientInstanceCapacity"})
    assert r.returncode == 0, r.stderr
    assert ["--instance-market-options" in c for c in launches(calls)] == [True, True, False]


def test_spot_only_never_starts_on_demand(box):
    r, calls = box("up", errors={"spot": "InsufficientInstanceCapacity"}, DEVBOX_MARKET="spot")
    assert r.returncode != 0 and "no GPU server" in r.stderr
    assert all("--instance-market-options" in c for c in launches(calls))


def test_a_failed_start_leaves_nothing(box, tmp_path):
    r, calls = box("up", errors={"spot": "UnauthorizedOperation"})
    assert r.returncode != 0 and len(launches(calls)) == 1  # not a capacity problem: do not retry
    assert not (tmp_path / "sg").exists() and not (tmp_path / "state/jaguarserve-devbox").exists()


def test_a_second_up_is_refused_and_does_not_delete_the_first(box, tmp_path):
    box("up")
    r, calls = box("up")
    assert r.returncode != 0 and "already exists" in r.stderr
    assert len(launches(calls)) == 1 and (tmp_path / "server").exists()


def test_status_and_down(box, tmp_path):
    box("up")
    assert box("status")[0].returncode == 1  # still there
    r, _ = box("down")
    assert r.returncode == 0, r.stderr
    assert not (tmp_path / "server").exists()
    assert box("down")[0].returncode == 0  # safe to repeat


@pytest.mark.parametrize("hours", ["0", "25", "1.5", "08", "2; id"])
def test_bad_hours_start_nothing(box, hours):
    r, calls = box("up", DEVBOX_HOURS=hours)
    assert r.returncode != 0 and "whole number" in r.stderr and calls == []


def test_check_creates_nothing(box):
    r, calls = box("check", errors={"spot": "DryRunOperation", "on-demand": "UnauthorizedOperation"})
    assert "ok g6.xlarge spot" in r.stdout and "! g6.xlarge on-demand" in r.stdout
    assert all("--dry-run" in c for c in launches(calls))
    assert not {c[1] for c in calls} & {"create-security-group", "import-key-pair"}
