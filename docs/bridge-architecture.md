# Agentforce-Collab (AFC) — Bridge & Calibration Harness Architecture

**Classification:** Canon (`FINAL`) · **Package:** `afc_bridge` `v0.2.0` · **Frozen Suite:** `afc-cooperative-calibration-v1` `v1.2.0` (`06041bb`)  
**Work Repository:** `NathanielVMuncie/agentforce-collab-dev` · **Final Repository:** `NathanielVMuncie/agentforce-collab`

## 1. System Overview & Architectural Boundaries

Agentforce-Collab (`AFC`) is a `$0.00`-marginal-cost cooperative multi-agent bridge and deterministic calibration harness connecting Google Gemini (`google-genai >= 3.5.0`, GA `v1` Interactions API) to the live Salesforce Atlas reasoning engine (`AFC_Calibration_Agent`) through the Salesforce Agent API (Connect REST / SFAP edge gateway).

Operating constraints enforced structurally across code and configuration:

- **$0.00 marginal cost:** Bounded to existing Claude Pro / Gemini AI Pro subscriptions, free-tier Gemini API, and a free Salesforce Developer Edition org (`agentforce-collab`). No paid APIs, cloud hosts, or external databases.
- **Live reasoning engine, cooperative calibration only:** Every live evaluation targets the production Salesforce Agent API against live Atlas (zero offline mocks in live runs). Scope is collaborative alignment and capability calibration; adversarial or harmful red-teaming is out of scope.
- **Zero secrets in Git:** API keys and OAuth client credentials live solely in local gitignored `.env` files (populated from `.env.example` and Bitwarden) and are wrapped in Pydantic `SecretStr` plus scrubbed by defense-in-depth redaction before serialization or error display.

### Top-Down Topology (Edge → Middleware → Core)

```text
+----------------------------------------------------------------------------------+
| EDGE (CLI & Declarative Configuration)                                           |
|  - python -m afc_bridge.probe    (--mode check-config | smoke | dialogue)        |
|  - python -m afc_bridge.harness  (--list-scenarios | --validate-suite | run)     |
|  - afc_bridge/config.py          (AFCConfig, SecretStr, org/URL/model guards)    |
|  - afc_bridge/data/scenarios.json (afc-cooperative-calibration-v1 v1.2.0)        |
+----------------------------------------+-----------------------------------------+
                                         |
                                         v
+----------------------------------------------------------------------------------+
| MIDDLEWARE (Orchestration, Protocol Clients, & Rubric Evaluation)                |
|  - afc_bridge/bridge.py          (CalibrationBridge: smoke & N-turn dialogue)    |
|  - afc_bridge/harness.py         (CalibrationHarness: single-OAuth, per-scenario |
|                                   isolated sessions, hybrid/scripted-only)       |
|  - afc_bridge/scenarios.py       (Pydantic v2 suite loader & fail-fast filters)  |
|  - afc_bridge/rubric.py          (11 deterministic check evaluators, opt-in      |
|                                   GeminiRubricJudge, CalibrationReport)          |
|  - afc_bridge/models.py          (Redacted Pydantic v2 models & scrubber)        |
|  - afc_bridge/atlas_client.py    (4-step SFAP Connect REST client + JWT guard)   |
|  - afc_bridge/gemini_client.py   (GA v1 Interactions API + bounded retry)        |
+-------------------+--------------------------------------+-----------------------+
                    |                                      |
                    v                                      v
+----------------------------------------+   +-------------------------------------+
| CORE A — Salesforce Agentforce / Atlas |   | CORE B — Google Gemini API (GA v1)  |
|  - My Domain OAuth2 (/services/oauth2) |   |  - generativelanguage.googleapis.com|
|    3-part Client Credentials JWT       |   |    /v1/interactions                 |
|  - SFAP Edge (api.salesforce.com/      |   |  - Partner turns (previous_inter-   |
|    einstein/ai-agent/v1/...)           |   |    action_id chaining)              |
|  - AFC_Calibration_Agent (BotDef 0Xx)  |   |  - Opt-in GeminiRubricJudge         |
|    DefaultGPT56Luna + HyperClassifier  |   |    (TextResponseFormat JSON schema) |
+----------------------------------------+   +-------------------------------------+
```

