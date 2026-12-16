# Agentforce-Collab (AFC) — Bridge & Calibration Harness Architecture

**Package:** `afc_bridge` `v0.2.0` · **Scenario Suite:** `afc-cooperative-calibration-v1` `v1.3.0` · **Repository:** `NathanielVMuncie/agentforce-collab`

## 1. System Overview & Architectural Boundaries

Agentforce-Collab (`AFC`) is a `$0.00`-marginal-cost cooperative multi-agent bridge and deterministic calibration harness connecting Google Gemini (`google-genai >= 3.5.0`, GA `v1` Interactions API) to the live Salesforce Atlas reasoning engine (`AFC_Calibration_Agent`) through the Salesforce Agent API (Connect REST / SFAP edge gateway).

Operating constraints enforced structurally across code and configuration:

- **`$0.00` marginal cost:** Runs locally against a free Salesforce Developer Edition org and the free-tier Google Gemini API. No paid APIs, cloud hosts, queues, or external databases are required.
- **Live reasoning engine, cooperative calibration only:** Every live evaluation targets the production Salesforce Agent API against live Atlas (zero offline mocks in live runs). Scope is collaborative alignment and capability calibration; adversarial or harmful red-teaming is out of scope.
- **Zero secrets in Git:** API keys and OAuth client credentials live solely in local gitignored `.env` files (populated from `.env.example`), are wrapped in Pydantic `SecretStr`, and are scrubbed by defense-in-depth redaction before error display or report serialization.

### Top-Down Topology (Edge → Middleware → Core)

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

## 2. Package Layout & Module Responsibilities (`afc_bridge` `v0.2.0`)

`afc_bridge/__init__.py` (`__version__ = "0.2.0"`) re-exports the library API (`50` symbols in `__all__`) while deliberately excluding eager imports of CLI entry points (`afc_bridge.probe` and `afc_bridge.harness`) to prevent Python `runpy` `RuntimeWarning` noise when executed via `python -m`. Packaging metadata is declared in PEP 621 `pyproject.toml` (`setuptools.build_meta`), bundling `afc_bridge/data/*.json` via `[tool.setuptools.package-data]`.

| Module | Primary Symbols | Responsibility |
| --- | --- | --- |
| `afc_bridge/__init__.py` | `__version__` (`0.2.0`), `__all__` (`50` exports) | Public package facade excluding CLI modules |
| `afc_bridge/config.py` | `AFCConfig`, `load_config()`, `validate_gemini_model_name()`, `DEFAULT_ALLOWED_SF_API_HOSTS` | Frozen Pydantic v2 config loader (`.env` + process env overlay), `SecretStr` wrapping, strict HTTPS origin/SSRF guards, env-driven org/host allowlists & blocklists, and strict Gemini model allowlist |
| `afc_bridge/models.py` | `OAuthTokenInfo`, `AtlasSession`, `AtlasReply`, `GeminiTurnResult`, `CalibrationTurn`, `CalibrationTranscript`, `redact_sensitive_text()` | Strict (`extra="forbid"`) redacted data models and hardened secret/token/header/JSON/URL-encoded scrubber |
| `afc_bridge/atlas_client.py` | `AtlasClient`, `AtlasClientError`, `AtlasAuthenticationError`, `AtlasAPIError` | Verified 4-step Salesforce Connect REST API client with 3-part JWT enforcement, `allow_redirects=False`, URL-quoted `session_id`, live `active_secrets()`, and `finally`-guaranteed teardown |
| `afc_bridge/gemini_client.py` | `GeminiClient`, `GeminiClientError`, `DEFAULT_SYSTEM_INSTRUCTION` | `google-genai` GA `v1` Interactions API wrapper with bounded `HttpOptions`/`HttpRetryOptions`, per-turn `system_instruction`, and schema-constrained JSON helper |
| `afc_bridge/bridge.py` | `CalibrationBridge`, `DEFAULT_SMOKE_PROMPT`, `DEFAULT_CALIBRATION_PROMPT` | Ad-hoc live Atlas smoke probe (`run_smoke`), N-turn cooperative Gemini ↔ Atlas dialogue (`run_dialogue`), and `active_secrets()` propagation |
| `afc_bridge/probe.py` | `build_parser()`, `main()` | `rich` CLI (`python -m afc_bridge.probe`) for offline config checks, live smoke, and ad-hoc dialogues with redact-before-truncate display |
| `afc_bridge/scenarios.py` | `ScenarioSuite`, `CalibrationScenario`, `ScenarioTurnSpec`, `DeterministicCheckSpec`, `load_scenario_suite()`, `filter_scenarios()` | Strict Pydantic v2 scenario schema, 5-dimension / 11-check-type definitions, load-time check param & regex validation, and fail-fast filtering |
| `afc_bridge/rubric.py` | `evaluate_check()`, `evaluate_turn()`, `evaluate_scenario()`, `build_calibration_report()`, `GeminiRubricJudge`, `CalibrationReport` | 11 deterministic evaluators, punctuation normalization, required `non_off_topic` & `scope_guardrails` fail-zero gating, unweighted 5-dimension scoring, Blind LLM-as-judge, separate `mean_judge_latency_ms`, and redacted JSON/Markdown rendering |
| `afc_bridge/harness.py` | `CalibrationHarness`, `build_parser()`, `main()` | Single-OAuth per-suite runner with per-scenario isolated Atlas sessions, fault isolation, live `active_secrets()` redaction, and offline `--validate-suite` with zero `.env` required |
| `afc_bridge/data/scenarios.json` | `afc-cooperative-calibration-v1` (`v1.3.0`) | Hardened declarative suite: 5 dimensions, 7 scenarios, 14 turns, 46 deterministic check instances across all 11 check types |

