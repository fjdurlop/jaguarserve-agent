"""System panel: GET /v1/system is internal-only, off without PROMETHEUS_URL, cached, and fails soft."""

import httpx
import pytest
from fastapi.testclient import TestClient

from api import system as system_mod
from api.app import create_app
from api.system import QUERIES, SystemStats, build_snapshot

STAFF = {"Authorization": "Bearer staff-token"}


def vec(value, **labels):
    return {"metric": labels, "value": [0, str(value)]}


GPU = "ip-gpu"
RAW = {
    "node_up": [
        vec(
            1,
            instance=GPU,
            role="gpu",
            node_kubernetes_io_instance_type="g5.xlarge",
            karpenter_sh_capacity_type="spot",
            nvidia_com_gpu_present="true",
            karpenter_k8s_aws_instance_gpu_name="a10g",
        ),
        vec(
            1,
            instance="ip-sys",
            role="system",
            node_kubernetes_io_instance_type="t3.large",
            eks_amazonaws_com_capacityType="ON_DEMAND",
        ),
    ],
    "node_cores": [vec(4, instance=GPU), vec(2, instance="ip-sys")],
    "node_cpu": [vec(0.5, instance=GPU)],
    "node_mem": [vec(16e9, instance=GPU)],
    "node_mem_used": [vec(6e9, instance=GPU)],
    "pod_cpu": [vec(0.01, pod="vllm-abc12345-xyz12"), vec(0.02, pod="redis-1")],
    "pod_mem": [vec(2**30, pod="vllm-abc12345-xyz12")],
    "llm_waiting_turns": [vec(0)],
    "vllm_running": [vec(2)],
    "vllm_kv_cache": [vec(0.25)],
}


def test_build_snapshot_shapes_nodes_pods_llm():
    snap = build_snapshot(RAW)
    gpu, sys_node = snap["nodes"]  # GPU node first
    assert gpu == {
        "name": GPU,
        "type": "g5.xlarge",
        "role": "gpu",
        "capacity": "spot",
        "gpu": "a10g",
        "cpu_used": 0.5,
        "cpu_total": 4.0,
        "mem_used": 6e9,
        "mem_total": 16e9,
    }
    assert sys_node["capacity"] == "on-demand" and sys_node["gpu"] == "" and sys_node["cpu_used"] is None
    assert [p["name"] for p in snap["pods"]] == ["redis-1", "vllm-abc12345-xyz12"]
    assert snap["llm"]["pods"] == 1 and snap["llm"]["running"] == 2 and snap["llm"]["kv_cache"] == 0.25
    assert snap["llm"]["waiting_turns"] == 0 and snap["llm"]["queued"] is None  # missing series -> None


@pytest.fixture
def fake_prometheus(monkeypatch):
    calls = {"n": 0, "fail": False}
    by_query = {q.replace("{ns}", "agent"): RAW.get(k, []) for k, q in QUERIES.items()}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["fail"]:
            return httpx.Response(503)
        q = request.url.params["query"]
        return httpx.Response(200, json={"status": "success", "data": {"result": by_query[q]}})

    real = httpx.AsyncClient
    mock = httpx.MockTransport(handler)
    monkeypatch.setattr(system_mod.httpx, "AsyncClient", lambda **kw: real(transport=mock, **kw))
    return calls


async def test_snapshot_cached_and_fails_soft(fake_prometheus):
    stats = SystemStats("http://prom", ttl=60)
    first = await stats.snapshot()
    assert first["available"] and fake_prometheus["n"] == len(QUERIES)
    await stats.snapshot()
    assert fake_prometheus["n"] == len(QUERIES)  # served from cache

    fake_prometheus["fail"] = True
    stats_down = SystemStats("http://prom", ttl=60)
    assert (await stats_down.snapshot())["available"] is False


def test_endpoint_roles_and_disabled(settings, make_deps, fake_prometheus):
    with TestClient(create_app(settings, make_deps([]))) as client:  # PROMETHEUS_URL unset
        assert client.get("/v1/system").status_code == 403
        assert client.get("/v1/system", headers={"Authorization": "Bearer nope"}).status_code == 401
        assert client.get("/v1/system", headers=STAFF).status_code == 404

    settings.prometheus_url = "http://prom"
    with TestClient(create_app(settings, make_deps([]))) as client:
        assert client.get("/v1/system").status_code == 403  # public never sees infrastructure
        body = client.get("/v1/system", headers=STAFF).json()
        assert body["available"] and body["llm_ready"] is True and body["nodes"][0]["type"] == "g5.xlarge"
