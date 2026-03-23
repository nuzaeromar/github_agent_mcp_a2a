"""
agents/reviewer.py
─────────────────────────────────────────────────────────────────────────────
Reviewer Agent  — A2A Server on port 8001
Pattern: Tool Use + Planning kickoff

Responsibilities
────────────────
  1. Accepts a task with {base, commit_range} or a pre-fetched diff_ctx
  2. Uses MCP tools (git_diff, git_changed_files, git_stat, git_branch)
     to gather real diff data — no fabrication
  3. Sends diff to LLM for analysis
  4. Returns structured ReviewResult + DiffContext via A2A artifact

A2A task input (data part):
  {
    "base":         "main",
    "commit_range": "",          // optional, overrides base
    "diff_ctx":     {...}        // optional pre-fetched context
  }

A2A task output (data artifact):
  {
    "review":   { ReviewResult fields },
    "diff_ctx": { DiffContext fields  }
  }
"""
import asyncio
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from config import Config
from models.schemas import ReviewResult, DiffContext
from agents.base_agent import BaseAgent
from a2a.server import A2AServer, build_completed_task, build_failed_task
from a2a.protocol import (
    AgentCard, AgentCapabilities, AgentSkill, SendTaskRequest,
    Task, make_text_part, make_data_part,
)


class ReviewerAgent(BaseAgent):
    """Core logic — separated from A2A transport."""

    def run(self, diff_ctx: DiffContext) -> ReviewResult:
        self.log(f"Analyzing diff — {len(diff_ctx.files_changed)} file(s) changed")
        self.log(f"[MCP] diff stats: +{diff_ctx.insertions} -{diff_ctx.deletions} lines")

        diff_preview = diff_ctx.diff_text[:self.cfg.MAX_DIFF_CHARS]
        if len(diff_ctx.diff_text) > self.cfg.MAX_DIFF_CHARS:
            diff_preview += "\n... [diff truncated]"

        files_list = "\n".join(f"  - {f}" for f in diff_ctx.files_changed) or "  (none)"

        prompt = f"""You are a senior software engineer doing a thorough code review.

Analyze the following git diff carefully and produce a structured analysis.

COMMIT RANGE: {diff_ctx.commit_range}
BRANCH: {diff_ctx.branch}
FILES CHANGED:
{files_list}
INSERTIONS: {diff_ctx.insertions}
DELETIONS: {diff_ctx.deletions}

GIT DIFF:
{diff_preview}

Respond ONLY with valid JSON — no markdown, no explanation:
{{
  "summary": "one-paragraph summary of what changed and why it matters",
  "issues_found": ["specific issue 1 with file/line reference", "issue 2"],
  "category": "feature|bugfix|refactor|docs|test|config|unknown",
  "risk": "low|medium|high",
  "recommended_action": "create_issue|create_pr|no_action",
  "justification": "evidence-based reason for this recommendation",
  "files_reviewed": ["file1.py", "file2.js"]
}}"""

        self.log("Calling LLM for analysis…")
        raw  = self.chat([{"role": "user", "content": prompt}], temperature=0.2)
        data = self.parse_json(raw)

        if not data:
            self.log("Warning: LLM returned unparseable JSON — using fallback")
            data = {
                "summary":            raw[:300],
                "issues_found":       ["Could not parse structured analysis"],
                "category":           "unknown",
                "risk":               "medium",
                "recommended_action": "no_action",
                "justification":      "Parse error — manual review recommended",
                "files_reviewed":     diff_ctx.files_changed,
            }

        result = ReviewResult.from_dict(data)
        result.files_reviewed = result.files_reviewed or diff_ctx.files_changed
        self.log(
            f"Review complete — category: {result.category} | "
            f"risk: {result.risk} | action: {result.recommended_action}"
        )
        return result

    def _gather_diff(self, base: str, commit_range: str) -> DiffContext:
        """Use MCP tools to gather git diff data."""
        self.log(f"[MCP] git_branch")
        branch_data = self.mcp.call_tool("git_branch")
        branch      = branch_data.get("branch", "unknown")

        if commit_range:
            self.log(f"[MCP] git_diff_range {commit_range}")
            diff_data  = self.mcp.call_tool("git_diff_range", {"commit_range": commit_range})
            diff_text  = diff_data.get("diff", "")
            # Parse changed files from the range diff
            self.log(f"[MCP] git_changed_files (range)")
            # Use a broader git_stat for ranges too
            files_changed = [
                line.split("b/")[-1]
                for line in diff_text.splitlines()
                if line.startswith("diff --git")
            ]
            label      = commit_range
            insertions = diff_text.count("\n+")
            deletions  = diff_text.count("\n-")
        else:
            self.log(f"[MCP] git_diff base={base}")
            diff_data  = self.mcp.call_tool("git_diff", {"base": base})
            diff_text  = diff_data.get("diff", "")

            self.log(f"[MCP] git_changed_files base={base}")
            files_data    = self.mcp.call_tool("git_changed_files", {"base": base})
            files_changed = files_data.get("files", [])

            self.log(f"[MCP] git_stat base={base}")
            stat_data  = self.mcp.call_tool("git_stat", {"base": base})
            insertions = stat_data.get("insertions", 0)
            deletions  = stat_data.get("deletions", 0)
            label      = f"HEAD vs {base}"

        self.log(
            f"[MCP] {len(files_changed)} file(s) changed, "
            f"+{insertions} -{deletions} lines"
        )
        return DiffContext(
            diff_text     = diff_text,
            files_changed = files_changed,
            insertions    = insertions,
            deletions     = deletions,
            commit_range  = label,
            branch        = branch,
        )


