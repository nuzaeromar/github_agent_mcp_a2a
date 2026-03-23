"""
orchestrator/pipeline.py
─────────────────────────────────────────────────────────────────────────────
Pipeline Orchestrator — A2A client coordinating all four agents.

The orchestrator is the ONLY component that knows about agent URLs.
It sends tasks via the A2A protocol and routes results through pipelines.

Pipelines
─────────
  review   → [Reviewer] → [Planner] → AgentReport
  draft    → [Reviewer] → [Planner] → [Writer] → [Gatekeeper] → AgentReport
  approve  → [Gatekeeper.create_*] → AgentReport
  improve  → [Writer.improve] → [Gatekeeper.reflect_improvement] → AgentReport

A2A Flow (example: draft_issue)
────────────────────────────────
  CLI → Orchestrator.draft("issue", "Add rate limiting")
    → A2A POST /tasks/send → Reviewer agent (port 8001)
        [Reviewer] uses MCP tools → git_diff, git_stat, git_branch
        [Reviewer] returns ReviewResult + DiffContext via A2A artifact
    → A2A POST /tasks/send → Planner agent (port 8002)
        [Planner] returns PlanResult via A2A artifact
    → A2A POST /tasks/send → Writer agent (port 8003)
        [Writer] returns IssueDraft via A2A artifact
    → A2A POST /tasks/send → Gatekeeper agent (port 8004)
        [Gatekeeper] returns ReflectionResult via A2A artifact
  ← AgentReport (persisted to state file for approve step)
"""
import json
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from config import Config
from models.schemas import (
    AgentReport, DiffContext, ReviewResult,
    PlanResult, IssueDraft, PRDraft, ImprovementResult, ReflectionResult,
)
from a2a.client import A2AClient


def _emit(fn: Optional[Callable], agent: str, msg: str):
    if fn:
        fn(agent, msg)