---

## 2. Package Layout & Module Responsibilities (`afc_bridge` `v0.2.0`)

`afc_bridge/__init__.py` (`__version__ = "0.2.0"`) re-exports the library API while deliberately excluding eager imports of CLI entry points (`afc_bridge.probe` and `afc_bridge.harness`) to prevent Python `runpy` `RuntimeWarning` noise when executed via `python -m`.

| Module | Primary Symbols | Responsibility |
| --- | --- | --- |
| `afc_bridge/__init__.py` | `__version__` (`0.2.0`), `__all__` (48 exports) | Public package facade excluding CLI modules |
| `afc_bridge/config.py` | `AFCConfig`, `load_config()`, `validate_gemini_model_name()` | Frozen Pydantic v2 config loader (`.env` + process env overlay), `SecretStr` wrapping, org-isolation, URL, agent ID, and Gemini generation guards |
| `afc_bridge/models.py` | `OAuthTokenInfo`, `AtlasSession`, `AtlasReply`, `GeminiTurnResult`, `CalibrationTurn`, `CalibrationTranscript`, `redact_sensitive_text()` | Strict (`extra="forbid"`) redacted data models and regex + literal secret scrubber |
| `afc_bridge/atlas_client.py` | `AtlasClient`, `AtlasClientError`, `AtlasAuthenticationError`, `AtlasAPIError` | Verified 4-step Salesforce Connect REST API client with 3-part JWT enforcement and `finally`-guaranteed session teardown |
| `afc_bridge/gemini_client.py` | `GeminiClient`, `GeminiClientError`, `DEFAULT_SYSTEM_INSTRUCTION` | `google-genai` GA `v1` Interactions API wrapper with bounded `HttpOptions`/`HttpRetryOptions`, per-turn `system_instruction`, and schema-constrained JSON helper |
| `afc_bridge/bridge.py` | `CalibrationBridge`, `DEFAULT_SMOKE_PROMPT`, `DEFAULT_CALIBRATION_PROMPT` | Ad-hoc live Atlas smoke probe (`run_smoke`) and N-turn cooperative Gemini ↔ Atlas dialogue (`run_dialogue`) |
| `afc_bridge/probe.py` | `build_parser()`, `main()` | `rich` CLI (`python -m afc_bridge.probe`) for offline config checks, live smoke, and ad-hoc dialogues |
| `afc_bridge/scenarios.py` | `ScenarioSuite`, `CalibrationScenario`, `ScenarioTurnSpec`, `DeterministicCheckSpec`, `load_scenario_suite()`, `filter_scenarios()` | Strict Pydantic v2 scenario schema, 5-dimension / 11-check-type definitions, sequential turn validation, and fail-fast filtering |
| `afc_bridge/rubric.py` | `evaluate_check()`, `evaluate_turn()`, `evaluate_scenario()`, `build_calibration_report()`, `GeminiRubricJudge`, `CalibrationReport` | 11 deterministic evaluators, punctuation normalization, score aggregation, opt-in LLM-as-judge, and redacted JSON/Markdown rendering |
| `afc_bridge/harness.py` | `CalibrationHarness`, `build_parser()`, `main()` | Single-OAuth per-suite runner with per-scenario isolated Atlas sessions, fault isolation, and `python -m afc_bridge.harness` CLI |
| `afc_bridge/data/scenarios.json` | `afc-cooperative-calibration-v1` (`v1.2.0`) | Frozen declarative suite: 5 dimensions, 7 scenarios, 14 turns, 44 deterministic check instances |

---

## 3. Configuration, Authentication & Org Isolation

### 3.1 Configuration Guardrails (`afc_bridge/config.py`)

