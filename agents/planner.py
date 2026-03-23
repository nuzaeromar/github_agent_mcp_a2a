"""
agents/planner.py
─────────────────────────────────────────────────────────────────────────────
Planner Agent  — A2A Server on port 8002
Pattern: Planning — structured decision before any drafting begins

Responsibilities
────────────────
  1. Receives ReviewResult + DiffContext + optional user instruction
  2. Validates scope, decides final action (create_issue | create_pr | no_action)
  3. Produces PlanResult with draft_hints for the Writer agent

A2A task input (data part):
  {
    "review":      { ReviewResult fields },
    "diff_ctx":    { DiffContext fields },
    "instruction": "optional user instruction string"
  }

A2A task output (data artifact):
  { "plan": { PlanResult fields } }
"""
import asyncio
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from config import Config
from models.schemas import ReviewResult, DiffContext, PlanResult
from agents.base_agent import BaseAgent
from a2a.server import A2AServer, build_completed_task, build_failed_task
from a2a.protocol import AgentCard, AgentCapabilities, AgentSkill, SendTaskRequest, Task


class PlannerAgent(BaseAgent):
    """Core planning logic."""

    def run(
        self,
        review:      ReviewResult,
        diff_ctx:    DiffContext,
        instruction: str = "",
    ) -> PlanResult:
        self.log("Building action plan…")

        instruction_block = f"\nUSER INSTRUCTION:\n{instruction}\n" if instruction else ""
        issues_block      = "\n".join(f"- {i}" for i in review.issues_found) or "- None"

        prompt = f"""You are a technical project manager deciding the next step after a code review.

REVIEW SUMMARY:
{review.summary}

ISSUES FOUND:
{issues_block}

RECOMMENDED ACTION: {review.recommended_action}
RISK LEVEL:         {review.risk}
CATEGORY:           {review.category}
JUSTIFICATION:      {review.justification}
{instruction_block}
FILES CHANGED: {', '.join(diff_ctx.files_changed[:10])}

Your job:
1. Validate the scope — is the action proportional to the changes?
2. Decide the FINAL action: create_issue | create_pr | no_action
3. Write specific, actionable draft_hints for the Writer agent.

Respond ONLY with valid JSON:
{{
  "action":      "create_issue|create_pr|no_action",
  "scope":       "brief description of exactly what will be created",
  "rationale":   "evidence-based reason for this action",
  "draft_hints": [
    "specific hint 1 — what to include in the draft",
    "specific hint 2",
    "specific hint 3"
  ],
  "risks": ["risk 1", "risk 2"]
}}"""

        self.log("Calling LLM for planning…")
        raw  = self.chat([{"role": "user", "content": prompt}], temperature=0.2)
        data = self.parse_json(raw)

        if not data:
            self.log("Warning: parse failed — using review defaults")
            data = {
                "action":      review.recommended_action,
                "scope":       "Auto-determined from review",
                "rationale":   review.justification,
                "draft_hints": ["Include evidence from diff", "Follow review findings"],
                "risks":       review.issues_found[:2],
            }

        result = PlanResult.from_dict(data)
        self.log(f"Plan validated — action: {result.action} | scope: {result.scope}")
        return result


class PlannerA2AServer(A2AServer):
    def __init__(self, cfg: Config):
        self.cfg   = cfg
        self.agent = PlannerAgent(cfg, "Planner")
        super().__init__(port=cfg.PLANNER_PORT, host=cfg.A2A_HOST)

    def get_agent_card(self) -> AgentCard:
        return AgentCard(
            name        = "Planner",
            description = (
                "Decides what action to take (create_issue, create_pr, no_action) "
                "based on the Reviewer's output. Produces a PlanResult with "
                "scope, rationale, and draft hints for the Writer."
            ),
            url         = self.cfg.PLANNER_URL,
            capabilities= AgentCapabilities(streaming=True),
            skills      = [
                AgentSkill(
                    id          = "plan_action",
                    name        = "Plan Action",
                    description = "Determine next action from a code review result",
                    tags        = ["planning", "decision"],
                    examples    = ["Plan from review: 3 issues found, high risk"],
                )
            ],
        )

    async def handle_task(self, task_req: SendTaskRequest) -> Task:
        task_id = task_req.id
        data    = task_req.message.data() or {}

        def _run():
            review      = ReviewResult.from_dict(data.get("review", {}))
            diff_ctx    = DiffContext.from_dict(data.get("diff_ctx", {}))
            instruction = data.get("instruction", "") or task_req.message.text()
            return self.agent.run(review, diff_ctx, instruction)

        try:
            plan = await asyncio.to_thread(_run)
        except Exception as e:
            return build_failed_task(task_id, str(e))

        summary = f"[Planner] Scope validated — action: {plan.action} | {plan.scope}"
        return build_completed_task(task_id, summary, {"plan": plan.to_dict()}, "plan_result")


def main():
    cfg    = Config()
    server = PlannerA2AServer(cfg)
    server.run()


if __name__ == "__main__":
    main()