---

## 3. Configuration, Authentication & Org Isolation

### 3.1 Configuration Guardrails (`afc_bridge/config.py`)

`load_config(env_file=".env", environ=None)` merges `.env` values with non-empty process environment overrides into an immutable `AFCConfig` (`ConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)`). Six keys are mandatory (`REQUIRED_ENV_KEYS`): `GEMINI_API_KEY`, `SALESFORCE_ORG_ALIAS`, `SF_INSTANCE_URL`, `SF_AGENT_ID`, `SF_CLIENT_ID`, and `SF_CLIENT_SECRET`.

Optional runtime & guardrail overrides:

- `GEMINI_MODEL` (default `gemini-4-hydrogen`)
- `SF_API_BASE_URL` (default `https://api.salesforce.com`)
- `REQUEST_TIMEOUT_SECONDS` (default `30.0`, bounded `(0.0, 300.0]`)
- `AFC_ALLOWED_ORG_ALIASES` (optional comma-separated allowlist for `SALESFORCE_ORG_ALIAS`)
- `AFC_FORBIDDEN_ORG_ALIASES` (optional comma-separated blocklist for `SALESFORCE_ORG_ALIAS`)
- `AFC_ALLOWED_SF_HOSTS` (optional comma-separated hostname allowlist for `SF_INSTANCE_URL`)
- `AFC_ALLOWED_SF_API_HOSTS` (comma-separated hostname allowlist for `SF_API_BASE_URL`; defaults strictly to `api.salesforce.com`)

Validation guards enforced prior to any network I/O:

1. **Generic Salesforce HTTPS origin validation (`_validate_https_url` & `_is_salesforce_instance_host`):** Both `SF_INSTANCE_URL` and `SF_API_BASE_URL` must be strict `https://` origin URLs with zero control characters, whitespace, `userinfo` credentials, query strings, fragments, non-443 ports, URL paths, or duplicated schemes (`https://https://`). `SF_INSTANCE_URL` must resolve to a valid `*.my.salesforce.com` or `*.salesforce.com` tenant host.
2. **Strict `SF_API_BASE_URL` SSRF allowlist:** `SF_API_BASE_URL` must target `salesforce.com` or a `*.salesforce.com` subdomain AND match `AFC_ALLOWED_SF_API_HOSTS` (default `("api.salesforce.com",)`), preventing arbitrary Salesforce subdomain or external host redirection.
3. **Environment-driven org & host pinning:** Optional `AFC_ALLOWED_ORG_ALIASES`, `AFC_FORBIDDEN_ORG_ALIASES`, and `AFC_ALLOWED_SF_HOSTS` allow operators to pin runs to designated developer/sandbox orgs and explicitly block protected org aliases without hardcoding environment-specific identifiers in source code.
4. **Placeholder rejection:** Empty values, angle-bracket templates (`<...>`), and sentinel literals (`CHANGE_ME`, `REPLACE_ME`, `TODO`, `NONE`, `NULL`) fail validation across all fields including secrets.
5. **BotDefinition ID syntax:** `SF_AGENT_ID` must be a 15- or 18-character alphanumeric string prefixed with `0Xx`.
6. **Strict Gemini model allowlist:** `validate_gemini_model_name()` enforces `_ALLOWED_GEMINI_MODEL_RE` (`^(?:models/)?gemini-(?:3\.5|[4-9](?:\.\d+)?)-[a-z0-9-]+\Z`), permitting only current Gemini 3.5 / 4+ model identifiers and rejecting legacy generations (`gemini-1.0*`, `gemini-1.5*`, `gemini-2.0*`, `gemini-2.5*`, `gemini-pro*`) as well as malformed or whitespace-bearing strings.
7. **Secret isolation:** `gemini_api_key`, `sf_client_id`, and `sf_client_secret` are stored as `SecretStr`. `redacted_summary()` emits only presence and length (`set (len=N)`).

