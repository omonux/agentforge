# OMONUX CYBER v2 — Ecosystem Comparison & Implementation Report

Date: 2027-01-01
Branch: `feat/omonux-cyber-v2` (based on `feat/omonux-cyber` @ `0c77181`; not merged, not deployed)
Scope: OMONUX CYBER only. No other AgentForge department, trading/billing functionality or external system was modified.

---

## 1. Verification method and evidence boundaries

| Component | How it was verified | Evidence quality |
|---|---|---|
| **CyberNeurova** | Installed `cyberneurova-cli@0.25.0` package metadata, `--help` output for all subcommands, bundled `dist/main.mjs` string inspection, installed package layout, README. No user credentials/sessions under `~/.cyberneurova` were read. | Verified features from distribution/help; source is a minified single-file ESM bundle, so internal implementation details are only observable at behavior/string level. |
| **Strix** | Installed `/home/kali/.strix/bin/strix --help`, public GitHub repository `usestrix/strix` README and Python source tree (cloned read-only to `/tmp/opencode/research/strix` for analysis). | Verified from source and CLI help. Config wrapper credentials were not inspected or reproduced. |
| **Atex** | Public GitHub repository `RHSecurityCompliance/atex` README and source tree (cloned read-only to `/tmp/opencode/research/atex`). No local Atex installation/project was found on this host. | Verified from public source. Note: this is the Ad-hoc Test EXecution framework, not an AI cybersecurity agent. |
| **OMONUX CYBER** | Existing codebase at `backend/app/cyber_*.py`, routes, tests, frontend workspace; improvements verified by automated tests and frontend production build. | Verified by code inspection, 556 backend tests and web build. |

No web search engine was usable in this environment (payment/anti-bot restrictions), so no unverified marketing claims were used. Facts below come from local packages and public source repositories.

---

## 2. What each system actually is

### 2.1 Atex (RHSecurityCompliance/atex)
- **Purpose:** Python framework for configurable test execution ("Ad-hoc Test EXecution"), designed for the FMF/TMT test ecosystem.
- **Architecture:** Small abstract APIs with pluggable implementations:
  - **Provisioner** — obtains test systems (local, podman, libvirt, Testing Farm, etc.).
  - **Executor** — prepares and runs individual tests on a system.
  - **Aggregator** — collects test artifacts/results (JSONL, compressed formats, ReportPortal, third-party upload).
  - **Orchestrator** — schedules a pool of systems and tests concurrently, with non-blocking `serve_once()` for embedding.
- **Strengths:** Clean separation of responsibilities; parallel provisioning; incremental result ingestion; not tied to one ecosystem; simple Python composition; thread-safe aggregator contract.
- **Weaknesses / gaps for cybersecurity:** Not an AI agent, not a vulnerability scanner, no built-in security rules, no finding triage, no AI provider layer, no defensive threat modeling. Active provisioning/SSH/VM features are outside OMONUX CYBER's local-only safety boundary.
- **Relevant lesson:** Orchestration, execution and aggregation should remain separable, and each run should emit explicit coverage/results records.

### 2.2 Strix (`usestrix/strix`)
- **Purpose:** Open-source AI penetration-testing tool ("Autonomous AI hackers that find and fix your app's vulnerabilities").
- **Distribution/license:** Python project, Apache-2.0; installed locally as a standalone binary.
- **Verified architecture/capabilities:**
  - Multi-agent graph with agent creation/messaging/wait/finish tools (`strix/tools/agents_graph`), sandboxed agents (`SandboxAgent`) and Docker runtime backends.
  - Offensive toolkit: browser tool, Caido HTTP interception proxy, shell, Python exploit/PoC runtime, web search, apply_patch, view_image, MCP client integration.
  - Security workflow tools: threat model, notes, todos, coverage recording, vulnerability/dependency reports, finish scan, skills as markdown documents, scope/URL safety helpers, action approvals.
  - Reporting: structured vulnerability reports, dedupe module, coverage module, SARIF writer (`strix/report/sarif.py`), usage/pricing tracking.
  - CLI: targets (URL/repo/local path/OpenAPI/Postman), multi-target lists, scan modes (`quick`, `standard`, `deep`), scope modes (`auto`, `diff`, `full`), instruction files, MCP config, budget/turn limits, non-interactive headless mode, fail-on severity, local web viewer, managed cloud CLI, ChatGPT OAuth login.
