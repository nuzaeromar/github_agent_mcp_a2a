# GitHub Review Agent — MCP + A2A Edition

> A production-grade multi-agent system for automated code review, GitHub Issue/PR drafting, and improvement — rebuilt using **Model Context Protocol (MCP)** for tooling and **Agent-to-Agent (A2A)** for inter-agent communication.

---

## Architecture Overview

### Original vs. This Implementation

| Aspect            | Original                       | MCP + A2A Edition                      |
|-------------------|-------------------------------|----------------------------------------|
| Tool invocation   | Direct Python function calls  | **MCP JSON-RPC 2.0** over HTTP         |
| Agent communication | Direct method calls (in-process) | **A2A protocol** over HTTP (per-agent server) |
| Agent discovery   | Hard-coded class imports       | `/.well-known/agent.json` capability cards |
| Deployability     | Single process                 | Independent microservices              |
| Protocol          | Proprietary                   | Open standards (MCP 2024-11-05, A2A)  |

---

## Protocol Design

### MCP (Model Context Protocol)

The **MCP Server** is a JSON-RPC 2.0 HTTP endpoint that exposes all git and GitHub operations as named tools. Agents call it when they need real data — the LLM never constructs shell commands.

```
Agent → POST /mcp → JSON-RPC 2.0
  {
    "jsonrpc": "2.0",
    "method":  "tools/call",
    "params":  { "name": "git_diff", "arguments": { "base": "main" } }
  }
  ← { "result": { "content": [{ "type": "text", "text": "{\"diff\": ...}" }] } }
```

**Exposed MCP tools:**

| Tool                  | Description                              |
|-----------------------|------------------------------------------|
| `git_diff`            | Unified diff vs base branch              |
| `git_diff_range`      | Diff for a commit range                  |
| `git_changed_files`   | Files changed vs base                    |
| `git_stat`            | Insertions/deletions summary             |
| `git_branch`          | Current branch name                      |
| `git_read_file`       | Read a file from the repo                |
| `git_recent_commits`  | Last N commit messages                   |
| `git_is_repo`         | Validate that path is a git repo         |
| `github_get_issue`    | Fetch a GitHub issue by number           |
| `github_get_pr`       | Fetch a GitHub PR by number              |
| `github_create_issue` | Create a GitHub issue (dry_run gated)    |
| `github_create_pr`    | Create a GitHub PR (dry_run gated)       |
| `github_update_issue` | Update an existing issue                 |
| `github_update_pr`    | Update an existing PR                    |
| `github_check_conn`   | Verify GitHub API connectivity           |

### A2A (Agent-to-Agent Protocol)

Each agent runs as an **independent HTTP server** exposing the A2A protocol surface:

```
GET  /.well-known/agent.json    → AgentCard (capability discovery)
POST /tasks/send                → submit task, receive completed Task
POST /tasks/sendSubscribe       → submit task, receive SSE stream
GET  /health                    → liveness probe
```

**Task format:**
```json
{
  "id":      "review-abc123",
  "message": {
    "role":  "user",
    "parts": [
      { "type": "text", "text": "Review changes against main" },
      { "type": "data", "data": { "base": "main", "commit_range": "" } }
    ]
  }
}
```

**Response Task with typed artifacts:**
```json
{
  "task": {
    "id":     "review-abc123",
    "status": { "state": "completed" },
    "artifacts": [
      {
        "name":  "review_result",
        "parts": [{ "type": "data", "data": { "review": {...}, "diff_ctx": {...} } }]
      }
    ]
  }
}
```

---

## System Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                     CLI / Orchestrator                              │
│                      (A2A Client)                                   │
└──────┬──────────┬──────────┬──────────────────┬───────────────────-┘
       │ A2A      │ A2A      │ A2A              │ A2A
       ▼          ▼          ▼                  ▼
 ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────────┐
 │ Reviewer │ │ Planner  │ │  Writer  │ │  Gatekeeper  │
 │ :8001    │ │ :8002    │ │  :8003   │ │  :8004       │
 └────┬─────┘ └──────────┘ └────┬─────┘ └──────┬───────┘
      │ MCP                     │ MCP           │ MCP
      ▼                         ▼               ▼
 ┌────────────────────────────────────────────────────┐
 │            MCP Server  :8500                       │
 │   git_diff · git_stat · github_get_issue · ...     │
 └────────────────────────────────────────────────────┘
                      │
              ┌───────┴────────┐
              │   Git Repo     │  GitHub API
              │   (local)      │  (REST)
              └────────────────┘