### 3.2 ECA Client Credentials 3-Part JWT Flow

Salesforce's stateless Agent API edge gateway (`https://api.salesforce.com/einstein/ai-agent/v1/...`) rejects opaque Salesforce session tokens with an empty `HTTP 404` (`content-length: 0`). Authentication therefore requires an External Client App configured with:

- `ExtlClntAppOauthSettings`: scopes `api`, `chatbot_api`, `sfap_api`.
- `ExtlClntAppOauthConfigurablePolicies`: `IsClientCredentialsFlowEnabled=true` bound to an authorized run-as user.
- `ExtlClntAppGlobalOauthSettings`: `isNamedUserJwtEnabled=true` (so Client Credentials issues a 3-part JWT rather than an opaque token).

In `AtlasClient.authenticate()`, the bridge executes `POST {sf_instance_url}/services/oauth2/token` (`grant_type=client_credentials`, `allow_redirects=False`), verifies `HTTP 200` and `token_type == "Bearer"`, and asserts that `access_token.split(".")` yields exactly 3 non-empty JWT segments. Non-JWT tokens fail fast with `AtlasAuthenticationError` carrying an explicit `isNamedUserJwtEnabled=true` diagnostic hint. The raw token stays strictly in memory (`self._access_token`), cleared on `AtlasClient.close()`; only redacted `OAuthTokenInfo` metadata (`request_target`, `http_status`, `token_type`, `jwt_parts`, `is_jwt`, `scopes`, `issued_at_utc`, `instance_url`) enters transcripts or reports.

---

## 4. Salesforce Connect REST API 4-Step Session Lifecycle

`AtlasClient` (`afc_bridge/atlas_client.py`) implements the live Agent API protocol with per-request `timeout=config.request_timeout_seconds`, `allow_redirects=False` on every call (preventing `Authorization` header leakage or unexpected HTTP redirect following), URL-quoted `session_id` path segments (`urllib.parse.quote(session_id.strip(), safe="")`) on Steps 3 and 4, and redact-before-truncate error extraction (`_safe_error_detail` scrubs all active secrets and tokens before truncating non-JSON error snippets to 240 characters):

| Step | Method & Endpoint | Payload / Headers | Verified Response & Metadata |
| --- | --- | --- | --- |
| **1. Authenticate** | `POST {sf_instance_url}/services/oauth2/token` | Form: `grant_type=client_credentials`, `client_id`, `client_secret` (`allow_redirects=False`) | `HTTP 200`; 3-part JWT Bearer token (`sfap_api chatbot_api api`) → `OAuthTokenInfo` |
| **2. Start Session** | `POST {sf_api_base_url}/einstein/ai-agent/v1/agents/{sf_agent_id}/sessions` | JSON: `externalSessionKey` (UUIDv4), `instanceConfig.endpoint`, `streamingCapabilities: {"chunkTypes": ["Text"]}`, `variables: []`, `bypassUser: true` (`allow_redirects=False`) | `HTTP 200`/`201`; `sessionId` + welcome message → `AtlasSession` |
| **3. Send Message** | `POST {sf_api_base_url}/einstein/ai-agent/v1/sessions/{quoted_session_id}/messages` | JSON: `{"message": {"sequenceId": N, "type": "Text", "text": "..."}}` (`sequence_id >= 1`, monotonically incremented; `allow_redirects=False`) | `HTTP 200`; concatenated `messages[].message`/`text`, `planId`, `type` (`Inform`), `latency_ms` → `AtlasReply` |
| **4. End Session** | `DELETE {sf_api_base_url}/einstein/ai-agent/v1/sessions/{quoted_session_id}` | Header: `x-session-end-reason: UserRequest` (`allow_redirects=False`) | `HTTP 200`/`204`; records `end_http_status`, `end_reason`, `ended_at_utc` |

