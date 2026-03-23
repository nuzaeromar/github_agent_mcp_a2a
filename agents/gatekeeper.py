"""
agents/gatekeeper.py
─────────────────────────────────────────────────────────────────────────────
Gatekeeper Agent  — A2A Server on port 8004
Pattern: Reflection — critiques every draft before it can reach GitHub

Responsibilities
────────────────
  1. REFLECT: critique drafts for quality, completeness, policy compliance
  2. GATE:    block GitHub writes unless reflection passes AND human approves
  3. CREATE:  call MCP tools to create/update GitHub resources (after approval)

A2A task input (data part):
  {
    "mode":         "reflect_issue" | "reflect_pr" | "reflect_improvement"
                  | "create_issue"  | "create_pr"  | "update_issue" | "update_pr",
    // for reflect:
    "draft_issue":  { IssueDraft fields },
    "draft_pr":     { PRDraft fields },
    "improvement":  { ImprovementResult fields },
    // for create/update:
    "title":        "...",
    "body":         "...",
    "head":         "branch",   // for create_pr
    "base":         "main",     // for create_pr
    "labels":       [...],
    "number":       42,         // for update
  }

A2A task output (data artifact):
  {
    "reflection": { ReflectionResult fields }           // for reflect modes
    "github_url": "https://..."                         // for create/update modes
    "dry_run":    true/false
  }
"""
import asyncio
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from config import Config
from models.schemas import (
    IssueDraft, PRDraft, ImprovementResult, ReflectionResult,
)
from agents.base_agent import BaseAgent
from a2a.server import A2AServer, build_completed_task, build_failed_task
from a2a.protocol import AgentCard, AgentCapabilities, AgentSkill, SendTaskRequest, Task


