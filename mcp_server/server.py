"""
mcp_server/server.py
─────────────────────────────────────────────────────────────────────────────
Model Context Protocol (MCP) Server — JSON-RPC 2.0 over HTTP.

Implements the MCP specification:
  POST /mcp  → handles: initialize, tools/list, tools/call
  GET  /     → health check

Agents connect as MCP clients and call tools through this server.
The LLM never sees raw shell commands — only structured tool results.

Exposed tools
─────────────
  git_diff              get unified diff vs base branch
  git_diff_range        get diff for a commit range
  git_changed_files     list files changed vs base
  git_stat              insertions/deletions summary
  git_branch            current branch name
  git_read_file         read a file from the repo
  git_recent_commits    last N commit messages
  git_is_repo           check if path is a git repo
  github_get_issue      fetch a GitHub issue by number
  github_get_pr         fetch a GitHub PR by number
  github_create_issue   create a GitHub issue (gated by dry_run)
  github_create_pr      create a GitHub PR (gated by dry_run)
  github_update_issue   update a GitHub issue
  github_update_pr      update a GitHub PR
  github_check_conn     verify GitHub connectivity
"""
import json
import sys
import os
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

# Allow imports from parent dir when run directly
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from config import Config
from tools.git_tools import (
    get_diff, get_diff_range, get_changed_files,
    get_diff_stat, get_current_branch, get_recent_commits,
    get_commit_range_files, read_file, is_git_repo,
)
from tools.github_tools import GitHubClient


# ── Tool registry ─────────────────────────────────────────────────────────────

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "git_diff",
        "description": "Get unified diff between current branch and a base branch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "base": {"type": "string", "description": "Base branch (default: main)"},
            },
            "required": [],
        },
    },
    {
        "name": "git_diff_range",
        "description": "Get unified diff for a specific commit range (e.g. HEAD~3..HEAD).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "commit_range": {"type": "string", "description": "Commit range e.g. HEAD~3..HEAD"},
            },
            "required": ["commit_range"],
        },
    },
    {
        "name": "git_changed_files",
        "description": "List files changed versus a base branch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "base": {"type": "string", "description": "Base branch (default: main)"},
            },
            "required": [],
        },
    },
    {
        "name": "git_stat",
        "description": "Get insertions/deletions summary versus a base branch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "base": {"type": "string", "description": "Base branch (default: main)"},
            },
            "required": [],
        },
    },
    {
        "name": "git_branch",
        "description": "Get the name of the current git branch.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "git_read_file",
        "description": "Read a file from the repository (up to max_chars characters).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Relative path within repo"},
                "max_chars": {"type": "integer", "description": "Max characters to read"},
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "git_recent_commits",
        "description": "Get the last N commit messages (one-line format).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "n": {"type": "integer", "description": "Number of commits (default: 5)"},
            },
            "required": [],
        },
    },
    {
        "name": "git_is_repo",
        "description": "Check if the configured path is a git repository.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "github_get_issue",
        "description": "Fetch a GitHub issue by its number.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "number": {"type": "integer", "description": "Issue number"},
            },
            "required": ["number"],
        },
    },
    {
        "name": "github_get_pr",
        "description": "Fetch a GitHub pull request by its number.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "number": {"type": "integer", "description": "PR number"},
            },
            "required": ["number"],
        },
    },
    {
        "name": "github_create_issue",
        "description": "Create a GitHub issue (gated by dry_run config).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title":  {"type": "string"},
                "body":   {"type": "string"},
                "labels": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["title", "body"],
        },
    },
    {
        "name": "github_create_pr",
        "description": "Create a GitHub pull request (gated by dry_run config).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title":  {"type": "string"},
                "body":   {"type": "string"},
                "head":   {"type": "string", "description": "Source branch"},
                "base":   {"type": "string", "description": "Target branch (default: main)"},
                "labels": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["title", "body", "head"],
        },
    },
    {
        "name": "github_update_issue",
        "description": "Update an existing GitHub issue title and body.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "number": {"type": "integer"},
                "title":  {"type": "string"},
                "body":   {"type": "string"},
            },
            "required": ["number", "title", "body"],
        },
    },
    {
        "name": "github_update_pr",
        "description": "Update an existing GitHub pull request title and body.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "number": {"type": "integer"},
                "title":  {"type": "string"},
                "body":   {"type": "string"},
            },
            "required": ["number", "title", "body"],
        },
    },
    {
        "name": "github_check_conn",
        "description": "Verify GitHub API connectivity and credentials.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
]


# ── MCP Server ─────────────────────────────────────────────────────────────────