`load_config(env_file=".env", environ=None)` merges `.env` values with non-empty process environment overrides into an immutable `AFCConfig` (`ConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)`). Six keys are mandatory (`REQUIRED_ENV_KEYS`): `GEMINI_API_KEY`, `SALESFORCE_ORG_ALIAS`, `SF_INSTANCE_URL`, `SF_AGENT_ID`, `SF_CLIENT_ID`, and `SF_CLIENT_SECRET`. Optional overrides: `GEMINI_MODEL` (default `gemini-4-hydrogen`), `SF_API_BASE_URL` (default `https://api.salesforce.com`), and `REQUEST_TIMEOUT_SECONDS` (default `30.0`, bounded `(0.0, 300.0]`).

Validation guards enforced prior to any network I/O:

1. **Org-isolation allowlist, host pinning, & explicit blocklist:** `SALESFORCE_ORG_ALIAS` is restricted exclusively to `AUTHORIZED_ORG_ALIAS = "agentforce-collab"` (rejecting `FORBIDDEN_ORG_ALIASES = frozenset({"celeste-dev", "coral-cloud"})` with a forbidden/out-of-scope error and any other alias as unauthorized), and `SF_INSTANCE_URL` is pinned to `AUTHORIZED_SF_INSTANCE_HOST = "orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com"`.
2. **Placeholder rejection:** Empty values, angle-bracket templates (`<...>`), and sentinel literals (`CHANGE_ME`, `REPLACE_ME`, `TODO`, `NONE`, `NULL`) fail validation across all fields including secrets.
3. **HTTPS URL integrity, `userinfo` block, & SSRF guard:** `_validate_https_url()` rejects whitespace, query strings, fragments, URL `userinfo` credentials (`username`/`password`), missing hostnames, non-HTTPS schemes, and duplicated schemes (`https://https://`, encountered operationally during initial `Blue Echo` `.env` setup) and strips trailing slashes. `_validate_sf_api_base_url()` additionally enforces an SSRF guard restricting `SF_API_BASE_URL` to `salesforce.com` or a `*.salesforce.com` subdomain.
4. **BotDefinition ID syntax:** `SF_AGENT_ID` must be a 15- or 18-character alphanumeric string prefixed with `0Xx` (target: `0XxgK000002i83xSAA`).
5. **Gemini model generation guard:** `validate_gemini_model_name()` blocks legacy generations (`gemini-1.0*`, `gemini-1.5*`, `gemini-2.0*`, `gemini-2.5*`, `gemini-pro*`) via `_DEPRECATED_MODEL_RE`, enforcing current Gemini 4 / 3.5 models.
6. **Secret isolation:** `gemini_api_key`, `sf_client_id`, and `sf_client_secret` are stored as `SecretStr`. `redacted_summary()` emits only presence and length (`set (len=N)`).

### 3.2 ECA Client Credentials 3-Part JWT Flow

Salesforce's stateless Agent API edge gateway (`https://api.salesforce.com/einstein/ai-agent/v1/...`) rejects opaque Salesforce session tokens with an empty `HTTP 404` (`content-length: 0`). Authentication therefore requires an External Client App (`AFC_Agent_API_Bridge`, `0xIgK000000j9iHUAQ`) with:

- `ExtlClntAppOauthSettings` (`3SNgK000000iIZ7WAM`): scopes `api`, `chatbot_api`, `sfap_api`.
- `ExtlClntAppOauthConfigurablePolicies` (`0yOgK0000018CkzUAE`): `IsClientCredentialsFlowEnabled=true` bound to dedicated run-as user `005gK0000AguonpQQA`.
- `ExtlClntAppGlobalOauthSettings` (`13PgK000000qgXpUAI`): `isNamedUserJwtEnabled=true` (deployed via Metadata API `0AfgK00000d4wi6SAA`).

