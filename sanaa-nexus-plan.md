# Sanaa Nexus — Build Plan

## Top-Level Overview

Build "Sanaa Nexus", an autonomous multi-agent creative orchestration pipeline in Python.
The system exposes a Flask REST API, uses Pydantic v2 for strict contract enforcement, integrates
with IBM watsonx.ai and Safaricom M-Pesa APIs, and degrades gracefully into a deterministic
mock/fail-forward mode when live credentials are absent.

All target files live inside the current workspace root (`c:\Users\jeffm\Desktop\sanaa-nexus`).
The virtual environment already contains all required packages:
Flask 3.1.x, Pydantic 2.x, python-dotenv 1.x, requests 2.x.

**Scope**: 6 files — `.env.development`, `config/settings.py`, `core/__init__.py`,
`core/models.py`, `core/mpesa.py`, `core/orchestrator.py`, `run.py`.

**Key design constraints**:
- `OFFLINE_MOCK_MODE` activates automatically when `IBM_CLOUD_API_KEY == "pending_api_key"`.
- Pydantic v2 strict models; `validate_flow` guards against duplicate `node_id` values.
- M-Pesa client wraps live requests in a five-clause try/except; mock bypasses all I/O.
- Orchestrator strips markdown fences before JSON parsing.
- Flask routes: `POST /api/orchestrate` and `POST /api/payment/callback`.

---

## Sub-Tasks

---

### Sub-Task 1 — Environment & Configuration Layer

**Intent**
Populate `.env.development` with the baseline credential template and build the
`config/settings.py` class-based loader so every other module can import a single
`Settings` object with a resolved `OFFLINE_MOCK_MODE` flag.

**Expected Outcomes**
- `.env.development` contains the four required keys.
- `Settings` loads vars from `.env.development` via `python-dotenv` (try/except guarded).
- `Settings.validate()` classmethod sets `OFFLINE_MOCK_MODE = True` and prints a structured
  warning when `IBM_CLOUD_API_KEY == "pending_api_key"`, without raising or exiting.
- Fallback defaults exist for `FLASK_ENV`, `FLASK_HOST`, `FLASK_PORT`.

**Todo List**
1. Write `.env.development` with keys: `IBM_CLOUD_API_KEY`, `IBM_WATSONX_PROJECT_ID`,
   `IBM_WATSONX_URL`, `ENVIRONMENT`.
2. Create `config/` directory stub `config/__init__.py` (empty, makes it a package).
3. Write `config/settings.py`:
   - Top-level `try/except` import of `load_dotenv` from `dotenv`; silently skip if missing.
   - Call `load_dotenv(".env.development")` at module load time.
   - `Settings` class with class-level attributes sourced from `os.getenv`.
   - `@classmethod validate(cls)` — checks `IBM_CLOUD_API_KEY`, sets `OFFLINE_MOCK_MODE`.

**Relevant Context**
- venv has `python-dotenv 1.2.2` installed.
- Other modules will do `from config.settings import Settings`.

**Status**: [ ] pending

---

### Sub-Task 2 — Pydantic Contract Models

**Intent**
Define the strict data layer that all agents and API routes share, preventing malformed
creative briefs from propagating through the pipeline.

**Expected Outcomes**
- `core/__init__.py` created (empty package marker).
- `AssetRequirement`, `NarrativeNode`, `CreativeBlueprint` Pydantic v2 models exist in
  `core/models.py`.
- `asset_type` restricted to `Literal["audio_cue", "visual_render", "ui_element", "script_block"]`.
- `CreativeBlueprint.validate_flow()` raises `ValueError` on duplicate `node_id` entries.

**Todo List**
1. Write `core/__init__.py` (empty file — package marker only).
2. Write `core/models.py`:
   - Import `Optional`, `List`, `Literal` from `typing`; `BaseModel`, `model_validator` from `pydantic`.
   - Define `AssetRequirement` with fields `asset_type`, `description`, `temporal_marker`.
   - Define `NarrativeNode` with fields `node_id`, `theme`, `content`, `assets`.
   - Define `CreativeBlueprint` with fields `project_title`, `target_audience`, `narrative_nodes`.
   - Add `validate_flow` as a `@model_validator(mode="after")` method that scans `narrative_nodes`
     for duplicate `node_id` strings and raises `ValueError` if any are found.

**Relevant Context**
- venv has `pydantic 2.13.4` — use v2 API (`model_validator`, not `@validator`).
- Downstream: `orchestrator.py` constructs `CreativeBlueprint` instances; `run.py` calls
  `.model_dump()` for JSON serialisation.

**Status**: [ ] pending

---

### Sub-Task 3 — M-Pesa Payment Client

**Intent**
Provide an `MpesaClient` that abstracts the Safaricom STK-push lifecycle, degrading
cleanly to deterministic mock returns in offline mode and isolating all network I/O
in a fault-tolerant try/except wrapper.

**Expected Outcomes**
- `MpesaClient.__init__` reads `Settings` and sets `self.mock_mode`.
- `get_access_token()` returns `{"token": "mock_access_token_dev"}` when mocked;
  otherwise makes a live OAuth GET with a five-clause try/except returning a failure dict
  on any error.
- `initiate_stk_push()` returns a realistic deterministic mock dict when mocked;
  otherwise makes a live POST with the same error-isolation pattern.