```

---

## Agent Roles

| Agent       | Port | Pattern    | Responsibility                                            |
|-------------|------|------------|-----------------------------------------------------------|
| Reviewer    | 8001 | Tool Use   | Calls MCP git tools, sends diff to LLM, returns ReviewResult |
| Planner     | 8002 | Planning   | Validates scope, decides action, produces PlanResult      |
| Writer      | 8003 | Multi-agent| Drafts Issues/PRs; critique-first improvement             |
| Gatekeeper  | 8004 | Reflection | Critiques drafts (PASS/FAIL); executes GitHub writes via MCP |
| MCP Server  | 8500 | Tool Use   | JSON-RPC 2.0 gateway for all git/github tools             |

---

## Installation

```bash
# 1. Clone / copy this project
cd github_agent_mcp_a2a

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment
cp .env.example .env
# Edit .env — set ANTHROPIC_API_KEY, GITHUB_TOKEN, REPO_PATH, etc.
export $(grep -v '^#' .env | xargs)
```

---

## Quick Start

### Step 1 — Start all services
```bash
python launch.py
```

This starts (in order):
- MCP Server on port 8500
- Reviewer agent on port 8001
- Planner agent on port 8002
- Writer agent on port 8003
- Gatekeeper agent on port 8004

### Step 2 — Check everything is running
```bash
python cli.py status
```

```
Component        URL                      Status
─────────────────────────────────────────────────
mcp_server       http://127.0.0.1:8500    ✓ online
reviewer         http://127.0.0.1:8001    ✓ online
planner          http://127.0.0.1:8002    ✓ online
writer           http://127.0.0.1:8003    ✓ online
gatekeeper       http://127.0.0.1:8004    ✓ online
```

### Step 3 — Run the agent
```bash
# Review current branch vs main
python cli.py review --base main

# Review a commit range
python cli.py review --range HEAD~3..HEAD

# Draft an issue from an explicit instruction
python cli.py draft issue --instruction "Add rate limiting to login endpoint"

# Draft a PR from an explicit instruction
python cli.py draft pr --instruction "Refactor duplicated pricing logic"

# Approve the pending draft (creates on GitHub)
python cli.py approve --yes

# Reject the draft
python cli.py approve --no

# Improve an existing issue
python cli.py improve issue --number 42

# Improve an existing PR
python cli.py improve pr --number 17
```

---

## Expected CLI Output

### Review Pipeline
```
[Orchestrator] Starting review pipeline…
            → A2A: Reviewer agent (http://127.0.0.1:8001)

 ──────────── Reviewer ────────────

  ▸ Analyzing diff — 3 file(s) changed
  ⟳ git_diff base=main
  ⟳ git_changed_files base=main
  ⟳ git_stat base=main
  ▸ Calling LLM for analysis…
  ▸ Review complete — category: bugfix | risk: high | action: create_issue

 ──────────── Planner ─────────────

  ▸ Building action plan…
  ▸ Scope validated — action: create_issue | Missing input validation on /login

Review Result
───────────────────────────────────────────────────────
 Code Analysis
 The diff introduces a new login endpoint without input validation...
 Category: bugfix   Risk: high   Action: create_issue
```

### Draft Pipeline
```
[Planner] Scope validated.
[Writer] Draft issue created.

 ─────────────────────────────────────────────────
  📋 Issue Draft

  Missing Input Validation on Login API Endpoint

  The /login endpoint introduced in auth.py:47 accepts username
  and password parameters without any sanitization or length checks...

  Evidence:
    · auth.py:47 — no input length checks on `username` parameter
    · auth.py:52 — raw SQL interpolation without parameterization
    · tests/ — no test coverage for invalid inputs

  Acceptance Criteria:
    ☐ Input is validated for type, length, and format before processing
    ☐ SQL queries use parameterized statements
    ☐ Unit tests cover invalid inputs and edge cases
    ☐ Returns 400 for invalid inputs, not 500

  Risk: HIGH   Labels: bug, security
 ─────────────────────────────────────────────────

 ─────────────────────────── Gatekeeper ──────────────────────────

  🔍 Gatekeeper Reflection

  ✓ PASS

  Suggestions:
    → Consider adding rate-limiting acceptance criterion
```

### Approve / Reject
```
[Gatekeeper] Creating Pull Request...
[Gatekeeper] [MCP] github_create_pr
[Tool] GitHub API call successful.
✓ Created successfully
  https://github.com/owner/repo/pull/123
```

```
[Gatekeeper] Draft rejected. No changes made.
```

---

## Running Individual Agents

You can start agents individually for development or debugging:

```bash
# Terminal 1 — MCP Server
python -m mcp_server.server

# Terminal 2 — Reviewer
python -m agents.reviewer

# Terminal 3 — Planner
python -m agents.planner

# Terminal 4 — Writer
python -m agents.writer

# Terminal 5 — Gatekeeper
python -m agents.gatekeeper
```

---

## Inspecting Agent Cards

Each A2A agent publishes its capabilities at `/.well-known/agent.json`:

```bash
curl http://127.0.0.1:8001/.well-known/agent.json | python -m json.tool
```

```json
{
  "name": "Reviewer",
  "description": "Analyzes git diffs using MCP tools...",
  "url": "http://127.0.0.1:8001",
  "capabilities": { "streaming": true },
  "skills": [
    {
      "id": "review_diff",
      "name": "Review Git Diff",
      "description": "Fetch and analyze a git diff via MCP tools",
      "tags": ["git", "code-review", "diff"]
    }
  ]
}
```

---

## Directly Calling Agents via A2A

```bash
# Send a task directly to the Reviewer agent
curl -X POST http://127.0.0.1:8001/tasks/send \
  -H "Content-Type: application/json" \
  -d '{
    "id": "test-001",
    "message": {
      "role": "user",
      "parts": [
        { "type": "data", "data": { "base": "main" } }
      ]
    }
  }'
