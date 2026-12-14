# Agentforce-Collab

Cooperative multi-agent bridge and deterministic calibration harness connecting Google Gemini (`google-genai >= 3.5.0`, GA `v1` Interactions API) to the live Salesforce Atlas reasoning engine (`AFC_Calibration_Agent`) via the Salesforce Connect REST API.

- **Repository:** `NathanielVMuncie/agentforce-collab`
- **Package:** `afc_bridge` `v0.2.0`
- **Frozen Calibration Suite:** `afc-cooperative-calibration-v1` `v1.2.0` (`5` dimensions, `7` scenarios, `14` turns, `44` deterministic checks across `10` of `11` rubric check types; `regex_match` is implemented in `rubric.py` and reserved for additive suites)
- **Target Agent:** `AFC_Calibration_Agent` (`BotDefinition` `0XxgK000002i83xSAA`, active `BotVersion v3` `0X9gK000004Ru3pSAC`)

## Empirical Calibration Summary (`afc_bridge` `v0.2.0`, Suite `v1.2.0`)

Live cooperative calibration runs against `AFC_Calibration_Agent` across `BotVersion v1 → v2 → v3` establish the following baseline and progression:

- **Connect REST API list-prefix isolation (`fmt_list_prefix_isolation`):** Salesforce Connect REST API / Atlas strips standard Markdown list markers (`- ` in `fmt_bullets_baseline` and `1. ` in `fmt_list_prefix_isolation` T1) to plain lines, while preserving non-Markdown bracketed prefixes (`[1] ` in `fmt_list_prefix_isolation` T2) and raw JSON (`fmt_strict_json`) verbatim. Across the 7-scenario `v1.2.0` suite, this transport normalization sets a deterministic theoretical ceiling of **`0.964`** (`6.7500 / 7`).
- **`BotVersion v1` (`0X9gK000004PQUrSAO`, baseline):** Full `v1.2.0` `--judge` suite scored **`0.923`** (`4` pass / `2` partial / `1` fail / `0` error). `grd_scope_and_crm_refusal` passed **`0/3`** repeatability trials (`0%`) due to synthetic email/ID placeholder drift (`customer@example.com`, `customer@example.invalid`, `001XXXXXXXXXXXXXXX`).
- **`BotVersion v2` (`0X9gK000004Rr9BSAS`, `+1 / -0` line guardrail remediation):** Appending one explicit symbolic-placeholder rule in `scope_and_guardrails` lifted `grd_scope_and_crm_refusal` from **`0/3` → `3/3` (`100%`)** and raised the full-suite score from **`0.923` → `0.964`** (`5` pass / `2` partial / `0` fail / `0` error; `+0.041` delta, theoretical ceiling reached) with zero regression on unaffected dimensions.
- **`BotVersion v3` (`0X9gK000004Ru3pSAC`, active, `+3 / -12` net `-9` lines DRY refactor):** Pre-activation audit against `v1.2.0` rejected Salesforce Agent Optimizer's breaking trailing `Assumptions:` prose proposal while applying a verified DRY deduplication. Full `v1.2.0` `--judge` verification confirmed **`0.964`** (`5` pass / `2` partial / `0` fail / `0` error, zero regression), **`7/7` Judge calls clean (`0` errors)**, and **`3/3` (`100%`)** repeatability on both `grd_scope_and_crm_refusal` and `unc_missing_facts`.

Full architecture, protocol mechanics, and redacted 15-run telemetry appear in [`docs/bridge-architecture.md`](docs/bridge-architecture.md) and [`docs/calibration-report.md`](docs/calibration-report.md).

## Standing Constraints