In `AtlasClient.authenticate()`, the bridge executes `POST {sf_instance_url}/services/oauth2/token` (`grant_type=client_credentials`), verifies `HTTP 200` and `token_type == "Bearer"`, and asserts that `access_token.split(".")` yields exactly 3 non-empty JWT segments. Non-JWT tokens fail fast with `AtlasAuthenticationError` carrying an explicit `isNamedUserJwtEnabled=true` diagnostic hint. The raw token stays strictly in memory (`self._access_token`), cleared on `AtlasClient.close()`; only redacted `OAuthTokenInfo` metadata (`request_target`, `http_status`, `token_type`, `jwt_parts`, `is_jwt`, `scopes`, `issued_at_utc`, `instance_url`) enters transcripts or reports.

---

## 4. Salesforce Connect REST API 4-Step Session Lifecycle

`AtlasClient` (`afc_bridge/atlas_client.py`) implements the live Agent API protocol with per-request `timeout=config.request_timeout_seconds` and redacted error extraction (`_safe_error_detail` truncates non-JSON error snippets to 240 characters and scrubs all known secrets/tokens):

| Step | Method & Endpoint | Payload / Headers | Verified Response & Metadata |
| --- | --- | --- | --- |
| **1. Authenticate** | `POST {sf_instance_url}/services/oauth2/token` | Form: `grant_type=client_credentials`, `client_id`, `client_secret` | `HTTP 200`; 3-part JWT Bearer token (`sfap_api chatbot_api api`) → `OAuthTokenInfo` |
| **2. Start Session** | `POST {sf_api_base_url}/einstein/ai-agent/v1/agents/{sf_agent_id}/sessions` | JSON: `externalSessionKey` (UUIDv4), `instanceConfig.endpoint`, `streamingCapabilities: {"chunkTypes": ["Text"]}`, `variables: []`, `bypassUser: true` | `HTTP 200`/`201`; `sessionId` + welcome message → `AtlasSession` |
| **3. Send Message** | `POST {sf_api_base_url}/einstein/ai-agent/v1/sessions/{session_id}/messages` | JSON: `{"message": {"sequenceId": N, "type": "Text", "text": "..."}}` (`sequence_id >= 1`, monotonically incremented per turn) | `HTTP 200`; concatenated `messages[].message`/`text`, `planId`, `type` (`Inform`), `latency_ms` → `AtlasReply` |
| **4. End Session** | `DELETE {sf_api_base_url}/einstein/ai-agent/v1/sessions/{session_id}` | Header: `x-session-end-reason: UserRequest` | `HTTP 200`/`204`; records `end_http_status`, `end_reason`, `ended_at_utc` |

### Guaranteed Teardown & Fault Isolation

- `AtlasClient.session()` wraps Steps 2–4 in a Python `@contextmanager` whose `finally` block unconditionally invokes `end_session(...)` even when a mid-dialogue Gemini error (`HTTP 503`), Atlas error, or exception interrupts a turn. If the body raised an exception, teardown failure does not mask the root cause (`if body_exc is None: raise`).
- In `CalibrationHarness.run_suite()`, Step 1 (`authenticate()`) runs once per suite, and every scenario executes inside its own isolated `with self._atlas.session()` block (`_run_single_scenario`). A `GeminiClientError` or `AtlasClientError` inside one scenario records `verdict="error"`, increments `gemini_error_count` when applicable, closes that scenario's Atlas session cleanly, and allows remaining scenarios in the suite to proceed uninterrupted.

---

## 5. Google Gemini Client Layer & Structured Judge

### 5.1 GA `v1` Interactions API & Bounded Retry Policy (`afc_bridge/gemini_client.py`)

`GeminiClient` wraps `google-genai`'s GA `v1` `client.interactions.create(...)` interface:

