"""The reaper Lambda with a fake AWS client."""

import importlib.util
import sys
from types import SimpleNamespace

import pytest

PATH = "deploy/terraform/bootstrap/reaper/reaper.py"


def instance(id_, expires, project="lab"):
    tags = {"project": project, "role": "devbox"} | ({"lab-expires-at": expires} if expires else {})
    return {"InstanceId": id_, "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}


@pytest.fixture
def reaper(monkeypatch):
    killed = []
    found = [
        instance("i-old", "2020-01-01T00:00:00Z"),
        instance("i-new", "2999-01-01T00:00:00Z"),
        instance("i-no-date", None),
        instance("i-other", "2020-01-01T00:00:00Z", project="other"),
    ]
    pages = SimpleNamespace(paginate=lambda **_: [{"Reservations": [{"Instances": found}]}])
    client = SimpleNamespace(
        list_clusters=lambda: {"clusters": []},
        get_paginator=lambda _: pages,
        terminate_instances=lambda InstanceIds: killed.extend(InstanceIds),  # noqa: N803
    )
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda _: client))
    monkeypatch.setenv("PROJECT_TAG", "lab")
    spec = importlib.util.spec_from_file_location("reaper", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, killed


def test_only_expired_devboxes_of_this_project_are_terminated(reaper):
    module, killed = reaper
    module.handler()
    assert killed == ["i-old"]


def test_dry_run_terminates_nothing(reaper, monkeypatch):
    module, killed = reaper
    monkeypatch.setattr(module, "DRY_RUN", True)
    assert module.handler()["actions"] == ["terminate 1 devbox"] and killed == []
