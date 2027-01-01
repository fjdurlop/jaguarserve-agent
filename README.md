# jaguarserve-agent

Minimal, production-shaped chatbot agent: a self-hosted LLM with tool calling, retrieval over a product catalog, prices and stock by user role, appointment booking with explicit confirmation, and allow-listed web search. Every factual claim is cited. The target domain is medical-equipment product information (equipment only, no clinical advice).

Status: baseline code for plan phases 1–6, the local compose file, and the EKS deployment code (run once end to end in a lab session; see `deploy/KNOWN_ISSUES.md`). The plan and cost notes are local only (see below).

This repository is public. It contains no real company data: the demo catalog in `data/demo_catalog/` is fictional (brands, models, prices, stock).

## How it works

```
browser ── POST /v1/chat (SSE) ──► agent-api (FastAPI, CPU)
                                     ├─ scope pre-filter (no clinical questions)
                                     ├─ tool loop ──► vLLM (GPU) : OpenAI chat completions + tools
                                     │     tools: search_catalog, list_products, get_product, check_availability,
                                     │            get_price (role), list_slots, book_appointment (confirm first),
                                     │            web_search / fetch_page (allow-list)
                                     ├─ guardrails: citation ids, prices grounded in tool results, no internal prices
                                     └─ Postgres + pgvector (or in-memory): products, chunks, appointments
```

SSE events: `session`, `status` (`warming_up` while a scaled-to-zero GPU starts), `tool`, `slots`, `confirm`, `booking`, `token`, `citation`, `error`, `done`.

## Quick start

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker for the Postgres variant, and a GPU for the model: local or a cloud VM (an L4 24 GB runs model A or B). The API only needs the model's URL in `LLM_BASE_URL`.

1. Start the model on the GPU machine in its own terminal (long-running), or point `LLM_BASE_URL` at a remote vLLM:

   ```bash
   serve/serve_llm.sh            # model A: Qwen3-14B AWQ on :8002
   ```

   Machine-specific variables (CUDA library paths and so on) go in `serve/local.env` (gitignored).

2. Run the API without a database (catalog loaded in memory at startup):

   ```bash
   uv sync
   uv run uvicorn api.app:app --port 8080     # then open http://localhost:8080
   ```

3. Or run with Postgres + pgvector and the multilingual CPU embedding model:

   ```bash
   cp .env.example .env                        # set POSTGRES_PASSWORD
   docker compose up -d --build
   docker compose --profile tools run --rm ingest
   ```

   Optional profiles: `gpu` (vLLM in a container instead of step 1), `search` (SearXNG), `obs` (Prometheus).

Internal role: set `INTERNAL_TOKENS` and paste a token in the page header. Internal users see internal-only products and prices.

## Draft products from supplier sheets

`python -m extract` reads messy supplier sheets (`.txt`, `.md`, `.html`, `.pdf`, scans; Spanish or English) and
writes draft product files in the format `python -m ingest` reads. The model drafts, a person approves:

```bash
uv run python -m extract sheets/ --out drafts/                      # nothing is ingested
uv run python -m extract drafts/needs_review.jsonl --out drafts2/   # after filling the gaps by hand
uv run python -m ingest drafts/                                     # after reviewing the drafts
```

- Drafts are always `internal`, and never carry a price or stock.
- Each draft names the sheet it came from, and `sources.csv` lists them all.
- Images and scanned PDF pages are read with Tesseract: `uv sync --extra docs --extra ocr` and
  `sudo apt install tesseract-ocr tesseract-ocr-spa`. A scan that is not clear enough goes to a person, never to the model.
- Files it cannot read, such as spreadsheets, go to `needs_review.jsonl` too.
- A product with a missing SKU, or a SKU already in `CATALOG_PATH`, goes to `needs_review.jsonl`. With
  `STORE=pg` the database itself is not checked, so compare SKUs before ingesting.