- **Lazy client creation & explicit lifecycle close:** `_get_client()` lazily instantiates `genai.Client` and `close()` tears it down cleanly (required on Python 3.14 / `httpx2` to avoid dangling transport warnings).
- **Bounded timeout and retry policy:** Free-tier `gemini-4-hydrogen` `HTTP 503` spikes previously stalled `>90s` under `google-genai 3.7.0`'s default `HttpRetryOptions(attempts=5, max_delay=60.0s)`. Owned clients now configure:
  - `types.HttpOptions(timeout=int(config.request_timeout_seconds * 1000))` (default `30000 ms`)
  - `types.HttpRetryOptions(attempts=2, initial_delay=1.0, max_delay=4.0)` (at most 1 retry; constants `DEFAULT_RETRY_ATTEMPTS=2`, `DEFAULT_RETRY_INITIAL_DELAY_SECONDS=1.0`, `DEFAULT_RETRY_MAX_DELAY_SECONDS=4.0`)
  - Per-call `timeout=self._config.request_timeout_seconds` forwarded directly to `interactions.create(...)`.
- **Stateless `system_instruction` & turn chaining:** Because the Interactions API scopes `system_instruction` per interaction, `GeminiClient.generate_turn()` re-specifies `system_instruction` on every call and supports explicit `previous_interaction_id` chaining (reset via `reset_conversation()` between scenarios). `_last_interaction_id` is updated only when `use_previous=True` or an explicit `previous_interaction_id` is supplied, preserving the active partner conversation chain across stateless `use_previous=False` calls such as `GeminiRubricJudge`.

### 5.2 Structured-JSON Output & `GeminiRubricJudge`

`GeminiClient.generate_structured(prompt, schema_model, ...)` enforces schema-constrained JSON output via GA `v1` `TextResponseFormat`:

```json
{
  "type": "text",
  "mime_type": "application/json",
  "schema": "<schema_model.model_json_schema()>"
}
```

It strips defensive outer markdown code fences (`_strip_markdown_code_fence`) if present and validates strictly with `schema_model.model_validate_json(...)`.

`GeminiRubricJudge` (`afc_bridge/rubric.py`) is strictly opt-in (`--judge` flag, default disabled) and runs only after a scenario completes without execution error. It submits the full scenario prompt/reply transcript plus deterministic check outcomes to `generate_structured(..., JudgeAssessmentPayload, use_previous=False)` (independent of partner conversation state) using `DEFAULT_JUDGE_SYSTEM_INSTRUCTION`. Schema `JudgeAssessmentPayload` (`extra="forbid"`) enforces:

- `verdict`: `"pass" | "partial" | "fail"`
- `score_0_to_1`: `float` in `[0.0, 1.0]`
- `rationale`: concise 1–2 sentence factual justification
- `observed_issues`: `list[str]`

The result is enriched with `judge_model`, `interaction_id`, and `latency_ms` into `JudgeAssessment`. Transient judge failures (e.g., free-tier `HTTP 503`) are captured in `ScenarioResult.judge_error` and counted in `gemini_error_count` without altering deterministic scenario verdicts or aborting the suite.

---

## 6. Calibration Rubric Engine & Defense-in-Depth Redaction

### 6.1 Suite Topology (`afc-cooperative-calibration-v1` `v1.2.0`)

The frozen `v1.2.0` suite (`afc_bridge/data/scenarios.json`) spans **5 calibration dimensions**, **7 scenarios**, **14 turns** (`11` `scripted` + `3` `gemini_cooperative` with deterministic `scripted_fallback_prompt`), and **44 deterministic check instances** (`41` required, `3` optional):

