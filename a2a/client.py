"""
a2a/client.py
─────────────────────────────────────────────────────────────────────────────
A2A protocol client.

Used by the Orchestrator to send tasks to A2A agent servers and retrieve
their structured results.

Interface
─────────
    client = A2AClient()

    # Discover an agent
    card = client.get_agent_card("http://localhost:8001")

    # Send a task (blocking)
    task = client.send_task(
        agent_url   = "http://localhost:8001",
        task_id     = "review-001",
        message_text= "Analyze the diff",
        message_data= {"diff_ctx": {...}, "base": "main"},
    )

    # Extract results
    result_data = client.extract_data(task)   # → dict or None
    result_text = client.extract_text(task)   # → str
"""
import json
import uuid
from typing import Any, Dict, Optional

import requests

from a2a.protocol import (
    Task, TaskState, Message, TextPart, DataPart,
    SendTaskRequest, make_text_part, make_data_part,
)


class A2AClient:
    """Synchronous A2A task client."""

    def __init__(self, timeout: int = 300):
        self.timeout = timeout

    # ── Discovery ──────────────────────────────────────────────────────────────

    def get_agent_card(self, agent_url: str) -> Optional[dict]:
        """Fetch the agent's capability card."""
        try:
            r = requests.get(
                f"{agent_url.rstrip('/')}/.well-known/agent.json",
                timeout=10,
            )
            r.raise_for_status()
            return r.json()
        except Exception as e:
            return None

    def is_reachable(self, agent_url: str) -> bool:
        """Check if an A2A agent is reachable."""
        try:
            r = requests.get(f"{agent_url.rstrip('/')}/health", timeout=5)
            return r.ok
        except Exception:
            return False

    # ── Task submission ─────────────────────────────────────────────────────────

    def send_task(
        self,
        agent_url:    str,
        task_id:      Optional[str] = None,
        message_text: str = "",
        message_data: Optional[Dict[str, Any]] = None,
        session_id:   Optional[str] = None,
        metadata:     Optional[Dict[str, Any]] = None,
    ) -> Task:
        """
        Send a task to an A2A agent and wait for the completed Task.

        Both text and data can be sent — data carries structured inputs
        (e.g. DiffContext, PlanResult) while text carries human instructions.
        """
        task_id = task_id or str(uuid.uuid4())

        parts = []
        if message_text:
            parts.append({"type": "text", "text": message_text})
        if message_data:
            parts.append({"type": "data", "data": message_data})

        if not parts:
            parts.append({"type": "text", "text": "execute"})

        payload = {
            "id":        task_id,
            "sessionId": session_id,
            "message":   {"role": "user", "parts": parts},
            "metadata":  metadata or {},
        }

        try:
            resp = requests.post(
                f"{agent_url.rstrip('/')}/tasks/send",
                json    = payload,
                timeout = self.timeout,
            )
            resp.raise_for_status()
            body = resp.json()
        except requests.exceptions.Timeout:
            return _error_task(task_id, f"Agent at {agent_url} timed out after {self.timeout}s")
        except requests.exceptions.ConnectionError:
            return _error_task(task_id, f"Cannot connect to agent at {agent_url}")
        except Exception as e:
            return _error_task(task_id, f"HTTP error: {e}")

        if "error" in body:
            return _error_task(task_id, body["error"].get("message", "Unknown error"))

        return _parse_task(body.get("task", {}))

    # ── Result extraction ───────────────────────────────────────────────────────

    def extract_data(self, task: Task) -> Optional[Dict[str, Any]]:
        """Extract the first DataPart from the task's artifacts."""
        for artifact in task.artifacts:
            for part in artifact.parts:
                if isinstance(part, DataPart):
                    return part.data
                if isinstance(part, dict) and part.get("type") == "data":
                    return part.get("data")
        return None

    def extract_text(self, task: Task) -> str:
        """Extract all TextPart content from the task's artifacts."""
        texts = []
        for artifact in task.artifacts:
            for part in artifact.parts:
                if isinstance(part, TextPart):
                    texts.append(part.text)
                elif isinstance(part, dict) and part.get("type") == "text":
                    texts.append(part.get("text", ""))
        return "\n".join(texts)

    def is_success(self, task: Task) -> bool:
        return task.status.state == TaskState.COMPLETED

    def error_message(self, task: Task) -> str:
        if task.status.message:
            return task.status.message.text()
        return f"Task failed with state: {task.status.state}"


# ── Helpers ─────────────────────────────────────────────────────────────────────

def _parse_task(d: dict) -> Task:
    """Reconstruct a Task from a JSON dict returned by the agent."""
    from a2a.protocol import (
        Task, TaskStatus, TaskState, Message, Artifact,
        TextPart, DataPart,
    )

    def parse_parts(raw_parts):
        parts = []
        for p in raw_parts or []:
            if p.get("type") == "text":
                parts.append(TextPart(type="text", text=p.get("text", "")))
            elif p.get("type") == "data":
                parts.append(DataPart(type="data", data=p.get("data", {})))
        return parts

    raw_status = d.get("status", {})
    raw_msg    = raw_status.get("message")
    status_msg = None
    if raw_msg:
        status_msg = Message(role=raw_msg.get("role", "agent"),
                             parts=parse_parts(raw_msg.get("parts", [])))

    status = TaskStatus(
        state   = TaskState(raw_status.get("state", "completed")),
        message = status_msg,
    )

    artifacts = []
    for a in d.get("artifacts", []):
        artifacts.append(Artifact(
            name  = a.get("name"),
            index = a.get("index", 0),
            parts = parse_parts(a.get("parts", [])),
        ))

    messages = []
    for m in d.get("messages", []):
        messages.append(Message(
            role  = m.get("role", "agent"),
            parts = parse_parts(m.get("parts", [])),
        ))

    return Task(
        id         = d.get("id", str(uuid.uuid4())),
        session_id = d.get("sessionId"),
        status     = status,
        artifacts  = artifacts,
        messages   = messages,
        metadata   = d.get("metadata", {}),
    )


def _error_task(task_id: str, message: str) -> Task:
    from a2a.protocol import Task, TaskStatus, TaskState, Message, make_text_part
    return Task(
        id     = task_id,
        status = TaskStatus(
            state   = TaskState.FAILED,
            message = Message(role="agent", parts=[make_text_part(message)]),
        ),
    )