def create_app(cfg: Optional[Config] = None) -> FastAPI:
    cfg = cfg or Config()

    github = GitHubClient(
        token   = cfg.GITHUB_TOKEN,
        owner   = cfg.GITHUB_OWNER,
        repo    = cfg.GITHUB_REPO,
        dry_run = cfg.DRY_RUN,
    )

    app = FastAPI(title="GitHub Agent MCP Server", version="1.0.0")

    # ── Tool dispatcher ───────────────────────────────────────────────────────

    def dispatch_tool(name: str, args: dict) -> Any:
        repo = cfg.REPO_PATH

        # ── Git tools ──────────────────────────────────────────────────────────
        if name == "git_diff":
            base = args.get("base", "main")
            diff = get_diff(repo, base)
            return {"diff": diff, "length": len(diff), "base": base}

        elif name == "git_diff_range":
            cr = args["commit_range"]
            diff = get_diff_range(repo, cr)
            return {"diff": diff, "length": len(diff), "commit_range": cr}

        elif name == "git_changed_files":
            base = args.get("base", "main")
            files = get_changed_files(repo, base)
            return {"files": files, "count": len(files)}

        elif name == "git_stat":
            base = args.get("base", "main")
            ins, dels = get_diff_stat(repo, base)
            return {"insertions": ins, "deletions": dels}

        elif name == "git_branch":
            return {"branch": get_current_branch(repo)}

        elif name == "git_read_file":
            fp       = args["file_path"]
            max_ch   = args.get("max_chars", 4000)
            content  = read_file(repo, fp, max_ch)
            return {"file_path": fp, "content": content}

        elif name == "git_recent_commits":
            n       = args.get("n", 5)
            commits = get_recent_commits(repo, n)
            return {"commits": commits}

        elif name == "git_is_repo":
            return {"is_repo": is_git_repo(repo), "path": repo}

        # ── GitHub tools ───────────────────────────────────────────────────────
        elif name == "github_get_issue":
            if not github.is_configured():
                return {"error": "GitHub not configured"}
            data = github.get_issue(args["number"])
            return {"title": data.get("title", ""),
                    "body":  data.get("body", ""),
                    "state": data.get("state", ""),
                    "url":   data.get("html_url", "")}

        elif name == "github_get_pr":
            if not github.is_configured():
                return {"error": "GitHub not configured"}
            data = github.get_pr(args["number"])
            return {"title":  data.get("title", ""),
                    "body":   data.get("body", ""),
                    "state":  data.get("state", ""),
                    "branch": data.get("head", {}).get("ref", ""),
                    "url":    data.get("html_url", "")}

        elif name == "github_create_issue":
            if not github.is_configured():
                return {"error": "GitHub not configured"}
            result = github.create_issue(
                args["title"], args["body"], args.get("labels", [])
            )
            return {"url": result.get("html_url", ""), "number": result.get("number", 0),
                    "dry_run": cfg.DRY_RUN}

        elif name == "github_create_pr":
            if not github.is_configured():
                return {"error": "GitHub not configured"}
            result = github.create_pr(
                args["title"], args["body"], args["head"],
                args.get("base", "main"), args.get("labels", [])
            )
            return {"url": result.get("html_url", ""), "number": result.get("number", 0),
                    "dry_run": cfg.DRY_RUN}

        elif name == "github_update_issue":
            if not github.is_configured():
                return {"error": "GitHub not configured"}
            result = github.update_issue(args["number"], args["title"], args["body"])
            return {"url": result.get("html_url", ""), "dry_run": cfg.DRY_RUN}

        elif name == "github_update_pr":
            if not github.is_configured():
                return {"error": "GitHub not configured"}
            result = github.update_pr(args["number"], args["title"], args["body"])
            return {"url": result.get("html_url", ""), "dry_run": cfg.DRY_RUN}

        elif name == "github_check_conn":
            ok = github.check_connection() if github.is_configured() else False
            return {"connected": ok, "configured": github.is_configured()}

        else:
            raise ValueError(f"Unknown tool: {name}")

    # ── JSON-RPC handler ──────────────────────────────────────────────────────

    def jsonrpc_error(req_id: Any, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": req_id,
                "error": {"code": code, "message": message}}

    def jsonrpc_ok(req_id: Any, result: Any) -> dict:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    # ── Routes ────────────────────────────────────────────────────────────────

    @app.get("/")
    def health():
        return {"status": "ok", "server": "github-agent-mcp",
                "tools": len(TOOLS), "repo": cfg.REPO_PATH}

    @app.post("/mcp")
    async def mcp_endpoint(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(jsonrpc_error(None, -32700, "Parse error"), status_code=400)

        # Support batch requests
        if isinstance(body, list):
            responses = [_handle_single(cfg, dispatch_tool, req) for req in body]
            return JSONResponse(responses)
        else:
            return JSONResponse(_handle_single(cfg, dispatch_tool, body))

    return app


def _handle_single(cfg: Config, dispatch_tool, req: dict) -> dict:
    req_id  = req.get("id")
    method  = req.get("method", "")
    params  = req.get("params", {})

    def ok(r):  return {"jsonrpc": "2.0", "id": req_id, "result": r}
    def err(c, m): return {"jsonrpc": "2.0", "id": req_id, "error": {"code": c, "message": m}}

    if method == "initialize":
        return ok({
            "protocolVersion": "2024-11-05",
            "serverInfo":      {"name": "github-agent-mcp", "version": "1.0.0"},
            "capabilities":    {"tools": {}},
        })

    elif method == "tools/list":
        return ok({"tools": TOOLS})

    elif method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments", {})
        try:
            result = dispatch_tool(tool_name, arguments)
            return ok({
                "content": [
                    {"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}
                ],
                "isError": False,
            })
        except ValueError as e:
            return err(-32601, str(e))
        except Exception as e:
            return ok({
                "content": [{"type": "text", "text": f"Tool error: {e}"}],
                "isError": True,
            })

    elif method == "notifications/initialized":
        # Notification — no response needed (return empty 204-style, but JSON-RPC has no id)
        return {}

    else:
        return err(-32601, f"Method not found: {method}")


def main():
    cfg = Config()
    app = create_app(cfg)
    print(f"[MCP Server] Starting on http://{cfg.MCP_HOST}:{cfg.MCP_PORT}")
    print(f"[MCP Server] Tools: {len(TOOLS)} | Repo: {cfg.REPO_PATH}")
    print(f"[MCP Server] GitHub: {'configured' if cfg.GITHUB_TOKEN else 'not configured'}")
    print(f"[MCP Server] DRY_RUN: {cfg.DRY_RUN}")
    uvicorn.run(app, host=cfg.MCP_HOST, port=cfg.MCP_PORT, log_level="warning")


if __name__ == "__main__":
    main()
