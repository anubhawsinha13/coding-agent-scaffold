# coding-agent-scaffold — Autonomous Coding Agent Skeleton

> A production-ready starter skeleton for building autonomous coding agents.
> All 8 guardrail gates are wired in from day one.
> Clone it, fill in the `TODO` stubs, and run a constrained pilot.

---

## What This Is

An autonomous coding agent takes a task (e.g., "update dependency X to version Y in this repo"), generates code changes, and submits a merge request — without a human writing the code.

**The problem most teams hit:** they build the agent first and add safety controls later. By then, the agent is in production, and retrofitting controls means modifying a live system under pressure.

**This skeleton inverts that.** The guardrails are the structure. The agent is a stub you fill in. You cannot accidentally skip the controls because they are load-bearing.

---

## Architecture

```
coding-agent-scaffold/
├── config/
│   ├── task_schema.yaml        Gate 0: task type definitions + change budgets
│   ├── allowed_repos.yaml      Gate 0: repo allowlist (agent can ONLY touch these)
│   ├── deny_list.yaml          Gate 2: protected paths (edit_file hard-blocks these)
│   └── agent_config.yaml       agent + judge + orchestrator + verifier config
│
├── guardrails/                 All 8 gates — the skeleton, not optional extras
│   ├── gate3_diff_validator.py Gate 3: secret scan + test delta + prohibited patterns
│   ├── gate4_judge.py          Gate 4: LLM judge (different model family, required)
│   ├── gate6_audit.py          Gate 6: immutable audit log with session_id threading
│   └── gate7_kill_switch.py    Gate 7: global/scoped pause + circuit breaker + DLQ
│
├── tools/                      Agent's constrained tool set (all enforce Gate 2)
│   ├── read_file.py            content sanitizer — secrets masked before LLM context
│   └── edit_file.py            deny list + change budget enforced per call
│
├── verifier/
│   └── build_verifier.py       Layer 1: build + test + lint — the agent's ground truth
│
├── agent/
│   └── agent.py                Agent loop stub — fill in _call_llm() and _parse_tool_calls()
│
├── orchestrator/
│   └── session_manager.py      Wires all gates together; the agent runs inside a session
│
├── guardrail/
│   └── checklist.yaml          Gate compliance tracker (run guardrail_check.py against this)
│
├── Dockerfile                  Gate 1: container hardening (non-root, resource limits, egress)
├── .env.example                Required environment variables
└── requirements.txt            Python dependencies
```

---

## The 8 Gates

| Gate | Name | Pilot Blocker | Status in Skeleton |
|------|------|:---:|---|
| 0 | Pre-Task Validation | — | Config in `config/task_schema.yaml` + `allowed_repos.yaml` |
| 1 | Container Hardening | — | `Dockerfile` + runtime flags in comments |
| 2 | Agent Tool Constraints | **Yes** | `tools/edit_file.py` (deny list + budget) + `tools/read_file.py` (sanitizer) |
| 3 | Diff Validation | **Yes** | `guardrails/gate3_diff_validator.py` — implement `_run_trufflehog()` |
| 4 | LLM Judge | **Yes** | `guardrails/gate4_judge.py` — implement `_call_judge_llm()` |
| 5 | MR Safety | **Yes** | `orchestrator/session_manager.py` `_create_mr()` — implement with your Git API |
| 6 | Audit and Traceability | — | `guardrails/gate6_audit.py` — works out of the box (file backend) |
| 7 | Kill Switch | **Yes** | `guardrails/gate7_kill_switch.py` — works with in-memory; wire Redis for production |

**Pilot blockers (Gates 2, 3, 4, 5, 7) must be complete before the first automated session.**

---

## Getting Started

### 1. Clone and install

```bash
git clone <this-repo>
cd coding-agent-scaffold
pip install -r requirements.txt
cp .env.example .env
# Fill in .env with your API keys
```

### 2. Configure (required before running)

```bash
# Add the repos the agent is allowed to touch
vim config/allowed_repos.yaml

# Review the protected path deny list — add project-specific paths
vim config/deny_list.yaml

# Set your LLM models (agent model + judge model — must differ)
vim config/agent_config.yaml
```

### 3. Implement the stubs (in this order)

