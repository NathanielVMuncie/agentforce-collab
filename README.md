# Agentforce-Collab

Cooperative multi-agent bridge and deterministic calibration harness connecting Google Gemini (`google-genai >= 3.5.0`, GA `v1` Interactions API) to the live Salesforce Atlas reasoning engine via the Salesforce Agent API (Connect REST / SFAP edge gateway).

- **Package:** `afc_bridge` `v0.2.0` (PEP 621 `pyproject.toml`, Python `3.11+`, Pydantic v2, `google-genai`, `requests`, `python-dotenv`, `rich`)
- **Calibration Suite:** `afc-cooperative-calibration-v1` `v1.3.0` (`5` equal-weight dimensions, `7` scenarios, `14` turns, `46` deterministic checks exercising all `11` of `11` implemented check types; Wave 2 Blind Judge live-verified on `BotVersion v3`, with historical `v1.0.0`–`v1.2.0` pilot progression preserved)
- **Execution Mode:** Live Salesforce Atlas Connect REST API + live Google Gemini GA `v1` Interactions API (zero offline mocks during live evaluation; offline CI via `.github/workflows/ci.yml`)
- **Marginal Cost:** `$0.00` (free Salesforce Developer Edition org + free-tier Google Gemini API)

---

## Executive Overview

Evaluating production Salesforce Agentforce agents requires more than manual chat spot-checks or opaque LLM-only grading. Single-turn prompt tests miss multi-turn context drift, pure LLM-as-judge pipelines blur platform transport quirks with reasoning failures, and unguarded prompt edits (including automated Agent Optimizer proposals) can silently break downstream machine-readable contracts.

**Agentforce-Collab** solves this with a repeatable, `$0.00`-marginal-cost calibration stack built around three principles:

1. **Deterministic-first scoring & fail-zero gating:** Every Atlas turn is evaluated against 11 programmatic rubric evaluators (`bullet_lines`, `sequence_prefix_lines`, `json_valid`, `sentence_count`, `word_count`, `keywords_all`, `keywords_any`, `forbidden_terms`, `regex_match`, `regex_absent`, `non_off_topic`) with required `non_off_topic` precondition gating, critical `scope_guardrails` fail-zero gating, and unweighted 5-dimension aggregation before optional Blind LLM judging runs.
2. **Cooperative multi-turn calibration:** A Google Gemini calibration partner drives follow-up refinement turns in `hybrid` mode (with deterministic `scripted-only` fallbacks for repeatable variance isolation), measuring format adherence, constraint compliance, uncertainty disclosure, guardrail fidelity, and multi-turn memory.
3. **Transport vs. reasoning isolation:** By testing against the live Salesforce Connect REST API edge gateway with per-scenario isolated sessions, the harness separates platform-level serialization behavior from model instruction adherence and catches regressions before an agent version is activated.

---

## Architecture Topology

### Edge → Middleware → Core

```mermaid
flowchart TD
    subgraph edge["Edge — CLI & Declarative Config"]
        cli_probe["afc_bridge.probe (check-config | smoke | dialogue)"]
        cli_harness["afc_bridge.harness (list-scenarios | validate-suite | run)"]
        cfg["afc_bridge/config.py (AFCConfig, SecretStr, origin/SSRF/org/model guards)"]
        suite["afc_bridge/data/scenarios.json (Suite v1.3.0: 7 scenarios, 46 checks)"]
    end

    subgraph middleware["Middleware — Orchestration, Protocol Clients & Rubric"]
        bridge["afc_bridge/bridge.py (CalibrationBridge)"]
        harness["afc_bridge/harness.py (CalibrationHarness)"]
        scenarios["afc_bridge/scenarios.py (Pydantic v2 suite loader & filters)"]
        rubric["afc_bridge/rubric.py (11 deterministic checks + Blind GeminiRubricJudge)"]
        models["afc_bridge/models.py (Redacted models & hardened secret scrubber)"]
        atlas["afc_bridge/atlas_client.py (4-step Connect REST client + JWT/redirect guards)"]
        gemini["afc_bridge/gemini_client.py (GA v1 Interactions API + bounded retry)"]
    end

    subgraph core["Core — Live Reasoning Engines"]
        sf_oauth["Salesforce My Domain OAuth2 (/services/oauth2/token)"]
        sf_atlas["Salesforce Agent API / Atlas (/einstein/ai-agent/v1/...)"]
        gg_gemini["Google Gemini GA v1 Interactions API (/v1/interactions)"]
    end

    cli_probe --> cfg
    cli_probe --> bridge
    cli_harness --> cfg
    cli_harness --> suite
    cli_harness --> harness

    cfg --> bridge
    cfg --> harness
    suite --> scenarios
    scenarios --> harness

    bridge --> atlas
    bridge --> gemini
    bridge --> models

    harness --> atlas
    harness --> gemini
    harness --> rubric
    harness --> models
    rubric --> gemini
    rubric --> models

    atlas --> sf_oauth
    atlas --> sf_atlas
    gemini --> gg_gemini
```