```

---

## Directly Calling the MCP Server

```bash
# List all tools
curl -X POST http://127.0.0.1:8500/mcp \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'

# Call a git tool
curl -X POST http://127.0.0.1:8500/mcp \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"git_branch","arguments":{}}}'
```

---

## Configuration Reference

| Variable          | Default                    | Description                               |
|-------------------|----------------------------|-------------------------------------------|
| `LLM_PROVIDER`    | `anthropic`                | `anthropic` or `ollama`                   |
| `ANTHROPIC_API_KEY` | —                         | Anthropic API key                         |
| `ANTHROPIC_MODEL` | `claude-sonnet-4-5`        | Claude model to use                       |
| `OLLAMA_MODEL`    | `llama3.2:3b`              | Ollama model (if using Ollama)            |
| `GITHUB_TOKEN`    | —                          | GitHub Personal Access Token              |
| `GITHUB_OWNER`    | —                          | GitHub username or org                    |
| `GITHUB_REPO`     | —                          | GitHub repository name                    |
| `REPO_PATH`       | `.`                        | Path to local git repository              |
| `DRY_RUN`         | `true`                     | `false` to enable real GitHub writes      |
| `MCP_PORT`        | `8500`                     | MCP server port                           |
| `REVIEWER_PORT`   | `8001`                     | Reviewer A2A agent port                   |
| `PLANNER_PORT`    | `8002`                     | Planner A2A agent port                    |
| `WRITER_PORT`     | `8003`                     | Writer A2A agent port                     |
| `GATEKEEPER_PORT` | `8004`                     | Gatekeeper A2A agent port                 |
| `MAX_DIFF_CHARS`  | `8000`                     | Truncate large diffs before sending to LLM|

---

## Agentic Patterns

| Pattern      | Where implemented                                    |
|--------------|------------------------------------------------------|
| **Planning** | `PlannerAgent.run()` — validates scope, decides action, produces hints |
| **Tool Use** | All agents via `MCPClient.call_tool()` → MCP Server → git/github tools |
| **Reflection** | `GatekeeperAgent.reflect_*()` — PASS/FAIL verdict + artifact        |
| **Multi-agent** | 5 independent A2A servers, orchestrated by `Orchestrator.pipeline`  |

---

## Project Structure

```
github_agent_mcp_a2a/
├── mcp_server/
│   ├── __init__.py
│   └── server.py          ← MCP JSON-RPC 2.0 server (15 tools)
├── a2a/
│   ├── __init__.py
│   ├── protocol.py        ← A2A data models (Task, AgentCard, Part, Artifact)
│   ├── server.py          ← A2A base server (FastAPI mixin)
│   └── client.py          ← A2A client (used by Orchestrator)
├── agents/
│   ├── __init__.py
│   ├── base_agent.py      ← MCPClient + LLMClient + BaseAgent
│   ├── reviewer.py        ← Reviewer A2A agent (:8001)
│   ├── planner.py         ← Planner A2A agent (:8002)
│   ├── writer.py          ← Writer A2A agent (:8003)
│   └── gatekeeper.py      ← Gatekeeper A2A agent (:8004)
├── orchestrator/
│   ├── __init__.py
│   └── pipeline.py        ← Pipeline orchestrator (A2A client)
├── models/
│   ├── __init__.py
│   └── schemas.py         ← Pydantic schemas (shared)
├── tools/
│   ├── __init__.py
│   ├── git_tools.py       ← Git subprocess wrappers (used by MCP server)
│   └── github_tools.py    ← GitHub REST client (used by MCP server)
├── config.py              ← Centralised configuration
├── cli.py                 ← Rich CLI
├── launch.py              ← Multi-process launcher
├── requirements.txt
├── .env.example
└── README.md
```