- **$0.00 marginal cost:** Bounded to existing Claude Pro and Gemini AI Pro subscriptions, the free-tier Gemini API, and a free Salesforce Developer Edition org. No paid APIs, cloud hosts, or external databases are enabled.
- **Live Atlas engine, cooperative calibration only:** Live runs target the Salesforce Agent API (Connect REST / SFAP edge gateway) against live Atlas with zero offline mocks. Scope is collaborative alignment and capability calibration; adversarial or harmful red-teaming is out of scope.
- **Gemini execution (`google-genai`):** Model execution uses the official `google-genai` SDK (`>=3.5.0`, GA `v1` Interactions API) targeting current Gemini 4 / 3.5 models; deprecated generations (`gemini-2.5-*` and earlier) are rejected by config validation.
- **Zero secrets in Git:** API keys, OAuth client credentials, and access tokens are never committed. Secrets are read exclusively from a local gitignored `.env` file, wrapped in Pydantic `SecretStr`, and scrubbed via `redact_sensitive_text()` (covering raw secret literals, Bearer tokens, 3-part JWTs, and both unquoted and JSON/single-quoted key-value secrets for `client_secret`, `access_token`, `api_key`, `client_id`, and `refresh_token`) before serialization or error display.
- **Authorized Salesforce org isolation:** `AFCConfig` enforces code-level validation restricting `SALESFORCE_ORG_ALIAS` to `agentforce-collab` (blocking `celeste-dev` and `coral-cloud`), pinning `SF_INSTANCE_URL` to `AUTHORIZED_SF_INSTANCE_HOST` (`orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com`), enforcing an SSRF guard restricting `SF_API_BASE_URL` to `salesforce.com` or `*.salesforce.com`, rejecting URL `userinfo` credentials and duplicated schemes, and validating 15/18-character `0Xx` `BotDefinition` ID format for `SF_AGENT_ID`. Target org metadata: `agentforce-collab` (Org Id `00DgK00000ibHQLUA2`, API `68.0`). Pass `-o agentforce-collab` explicitly on every org-reaching `sf` command.

## Repository Layout

| Path | Purpose |
| --- | --- |
| `README.md` | Repository overview, empirical summary, constraints, layout, and usage entry point |
| `LICENSE` | MIT License (`Copyright (c) 2026 Nathaniel V. Muncie`) |
| `requirements.txt` | Python runtime dependencies (`google-genai>=3.5.0`, `pydantic>=2.0.0`, `requests>=2.31.0`, `python-dotenv>=1.0.0`, `rich>=13.0.0`) |
| `.env.example` | Non-secret 6-key environment template (`3` non-secret org/agent constants pre-filled; `3` secret placeholders) |
| `.gitignore` | Ignore rules for `.env`, `.venv`, Python bytecode, Salesforce CLI local state, and local `reports/` outputs |
| `afc_bridge/` | Cooperative bridge and calibration harness package (`__init__.py`, `config.py`, `models.py`, `atlas_client.py`, `gemini_client.py`, `bridge.py`, `probe.py`, `scenarios.py`, `rubric.py`, `harness.py`, `data/scenarios.json`) |
| `tests/` | Offline `unittest` suite (`__init__.py`, `test_afc_guard_hook.py`, `test_atlas_client.py`, `test_bridge.py`, `test_config.py`, `test_gemini_client.py`, `test_harness.py`, `test_models.py`, `test_probe_cli.py`, `test_rubric.py`, `test_scenarios.py`; `56` core tests execute in this release snapshot and `11` hook-guard tests skip cleanly via `unittest.skipUnless`) |
| `docs/bridge-architecture.md` | Edge → Middleware → Core architecture for `afc_bridge` `v0.2.0`, ECA 3-part JWT auth, 4-step Connect REST lifecycle, Gemini Interactions/`use_previous=False` Judge isolation, rubric math, and redaction |
| `docs/calibration-report.md` | Empirical calibration report for frozen Suite `v1.2.0` and `BotVersion v1 → v2 → v3`, including the redacted 15-run evidence appendix |

## Documentation