class GatekeeperAgent(BaseAgent):
    """Core reflection and GitHub gate logic."""

    # ── Reflection ──────────────────────────────────────────────────────────────

    def reflect_issue(self, draft: IssueDraft) -> ReflectionResult:
        self.log("Running reflection on Issue draft…")
        prompt = f"""You are a strict quality reviewer checking a GitHub Issue draft before publication.

ISSUE TITLE:          {draft.title}
PROBLEM DESCRIPTION:  {draft.problem_description}
EVIDENCE:             {draft.evidence}
ACCEPTANCE CRITERIA:  {draft.acceptance_criteria}
RISK LEVEL:           {draft.risk_level}

Check for ALL of the following problems:
1. Unsupported claims (assertions without evidence in the diff)
2. Vague or unmeasurable acceptance criteria
3. Missing required fields (empty or placeholder values)
4. Evidence that doesn't match the stated problem
5. Policy violations (offensive, confidential, or out-of-scope content)

Respond ONLY with valid JSON:
{{
  "verdict":            "PASS|FAIL",
  "issues":             ["problem 1", "problem 2"],
  "suggestions":        ["fix suggestion 1", "fix suggestion 2"],
  "unsupported_claims": ["claim without evidence"],
  "missing_fields":     ["field name that is missing or vague"],
  "safe_to_proceed":    true|false
}}

PASS = draft is ready to create. FAIL = revision required before creation."""

        return self._run_reflection(prompt)

    def reflect_pr(self, draft: PRDraft) -> ReflectionResult:
        self.log("Running reflection on PR draft…")
        prompt = f"""You are a strict quality reviewer checking a GitHub Pull Request draft.

PR TITLE:       {draft.title}
SUMMARY:        {draft.summary}
FILES AFFECTED: {draft.files_affected}
BEHAVIOR CHANGE:{draft.behavior_change}
TEST PLAN:      {draft.test_plan}
RISK LEVEL:     {draft.risk_level}

Check for ALL of the following:
1. Missing or vague test plan (must be specific and executable)
2. Unsupported claims about behavior changes
3. High risk with no mitigation plan
4. Incomplete or placeholder content in any field
5. Missing files that appear changed but aren't listed

Respond ONLY with valid JSON:
{{
  "verdict":            "PASS|FAIL",
  "issues":             ["problem 1"],
  "suggestions":        ["fix 1"],
  "unsupported_claims": ["claim without evidence"],
  "missing_fields":     ["missing field"],
  "safe_to_proceed":    true|false
}}"""

        return self._run_reflection(prompt)

    def reflect_improvement(self, result: ImprovementResult) -> ReflectionResult:
        self.log(f"Reflecting on {result.kind} improvement…")
        prompt = f"""Review this proposed improvement to a GitHub {result.kind.upper()}.

CRITIQUE POINTS:
{chr(10).join(f'- {c}' for c in result.critique)}

IMPROVED TITLE: {result.improved_title}
IMPROVED BODY (first 2000 chars):
{result.improved_body[:2000]}

CHANGES MADE:
{chr(10).join(f'- {c}' for c in result.changes_made)}

Does the improved version actually address ALL critique points?
Is it substantially better than the original?
Is every stated change actually reflected in the body?

Respond ONLY with valid JSON:
{{
  "verdict":            "PASS|FAIL",
  "issues":             ["remaining problem if any"],
  "suggestions":        ["further improvement"],
  "unsupported_claims": [],
  "missing_fields":     [],
  "safe_to_proceed":    true|false
}}"""

        return self._run_reflection(prompt)

    def _run_reflection(self, prompt: str) -> ReflectionResult:
        raw  = self.chat([{"role": "user", "content": prompt}], temperature=0.1)
        data = self.parse_json(raw)

        if not data:
            result = ReflectionResult(
                verdict            = "FAIL",
                issues             = ["Could not parse reflection response"],
                suggestions        = ["Manual review required"],
                unsupported_claims = [],
                missing_fields     = [],
                safe_to_proceed    = False,
            )
        else:
            result = ReflectionResult.from_dict(data)

        self.log(f"Reflection verdict: {result.verdict}")
        if result.issues:
            for issue in result.issues:
                self.log(f"  ✗ {issue}")
        return result

    # ── GitHub Creation (via MCP) ───────────────────────────────────────────────

    def create_github_issue(self, title: str, body: str, labels: list) -> str:
        self.log("[MCP] github_create_issue")
        data = self.mcp.call_tool("github_create_issue", {
            "title": title, "body": body, "labels": labels
        })
        if "error" in data:
            raise RuntimeError(data["error"])
        url = data.get("url", "[DRY RUN]")
        self.log(f"Issue: {url}")
        return url

    def create_github_pr(self, title: str, body: str,
                         head: str, base: str, labels: list) -> str:
        self.log("[MCP] github_create_pr")
        data = self.mcp.call_tool("github_create_pr", {
            "title": title, "body": body,
            "head": head, "base": base, "labels": labels,
        })
        if "error" in data:
            raise RuntimeError(data["error"])
        url = data.get("url", "[DRY RUN]")
        self.log(f"PR: {url}")
        return url

    def update_github_issue(self, number: int, title: str, body: str) -> str:
        self.log(f"[MCP] github_update_issue #{number}")
        data = self.mcp.call_tool("github_update_issue", {
            "number": number, "title": title, "body": body,
        })
        if "error" in data:
            raise RuntimeError(data["error"])
        return data.get("url", "[DRY RUN]")

    def update_github_pr(self, number: int, title: str, body: str) -> str:
        self.log(f"[MCP] github_update_pr #{number}")
        data = self.mcp.call_tool("github_update_pr", {
            "number": number, "title": title, "body": body,
        })
        if "error" in data:
            raise RuntimeError(data["error"])
        return data.get("url", "[DRY RUN]")


