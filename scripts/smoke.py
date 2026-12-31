"""Smoke test for a running API. No model server needed.

python3 scripts/smoke.py [http://127.0.0.1:8080]
"""

import sys
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080").rstrip("/")
# path, expected status, text the body must contain
CHECKS = [
    ("/healthz", 200, '"ok":true'),
    ("/readyz", 200, '"ok":true'),  # database and Redis answer
    ("/", 200, "<html"),
    ("/metrics", 200, "# HELP"),
    ("/v1/appointments/does-not-exist", 404, ""),
    ("/v1/system", 403, ""),  # internal role only
]


def get(path: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(BASE + path, timeout=5) as r:  # noqa: S310 (URL comes from the caller)
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except OSError as e:
        return 0, str(e)


def main() -> int:
    deadline = time.monotonic() + 60
    while get("/readyz")[0] != 200 and time.monotonic() < deadline:
        time.sleep(1)
    failed = 0
    for path, status, text in CHECKS:
        got, body = get(path)
        ok = got == status and text in body
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {path} -> {got}" + ("" if ok else f", expected {status} {text}"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