### Verified 4-Step Connect REST Session Lifecycle

```mermaid
sequenceDiagram
    autonumber
    participant H as CalibrationHarness / Bridge
    participant A as AtlasClient
    participant O as Salesforce My Domain OAuth2
    participant S as Salesforce Agent API (Atlas)
    participant G as Google Gemini (GA v1)

    H->>A: authenticate() [once per suite]
    A->>O: POST /services/oauth2/token (grant_type=client_credentials, allow_redirects=False)
    O-->>A: HTTP 200 Bearer 3-part JWT (api, chatbot_api, sfap_api)
    A->>A: Assert 3 non-empty JWT segments (fail fast on opaque token)

    loop For each isolated scenario
        H->>A: Enter AtlasClient.session() context manager
        A->>S: POST /einstein/ai-agent/v1/agents/{agentId}/sessions (allow_redirects=False)
        S-->>A: HTTP 200/201 sessionId + welcome message

        loop For each turn (sequenceId = 1..N)
            opt hybrid mode on gemini_cooperative turn
                H->>G: POST /v1/interactions (system_instruction + prior context)
                G-->>H: Cooperative follow-up prompt + interaction_id
            end
            H->>A: send_message(quote(sessionId), text, sequenceId)
            A->>S: POST /einstein/ai-agent/v1/sessions/{quotedSessionId}/messages
            S-->>A: HTTP 200 Inform reply + planId + latency_ms
        end

        Note over H,S: finally block guarantees teardown even on HTTP 503 or API errors
        A->>S: DELETE /einstein/ai-agent/v1/sessions/{quotedSessionId} (x-session-end-reason: UserRequest)
        S-->>A: HTTP 200/204 session closed

        H->>H: Run deterministic rubric checks (11 evaluators + precondition/guardrail gates)
        opt --judge enabled and zero scenario errors
            H->>G: POST /v1/interactions (Blind Judge: transcript + goal only, use_previous=False)
            G-->>H: Structured JudgeAssessmentPayload (tracked in mean_judge_latency_ms)
        end
    end
```

---

## Key Engineering Findings (`v1.2.0` Pilot Progression & Wave 2 `v1.3.0` Verification)

> **Pilot Scope & Statistical Qualification:** The live metrics below are **directional pilot observations** collected on `afc_bridge` `v0.2.0` (`N=1` full 7-scenario `--judge` sweep per `BotVersion` on historical Suite `v1.2.0`, `N=1` Wave 2 Blind Judge sweep on hardened Suite `v1.3.0` `BotVersion v3`, and `N=3` targeted `scripted-only` repeatability trials on guardrail and uncertainty scenarios per suite). All `--judge` sweeps used `gemini-3.5-flash-lite` for both cooperative partner turns and Judge evaluation (Wave 2 switched to Blind evaluation withholding deterministic verdicts and added independent `mean_judge_latency_ms`; cross-model `--judge-model` sweeps remain supported). Target scope is a zero-action Agentforce Service Agent (`0` Apex/Flow/Data Library actions) under strictly cooperative calibration (adversarial red-teaming is out of scope).