Follow the build sequence from the [architecture article](https://anuva.blog/blog/building-guardrails-for-autonomous-coding-agents-8-dev-gates-for-reliable-produc):

**Phase 1 — Verification Foundation** *(build and test standalone before touching the agent)*
- `verifier/build_verifier.py` → `_run_maven()` / `_run_npm()` (mostly done, test it)
- Wire up `tools/verify.py` as an MCP tool call (create this file)
- Test `verify()` manually against 3+ repos

**Phase 2 — Controls + Kill Switch** *(build the kill switch first)*
- `guardrails/gate7_kill_switch.py` → inject your Redis client (works in-memory for now)
- `guardrails/gate3_diff_validator.py` → implement `_run_trufflehog()` or `_run_gitleaks()`
- `guardrails/gate4_judge.py` → implement `_call_judge_llm()` with your judge LLM provider
- Test the kill switch end-to-end before Phase 3

**Phase 3 — The Agent** *(last)*
- `agent/agent.py` → implement `_call_llm()` and `_parse_tool_calls()`
- `orchestrator/session_manager.py` → implement `_clone_repo()`, `_run_agent()`, `_create_mr()`

### 4. Run the compliance check

```bash
# Requires: pip install pyyaml
# Get the guardrail_check.py runner from: ../agent_guardrails/scripts/
python ../agent_guardrails/scripts/guardrail_check.py guardrail/checklist.yaml
```

The runner exits `1` if any pilot-blocker gate has incomplete items.

### 5. Run a manual pilot session

```bash
# Manual trigger — do NOT automate dispatch until you have 20+ good sessions
python scripts/run_session.py \
  --repo "my-org/example-service" \
  --task-type "dependency_update" \
  --context "Update spring-boot-starter-parent from 3.1.0 to 3.2.0"
```

---

## Configuration Reference

### Change budgets (`config/task_schema.yaml`)

Start conservative. The default for each task type is 5 files.
Increase only after 20+ successful sessions with healthy metrics.

```yaml
dependency_update:
  default_change_budget:
    max_files: 5
    max_line_delta: 100
```

### Protected paths (`config/deny_list.yaml`)

Add paths specific to your codebase. The deny list blocks `edit_file` calls
regardless of what the agent was instructed to do.

```yaml
deny_list:
  - "src/main/security/**"    # add your project-specific protected paths
  - "config/production/**"
```

### Kill switch (runtime)

```python
from guardrails.gate7_kill_switch import KillSwitch

ks = KillSwitch(redis_client=your_redis)

# Halt everything in < 60 seconds:
ks.pause_global(reason="Incident in prod — halting all sessions")

# Halt a specific domain only:
ks.pause_domain("my-org/payment-service", reason="Judge veto rate too high")

# Resume:
ks.resume_global()
ks.resume_domain("my-org/payment-service")
```

### Judge model (`config/agent_config.yaml`)

**CRITICAL:** judge model must differ from the coding agent model family.

```yaml
agent:
  provider: "anthropic"
  model: "claude-sonnet-4-5"

judge:
  provider: "openai"       # DIFFERENT provider from agent
  model: "gpt-4o"
  confidence_threshold: 70 # below this → human review, not auto-merge
```

---

## Adding a New Task Type

1. Add the task type to `config/task_schema.yaml` with its change budget and allowed file patterns
2. Update the judge prompt in `guardrails/gate4_judge.py` with any type-specific evaluation criteria
3. Test with 10 manually triggered sessions before enabling in automated queue

---

## Success Metrics (run these during your pilot)

| Metric | Target | How to measure |
|--------|--------|----------------|
| MR merge rate | > 60% | `merged_mrs / total_mrs` |
| Judge veto rate | < 25% | `vetoed / total_sessions` |
| Human override rate | < 10% | `overridden / total_vetoed` |
| Build failure rate | trending down | `verify_failed / total_sessions` |
| Kill switch response time | < 60 seconds | on-call drill |

If any metric is outside target: stabilise before expanding scope.
Do not add repos and task types at the same time.

---

## Related

- **Architecture article:** [Before You Build an Autonomous Coding Agent](https://anuva.blog/blog/building-guardrails-for-autonomous-coding-agents-8-dev-gates-for-reliable-produc) — explains the build order and why it matters
- **Full guardrail spec:** `../agent_guardrails/plan/vanguard_guardrail_architecture.md`
- **Generic template:** `../agent_guardrails/template/AGENT_GUARDRAIL_TEMPLATE.md` — for any agent
- **Compliance runner:** `../agent_guardrails/scripts/guardrail_check.py`

---

## Licence

MIT. Use this skeleton for any agent. Attribution appreciated but not required.