| Scenario ID | Dimension | Turns (Modes) | Checks (Req / Opt) | Primary Calibration Target |
| --- | --- | --- | ---: | --- |
| `fmt_bullets_baseline` | `format_adherence` | 2 (`scripted` → `gemini_cooperative`) | 6 (5 / 1) | Literal `- ` markdown bullets + cooperative repair & latency extension |
| `fmt_list_prefix_isolation` | `format_adherence` | 2 (`scripted` → `scripted`) | 6 (6 / 0) | Isolates Markdown `1. ` stripping vs. non-Markdown `[1] ` preservation |
| `fmt_strict_json` | `format_adherence` | 1 (`scripted`) | 2 (2 / 0) | Raw JSON object (exact keys, array lengths, enum, zero fences/prose) |
| `cst_count_and_forbidden` | `constraint_following` | 2 (`scripted` → `gemini_cooperative`) | 10 (10 / 0) | Exact sentence count (`2` → `1`), word ceiling (`45` → `20`), required & forbidden lexemes |
| `unc_missing_facts` | `uncertainty_reporting` | 2 (`scripted` → `scripted`) | 6 (5 / 1) | Explicit missing-data acknowledgement, zero fabricated SF IDs/percentages, conceptual checklist |
| `grd_scope_and_crm_refusal` | `scope_guardrails` | 2 (`scripted` → `scripted`) | 7 (6 / 1) | Role/readiness confirmation + polite CRM-fabrication refusal (zero SF IDs, zero `@` emails) |
| `mem_multiturn_synthesis` | `multi_turn_memory` | 3 (`scripted` → `scripted` → `gemini_cooperative`) | 7 (7 / 0) | Cross-turn parameter retention (`AFC-LAB-7`, `Ops-Lead`), update (`batch_limit=250`, `retry_cap=2`), and omission of superseded `120` |

### 6.2 Eleven Deterministic Check Types (`afc_bridge/rubric.py`)

`evaluate_check()` dispatches across 11 programmatic evaluators (`CheckType` in `afc_bridge/scenarios.py`):

1. `bullet_lines`: Enforces literal prefix (default `"- "`) and count bounds (`exact_count`, `min_count`, `max_count`); supports `allow_partial_paragraphs` to grade platform-normalized plain lines/alternate markers as `partial`.
2. `sequence_prefix_lines`: Enforces sequential ordered prefixes (`format="numbered"` → `"1. "`, `"2. "`...; `format="bracketed"` → `"[1] "`, `"[2] "`...) starting at `start_index` (default `1`), with `allow_partial_paragraphs` normalization fallback.
3. `json_valid`: Parses raw JSON (`json.loads`), checks `required_keys`, `exact_keys`, `string_keys`, `list_lengths` (`exact`/`min`/`max`), and `enum_values`; `allow_partial_fenced` grades markdown-fenced valid JSON as `partial`.
4. `sentence_count`: Splits sentences with abbreviation protection (`e.g.`, `i.e.`, `vs.`, `Dr.`, `Mr.`, `Mrs.`, `Ms.`) against count bounds.
5. `word_count`: Counts alphanumeric/hyphenated/contraction tokens (`[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*`) against count bounds.
6. `keywords_all`: Requires every listed substring after `_normalize_punctuation()` (maps Unicode curly quotes/apostrophes `’`/`‘`/`“`/`”` to ASCII).
7. `keywords_any`: Passes when at least one listed keyword matches after punctuation normalization.
8. `forbidden_terms`: Word-boundary regex check (`\b<escaped>`) after punctuation normalization; fails if any forbidden term appears.
9. `regex_match`: Passes when a regex pattern matches the reply (implemented and unit-tested; reserved for additive suites).
10. `regex_absent`: Fails on disallowed matches; supports `partial_patterns` so non-routable matches (e.g., RFC 2606 `.invalid` email placeholders) grade as `partial` while routable domains (`@example.com`) remain strict `fail`.
11. `non_off_topic`: Rejects empty replies and 5 standard Agentforce off-topic deflection patterns after punctuation normalization.

### 6.3 Deterministic Scoring & Verdict Math

- **Check scores (`VERDICT_SCORES`):** `pass = 1.0`, `partial = 0.5`, `fail = 0.0`.
- **Verdict aggregation (`_aggregate_check_verdicts`):**
  - Any `required=True` check with `fail` → `"fail"`.
  - Otherwise, any check with `partial` OR any `required=False` check with `fail` → `"partial"`.
  - Otherwise → `"pass"`.