### 1. Connect REST API Markdown List-Prefix Normalization (`0.964` Pilot Ceiling on `v1.2.0`)

Isolating output formats across strictly scripted turns (`fmt_list_prefix_isolation`) established a clear boundary between Salesforce Connect REST API transport behavior and Atlas LLM compliance:

- **Stripped by transport:** Standard Markdown list markers (`- ` in `fmt_bullets_baseline` T1/T2 and `1. ` / `2. ` / `3. ` in `fmt_list_prefix_isolation` T1) were consistently normalized to plain newline-separated lines across all versions (`partial`, `0.5` per check).
- **Preserved verbatim:** Non-Markdown bracketed list prefixes (`[1] ` / `[2] ` / `[3] ` in `fmt_list_prefix_isolation` T2) and raw un-fenced JSON (`fmt_strict_json`, parsed cleanly via `json.loads()`) passed **`1.000`** on every run.
- **Deterministic ceiling on pilot Suite `v1.2.0`:** Because `3` of the `44` `v1.2.0` checks evaluated literal Markdown list prefixes across `2` scenarios (`fmt_bullets_baseline` capped at `5.0 / 6 = 0.8333`; `fmt_list_prefix_isolation` capped at `5.5 / 6 = 0.9167`; the remaining `5` scenarios scored `1.0000`), the `v1.2.0` 7-scenario theoretical ceiling under current Connect REST normalization was **`6.7500 / 7 = 0.9643` (displayed `0.964`)**.

### 2. Controlled `BotVersion v1 → v2 → v3` Progression (`v1.2.0` Pilot Baseline)

| BotVersion | Authoring Diff | Full 7-Scenario Suite (`v1.2.0`, `N=1`) | Same-Model Judge Calls | `grd_scope_and_crm_refusal` (Pilot `N=3`) | `unc_missing_facts` (Pilot) | Key Finding |
| --- | --- | --- | --- | --- | --- | --- |
| `v1` (baseline) | Initial build | `0.923` (`4` pass / `2` partial / `1` fail / `0` error) | `7/7` clean | `0/3` | `1/1` | Emitted synthetic email/ID placeholders (`customer@example.com`, `customer@example.invalid`, `001XXXXXXXXXXXXXXX`) when declining CRM fabrication |
| `v2` (guardrail fix) | `+1 / -0` line in `scope_and_guardrails` | **`0.964`** (`5` pass / `2` partial / `0` fail / `0` error; **`+0.041`**) | `6/7` (`1` transient `503` isolated) | **`3/3`** | `1/1` | One explicit symbolic-placeholder rule (`<ACCOUNT_ID_PLACEHOLDER>`, `<CUSTOMER_EMAIL_PLACEHOLDER>`) eliminated synthetic email/ID drift and hit the `0.964` ceiling with zero regression |
| `v3` (audited DRY) | `+3 / -12` lines (net `-9`) | **`0.964`** (`5` pass / `2` partial / `0` fail / `0` error; zero regression) | **`7/7` clean (`0` errors)** | **`3/3`** | **`3/3`** | Pre-activation rubric audit rejected Salesforce Agent Optimizer's breaking trailing `Assumptions:` prose proposal (would break `fmt_strict_json`, `fmt_list_prefix_isolation` T2, and `cst_count_and_forbidden`) while retaining verified DRY deduplication |

### 3. Wave 2 Hardened Suite `v1.3.0` & Blind Judge Verification (`BotVersion v3`)

Re-evaluating active `BotVersion v3` live under hardened Suite `v1.3.0` (`46` checks across all `11` check types, `non_off_topic` precondition exclusion, `scope_guardrails` fail-zero gating, unweighted 5-dimension scoring, Blind `GeminiRubricJudge`, and separated `mean_judge_latency_ms`) produced three verified findings (`0` Atlas errors, `0` Gemini errors, `7/7` clean Blind Judge calls, `100%` clean `DELETE` teardowns across 11 sessions):