- **Strengths:** Deep security-specific multi-agent workflow, strong reporting/coverage/dedupe, CI integration, local viewer, plugin/skills extensibility, authorized-scope UX.
- **Weaknesses / risks:** Offensive active testing requires explicit authorization and sandboxing; large attack surface; API-key/cloud dependency; not a passive local source/config reviewer first; integrating its runtime would conflict with OMONUX CYBER's local-only safety policy.
- **Relevant lessons adopted:** structured finding lifecycle, dedupe/coverage records, SARIF export, portable skill documents and multi-agent coordination concepts — without importing active offensive tooling.

### 2.3 CyberNeurova (`cyberneurova-cli@0.25.0`)
- **Purpose verified:** General terminal AI **coding agent** ("The CyberNeurova terminal AI coding agent"), not a dedicated security scanner.
- **Distribution/license:** MIT, Node >= 22.19, single bundled/minified `dist/main.mjs` (~4.6 MB) plus `dist-web` assets; optional native deps (node-pty, koffi), commander, zod, smol-toml, internal `@cyberneurova/*` packages (sdk, server, vis-server, vis-web, web, oauth, telemetry per package metadata).
- **Verified features:**
  - Interactive TUI, one-shot prompt mode with text/stream-json output, session resume/continue, session ZIP export.
  - Permission modes (`--yolo`, `--auto`, plan mode), model aliases, configurable compatible providers, provider add/remove/list/catalog, OAuth/API-key login.
  - Built-in coder/explore/plan subagents, skills directory loading, lifecycle hooks, MCP server configuration (`/mcp-config`), memory/compaction concepts, plan review/revise workflow.
  - Local REST + WebSocket + web UI server (`cyberneurova server run|ps|kill`), web UI launcher, visualizer (`vis`), ACP stdio server (`acp`), export command, doctor, upgrade, bug/support commands.
  - Video input and web fetch/search capabilities exposed as tools/context.
- **Security scanner findings:** No built-in nmap/nuclei/semgrep/trivy/SQLMap scanner orchestration or vulnerability/CVE engine was found in help or bundled strings. Security work is indirect via shell, MCP servers, web tools and user-defined skills. Some config/code-edit safety and approval flows exist, but no dedicated defensive analysis ruleset or findings lifecycle.
- **Strengths:** Strong agent UX (TUI, sessions, subagents, plan mode, MCP, hooks, skills), broad provider support, web/desktop access, ACP interoperability, local server/WebSocket architecture, session export.
- **Weaknesses relevant to security:** General coding agent rather than security platform; bundled minified distribution is not a stable embeddable API; embedded shell/subagent autonomy is risky to reuse in a defensive backend; provider/OAuth/telemetry integration adds Node runtime and credential-handling surface; no built-in security posture/finding triage/reporting pipeline.
- **Reuse decision:** **Adopt concepts only.** No bundle code copied or executed; no `~/.cyberneurova` data read; no external agent process spawned. Adopted ideas: provider registry UX, agent exchange/skill documents, session/report export surface.

### 2.4 OMONUX CYBER (before v2 and after v2)
- **Purpose:** Defensive cybersecurity workspace inside AgentForge; independent department with its own persistence, provider layer, deterministic local analysis engines, report history, reused CyberLab tool registry and evidence-gated target registry.
- **Before v2 (from commit `0c77181`):** 8 deterministic engines (code/config/dependency/incident/threat-intel/architecture/monitoring/lab), task + report + execution history, independent OpenAI-compatible provider layer with encrypted keys, 9 intents, basic task pipeline and chat, reused CyberLab tools/targets, 2 frontend workspace features (command/tasks/reports/tools/labs/providers/targets), 547 passing tests.
- **After v2 (this branch):** Adds deterministic multi-agent playbooks, agent transcript persistence, coverage tracking, declarative rule packs, cross-report finding lifecycle/triage, risk scoring/dedupe, SARIF/JSON/skill exports, offline CLI, sanitized model planning, non-invasive interoperability manifest and frontend tabs for Findings/Playbooks.

---

## 3. Comparison matrix

