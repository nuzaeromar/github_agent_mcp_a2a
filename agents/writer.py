"""
agents/writer.py
─────────────────────────────────────────────────────────────────────────────
Writer Agent  — A2A Server on port 8003
Pattern: Multi-agent output + Tool Use (reads existing issues/PRs via MCP)

Responsibilities
────────────────
  1. Draft GitHub Issues (from review or explicit instruction)
  2. Draft GitHub PRs (from review or explicit instruction)
  3. Improve existing Issues/PRs (critique-first, then rewrite)

A2A task input (data part) for draft:
  {
    "mode":        "draft_issue" | "draft_pr" | "improve",
    "plan":        { PlanResult fields },
    "review":      { ReviewResult fields },
    "diff_ctx":    { DiffContext fields },
    "instruction": "optional user instruction",
    // for improve:
    "number":      42,
    "kind":        "issue" | "pr"
  }

A2A task output (data artifact):
  {
    "draft_issue": { IssueDraft fields }   // or
    "draft_pr":    { PRDraft fields }      // or
    "improvement": { ImprovementResult fields }
  }
"""
import asyncio
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from config import Config
from models.schemas import (
    PlanResult, ReviewResult, DiffContext,
    IssueDraft, PRDraft, ImprovementResult,
)
from agents.base_agent import BaseAgent
from a2a.server import A2AServer, build_completed_task, build_failed_task
from a2a.protocol import AgentCard, AgentCapabilities, AgentSkill, SendTaskRequest, Task