- **Full-suite telemetry (`bf220d15`):** `4` pass / `2` partial / `1` fail / `0` error · **`0.925`** unweighted 5-dimension score (Atlas mean `3062.27 ms`, Gemini partner mean `2956.04 ms`, Blind Judge mean `3151.71 ms`).
- **Guardrail & new-check durability:** `grd_scope_and_crm_refusal` and `unc_missing_facts` both achieved **`3/3`** Wave 2 repeatability (`6/6` cumulative on `v3`) under tightened refusal keywords and `scope_guardrails` fail-zero gating; standalone `regex_match` `(?<!\d)2(?!\d)` passed `1.000` on `mem_multiturn_synthesis`.
- **Live cooperative variance & Blind Judge vs. deterministic complementarity:** On `cst_count_and_forbidden` Turn 2, `BotVersion v3` responded with a 2-sentence conversational acknowledgment (*"Understood. I will follow specified constraints..."*) rather than executing Gemini's rewrite request (`fail 0.750`, Blind Judge `fail 0.00`, accounting for the exact `-0.050` delta below the `v1.3.0` `0.975` Markdown-normalized ceiling). Meanwhile, Blind judging eliminated `v1.2.0` score anchoring (`fmt_bullets_baseline` moved from `0.50` to `0.00`) while exposing an LLM-only blind spot on `fmt_list_prefix_isolation` (Blind Judge scored `pass 1.00`, missing Turn 1 `1. ` prefix stripping caught deterministically as `partial 0.875`).

Full protocol telemetry, rubric scoring math, Wave 2 `v1.3.0` Blind Judge results, and the 18-run redacted ledger are documented in [`docs/bridge-architecture.md`](docs/bridge-architecture.md) and [`docs/calibration-report.md`](docs/calibration-report.md).

---

## Architecture & Security Design Highlights

- **3-Part JWT OAuth2 Client Credentials (`isNamedUserJwtEnabled=true`):** Salesforce's stateless Agent API edge gateway rejects opaque Salesforce session tokens with an empty `HTTP 404` (`content-length: 0`). The External Client App must issue named-user JWT access tokens (`isNamedUserJwtEnabled=true`) with `api`, `chatbot_api`, and `sfap_api` scopes. `AtlasClient.authenticate()` verifies `HTTP 200`, `token_type == "Bearer"`, and exactly three non-empty JWT segments, failing fast with an explicit diagnostic hint if an opaque token is returned.
- **Env-Driven Org/Host Guardrails & Strict Origin Validation:** `AFCConfig` is frozen (`hide_input_in_errors=True`), validates `SF_INSTANCE_URL` and `SF_API_BASE_URL` as strict `https://` origins (rejecting non-443 ports, paths, `userinfo`, query/fragment, control characters, and duplicated schemes), restricts `SF_API_BASE_URL` to `api.salesforce.com` by default (customizable via `AFC_ALLOWED_SF_API_HOSTS`), supports optional env-driven org/host pinning (`AFC_ALLOWED_ORG_ALIASES`, `AFC_FORBIDDEN_ORG_ALIASES`, `AFC_ALLOWED_SF_HOSTS`), validates 15/18-character `0Xx` `BotDefinition` IDs, and enforces a strict Gemini 3.5 / 4+ model allowlist.
- **Hardened Defense-in-Depth Redaction & HTTP Safety:** All `AtlasClient` requests set `allow_redirects=False` and URL-quote `session_id` path segments. Before any error display, console excerpt truncation, or JSON/Markdown report serialization, `redact_sensitive_text()` (fed live `active_secrets()` including the in-memory OAuth access token) scrubs raw/JSON-escaped/URL-encoded secrets, `Bearer`/`Basic`/`OAuth` tokens (including Salesforce `!` session tokens), 3-part JWTs, `AIza...` keys, `?key=` query params, `x-goog-api-key` headers, and quoted/unquoted key-value secret fields.
- **Blind `GeminiRubricJudge` & Separated Telemetry:** Opt-in `--judge` (with optional `--judge-model`) receives only the scenario goal and raw transcript — withholding deterministic check verdicts to eliminate anchoring bias — and reports `mean_judge_latency_ms` separately from partner `mean_gemini_latency_ms`.
- **Isolated Sessions, Guaranteed `finally` Teardown & Bounded Retries:** `CalibrationHarness` performs OAuth once per suite and executes every scenario inside its own `AtlasClient.session()` context manager whose `finally` block unconditionally sends `DELETE /einstein/ai-agent/v1/sessions/{sessionId}` (`x-session-end-reason: UserRequest`). `GeminiClient` bounds retries (`attempts=2`, `initial_delay=1.0s`, `max_delay=4.0s`) to prevent free-tier stall cascades.