| Dimension | Atex | Strix | CyberNeurova | OMONUX CYBER v2 |
|---|---|---|---|---|
| Primary category | Test execution orchestration framework | AI offensive security / pentest platform | Terminal AI coding agent | Defensive cybersecurity workspace |
| AI intelligence | None built in | LLM-driven multi-agent pentest graph | LLM coding agent with subagents/plan mode | Deterministic engines first + optional OpenAI-compatible planning/synthesis; model plan sanitized to local tool allowlist |
| Multi-agent coordination | Provisioner/Executor/Aggregator/Orchestrator abstractions (not AI agents) | Agent graph with messaging, wait, stop, shared discoveries | coder/explore/plan subagents | 11 deterministic specialist roles across 10 playbooks; persisted agent transcript; composite review playbook |
| CLI | Python-based CLI helpers (fmf/reportportal/testingfarm) and library API | Rich CLI: targets, scan modes, diff scope, budgets, headless, fail-on, viewer, cloud | Rich CLI: TUI, prompt mode, session resume/export, server, web, vis, ACP, doctor | New offline `python -m app.cyber_cli` (analyze/playbooks/rules/export, formats, fail-on) |
| Tools / scanning | Test executors; no security rules | Browser, Caido proxy, shell, exploit runtime, web search, MCP, skills | Shell, file edit/read/write, search/fetch, subagents, MCP | 23 local regex/defensive rules (14 core + 9 extended) + extensible custom rule packs; reused CyberLab inventory (not executed from chat); no active scanning |
| Security analysis depth | None | Broad OWASP/DAST/SAST-style active testing with validation | Indirect via tools/skills/MCP | Bounded local static/config/dependency/incident/threat-intel/architecture/monitoring/lab analysis; honest limitation notes |
| Reporting | Artifact aggregation/upload | Vulnerability reports, coverage, dedupe, SARIF, viewer | Session export ZIP, text/stream-json | Markdown reports with coverage + agent transcript; JSON, SARIF 2.1.0 and portable SKILL.md exports |
| Finding lifecycle | Test results only | Report create/update/delete, coverage, dedupe | None dedicated | Cross-report fingerprints, occurrence counts, triage statuses (`new/triaged/accepted/false_positive/risk_accepted/fixed`), notes, risk scores |
| Persistence | Framework-dependent (artifacts/JSONL) | Run files, notes, todos, coverage on disk | Sessions, local server, OAuth config | Dedicated `cyber_*` tables: conversations, messages, tasks, steps, reports, executions, findings, agent events, providers, settings |
| Safety model | Not a security boundary | Scope rules, approvals, sandbox, URL safety; active testing by design | Permission modes (`--yolo`/`--auto`), approvals; autonomous shell by design | Local analysis only from chat/API; deterministic gates; no shell/network in analysis engines; active CyberLab tooling remains behind authorized-target evidence gate |
| Extensibility | Pluggable Python implementations | Skills, MCP, custom tools, cloud | Skills dir, MCP, hooks, custom providers | Built-in + validated custom JSON rule packs; playbooks/agents registry; declarative tool manifest for external wrappers; no arbitrary code plugins |
| UI / API | Library/CLI | Local web viewer + cloud | TUI, web UI, REST + WebSocket + ACP | Authenticated FastAPI `/api/v1/cyber` routes + React OMONUX Cyber workspace tabs (Command, Tasks, Reports, Findings, Playbooks, Tools, Labs, Providers, Targets) |
| Independent from AgentForge trading | N/A | N/A | N/A | Yes — own provider table/keys, own tables/routes/UI; no trading/billing changes |
| Dependency footprint | Python + optional infra provisioners | Python + Docker + browser/proxy tooling | Node >= 22 + native node-pty/koffi + bundled app | Zero new dependencies; existing FastAPI/SQLite/Postgres + React |

### Missing capabilities after v2 (explicitly acknowledged)
- No compiler-grade taint/data-flow SAST engine or full dependency CVE resolution (recommend `pip-audit`/`npm audit`/Semgrep in CI as separate authorized steps; analysis describes manifests only).
- No active external scanning, exploit validation or arbitrary-target execution from OMONUX CYBER (intentional safety boundary).
- No distributed worker queue / horizontal orchestration for large jobs yet (current playbooks run synchronously in-process; Atex-style provisioner/worker separation remains a future design option if local lab execution is later approved).
- No code-editing/auto-fix loop (unlike Strix/CyberNeurova); remediation is guidance only.
- Custom rule pack ReDoS protection uses bounded pattern length/rule count and rejects backreferences/nested quantifiers; it is a practical heuristic, not a formal regex-safety proof.
- Model synthesis quality depends on configured provider; deterministic engine output remains authoritative.