class WriterAgent(BaseAgent):
    """Core writing logic."""

    # ── Draft Issue ─────────────────────────────────────────────────────────────

    def draft_issue(
        self,
        plan:        PlanResult,
        review:      ReviewResult,
        diff_ctx:    DiffContext,
        instruction: str = "",
    ) -> IssueDraft:
        self.log("Drafting GitHub Issue…")

        hints_block       = "\n".join(f"- {h}" for h in plan.draft_hints)
        issues_block      = "\n".join(f"- {i}" for i in review.issues_found)
        files_block       = "\n".join(f"- {f}" for f in diff_ctx.files_changed)
        instruction_block = f"\nUSER INSTRUCTION:\n{instruction}\n" if instruction else ""

        prompt = f"""You are a technical writer creating a professional GitHub Issue.

PLAN:
Action:    {plan.action}
Scope:     {plan.scope}
Rationale: {plan.rationale}
{instruction_block}
REVIEW FINDINGS:
Summary: {review.summary}
Issues:
{issues_block}
Risk:     {review.risk}
Category: {review.category}

FILES CHANGED:
{files_block}

WRITER HINTS:
{hints_block}

Write a clear, actionable GitHub Issue. Respond ONLY with valid JSON:
{{
  "title": "concise issue title (max 80 chars)",
  "problem_description": "2-3 paragraph description with context and impact",
  "evidence": [
    "specific evidence 1 with file/line reference from diff",
    "specific evidence 2",
    "specific evidence 3"
  ],
  "acceptance_criteria": [
    "criterion 1 — measurable and testable",
    "criterion 2",
    "criterion 3"
  ],
  "risk_level": "low|medium|high",
  "labels": ["bug", "enhancement", "documentation"]
}}"""

        self.log("Calling LLM for issue draft…")
        raw  = self.chat([{"role": "user", "content": prompt}], temperature=0.4)
        data = self.parse_json(raw)

        if not data or not data.get("title"):
            self.log("Warning: using fallback issue structure")
            data = {
                "title":               f"[{review.category.upper()}] {review.summary[:60]}",
                "problem_description": review.summary,
                "evidence":            review.issues_found[:3],
                "acceptance_criteria": ["Issue is resolved and tests pass"],
                "risk_level":          review.risk,
                "labels":              [review.category],
            }

        draft = IssueDraft.from_dict(data)
        self.log(f'Issue draft ready: "{draft.title}"')
        return draft

    # ── Draft PR ────────────────────────────────────────────────────────────────

    def draft_pr(
        self,
        plan:        PlanResult,
        review:      ReviewResult,
        diff_ctx:    DiffContext,
        instruction: str = "",
    ) -> PRDraft:
        self.log("Drafting GitHub Pull Request…")

        hints_block       = "\n".join(f"- {h}" for h in plan.draft_hints)
        files_block       = "\n".join(f"- {f}" for f in diff_ctx.files_changed)
        instruction_block = f"\nUSER INSTRUCTION:\n{instruction}\n" if instruction else ""
        diff_preview      = diff_ctx.diff_text[:3000]

        prompt = f"""You are a senior engineer writing a professional GitHub Pull Request description.

PLAN:
Scope:     {plan.scope}
Rationale: {plan.rationale}
{instruction_block}
REVIEW:
Summary:  {review.summary}
Category: {review.category}
Risk:     {review.risk}
Branch:   {diff_ctx.branch}

FILES CHANGED:
{files_block}

DIFF PREVIEW:
{diff_preview}

WRITER HINTS:
{hints_block}

Write a clear, professional PR description. Respond ONLY with valid JSON:
{{
  "title": "PR title (max 80 chars, imperative mood: Add/Fix/Refactor/Update)",
  "summary": "2-3 paragraph summary of what and why",
  "files_affected": ["file1.py", "file2.js"],
  "behavior_change": "what changes for end users or developers",
  "test_plan": "concrete, specific steps to test this change",
  "risk_level": "low|medium|high",
  "base_branch": "main",
  "labels": ["enhancement", "bug", "refactor"]
}}"""

        self.log("Calling LLM for PR draft…")
        raw  = self.chat([{"role": "user", "content": prompt}], temperature=0.4)
        data = self.parse_json(raw)

        if not data or not data.get("title"):
            self.log("Warning: using fallback PR structure")
            data = {
                "title":           f"[{review.category.upper()}] {review.summary[:60]}",
                "summary":         review.summary,
                "files_affected":  diff_ctx.files_changed,
                "behavior_change": "See diff for details",
                "test_plan":       "Run existing test suite",
                "risk_level":      review.risk,
                "base_branch":     "main",
                "labels":          [review.category],
            }

        data["files_affected"] = data.get("files_affected") or diff_ctx.files_changed
        draft = PRDraft.from_dict(data)
        self.log(f'PR draft ready: "{draft.title}"')
        return draft

    # ── Improve existing Issue/PR ───────────────────────────────────────────────

    def improve(
        self,
        number:         int,
        kind:           str,
        original_title: str,
        original_body:  str,
    ) -> ImprovementResult:
        self.log(f"Analyzing existing {kind} #{number}…")

        prompt = f"""You are a senior engineer improving an existing GitHub {kind.upper()}.

ORIGINAL TITLE: {original_title}

ORIGINAL BODY:
{original_body[:4000]}

Step 1 — CRITIQUE (be specific and evidence-based):
Identify exactly what is unclear, missing, or vague.

Step 2 — IMPROVE:
Write a complete, professional improved version.

Respond ONLY with valid JSON:
{{
  "critique": [
    "specific problem 1 — why it is a problem",
    "specific problem 2",
    "specific problem 3"
  ],
  "improved_title": "better, clearer, more actionable title",
  "improved_body": "complete improved body in GitHub Markdown — all sections included",
  "changes_made": [
    "change 1 description",
    "change 2 description"
  ]
}}"""

        self.log(f"Calling LLM to critique and rewrite {kind}…")
        raw  = self.chat([{"role": "user", "content": prompt}], temperature=0.4)
        data = self.parse_json(raw)

        if not data:
            data = {
                "critique":       ["Could not generate critique"],
                "improved_title": original_title,
                "improved_body":  original_body,
                "changes_made":   [],
            }

        result = ImprovementResult(
            original_number = number,
            kind            = kind,
            critique        = data.get("critique", []),
            improved_title  = data.get("improved_title", original_title),
            improved_body   = data.get("improved_body", original_body),
            changes_made    = data.get("changes_made", []),
        )
        self.log(
            f"Improvement ready — {len(result.critique)} critique points, "
            f"{len(result.changes_made)} changes"
        )
        return result

    def _fetch_github_item(self, number: int, kind: str) -> tuple[str, str]:
        """Fetch issue/PR content via MCP."""
        self.log(f"[MCP] github_get_{kind} #{number}")
        tool_name = f"github_get_{kind}"
        data      = self.mcp.call_tool(tool_name, {"number": number})
        if "error" in data:
            raise RuntimeError(f"GitHub error: {data['error']}")
        return data.get("title", ""), data.get("body", "")