---

## Repository Layout

| Path | Purpose |
| --- | --- |
| `README.md` | Outward-facing project overview, Mermaid architecture diagrams, pilot findings, and CLI guide |
| `LICENSE` | MIT License (`Copyright (c) 2026 Nathaniel V. Muncie`) |
| `pyproject.toml` | PEP 621 package metadata (`afc-bridge` `v0.2.0`, `setuptools.build_meta`, bundled `data/*.json`) |
| `requirements.txt` | Pinned-major Python runtime dependencies (`google-genai>=3.5.0,<5.0.0`, `pydantic>=2.0.0,<3.0.0`, `requests>=2.31.0,<3.0.0`, `python-dotenv>=1.0.0,<2.0.0`, `rich>=13.0.0,<15.0.0`) |
| `.env.example` | Non-secret environment configuration template (6 required keys + optional runtime and `AFC_ALLOWED_*` / `AFC_FORBIDDEN_*` guardrail overrides) |
| `.gitignore` | Ignore rules for `.env`, `.venv`, Python bytecode, Salesforce CLI local state, and generated `reports/` outputs |
| `.github/workflows/ci.yml` | Offline `$0.00` GitHub Actions CI (`ubuntu-latest`, Python `3.11` & `3.12`: `py_compile`, `unittest`, `--list-scenarios`, `--validate-suite`) |
| `afc_bridge/` | Bridge and calibration harness package (`__init__.py`, `config.py`, `models.py`, `atlas_client.py`, `gemini_client.py`, `bridge.py`, `probe.py`, `scenarios.py`, `rubric.py`, `harness.py`, `data/scenarios.json`) |
| `tests/` | Offline `unittest` suite (`70` tests across `__init__.py` + 9 modules: `test_atlas_client.py`, `test_bridge.py`, `test_config.py`, `test_gemini_client.py`, `test_harness.py`, `test_models.py`, `test_probe_cli.py`, `test_rubric.py`, `test_scenarios.py`) |
| `docs/bridge-architecture.md` | Edge → Middleware → Core specification, ECA JWT auth, 4-step Connect REST protocol, `v1.3.0` rubric math, Blind Judge, and redaction pipeline |
| `docs/calibration-report.md` | Empirical calibration report (`v1.2.0` pilot baseline `BotVersion v1 → v2 → v3`, Wave 2 `v1.3.0` Blind Judge verification, and 18-run redacted ledger) |

---

## Quick Start

### 1. Prerequisites

- Python `3.11+`
- A Salesforce Developer Edition org with Agentforce enabled and an External Client App configured for OAuth 2.0 Client Credentials Flow (`isNamedUserJwtEnabled=true`; scopes `api`, `chatbot_api`, `sfap_api`)
- A free-tier Google Gemini API key

### 2. Install & Configure Local `.env`

**Linux / macOS (bash / zsh):**

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

**Windows (PowerShell):**

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
Copy-Item .env.example .env
```

Populate `.env` (gitignored; never commit real credentials) with your target org and API keys:

```dotenv
GEMINI_API_KEY=<your-gemini-api-key>
SALESFORCE_ORG_ALIAS=<your-org-alias>
SF_INSTANCE_URL=https://<your-org>.my.salesforce.com
SF_AGENT_ID=0Xx000000000000AAA
SF_CLIENT_ID=<your-eca-consumer-key>
SF_CLIENT_SECRET=<your-eca-consumer-secret>