**Todo List**
1. Write `core/mpesa.py`:
   - Import `requests`, `base64`, `datetime`, `logging`, and `Settings`.
   - Define `MpesaClient` class.
   - `__init__`: pull credentials from `Settings`; set `self.mock_mode`.
   - `get_access_token(self) -> dict`: mock branch → return fake token dict;
     live branch → `requests.get(...)` inside 5-clause try/except
     (`requests.exceptions.Timeout`, `requests.exceptions.ConnectionError`,
     `requests.exceptions.HTTPError`, `requests.exceptions.RequestException`,
     bare `Exception`) each returning a structured failure dict.
   - `initiate_stk_push(self, phone: str, amount: int, account_ref: str) -> dict`:
     mock branch → return deterministic success dict; live branch → `requests.post(...)`
     inside the same 5-clause pattern.

**Relevant Context**
- `config/settings.py` must be complete before this file is written (dependency on `Settings`).
- Module-level `logger = logging.getLogger(__name__)` for structured log output.

**Status**: [ ] pending

---

### Sub-Task 4 — Multi-Agent Creative Orchestrator

**Intent**
Implement the central routing engine that either calls watsonx.ai to process a raw brief
or short-circuits with a fully-validated Kenyan Fintech Ad Campaign mock blueprint in
offline mode.

**Expected Outcomes**
- `CreativeOrchestrator.process_brief(raw_brief)` returns a `dict` (`.model_dump()` output).
- In mock mode, constructs a `CreativeBlueprint` with exactly 4 narrative nodes, each with
  multiple assets spanning `audio_cue`, `visual_render`, `ui_element`, and `script_block` types.
- In live mode, calls watsonx.ai, strips markdown fences from the response, parses JSON, and
  validates through `CreativeBlueprint`.
- Handles JSON parse errors and Pydantic validation errors distinctly, returning a structured
  error dict rather than raising.

**Todo List**
1. Write `core/orchestrator.py`:
   - Import `re`, `json`, `logging`, `requests`, `Settings`, `CreativeBlueprint`,
     `NarrativeNode`, `AssetRequirement`.
   - Module-level `logger = logging.getLogger(__name__)`.
   - `CreativeOrchestrator` class with `__init__` setting `self.mock_mode`, `self.api_key`,
     `self.project_id`, `self.watsonx_url`.
   - `_strip_fences(self, text: str) -> str` helper — regex to remove ```json ... ``` wrappers.
   - `_build_mock_blueprint(self) -> CreativeBlueprint` — constructs the 4-node Kenyan
     Fintech Ad Campaign blueprint with rich asset lists.
   - `process_brief(self, raw_brief: str) -> dict` — mock branch calls `_build_mock_blueprint()`
     and returns `.model_dump()`; live branch calls watsonx.ai, strips fences, parses, validates,
     and returns `.model_dump()`, with granular except clauses.

**Relevant Context**
- `core/models.py` and `config/settings.py` must be complete first.
- The mock blueprint must pass `validate_flow` (no duplicate `node_id`).
- `node_id` values should be deterministic strings like `"node_001"` through `"node_004"`.

**Status**: [ ] pending

---

### Sub-Task 5 — Flask Application Entry Point

**Intent**
Wire all components into a runnable Flask microservice with the two required API endpoints
and dynamic server configuration.

**Expected Outcomes**
- `POST /api/orchestrate` accepts `{"brief": "..."}`, delegates to `CreativeOrchestrator`,
  and returns the model dict as JSON with HTTP 200; returns HTTP 400 on missing brief;
  returns HTTP 500 with error message on orchestration failure.
- `POST /api/payment/callback` accepts arbitrary JSON, logs the full payload, returns HTTP 200.
- Flask runs with host/port pulled from `Settings.FLASK_HOST` / `Settings.FLASK_PORT`.
- `Settings.validate()` is called at startup before `app.run()`.

**Todo List**
1. Write `run.py`:
   - Imports: `Flask`, `request`, `jsonify` from `flask`; `logging`; `Settings` from
     `config.settings`; `CreativeOrchestrator` from `core.orchestrator`.
   - Configure `logging.basicConfig(level=logging.INFO, ...)`.
   - Instantiate `app = Flask(__name__)` and `orchestrator = CreativeOrchestrator()`.
   - Define `POST /api/orchestrate` route with request parsing, orchestrator delegation,
     and tiered error responses.
   - Define `POST /api/payment/callback` route with payload logging and 200 acknowledgement.
   - `if __name__ == "__main__":` block calling `Settings.validate()` then `app.run(...)`.

**Relevant Context**
- All core modules must be complete before this file is written.
- Use `app.logger` for route-level logging and module `logger` for orchestration logs.
- `orchestrator.process_brief()` returns a dict; wrap in `jsonify()` directly.

**Status**: [ ] pending

---

### Sub-Task 6 — requirements.txt

**Intent**
Capture the exact package versions present in the venv so the project is reproducible.

**Expected Outcomes**
- `requirements.txt` at the workspace root lists Flask, pydantic, python-dotenv, requests
  at their venv-pinned versions.

**Todo List**
1. Write `requirements.txt` with the four core packages pinned to venv versions:
   - `Flask==3.1.3`
   - `pydantic==2.13.4`
   - `python-dotenv==1.2.2`
   - `requests==2.34.2`

**Status**: [ ] pending

---

## Implementation Order

Sub-tasks must be implemented in order due to import dependencies:

1 → 2 → 3 → 4 → 5 → 6

`settings.py` is the foundation; models, mpesa, and orchestrator each depend on it.
`run.py` depends on everything.