---

## 4. Implemented improvements (OMONUX CYBER v2)

### 4.1 New modules (original implementation, no vendored code)
- **`backend/app/cyber_playbooks.py`**
  - 11 specialist roles: `coordinator`, `static_analyst`, `config_analyst`, `dependency_analyst`, `incident_analyst`, `threat_analyst`, `architecture_analyst`, `detection_engineer`, `lab_mentor`, `quality_reviewer`, `report_writer`.
  - 10 playbooks: `general-guidance`, `code-security-review`, `configuration-hardening`, `supply-chain-review`, `incident-triage`, `threat-intel-review`, `architecture-review`, `monitoring-design`, `controlled-lab`, `comprehensive-local-review` (composite code+config+dependency campaign).
  - Execution produces structured agent events, prioritized/deduplicated findings, coverage (`stages_planned/completed/failed`, input size, engines, rules evaluated, findings raw/reported/deduplicated, limitations) and deterministic plan/steps.
  - All stages invoke existing pure local analysis functions; no shell, network or model call in this module.
- **`backend/app/cyber_triage.py`**
  - Stable finding fingerprint (intent + rule id + normalized title + line-number-insensitive location), dedupe keeping highest priority copy and counting occurrences.
  - Deterministic risk score (severity base + confidence bonus, capped 0–100) and severity sorting.
  - SARIF 2.1.0 generator (`findings_to_sarif`, `report_to_sarif`) with rule metadata, OWASP/CWE tags, partial fingerprints and physical line locations.
  - Export envelope generator for Markdown, JSON (`omonux-cyber-report/2.0`) and SARIF.
- **`backend/app/cyber_rulepacks.py`**
  - Built-in extended defensive pack `omonux-extended-defensive` with 9 new rules: weak token randomness, path traversal open, unverified JWT, SSRF f-string URL, template string rendering, auth-via-assert, hardcoded basic auth, raw SQL string, insecure tempfile.
  - Custom JSON packs loaded from `CYBER_RULEPACK_DIR`; strict validation (IDs prefixed `pack-`, severity/confidence allowlists, pattern length <= 220, nesting/backreference rejection, max rules per pack/total), no code execution. Invalid rules are reported, not silently accepted.
- **`backend/app/cyber_cli.py`**
  - Offline CLI: `analyze <intent|alias> [file] [--playbook] [--format markdown|json|sarif] [--fail-on critical|high|medium|low|info] [--output]`; `playbooks`; `rules`; `export <report.json> --format markdown|json|sarif|skill`; `--version`.
  - Does not import the DB/web app/provider layer; reads file or stdin; exit code 2 when fail-on threshold reached for CI use.
- **`backend/app/cyber_interop.py`**
  - Verified reuse evaluation data for CyberNeurova/Strix/Atex, portable SKILL.md report export (agent exchange document), declarative local-CLI tool manifest (no network), read-only presence check via `shutil.which` only. Never launches external processes or reads credential directories.

### 4.2 Existing module upgrades
- **`cyber_analysis.py`**: `scan_code` now loads built-in + custom extra rules dynamically, reports `rules_evaluated` and pack metadata; `build_report` renders Coverage, Agent transcript, risk score/fingerprint, specialist agents and playbook id while preserving Markdown structure and limitations.
- **`cyber_store.py`**: additive tables only — `cyber_findings` (unique fingerprint, triage status/note, occurrences, evidence/remediation, source intent, first/last report) and `cyber_agent_events` (task transcript); functions for report→finding registration/dedupe, filtered listing, triage update, summary stats and event persistence. Existing tables untouched.
- **`cyber_service.py`**: `run_task` executes playbooks, persists agent events, registers findings, includes coverage/playbook metadata, and keeps audit logging; chat accepts explicit playbook id; status exposes findings/playbooks/agent counts; adds service functions for playbooks, rulepacks, findings, triage, exports and interop. Model planning now saved as `model_guidance` and never replaces deterministic steps/tools.
- **`cyber_ai.py`**: `sanitize_plan` strips unknown/unsafe model-proposed tools and steps tools to an allowlist, records `dropped_tools`, marks steps advisory. Existing provider resolution/retry/encryption behavior unchanged.
- **`cyber_api.py`**: added routes (all under existing authenticated `/api/v1/cyber` router + CSRF middleware):
  - `GET /playbooks`, `GET /rulepacks`, `GET /interop`
  - `GET /findings`, `GET /findings/{id}`, `PATCH /findings/{id}`
  - `GET /reports/{id}/export?format=markdown|json|sarif|skill`
  - `POST /tasks` and `POST /chat` accept optional `playbook_id`; `GET /tasks/{id}` includes `agent_events`.