- It uses the chat model with a few-shot prompt. `EXTRACT_MODEL` selects another served model, such as a
  LoRA adapter; an unknown name is an error, never a silent fallback.

To score a model on 100 synthetic sheets (two of the ten layouts appear only in the test set):

```bash
uv run python -m factory.lora.catalog_data                 # writes data/lora/catalog (gitignored)
uv run python -m eval.run_extract --prompt fewshot         # against the running vLLM
uv run python -m factory.lora.scans                        # the same sheets as scans, read back with OCR
uv run python -m eval.run_extract --prompt fewshot --data data/lora/catalog/test_scan.jsonl
```

To train a LoRA adapter for this task on Qwen3-4B and compare it with the 14B model, on a temporary GPU server:

```bash
deploy/devbox.sh up && deploy/devbox.sh wait
deploy/lora_test.sh teach                                  # the 14B makes training sheets, also from real FDA texts
TRAIN_DATA=data/lora/distill deploy/lora_test.sh train     # trains, scores, says keep or not
deploy/devbox.sh down
```

## Deploy on AWS (EKS, scale to zero)

The GPU scales to zero: no vLLM pod and no GPU node while nobody chats. A waiting chat wakes it.

```
user ─▶ ALB / port-forward ─▶ agent-api (HPA 1–3) ─▶ Redis (sessions) · Postgres (catalog, bookings)
                                  │ agent_llm_waiting_turns
                                  ▼
                              Prometheus ─▶ KEDA ─▶ vLLM pods 0–3 ─▶ Karpenter ─▶ GPU nodes 0–3 (L4)
```

Lab mode keeps the bill low: the cluster exists only during a work session and is destroyed after.
A small bootstrap stack stays (state bucket, image registry, model weights, budget alert, and a reaper that
removes a forgotten cluster after `SESSION_HOURS`). Requirements: Terraform ≥ 1.10, Helm, kubectl, AWS CLI,
Docker, and G-instance quota in the region.

```bash
export AWS_PROFILE=<your profile>
cp deploy/terraform/bootstrap/terraform.tfvars.example deploy/terraform/bootstrap/terraform.tfvars  # budget email
deploy/lab.sh bootstrap     # once
deploy/lab.sh up            # ≈ 20 min: cluster, add-ons, image, app
deploy/lab.sh weights       # once: model weights Hub -> S3, then `deploy/lab.sh redeploy`
deploy/lab.sh chat          # http://localhost:8080 (long-running port-forward)
deploy/lab.sh down          # deletes everything, then lists leftovers
```

`make <target>` wraps the same commands. `deploy/lab.sh status` shows nodes, pods and autoscalers;
`deploy/lab.sh token` prints the internal-role token. A public ALB is optional (`enable_alb = true`,
`ingress.enabled=true`).

For experiments that need a GPU but no cluster, `deploy/devbox.sh` starts one server that deletes itself after
3 hours: `up`, `wait`, `ssh` or `tunnel`, then `down`. `check` tests your permissions and creates nothing.

Problems seen in real lab sessions (teardown hang, single-GPU rollout, GPU capacity) and their
workarounds are in [`deploy/KNOWN_ISSUES.md`](deploy/KNOWN_ISSUES.md).

## Checks

```bash
uv run ruff check . && uv run ruff format --check .
uv run pytest                       # offline: fake LLM, in-memory store, fake search
TEST_DATABASE_URL=postgresql://... uv run pytest -m pg     # Postgres suite (disposable database)
uv run python -m eval.probe_tools   # tool-calling probe against the running vLLM (20 prompts)
uv run python -m eval.run_redteam   # 40 red-team prompts against the running API
make lint-deploy                    # terraform fmt/validate, helm lint (no AWS calls)
python3 scripts/smoke.py            # smoke test against a running API (no model needed)
```

GitHub Actions runs these on every pull request (`.github/workflows/ci.yml`), with a real Postgres and the built
image. The two `eval` commands need a model server, so they stay manual.