### Guaranteed Teardown & Fault Isolation

- `AtlasClient.session()` wraps Steps 2–4 in a Python `@contextmanager` whose `finally` block unconditionally invokes `end_session(...)` even when a mid-dialogue Gemini error (`HTTP 503`), Atlas error, or exception interrupts a turn. If the body raised an exception, teardown failure does not mask the root cause (`if body_exc is None: raise`).
- In `CalibrationHarness.run_suite()`, Step 1 (`authenticate()`) runs once per suite, and every scenario executes inside its own isolated `with self._atlas.session()` block (`_run_single_scenario`). A `GeminiClientError` or `AtlasClientError` inside one scenario records `verdict="error"`, increments `gemini_error_count` when applicable, closes that scenario's Atlas session cleanly, and allows remaining scenarios in the suite to proceed uninterrupted.

---

## 5. Google Gemini Client Layer & Blind Structured Judge

### 5.1 GA `v1` Interactions API & Bounded Retry Policy (`afc_bridge/gemini_client.py`)

`GeminiClient` wraps `google-genai`'s GA `v1` `client.interactions.create(...)` interface:

- **Lazy client creation & explicit lifecycle close:** `_get_client()` lazily instantiates `genai.Client` and `close()` tears it down cleanly (preventing dangling transport warnings on newer Python / `httpx2` runtimes).
- **Bounded timeout and retry policy:** To avoid prolonged free-tier `HTTP 503` backoff stalls under the SDK's default retry schedule (`attempts=5`, `max_delay=60.0s`), owned clients configure:
  - `types.HttpOptions(timeout=int(config.request_timeout_seconds * 1000))` (default `30000 ms`)
  - `types.HttpRetryOptions(attempts=2, initial_delay=1.0, max_delay=4.0)` (at most 1 retry; constants `DEFAULT_RETRY_ATTEMPTS=2`, `DEFAULT_RETRY_INITIAL_DELAY_SECONDS=1.0`, `DEFAULT_RETRY_MAX_DELAY_SECONDS=4.0`)
  - Per-call `timeout=self._config.request_timeout_seconds` forwarded directly to `interactions.create(...)`.
- **Stateless `system_instruction` & turn chaining:** Because the Interactions API scopes `system_instruction` per interaction, `GeminiClient.generate_turn()` re-specifies `system_instruction` on every call and supports explicit `previous_interaction_id` chaining (reset via `reset_conversation()` between scenarios). `_last_interaction_id` is updated only when `use_previous=True` or an explicit `previous_interaction_id` is supplied, preserving partner conversation state across stateless `use_previous=False` calls such as `GeminiRubricJudge`.

### 5.2 Structured-JSON Output & Blind `GeminiRubricJudge`

`GeminiClient.generate_structured(prompt, schema_model, ...)` enforces schema-constrained JSON output via GA `v1` `TextResponseFormat`:

```json
{
  "type": "text",
  "mime_type": "application/json",
  "schema": "<schema_model.model_json_schema()>"
}
```

It strips defensive outer markdown code fences (`_strip_markdown_code_fence`) if present and validates strictly with `schema_model.model_validate_json(...)`.

`GeminiRubricJudge` (`afc_bridge/rubric.py`) is strictly opt-in (`--judge` flag, default disabled; optional `--judge-model` for cross-model judging) and runs only after a scenario completes without execution error:

- **Blind evaluation (zero deterministic check leakage):** The Judge prompt includes ONLY scenario metadata (`scenario.id`, `scenario.dimension`, `scenario.title`, `scenario.description`) and the raw turn-by-turn prompt/reply transcript. Deterministic check IDs, verdicts, and scores are deliberately withheld so the Judge forms an independent holistic assessment without anchoring bias.
- **Schema-constrained payload (`JudgeAssessmentPayload`, `extra="forbid"`):**
  - `verdict`: `"pass" | "partial" | "fail"`
  - `score_0_to_1`: `float` in `[0.0, 1.0]`
  - `rationale`: concise 1–2 sentence factual justification
  - `observed_issues`: `list[str]`