- **Frontend (`apps/web/src/OmonuxCyber.tsx`, `omonux-cyber.css`)**:
  - New **Findings** tab: lifecycle list with status filter, detail view, triage note and status actions (triaged/accepted/false_positive/risk_accepted/fixed/reopen), linked report.
  - New **Playbooks** tab: playbook/agent/stage catalog, “Use this playbook” selector, verified CyberNeurova/Strix/Atex reuse-evaluation cards, agent exchange/offline CLI panel.
  - Compose box has optional playbook selector; Reports have MD/JSON/SARIF/Skill export buttons; KPI strip shows open findings count; refresh reloads all new data.

### 4.3 Reuse evaluation summary (no external component code added)
| Component | Decision | Dependencies added | Safety impact |
|---|---|---|---|
| CyberNeurova CLI 0.25.0 | Concepts only: provider registry UX, skill/report exchange document, export surface | None | Avoids Node runtime, embedded autonomous shell agent, OAuth/telemetry/credential surface, and brittle import of minified bundle |
| Strix | Concepts only: finding lifecycle/dedupe/coverage, SARIF, skills exchange | None | Avoids offensive runtime, browser/proxy/exploit sandbox and Docker orchestration not needed for local defensive analysis |
| Atex | Reference only: separation of orchestration/execution/aggregation, explicit run records | None | Avoids active provisioning/SSH/VM execution outside local-only boundary |

No code or config was copied from these projects; all new code is original to OMONUX CYBER. No existing CyberNeurova installation, `~/.cyberneurova` data, Strix wrapper config or other department was modified or read for secrets.

---

## 5. Verification

- Backend full suite: **`556 passed`** (previous 547 + 9 new tests in `backend/tests/test_cyber_v2.py`; existing `test_cyber_analysis.py` and `test_cyber_api.py` continue to pass).
- New tests cover: fingerprint/dedupe/scoring/SARIF; playbook events/coverage/dedupe; composite multi-specialist run; custom rule pack validation/application; model plan sanitization; CLI analyze/export/fail-on; API playbooks/rulepacks/interop; campaign task + findings lifecycle + repeat occurrence + exports; chat/task playbook errors.
- Frontend: `npm run build` (`tsc -b && vite build`) succeeded with the new tabs/controls.
- Manual CLI check: deterministic scan, playbook listing, SARIF fail-on exit code 2 verified.

### How to use the offline CLI
```bash
cd backend
python -m app.cyber_cli analyze code_review path/to/file.py --format markdown
python -m app.cyber_cli analyze dependency_analysis requirements.txt --format sarif --fail-on high
cat app.py | python -m app.cyber_cli analyze code_review --format json
python -m app.cyber_cli analyze composite_review mixed.txt --playbook comprehensive-local-review
python -m app.cyber_cli playbooks --format markdown
python -m app.cyber_cli rules --format markdown
python -m app.cyber_cli export report-export.json --format sarif
```
Custom rules: set `CYBER_RULEPACK_DIR=/path/to/rulepacks` containing JSON files with `{ "id", "name", "version", "rules": [{ "id", "title", "severity", "pattern", "explanation", "remediation", "confidence", "owasp" }] }`.

---

## 6. Operational notes
- Branch `feat/omonux-cyber-v2` is intentionally not merged to `main` and not deployed.
- Security hygiene outside this task: existing environment notes indicate credential rotation is advisable for an exposed NVIDIA wrapper credential and an embedded GitHub token in a git remote URL; neither value was printed or used here, and both are unrelated to OMONUX CYBER code changes. Rotate them through the respective consoles and update local config/remotes securely.
- Untracked local `agentforge.db` was not committed.