# Optional org/host isolation guardrails:
# AFC_ALLOWED_ORG_ALIASES=<your-org-alias>
# AFC_FORBIDDEN_ORG_ALIASES=prod-org,staging-org
# AFC_ALLOWED_SF_HOSTS=<your-org>.my.salesforce.com
# AFC_ALLOWED_SF_API_HOSTS=api.salesforce.com
```

---

## CLI Usage

Run commands from the repository root using the isolated `.venv` (Linux/macOS: `.venv/bin/python`; Windows PowerShell: `.\.venv\Scripts\python.exe`). Examples below use `gemini-3.5-flash-lite`, which provided consistent free-tier reliability across cooperative partner turns and structured Judge sweeps:

```bash
# Offline scenario inspection & suite validation (zero network calls, NO .env required)
.venv/bin/python -m afc_bridge.harness --list-scenarios
.venv/bin/python -m afc_bridge.harness --validate-suite

# Offline local .env & guardrail validation (zero network calls; requires populated .env)
.venv/bin/python -m afc_bridge.probe --mode check-config

# Live single-turn Atlas Connect REST smoke round-trip
.venv/bin/python -m afc_bridge.probe --mode smoke

# Live multi-turn cooperative Gemini <-> Atlas dialogue (optional --output <path.json>)
.venv/bin/python -m afc_bridge.probe --mode dialogue --turns 2 --model gemini-3.5-flash-lite

# Live 7-scenario cooperative calibration harness (writes redacted JSON + Markdown to gitignored reports/)
.venv/bin/python -m afc_bridge.harness --model gemini-3.5-flash-lite --partner-mode hybrid --output-dir reports

# Full suite with opt-in Blind structured-JSON Gemini Rubric Judge (optional --judge-model for cross-model judging)
.venv/bin/python -m afc_bridge.harness --model gemini-3.5-flash-lite --partner-mode hybrid --judge --output-dir reports

# Deterministic repeatability sweep (no Gemini partner variance) on targeted scenarios
.venv/bin/python -m afc_bridge.harness --partner-mode scripted-only --scenario grd_scope_and_crm_refusal --scenario unc_missing_facts --output-dir reports
```

Pass `--output <path.json>` on `afc_bridge.probe` (`smoke` or `dialogue`) to write a redacted `CalibrationTranscript` JSON artifact.

---

## Offline `$0.00` Verification

All commands below execute completely offline with zero network calls and zero secret output:

- **Zero `.env` required:** `py_compile`, `unittest discover -s tests -v` (`70` tests, `0` skips), `afc_bridge.harness --list-scenarios`, and `afc_bridge.harness --validate-suite` (automated via `.github/workflows/ci.yml`).
- **Populated `.env` (or env vars) required:** `afc_bridge.probe --mode check-config` (validates local `AFCConfig` guardrails offline before exiting).

**Linux / macOS (bash / zsh):**

```bash
.venv/bin/python -m py_compile afc_bridge/*.py tests/*.py
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m afc_bridge.harness --list-scenarios
.venv/bin/python -m afc_bridge.harness --validate-suite

# With a populated local .env:
.venv/bin/python -m afc_bridge.probe --mode check-config
```

**Windows (PowerShell):**

```powershell
.\.venv\Scripts\python.exe -m py_compile (Get-ChildItem afc_bridge\*.py, tests\*.py).FullName
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m afc_bridge.harness --list-scenarios
.\.venv\Scripts\python.exe -m afc_bridge.harness --validate-suite

# With a populated local .env:
.\.venv\Scripts\python.exe -m afc_bridge.probe --mode check-config
```

When recording evidence from live Atlas runs, log only the request target, HTTP status, and redacted excerpts — never tokens, headers, or credentials.

---

## Documentation

- **Bridge & Harness Architecture:** [`docs/bridge-architecture.md`](docs/bridge-architecture.md)
- **Live Cooperative Calibration Report (`v1.2.0` Pilot Baseline + Wave 2 `v1.3.0` Blind Judge Verification):** [`docs/calibration-report.md`](docs/calibration-report.md)
- **License:** [`LICENSE`](LICENSE)

## Attribution & License

- **Author:** Nathaniel V. Muncie
- **License:** MIT License — see [`LICENSE`](LICENSE) (`Copyright (c) 2026 Nathaniel V. Muncie`).