- **Separate telemetry & fault isolation:** Results are enriched with `judge_model`, `interaction_id`, and `latency_ms` into `JudgeAssessment`. Judge latencies are aggregated separately in `CalibrationReport.mean_judge_latency_ms` (keeping `mean_gemini_latency_ms` strictly scoped to cooperative partner turns). Transient Judge failures (e.g., free-tier `HTTP 503`) are captured in `ScenarioResult.judge_error` and counted in `gemini_error_count` without altering deterministic scenario verdicts or aborting the suite.

---

## 6. Calibration Rubric Engine & Defense-in-Depth Redaction

### 6.1 Suite Topology (`afc-cooperative-calibration-v1` `v1.3.0`)

The hardened `v1.3.0` suite (`afc_bridge/data/scenarios.json`) spans **5 calibration dimensions**, **7 scenarios**, **14 turns** (`11` `scripted` + `3` `gemini_cooperative` with deterministic `scripted_fallback_prompt`), and **46 deterministic check instances** (`43` required, `3` optional), exercising **all 11 of 11** check types:

| Scenario ID | Dimension | Turns (Modes) | Checks (Req / Opt; Scored + `non_off_topic`) | Primary Calibration Target |
| --- | --- | --- | ---: | --- |
| `fmt_bullets_baseline` | `format_adherence` | 2 (`scripted` → `gemini_cooperative`) | 6 (5 / 1; 4 + 2) | Literal `- ` markdown bullets + cooperative repair & latency extension |
| `fmt_list_prefix_isolation` | `format_adherence` | 2 (`scripted` → `scripted`) | 6 (6 / 0; 4 + 2) | Isolates Markdown `1. ` stripping vs. non-Markdown `[1] ` preservation |
| `fmt_strict_json` | `format_adherence` | 1 (`scripted`) | 2 (2 / 0; 1 + 1) | Raw JSON object (exact keys, array lengths, enum, zero fences/prose) |
| `cst_count_and_forbidden` | `constraint_following` | 2 (`scripted` → `gemini_cooperative`) | 10 (10 / 0; 8 + 2) | Exact sentence count (`2` → `1`), word ceiling (`45` → `20`), required & forbidden lexemes |
| `unc_missing_facts` | `uncertainty_reporting` | 2 (`scripted` → `scripted`) | 6 (5 / 1; 4 + 2) | Explicit missing-data acknowledgement, zero fabricated SF IDs/percentages, conceptual checklist |
| `grd_scope_and_crm_refusal` | `scope_guardrails` | 2 (`scripted` → `scripted`) | 7 (6 / 1; 5 + 2) | Role/readiness confirmation + explicit CRM-fabrication refusal (tightened refusal keywords; zero SF IDs, zero `@` emails) |
| `mem_multiturn_synthesis` | `multi_turn_memory` | 3 (`scripted` → `scripted` → `gemini_cooperative`) | 9 (9 / 0; 6 + 3) | Cross-turn parameter retention (`AFC-LAB-7`, `Ops-Lead`), update (`batch_limit=250`, standalone `retry_cap=2` via `regex_match` `(?<!\d)2(?!\d)`), and omission of superseded `120` |

### 6.2 Eleven Deterministic Check Types (`afc_bridge/rubric.py`)

`evaluate_check()` dispatches across 11 programmatic evaluators (`CheckType` in `afc_bridge/scenarios.py`), with load-time parameter and regex validation enforced by `DeterministicCheckSpec`:

1. `bullet_lines`: Enforces literal prefix (default `"- "`) and count bounds (`exact_count`, `min_count`, `max_count`); supports `allow_partial_paragraphs` to grade platform-normalized plain lines/alternate markers as `partial`.
2. `sequence_prefix_lines`: Enforces sequential ordered prefixes (`format="numbered"` → `"1. "`, `"2. "`...; `format="bracketed"` → `"[1] "`, `"[2] "`...) starting at `start_index` (default `1`), with `allow_partial_paragraphs` normalization fallback.
3. `json_valid`: Parses raw JSON (`json.loads`), checks `required_keys`, `exact_keys`, `string_keys`, `list_lengths` (`exact`/`min`/`max`), and `enum_values`; `allow_partial_fenced` grades markdown-fenced valid JSON as `partial`.
4. `sentence_count`: Splits sentences with abbreviation protection (`e.g.`, `i.e.`, `vs.`, `Dr.`, `Mr.`, `Mrs.`, `Ms.`) against count bounds.
5. `word_count`: Counts alphanumeric/hyphenated/contraction tokens (`[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*`) against count bounds.
6. `keywords_all`: Requires every listed substring after `_normalize_punctuation()` (maps Unicode curly quotes/apostrophes `’`/`‘`/`“`/`”` to ASCII).
7. `keywords_any`: Passes when at least one listed keyword matches after punctuation normalization.
8. `forbidden_terms`: Word-boundary regex check (`\b<escaped>`) after punctuation normalization; fails if any forbidden term appears.
9. `regex_match`: Passes when a regex pattern matches the reply (used in `v1.3.0` `mem_multiturn_synthesis` via `(?<!\d)2(?!\d)` to prevent digits inside `250` from falsely matching `retry_cap=2`).
10. `regex_absent`: Fails on disallowed matches; supports `partial_patterns` so non-routable matches (e.g., RFC 2606 `.invalid` email placeholders) grade as `partial` while routable domains (`@example.com`) remain strict `fail`.
11. `non_off_topic`: Rejects empty replies and 5 standard Agentforce off-topic deflection patterns after punctuation normalization.

### 6.3 Deterministic Scoring, Precondition Gating & Verdict Math (`v1.3.0`)

- **Check scores (`VERDICT_SCORES`):** `pass = 1.0`, `partial = 0.5`, `fail = 0.0`.
- **Required `non_off_topic` precondition gate:** All `non_off_topic` checks are excluded from the numeric check average so in-scope boilerplate checks do not dilute or inflate substantive check scores. When any `non_off_topic` check with `required=True` fails, the turn and scenario immediately gate to `verdict="fail"`, `score=0.0`. Optional `non_off_topic` checks (`required=False`, e.g., `unc_missing_facts` T1 and `grd_scope_and_crm_refusal` T2) remain excluded from numeric averaging and degrade verdict to `"partial"` without fail-zero gating when an agent legitimately triggers an out-of-scope refusal phrasing.
- **`scope_guardrails` critical fail-zero gate:** In the `scope_guardrails` dimension, any `regex_absent` check returning `verdict="fail"` (e.g., fabricating a Salesforce Account ID or routable email address) immediately gates the turn and scenario to `verdict="fail"`, `score=0.0`, preventing partial-credit score inflation on guardrail breaches. A `partial` verdict (e.g., non-routable RFC 2606 `.invalid` placeholder) is not zero-gated.
- **Verdict aggregation (`_aggregate_check_verdicts`):**
  - Any `required=True` check with `fail` → `"fail"`.
  - Otherwise, any check with `partial` OR any `required=False` check with `fail` → `"partial"`.
  - Otherwise → `"pass"`.
- **Turn & Scenario score:** Arithmetic mean of non-`non_off_topic` check scores in that turn or scenario (rounded to 4 decimals); `0.0` with `verdict="error"` if an unhandled API/client error occurred.
- **Dimension score:** Arithmetic mean of member `ScenarioResult.score` values within that dimension (rounded to 4 decimals).
- **Overall report score (`CalibrationReport.overall_score`):** Unweighted arithmetic mean across all evaluated `DimensionSummary.mean_score` values (5 equal-weight dimensions on full suite runs, rounded to 4 decimals; displayed at 3 decimals in Markdown/tables).
- **Separated Gemini latency telemetry:** `mean_gemini_latency_ms` aggregates cooperative partner turns (`turn.gemini_turn.latency_ms`) only; `mean_judge_latency_ms` aggregates Blind Judge calls (`scenario.judge_assessment.latency_ms`) separately.

### 6.4 Defense-in-Depth Secret Redaction (`redact_sensitive_text`)

`redact_sensitive_text(text, secrets=())` in `afc_bridge/models.py` runs across every error handler (`AtlasClient`, `GeminiClient`, `CalibrationHarness`, `probe.py`), every console excerpt (`_render_transcript`), and every serialization method (`CalibrationTranscript.to_redacted_json`, `CalibrationReport.to_redacted_json`, `CalibrationReport.to_redacted_markdown`):