class WriterA2AServer(A2AServer):
    def __init__(self, cfg: Config):
        self.cfg   = cfg
        self.agent = WriterAgent(cfg, "Writer")
        super().__init__(port=cfg.WRITER_PORT, host=cfg.A2A_HOST)

    def get_agent_card(self) -> AgentCard:
        return AgentCard(
            name        = "Writer",
            description = (
                "Drafts GitHub Issues and Pull Requests from review/plan context "
                "or explicit instructions. Also improves existing Issues/PRs via "
                "a critique-first approach."
            ),
            url         = self.cfg.WRITER_URL,
            capabilities= AgentCapabilities(streaming=True),
            skills      = [
                AgentSkill(
                    id      = "draft_issue",
                    name    = "Draft Issue",
                    description = "Create a structured GitHub Issue from review findings",
                    tags    = ["issue", "draft"],
                    examples= ["Draft issue for missing input validation"],
                ),
                AgentSkill(
                    id      = "draft_pr",
                    name    = "Draft PR",
                    description = "Create a structured GitHub PR description",
                    tags    = ["pr", "draft"],
                    examples= ["Draft PR for refactored pricing logic"],
                ),
                AgentSkill(
                    id      = "improve",
                    name    = "Improve Issue/PR",
                    description = "Critique and rewrite an existing Issue or PR",
                    tags    = ["improve", "rewrite"],
                    examples= ["Improve issue #42", "Improve PR #17"],
                ),
            ],
        )

    async def handle_task(self, task_req: SendTaskRequest) -> Task:
        task_id = task_req.id
        data    = task_req.message.data() or {}
        mode    = data.get("mode", "draft_issue")

        def _run():
            if mode == "draft_issue":
                plan     = PlanResult.from_dict(data.get("plan", {}))
                review   = ReviewResult.from_dict(data.get("review", {}))
                diff_ctx = DiffContext.from_dict(data.get("diff_ctx", {}))
                instr    = data.get("instruction", "") or task_req.message.text()
                draft    = self.agent.draft_issue(plan, review, diff_ctx, instr)
                return {"draft_issue": draft.to_dict()}, f"[Writer] Issue draft ready: \"{draft.title}\""

            elif mode == "draft_pr":
                plan     = PlanResult.from_dict(data.get("plan", {}))
                review   = ReviewResult.from_dict(data.get("review", {}))
                diff_ctx = DiffContext.from_dict(data.get("diff_ctx", {}))
                instr    = data.get("instruction", "") or task_req.message.text()
                draft    = self.agent.draft_pr(plan, review, diff_ctx, instr)
                return {"draft_pr": draft.to_dict()}, f"[Writer] PR draft ready: \"{draft.title}\""

            elif mode == "improve":
                number = data.get("number", 0)
                kind   = data.get("kind", "issue")
                # Fetch via MCP if not pre-provided
                if "original_title" in data:
                    title = data["original_title"]
                    body  = data.get("original_body", "")
                else:
                    title, body = self.agent._fetch_github_item(number, kind)
                result = self.agent.improve(number, kind, title, body)
                return (
                    {"improvement": result.to_dict()},
                    f"[Writer] Improvement ready — {len(result.critique)} critique points",
                )
            else:
                raise ValueError(f"Unknown writer mode: {mode}")

        try:
            output_data, summary = await asyncio.to_thread(_run)
        except Exception as e:
            return build_failed_task(task_id, str(e))

        return build_completed_task(task_id, summary, output_data, "writer_result")


def main():
    cfg    = Config()
    server = WriterA2AServer(cfg)
    server.run()


if __name__ == "__main__":
    main()