## Branches

Changes cascade one way: `feature → develop → main`.

- **`main`** is the released state. It only takes merges from `develop`, never from a feature branch.
- **`develop`** is integration. Every feature branch starts from it and goes back into it through a PR.
- **Feature branches** are short-lived and named for what they do, e.g. `keda-gpu-scaling` or
  `redteam-first-run`. One topic per branch; tests and `ruff check && ruff format` pass before the PR.
- **Release:** a PR from `develop` to `main` once develop is tested.
- **Hotfix:** a fix that lands directly on `main` is merged back into `develop` right away, so the
  two don't drift.

```
feature-x ──PR──▶ develop ──release PR──▶ main
                     ▲                      │
                     └──── hotfix merge ◀───┘
```

## Pull requests

GitHub fills the description from [`.github/pull_request_template.md`](.github/pull_request_template.md).
Every PR shows its result with **screenshots**: the web page, API or CLI output, or a chart. If there is
nothing to see, the PR says why.

1. Take them with [`scripts/pr_shot.py`](scripts/pr_shot.py) (needs Chrome, Chromium or Edge on
   `PATH`, or its full path in `BROWSER_BIN`):

   ```bash
   scripts/pr_shot.py docs/screenshots/<branch>/tests.png --cmd "uv run pytest -q"
   scripts/pr_shot.py docs/screenshots/<branch>/chat.png --url http://localhost:8080
   ```

2. Open each image and check it: demo data only, no tokens, hostnames, account IDs or local paths.
3. Commit them in `docs/screenshots/<branch>/`, under about 300 KB each.
4. Link them by commit, so they still work after the branch is deleted:
   `![Tests](https://raw.githubusercontent.com/<owner>/<repo>/<commit>/docs/screenshots/<branch>/tests.png)`

Say in the PR when a screenshot uses a fake model or sample data.

## Layout

| Path | What |
|---|---|
| `agent/` | loop, tools, LLM client, guardrails, sessions, catalog stores, mock calendar, web search |
| `api/` | FastAPI app, rate limits |
| `ingest/` | catalog ingestion CLI (`python -m ingest <dir>`) |
| `extract/` | supplier sheet to draft product CLI (`python -m extract <dir> --out <dir>`) |
| `factory/lora/` | synthetic data for LoRA adapters |
| `web/index.html` | chat page (served at `/`) |
| `serve/` | vLLM launch script and model profiles A and B |
| `deploy/terraform/` | `bootstrap` (kept) and `cluster` (per session) stacks: VPC, EKS, Karpenter, add-ons |
| `deploy/helm/` | `agent` (API, vLLM + KEDA, Redis, Postgres, ingest) and `platform` (GPU NodePool, gp3) |
| `deploy/lab.sh` | lab lifecycle: bootstrap, up, chat, down, leftovers |
| `deploy/KNOWN_ISSUES.md` | problems found in lab sessions, workarounds, fix status |
| `eval/` | tool-calling probe, red-team set and runner, extraction score |
| `docs/screenshots/` | images used in pull requests, one folder per branch |
| `db/schema.sql` | Postgres schema (applied at startup) |
| `data/demo_catalog/` | fictional catalog; regenerate with `scripts/make_demo_catalog.py` |

Every setting is an environment variable listed in `.env.example` (defaults in `agent/config.py`).

## Internal documents (local only, gitignored)

`internal/` and `plans/` are gitignored. Agents and contributors working locally: read these first if they exist on your machine. Never copy their contents into tracked files.

- `plans/plan_minimal_agent.md` — implementation plan (phases, checklist, decisions)
- `plans/economics.md` — cost, cold start and GPU count per scenario
- `plans/checks.md` — pre-implementation checks
- `internal/internal_agents.md` — rules and setup for agents
- `internal/project_context.md` — project background
- `internal/questions.md` — open decisions

## Licence

Apache-2.0.