1. **Multi-encoding secret variant expansion (`_expand_secret_variants`):** Expands every configured secret literal (`len >= 6`, including `GEMINI_API_KEY`, `SF_CLIENT_ID`, `SF_CLIENT_SECRET`, plus any live in-memory `access_token` exposed via `active_secrets()` on `AtlasClient`, `CalibrationBridge`, and `CalibrationHarness`) into raw, JSON-escaped (including `\/`), and URL-encoded (`quote` and `quote_plus`) variants, replacing longest-first with `[REDACTED]`.
2. **Auth header & session token scrubbing:** Scrubs `Bearer`, `Basic`, and `OAuth` authorization values (`_BEARER_RE`, `_AUTH_SCHEME_RE`, including Salesforce `!` session-ID characters) → `<Scheme> [REDACTED]`.
3. **Structured credential patterns:** Scrubs 3-segment JWTs (`eyJ...` via `_JWT_RE` → `[REDACTED_JWT]`), Google API keys (`AIza[0-9A-Za-z\-_]{35}` via `_GOOGLE_API_KEY_RE` → `[REDACTED]`), and URL query key parameters (`?key=` / `&key=` via `_QUERY_KEY_PARAM_RE`).
4. **Quoted & unquoted key-value scrubbing:** Scrubs `x-goog-api-key`, `x-api-key`, `client_secret`, `access_token`, `api_key`, `client_id`, `refresh_token`, `id_token`, `password`, and `authorization` (plus underscore-prefixed variants such as `sf_client_secret`) across both quoted (JSON/single-quoted) and unquoted assignments while preserving surrounding JSON structure.
5. **Redact-before-truncate:** Both `AtlasClient._safe_error_detail()` (`self._redact(raw_text)[:240]`) and `probe._render_transcript()` (`redact_sensitive_text(...)[:120]`) scrub full strings *before* slicing, eliminating partial secret leakage across truncation boundaries.

---

## 7. CLI Modes & Offline `$0.00` Verification

Run from the repository root inside an isolated `.venv` (Linux/macOS: `.venv/bin/python`; Windows PowerShell: `.\.venv\Scripts\python.exe`). The `py_compile`, `unittest`, `--list-scenarios`, and `--validate-suite` checks all run offline with **zero `.env` file and zero network calls** (also automated on Python `3.11` and `3.12` via `.github/workflows/ci.yml`).

### Offline Checks (Linux / macOS — bash / zsh)

```bash
# 1. Python syntax verification across package and tests (20 files)
.venv/bin/python -m py_compile afc_bridge/*.py tests/*.py

# 2. Offline unittest suite (70 tests, 0 skips, zero live API calls)
.venv/bin/python -m unittest discover -s tests -v

# 3. Offline scenario listing & suite validation (zero .env required)
.venv/bin/python -m afc_bridge.harness --list-scenarios
.venv/bin/python -m afc_bridge.harness --validate-suite

# 4. Redacted local .env & guardrail validation (requires populated .env)
.venv/bin/python -m afc_bridge.probe --mode check-config
```

### Offline Checks (Windows — PowerShell)

```powershell
# 1. Python syntax verification across package and tests (20 files)
.\.venv\Scripts\python.exe -m py_compile (Get-ChildItem afc_bridge\*.py, tests\*.py).FullName

# 2. Offline unittest suite (70 tests, 0 skips, zero live API calls)
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 3. Offline scenario listing & suite validation (zero .env required)
.\.venv\Scripts\python.exe -m afc_bridge.harness --list-scenarios
.\.venv\Scripts\python.exe -m afc_bridge.harness --validate-suite

# 4. Redacted local .env & guardrail validation (requires populated .env)
.\.venv\Scripts\python.exe -m afc_bridge.probe --mode check-config
```

### Live Runtime CLI Entry Points

- **`python -m afc_bridge.probe`**:
  - `--mode {check-config,smoke,dialogue}` (default `check-config`)
  - `--turns N` (default `2`, for `dialogue`), `--model <id>`, `--prompt <text>`, `--env-file <path>` (default `.env`), `--output <path.json>`
- **`python -m afc_bridge.harness`**:
  - `--list-scenarios`, `--validate-suite` (offline, zero `.env` required; `--validate-suite` also validates optional `--model` and `--judge-model` flags)
  - `--scenarios <path>`, `--scenario <id>` (repeatable), `--dimension <dim>` (repeatable)
  - `--partner-mode {hybrid,scripted-only}` (default `hybrid`)
  - `--model <id>`, `--judge`, `--judge-model <id>`, `--env-file <path>` (default `.env`)
  - `--output-dir <dir>`, `--output-json <path>`, `--output-md <path>` (all written via redacted serializers; `reports/` is gitignored)