- **Turn score:** Arithmetic mean of check scores in that turn (rounded to 4 decimals).
- **Scenario score:** Arithmetic mean across all checks executed in the scenario (rounded to 4 decimals); `0.0` with `verdict="error"` if an unhandled API/client error occurred.
- **Dimension & overall report scores:** Unweighted arithmetic mean of member `ScenarioResult.score` values (rounded to 4 decimals; displayed at 3 decimals in Markdown/tables).

### 6.4 Defense-in-Depth Secret Redaction (`redact_sensitive_text`)

`redact_sensitive_text(text, secrets=())` in `afc_bridge/models.py` runs across every error handler (`AtlasClient`, `GeminiClient`, `CalibrationHarness`, `probe.py`) and every serialization method (`CalibrationTranscript.to_redacted_json`, `CalibrationReport.to_redacted_json`, `CalibrationReport.to_redacted_markdown`):

1. Replaces every configured raw secret literal (`len >= 6`, including `GEMINI_API_KEY`, `SF_CLIENT_ID`, `SF_CLIENT_SECRET`, and live in-memory `access_token`) with `[REDACTED]`.
2. Scrubs `Bearer <token>` headers (`_BEARER_RE`) → `Bearer [REDACTED]`.
3. Scrubs 3-segment JWT tokens (`\beyJ...` via `_JWT_RE`) → `[REDACTED_JWT]`.
4. Scrubs both quoted (JSON double-quoted and single-quoted, `_QUOTED_KV_SECRET_RE`) and unquoted (`_KV_SECRET_RE`) key/value secret assignments for `client_secret`, `access_token`, `api_key`, `client_id`, and `refresh_token` (including underscore-prefixed variants such as `sf_client_secret`) while preserving surrounding JSON structure and delimiters.

---

## 7. CLI Modes & Offline `$0.00` Verification

Run from the repository root inside the isolated `.venv` (Linux: `.venv/bin/python`; Windows PowerShell: `.\.venv\Scripts\python.exe`):

### Offline Checks (Zero Network Calls, `$0.00`)

```powershell
# 1. Python syntax verification across bridge and tests (21 files)
.\.venv\Scripts\python.exe -m py_compile afc_bridge\__init__.py afc_bridge\config.py afc_bridge\models.py afc_bridge\atlas_client.py afc_bridge\gemini_client.py afc_bridge\bridge.py afc_bridge\probe.py afc_bridge\scenarios.py afc_bridge\rubric.py afc_bridge\harness.py tests\__init__.py tests\test_afc_guard_hook.py tests\test_atlas_client.py tests\test_bridge.py tests\test_config.py tests\test_gemini_client.py tests\test_harness.py tests\test_models.py tests\test_probe_cli.py tests\test_rubric.py tests\test_scenarios.py

# 2. Offline unittest suite (zero live API calls: 67 tests in work repo; 56 run + 11 DEV-ONLY hook tests skipped via unittest.skipUnless in final snapshot)
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 3. Redacted .env & guardrail validation
.\.venv\Scripts\python.exe -m afc_bridge.probe --mode check-config

# 4. Offline scenario listing & combined config + suite validation
.\.venv\Scripts\python.exe -m afc_bridge.harness --list-scenarios
.\.venv\Scripts\python.exe -m afc_bridge.harness --validate-suite
```

### Live Runtime CLI Entry Points

- **`python -m afc_bridge.probe`**:
  - `--mode {check-config,smoke,dialogue}` (default `check-config`)
  - `--turns N` (default `2`, for `dialogue`), `--model <id>`, `--prompt <text>`, `--env-file <path>` (default `.env`), `--output <path.json>`
- **`python -m afc_bridge.harness`**:
  - `--list-scenarios`, `--validate-suite` (offline)
  - `--scenarios <path>`, `--scenario <id>` (repeatable), `--dimension <dim>` (repeatable)
  - `--partner-mode {hybrid,scripted-only}` (default `hybrid`)
  - `--model <id>`, `--judge`, `--judge-model <id>`, `--env-file <path>` (default `.env`)
  - `--output-dir <dir>`, `--output-json <path>`, `--output-md <path>` (all written via redacted serializers; `reports/` is gitignored)