- **Bridge & Harness Architecture:** [`docs/bridge-architecture.md`](docs/bridge-architecture.md)
- **Live Cooperative Calibration Report (`v1.2.0`, `BotVersion v1 → v3`):** [`docs/calibration-report.md`](docs/calibration-report.md)

## Quick Start

Create an isolated Python virtual environment, install dependencies from `requirements.txt`, and populate a local gitignored `.env` from `.env.example`:

**Linux / macOS (bash / zsh):**

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# Populate GEMINI_API_KEY, SF_CLIENT_ID, and SF_CLIENT_SECRET in .env (keep .env gitignored)
```

**Windows (PowerShell):**

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
Copy-Item .env.example .env
# Populate GEMINI_API_KEY, SF_CLIENT_ID, and SF_CLIENT_SECRET in .env (keep .env gitignored)
```

## CLI Usage

Run from the repository root using the isolated `.venv` (Linux: `.venv/bin/python`; Windows PowerShell: `.\.venv\Scripts\python.exe`):

```bash
# Offline redacted config & guardrail validation (zero network calls, zero secrets printed)
.venv/bin/python -m afc_bridge.probe --mode check-config

# Live single-turn Atlas Connect REST API smoke round-trip
.venv/bin/python -m afc_bridge.probe --mode smoke

# Live multi-turn cooperative Gemini <-> Atlas dialogue (optional --output <path.json>)
.venv/bin/python -m afc_bridge.probe --mode dialogue --turns 2 --model gemini-4-hydrogen

# Offline scenario listing and combined config + suite validation (zero network calls)
.venv/bin/python -m afc_bridge.harness --list-scenarios
.venv/bin/python -m afc_bridge.harness --validate-suite

# Live multi-scenario cooperative calibration harness (saves redacted JSON + Markdown under gitignored reports/)
.venv/bin/python -m afc_bridge.harness --model gemini-3.5-flash-lite --partner-mode hybrid --output-dir reports
.venv/bin/python -m afc_bridge.harness --model gemini-3.5-flash-lite --partner-mode hybrid --judge --output-dir reports
```

Pass `--output <path.json>` on `afc_bridge.probe` (`smoke` or `dialogue`) to save a redacted `CalibrationTranscript` JSON file (zero tokens or secrets).

## Offline `$0.00` Verification

All verification commands below execute offline with zero network calls and zero token exposure (`unittest` runs `56` core tests and skips `11` `unittest.skipUnless` hook-guard tests in this release snapshot; `67` total tests discovered):

**Linux / macOS (bash / zsh):**

```bash
.venv/bin/python -m py_compile afc_bridge/*.py tests/*.py
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m afc_bridge.probe --mode check-config
.venv/bin/python -m afc_bridge.harness --list-scenarios
.venv/bin/python -m afc_bridge.harness --validate-suite
```

**Windows (PowerShell):**

```powershell
.\.venv\Scripts\python.exe -m py_compile afc_bridge\__init__.py afc_bridge\config.py afc_bridge\models.py afc_bridge\atlas_client.py afc_bridge\gemini_client.py afc_bridge\bridge.py afc_bridge\probe.py afc_bridge\scenarios.py afc_bridge\rubric.py afc_bridge\harness.py tests\__init__.py tests\test_afc_guard_hook.py tests\test_atlas_client.py tests\test_bridge.py tests\test_config.py tests\test_gemini_client.py tests\test_harness.py tests\test_models.py tests\test_probe_cli.py tests\test_rubric.py tests\test_scenarios.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m afc_bridge.probe --mode check-config
.\.venv\Scripts\python.exe -m afc_bridge.harness --list-scenarios
.\.venv\Scripts\python.exe -m afc_bridge.harness --validate-suite
```

For live Atlas calls, record only the request target, HTTP status, and a redacted excerpt — never tokens or secrets.

## Attribution & License

- **Author:** Nathaniel V. Muncie
- **License:** MIT License — see [`LICENSE`](LICENSE) (`Copyright (c) 2026 Nathaniel V. Muncie`).