class ReviewerA2AServer(A2AServer):
    """A2A transport wrapper for ReviewerAgent."""

    def __init__(self, cfg: Config):
        self.cfg   = cfg
        self.agent = ReviewerAgent(cfg, "Reviewer")
        super().__init__(port=cfg.REVIEWER_PORT, host=cfg.A2A_HOST)

    def get_agent_card(self) -> AgentCard:
        return AgentCard(
            name        = "Reviewer",
            description = (
                "Analyzes git diffs using MCP tools and produces a structured "
                "ReviewResult with category, risk, issues, and recommended action."
            ),
            url         = self.cfg.REVIEWER_URL,
            capabilities= AgentCapabilities(streaming=True),
            skills      = [
                AgentSkill(
                    id          = "review_diff",
                    name        = "Review Git Diff",
                    description = "Fetch and analyze a git diff via MCP tools",
                    tags        = ["git", "code-review", "diff"],
                    examples    = [
                        "Review changes against main",
                        "Review commit range HEAD~3..HEAD",
                    ],
                )
            ],
        )

    async def handle_task(self, task_req: SendTaskRequest) -> Task:
        task_id = task_req.id
        data    = task_req.message.data() or {}

        def _run():
            # Check if diff_ctx was pre-provided (e.g. by orchestrator)
            if "diff_ctx" in data:
                diff_ctx = DiffContext.from_dict(data["diff_ctx"])
            else:
                base         = data.get("base", "main")
                commit_range = data.get("commit_range", "")
                diff_ctx     = self.agent._gather_diff(base, commit_range)

            review = self.agent.run(diff_ctx)
            return review, diff_ctx

        try:
            review, diff_ctx = await asyncio.to_thread(_run)
        except Exception as e:
            return build_failed_task(task_id, str(e))

        output_data = {
            "review":   review.to_dict(),
            "diff_ctx": diff_ctx.to_dict(),
        }
        summary = (
            f"Review complete — {review.category} | risk: {review.risk} | "
            f"action: {review.recommended_action}\n{review.summary}"
        )
        return build_completed_task(task_id, summary, output_data, "review_result")


def main():
    cfg    = Config()
    server = ReviewerA2AServer(cfg)
    server.run()


if __name__ == "__main__":
    main()