class GatekeeperA2AServer(A2AServer):
    def __init__(self, cfg: Config):
        self.cfg   = cfg
        self.agent = GatekeeperAgent(cfg, "Gatekeeper")
        super().__init__(port=cfg.GATEKEEPER_PORT, host=cfg.A2A_HOST)

    def get_agent_card(self) -> AgentCard:
        return AgentCard(
            name        = "Gatekeeper",
            description = (
                "Applies the Reflection pattern: critiques every draft for quality, "
                "completeness, and policy compliance before anything reaches GitHub. "
                "Also executes approved GitHub creates/updates via MCP tools."
            ),
            url         = self.cfg.GATEKEEPER_URL,
            capabilities= AgentCapabilities(streaming=True),
            skills      = [
                AgentSkill(
                    id      = "reflect_issue",
                    name    = "Reflect Issue",
                    description = "Quality-check a GitHub Issue draft",
                    tags    = ["reflection", "quality"],
                    examples= ["Reflect issue draft before creation"],
                ),
                AgentSkill(
                    id      = "reflect_pr",
                    name    = "Reflect PR",
                    description = "Quality-check a GitHub PR draft",
                    tags    = ["reflection", "quality"],
                ),
                AgentSkill(
                    id      = "reflect_improvement",
                    name    = "Reflect Improvement",
                    description = "Verify an improvement actually addresses its critique",
                    tags    = ["reflection", "improvement"],
                ),
                AgentSkill(
                    id      = "create_github",
                    name    = "Create on GitHub",
                    description = "Create or update GitHub resources via MCP (after approval)",
                    tags    = ["github", "create", "update"],
                ),
            ],
        )

    async def handle_task(self, task_req: SendTaskRequest) -> Task:
        task_id = task_req.id
        data    = task_req.message.data() or {}
        mode    = data.get("mode", "reflect_issue")

        def _run():
            # ── Reflection modes ────────────────────────────────────────────────
            if mode == "reflect_issue":
                draft = IssueDraft.from_dict(data.get("draft_issue", {}))
                refl  = self.agent.reflect_issue(draft)
                verdict = f"[Gatekeeper] Reflection verdict: {refl.verdict}"
                if refl.verdict == "FAIL":
                    verdict += " — revision required"
                return {"reflection": refl.to_dict()}, verdict

            elif mode == "reflect_pr":
                draft = PRDraft.from_dict(data.get("draft_pr", {}))
                refl  = self.agent.reflect_pr(draft)
                verdict = f"[Gatekeeper] Reflection verdict: {refl.verdict}"
                if refl.verdict == "FAIL":
                    verdict += " — revision required"
                return {"reflection": refl.to_dict()}, verdict

            elif mode == "reflect_improvement":
                imp  = ImprovementResult.from_dict(data.get("improvement", {}))
                refl = self.agent.reflect_improvement(imp)
                verdict = f"[Gatekeeper] Reflection verdict: {refl.verdict}"
                return {"reflection": refl.to_dict()}, verdict

            # ── GitHub creation modes ───────────────────────────────────────────
            elif mode == "create_issue":
                url = self.agent.create_github_issue(
                    data["title"], data["body"], data.get("labels", [])
                )
                return {"github_url": url, "dry_run": self.cfg.DRY_RUN}, \
                       f"[Gatekeeper] Issue created: {url}"

            elif mode == "create_pr":
                url = self.agent.create_github_pr(
                    data["title"], data["body"],
                    data["head"], data.get("base", "main"),
                    data.get("labels", []),
                )
                return {"github_url": url, "dry_run": self.cfg.DRY_RUN}, \
                       f"[Gatekeeper] PR created: {url}"

            elif mode == "update_issue":
                url = self.agent.update_github_issue(
                    data["number"], data["title"], data["body"]
                )
                return {"github_url": url, "dry_run": self.cfg.DRY_RUN}, \
                       f"[Gatekeeper] Issue #{data['number']} updated: {url}"

            elif mode == "update_pr":
                url = self.agent.update_github_pr(
                    data["number"], data["title"], data["body"]
                )
                return {"github_url": url, "dry_run": self.cfg.DRY_RUN}, \
                       f"[Gatekeeper] PR #{data['number']} updated: {url}"

            else:
                raise ValueError(f"Unknown gatekeeper mode: {mode}")

        try:
            output_data, summary = await asyncio.to_thread(_run)
        except Exception as e:
            return build_failed_task(task_id, str(e))

        return build_completed_task(task_id, summary, output_data, "gatekeeper_result")


def main():
    cfg    = Config()
    server = GatekeeperA2AServer(cfg)
    server.run()


if __name__ == "__main__":
    main()
