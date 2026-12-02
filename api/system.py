"""Cluster snapshot for the chat page's System panel (internal role only).

One cached Prometheus round trip serves every viewer: the page polls every few seconds, the API asks
Prometheus at most once per `ttl`. Only metrics the stock chart already collects are used (cAdvisor,
vLLM, agent). GPU utilisation would need the NVIDIA DCGM exporter, which is not installed.
"""

import asyncio
import logging
import time

import httpx

log = logging.getLogger("api.system")

_C = 'namespace="{ns}",container!="",container!="POD"'
QUERIES = {
    "node_up": 'up{job="kubernetes-nodes"}',
    "node_cores": "machine_cpu_cores",
    "node_mem": "machine_memory_bytes",
    "node_cpu": 'sum by (instance)(rate(container_cpu_usage_seconds_total{id="/"}[2m]))',
    "node_mem_used": 'container_memory_working_set_bytes{id="/"}',
    "pod_cpu": "sum by (pod)(rate(container_cpu_usage_seconds_total{" + _C + "}[2m]))",
    "pod_mem": "sum by (pod)(container_memory_working_set_bytes{" + _C + "})",
    "llm_waiting_turns": "sum(agent_llm_waiting_turns)",
    "vllm_running": "sum(vllm:num_requests_running)",
    "vllm_queued": "sum(vllm:num_requests_waiting)",
    "vllm_kv_cache": "avg(vllm:kv_cache_usage_perc)",
    "vllm_gen_tps": "sum(rate(vllm:generation_tokens_total[1m]))",
    "vllm_prompt_tps": "sum(rate(vllm:prompt_tokens_total[1m]))",
}


def _num(result: list) -> float | None:
    return float(result[0]["value"][1]) if result else None


def _by(result: list, label: str) -> dict[str, float]:
    return {r["metric"].get(label, ""): float(r["value"][1]) for r in result}


def build_snapshot(r: dict[str, list]) -> dict:
    """Shape raw Prometheus vector results (by query key) into the panel's JSON."""
    cores, mem = _by(r.get("node_cores", []), "instance"), _by(r.get("node_mem", []), "instance")
    cpu, mem_used = _by(r.get("node_cpu", []), "instance"), _by(r.get("node_mem_used", []), "instance")
    nodes = []
    for item in r.get("node_up", []):
        m, name = item["metric"], item["metric"].get("instance", "")
        capacity = m.get("karpenter_sh_capacity_type") or m.get("eks_amazonaws_com_capacityType", "")
        gpu = m.get("karpenter_k8s_aws_instance_gpu_name", "") if m.get("nvidia_com_gpu_present") else ""
        nodes.append(
            {
                "name": name,
                "type": m.get("node_kubernetes_io_instance_type", ""),
                "role": m.get("role", ""),
                "capacity": capacity.lower().replace("_", "-"),
                "gpu": gpu,
                "cpu_used": cpu.get(name),
                "cpu_total": cores.get(name),
                "mem_used": mem_used.get(name),
                "mem_total": mem.get(name),
            }
        )
    nodes.sort(key=lambda n: (n["role"] != "gpu", n["name"]))
    pod_mem = _by(r.get("pod_mem", []), "pod")
    pod_cpu = sorted(_by(r.get("pod_cpu", []), "pod").items())
    pods = [{"name": p, "cpu": c, "mem": pod_mem.get(p)} for p, c in pod_cpu]
    llm = {k.removeprefix("vllm_").removeprefix("llm_"): _num(r.get(k, [])) for k in QUERIES if "llm_" in k}
    llm["pods"] = sum(1 for p in pods if p["name"].startswith("vllm-"))
    return {"available": True, "nodes": nodes, "pods": pods, "llm": llm}


class SystemStats:
    def __init__(self, prometheus_url: str, namespace: str = "agent", ttl: float = 5.0):
        self.url = prometheus_url.rstrip("/") + "/api/v1/query"
        self.ns, self.ttl = namespace, ttl
        self._cached: tuple[float, dict] | None = None
        self._lock = asyncio.Lock()

    async def _query(self, client: httpx.AsyncClient, q: str) -> list:
        resp = await client.get(self.url, params={"query": q.replace("{ns}", self.ns)})
        resp.raise_for_status()
        return resp.json()["data"]["result"]

    async def snapshot(self) -> dict:
        async with self._lock:  # concurrent viewers share one refresh
            if self._cached and time.monotonic() - self._cached[0] < self.ttl:
                return self._cached[1]
            try:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    results = await asyncio.gather(*(self._query(client, q) for q in QUERIES.values()))
                snap = build_snapshot(dict(zip(QUERIES, results, strict=True)))
            except (httpx.HTTPError, KeyError, ValueError):
                log.warning("prometheus query failed")
                snap = {"available": False}
            snap["at"] = time.time()
            self._cached = (time.monotonic(), snap)
            return snap