class Orchestrator:
    """
    Routes tasks through the A2A agent network.
    All inter-agent communication uses the A2A protocol.
    """

    def __init__(self, cfg: Config):
        self.cfg    = cfg
        self.client = A2AClient(timeout=300)

    # ── Connectivity helpers ────────────────────────────────────────────────────

    def check_agents(self) -> Dict[str, bool]:
        """Return reachability status for all agents."""
        return {
            "mcp_server":  self._check_mcp(),
            "reviewer":    self.client.is_reachable(self.cfg.REVIEWER_URL),
            "planner":     self.client.is_reachable(self.cfg.PLANNER_URL),
            "writer":      self.client.is_reachable(self.cfg.WRITER_URL),
            "gatekeeper":  self.client.is_reachable(self.cfg.GATEKEEPER_URL),
        }

    def _check_mcp(self) -> bool:
        try:
            import requests
            r = requests.get(f"{self.cfg.MCP_URL}/", timeout=3)
            return r.ok
        except Exception:
            return False

    # ── Pipeline 1: Review ──────────────────────────────────────────────────────

    def review(
        self,
        base:         str = "main",
        commit_range: str = "",
        emit: Optional[Callable] = None,
    ) -> AgentReport:
        _emit(emit, "Orchestrator", "Starting review pipeline…")

        # Step 1: Reviewer → ReviewResult + DiffContext
        _emit(emit, "Orchestrator", f"→ A2A: Reviewer agent ({self.cfg.REVIEWER_URL})")
        task = self.client.send_task(
            agent_url    = self.cfg.REVIEWER_URL,
            task_id      = f"review-{uuid.uuid4().hex[:8]}",
            message_text = f"Review changes against {base}",
            message_data = {"base": base, "commit_range": commit_range},
        )
        if not self.client.is_success(task):
            raise RuntimeError(f"Reviewer failed: {self.client.error_message(task)}")

        result_data = self.client.extract_data(task) or {}
        review   = ReviewResult.from_dict(result_data.get("review", {}))
        diff_ctx = DiffContext.from_dict(result_data.get("diff_ctx", {}))
        _emit(emit, "Reviewer",
              f"Review complete — {review.category} | risk: {review.risk} | "
              f"action: {review.recommended_action}")

        # Step 2: Planner → PlanResult
        _emit(emit, "Orchestrator", f"→ A2A: Planner agent ({self.cfg.PLANNER_URL})")
        task = self.client.send_task(
            agent_url    = self.cfg.PLANNER_URL,
            task_id      = f"plan-{uuid.uuid4().hex[:8]}",
            message_text = "Plan action based on review",
            message_data = {"review": review.to_dict(), "diff_ctx": diff_ctx.to_dict()},
        )
        if not self.client.is_success(task):
            raise RuntimeError(f"Planner failed: {self.client.error_message(task)}")

        plan_data = self.client.extract_data(task) or {}
        plan      = PlanResult.from_dict(plan_data.get("plan", {}))
        _emit(emit, "Planner", f"Scope validated — action: {plan.action} | {plan.scope}")

        report        = AgentReport(task="review")
        report.review = review
        report.plan   = plan
        _save_state(self.cfg, report)
        return report

    # ── Pipeline 2: Draft Issue or PR ───────────────────────────────────────────

    def draft(
        self,
        kind:        str,
        instruction: str = "",
        base:        str = "main",
        emit: Optional[Callable] = None,
    ) -> AgentReport:
        _emit(emit, "Orchestrator", f"Starting draft-{kind} pipeline…")

        # Step 1: Reviewer
        _emit(emit, "Orchestrator", f"→ A2A: Reviewer agent ({self.cfg.REVIEWER_URL})")
        task = self.client.send_task(
            agent_url    = self.cfg.REVIEWER_URL,
            task_id      = f"review-{uuid.uuid4().hex[:8]}",
            message_text = f"Review changes for {kind} draft",
            message_data = {"base": base, "commit_range": ""},
        )
        if not self.client.is_success(task):
            raise RuntimeError(f"Reviewer failed: {self.client.error_message(task)}")

        rd       = self.client.extract_data(task) or {}
        review   = ReviewResult.from_dict(rd.get("review", {}))
        diff_ctx = DiffContext.from_dict(rd.get("diff_ctx", {}))
        _emit(emit, "Reviewer",
              f"Review complete — {review.category} | risk: {review.risk}")

        # Step 2: Planner
        _emit(emit, "Orchestrator", f"→ A2A: Planner agent ({self.cfg.PLANNER_URL})")
        task = self.client.send_task(
            agent_url    = self.cfg.PLANNER_URL,
            task_id      = f"plan-{uuid.uuid4().hex[:8]}",
            message_text = instruction or f"Plan {kind} draft",
            message_data = {
                "review":      review.to_dict(),
                "diff_ctx":    diff_ctx.to_dict(),
                "instruction": instruction,
            },
        )
        if not self.client.is_success(task):
            raise RuntimeError(f"Planner failed: {self.client.error_message(task)}")

        pd   = self.client.extract_data(task) or {}
        plan = PlanResult.from_dict(pd.get("plan", {}))
        _emit(emit, "Planner", f"Scope validated — action: {plan.action}")

        # Step 3: Writer
        _emit(emit, "Orchestrator", f"→ A2A: Writer agent ({self.cfg.WRITER_URL})")
        writer_mode = f"draft_{kind}"
        task = self.client.send_task(
            agent_url    = self.cfg.WRITER_URL,
            task_id      = f"write-{uuid.uuid4().hex[:8]}",
            message_text = instruction or f"Draft {kind}",
            message_data = {
                "mode":        writer_mode,
                "plan":        plan.to_dict(),
                "review":      review.to_dict(),
                "diff_ctx":    diff_ctx.to_dict(),
                "instruction": instruction,
            },
        )
        if not self.client.is_success(task):
            raise RuntimeError(f"Writer failed: {self.client.error_message(task)}")

        wd = self.client.extract_data(task) or {}
        draft_issue: Optional[IssueDraft] = None
        draft_pr:    Optional[PRDraft]    = None

        if "draft_issue" in wd:
            draft_issue = IssueDraft.from_dict(wd["draft_issue"])
            _emit(emit, "Writer", f'Issue draft ready: "{draft_issue.title}"')
        elif "draft_pr" in wd:
            draft_pr = PRDraft.from_dict(wd["draft_pr"])
            _emit(emit, "Writer", f'PR draft ready: "{draft_pr.title}"')

        # Step 4: Gatekeeper — Reflection
        _emit(emit, "Orchestrator", f"→ A2A: Gatekeeper agent ({self.cfg.GATEKEEPER_URL})")
        gk_mode = f"reflect_{kind}"
        gk_data: Dict[str, Any] = {"mode": gk_mode}
        if draft_issue:
            gk_data["draft_issue"] = draft_issue.to_dict()
        elif draft_pr:
            gk_data["draft_pr"] = draft_pr.to_dict()

        task = self.client.send_task(
            agent_url    = self.cfg.GATEKEEPER_URL,
            task_id      = f"gate-{uuid.uuid4().hex[:8]}",
            message_text = "Reflect on draft",
            message_data = gk_data,
        )
        if not self.client.is_success(task):
            raise RuntimeError(f"Gatekeeper failed: {self.client.error_message(task)}")

        gd         = self.client.extract_data(task) or {}
        reflection = ReflectionResult.from_dict(gd.get("reflection", {}))
        verdict    = reflection.verdict
        _emit(emit, "Gatekeeper",
              f"Reflection verdict: {verdict}" +
              (" — revision required" if verdict == "FAIL" else " — safe to proceed"))

        report             = AgentReport(task=f"draft_{kind}")
        report.review      = review
        report.plan        = plan
        report.draft_issue = draft_issue
        report.draft_pr    = draft_pr
        report.reflection  = reflection
        _save_state(self.cfg, report)
        return report

    # ── Pipeline 3: Approve ────────────────────────────────────────────────────

    def approve(
        self,
        approved: bool,
        emit: Optional[Callable] = None,
    ) -> AgentReport:
        report = _load_state(self.cfg)
        if not report:
            raise RuntimeError("No pending draft. Run `agent draft` first.")

        report.approved = approved

        if not approved:
            _emit(emit, "Gatekeeper", "Draft rejected. No changes made.")
            _save_state(self.cfg, report)
            return report

        if report.reflection and not report.reflection.safe_to_proceed:
            _emit(emit, "Gatekeeper",
                  "Cannot approve — reflection verdict is FAIL. Revise first.")
            report.approved = False
            return report

        _emit(emit, "Gatekeeper", "Approval received — creating on GitHub via MCP…")
        _emit(emit, "Orchestrator", f"→ A2A: Gatekeeper agent ({self.cfg.GATEKEEPER_URL})")

        try:
            if report.draft_issue:
                d = report.draft_issue
                task = self.client.send_task(
                    agent_url    = self.cfg.GATEKEEPER_URL,
                    task_id      = f"create-{uuid.uuid4().hex[:8]}",
                    message_text = "Create GitHub issue",
                    message_data = {
                        "mode":   "create_issue",
                        "title":  d.title,
                        "body":   d.to_markdown(),
                        "labels": d.labels,
                    },
                )
            elif report.draft_pr:
                d = report.draft_pr
                # Get current branch from reviewer context
                branch = getattr(report, "_branch", "feature-branch")
                if report.review:
                    pass  # branch is stored in diff_ctx, not review
                task = self.client.send_task(
                    agent_url    = self.cfg.GATEKEEPER_URL,
                    task_id      = f"create-{uuid.uuid4().hex[:8]}",
                    message_text = "Create GitHub PR",
                    message_data = {
                        "mode":   "create_pr",
                        "title":  d.title,
                        "body":   d.to_markdown(),
                        "head":   branch,
                        "base":   d.base_branch,
                        "labels": d.labels,
                    },
                )
            elif report.improvement:
                imp = report.improvement
                mode = "update_issue" if imp.kind == "issue" else "update_pr"
                task = self.client.send_task(
                    agent_url    = self.cfg.GATEKEEPER_URL,
                    task_id      = f"update-{uuid.uuid4().hex[:8]}",
                    message_text = f"Update {imp.kind} #{imp.original_number}",
                    message_data = {
                        "mode":   mode,
                        "number": imp.original_number,
                        "title":  imp.improved_title,
                        "body":   imp.improved_body,
                    },
                )
            else:
                raise RuntimeError("No draft or improvement to create.")

            if not self.client.is_success(task):
                raise RuntimeError(self.client.error_message(task))

            gd = self.client.extract_data(task) or {}
            report.github_url = gd.get("github_url", "")
            _emit(emit, "Gatekeeper", f"[tool] GitHub API call successful.")
            _emit(emit, "Gatekeeper", f"Created: {report.github_url}")

        except Exception as e:
            report.error = str(e)
            _emit(emit, "Gatekeeper", f"GitHub API error: {e}")

        _save_state(self.cfg, report)
        return report

    # ── Pipeline 4: Improve ────────────────────────────────────────────────────

    def improve(
        self,
        kind:   str,
        number: int,
        emit: Optional[Callable] = None,
    ) -> AgentReport:
        _emit(emit, "Orchestrator", f"Starting improve-{kind} pipeline for #{number}…")

        # Step 1: Writer — fetch via MCP + critique + rewrite
        _emit(emit, "Reviewer", f"[MCP] Fetching {kind} #{number} from GitHub…")
        _emit(emit, "Orchestrator", f"→ A2A: Writer agent ({self.cfg.WRITER_URL})")
        task = self.client.send_task(
            agent_url    = self.cfg.WRITER_URL,
            task_id      = f"improve-{uuid.uuid4().hex[:8]}",
            message_text = f"Improve {kind} #{number}",
            message_data = {"mode": "improve", "number": number, "kind": kind},
        )
        if not self.client.is_success(task):
            raise RuntimeError(f"Writer failed: {self.client.error_message(task)}")

        wd          = self.client.extract_data(task) or {}
        improvement = ImprovementResult.from_dict(wd.get("improvement", {}))
        _emit(emit, "Reviewer",
              f'Fetched: "{improvement.improved_title[:50]}" — '
              f"{len(improvement.critique)} critique points")
        _emit(emit, "Writer",
              f"Proposed improved structured version.")

        # Step 2: Gatekeeper — reflect on improvement
        _emit(emit, "Orchestrator", f"→ A2A: Gatekeeper agent ({self.cfg.GATEKEEPER_URL})")
        task = self.client.send_task(
            agent_url    = self.cfg.GATEKEEPER_URL,
            task_id      = f"gate-{uuid.uuid4().hex[:8]}",
            message_text = f"Reflect on {kind} improvement",
            message_data = {
                "mode":        "reflect_improvement",
                "improvement": improvement.to_dict(),
            },
        )
        if not self.client.is_success(task):
            raise RuntimeError(f"Gatekeeper failed: {self.client.error_message(task)}")

        gd         = self.client.extract_data(task) or {}
        reflection = ReflectionResult.from_dict(gd.get("reflection", {}))
        _emit(emit, "Gatekeeper", f"Reflection verdict: {reflection.verdict}.")

        improvement.reflection = reflection
        report             = AgentReport(task=f"improve_{kind}")
        report.improvement = improvement
        report.reflection  = reflection
        _save_state(self.cfg, report)
        return report


# ── State persistence ───────────────────────────────────────────────────────────

def _save_state(cfg: Config, report: AgentReport) -> None:
    try:
        Path(cfg.STATE_FILE).write_text(
            json.dumps(report.to_dict(), indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def _load_state(cfg: Config) -> Optional[AgentReport]:
    try:
        path = Path(cfg.STATE_FILE)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return AgentReport.from_dict(data)
    except Exception:
        return None
