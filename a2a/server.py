"""
a2a/server.py
─────────────────────────────────────────────────────────────────────────────
Base A2A agent server.

Each agent (Reviewer, Planner, Writer, Gatekeeper) embeds this mixin to
expose the standard A2A HTTP surface:

  GET  /.well-known/agent.json   → AgentCard (capability discovery)
  POST /tasks/send               → submit task, receive completed Task
  POST /tasks/sendSubscribe      → submit task, stream SSE events
  GET  /health                   → liveness probe

Usage
─────
    class MyAgent(A2AServer):
        def get_agent_card(self) -> AgentCard: ...
        async def handle_task(self, task_req: SendTaskRequest) -> Task: ...

    agent = MyAgent(cfg, port=8001)
    agent.run()   # blocks — starts uvicorn
"""
import asyncio
import json
import uuid
from abc import ABC, abstractmethod
from typing import AsyncGenerator

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError

from a2a.protocol import (
    AgentCard, Task, TaskState, TaskStatus, SendTaskRequest,
    Message, TextPart, DataPart, Artifact, make_text_part,
)


class A2AServer(ABC):
    """
    Abstract base for all A2A agent servers.
    Subclasses implement:
      - get_agent_card() → AgentCard
      - handle_task()    → Task   (the actual agent logic)
    """

    def __init__(self, port: int, host: str = "127.0.0.1"):
        self.port = port
        self.host = host
        self.app  = self._build_app()

    def _build_app(self) -> FastAPI:
        app = FastAPI(title=f"A2A Agent — {self.__class__.__name__}")

        # ── Agent discovery ────────────────────────────────────────────────────
        @app.get("/.well-known/agent.json")
        def agent_card():
            return self.get_agent_card().model_dump()

        # ── Health ─────────────────────────────────────────────────────────────
        @app.get("/health")
        def health():
            card = self.get_agent_card()
            return {"status": "ok", "agent": card.name, "url": card.url}

        # ── tasks/send (non-streaming) ─────────────────────────────────────────
        @app.post("/tasks/send")
        async def tasks_send(request: Request) -> JSONResponse:
            try:
                body = await request.json()
                task_req = SendTaskRequest(**body)
            except (ValidationError, Exception) as e:
                return JSONResponse(
                    {"error": {"code": -32600, "message": str(e)}},
                    status_code=400,
                )

            try:
                task = await self.handle_task(task_req)
            except Exception as e:
                task = Task(
                    id     = task_req.id,
                    status = TaskStatus(
                        state   = TaskState.FAILED,
                        message = Message(role="agent",
                                          parts=[make_text_part(str(e))]),
                    ),
                )

            return JSONResponse({"task": task.model_dump()})

        # ── tasks/sendSubscribe (SSE streaming) ────────────────────────────────
        @app.post("/tasks/sendSubscribe")
        async def tasks_send_subscribe(request: Request):
            try:
                body = await request.json()
                task_req = SendTaskRequest(**body)
            except Exception as e:
                return JSONResponse({"error": str(e)}, status_code=400)

            async def event_stream() -> AsyncGenerator[str, None]:
                # Emit "working" status immediately
                working_event = {
                    "id":     task_req.id,
                    "status": {"state": TaskState.WORKING.value},
                }
                yield f"data: {json.dumps(working_event)}\n\n"

                try:
                    task = await self.handle_task(task_req)
                except Exception as e:
                    fail_event = {
                        "id":     task_req.id,
                        "status": {"state": TaskState.FAILED.value,
                                   "message": {"role": "agent",
                                               "parts": [{"type": "text",
                                                           "text": str(e)}]}},
                    }
                    yield f"data: {json.dumps(fail_event)}\n\n"
                    return

                # Emit each artifact as a streaming event
                for artifact in task.artifacts:
                    artifact_event = {
                        "id":       task.id,
                        "artifact": artifact.model_dump(),
                    }
                    yield f"data: {json.dumps(artifact_event)}\n\n"

                # Final completed event
                final_event = {
                    "id":     task.id,
                    "status": {"state": TaskState.COMPLETED.value},
                    "final":  True,
                }
                yield f"data: {json.dumps(final_event)}\n\n"

            return StreamingResponse(event_stream(), media_type="text/event-stream")

        return app

    @abstractmethod
    def get_agent_card(self) -> AgentCard:
        """Return the AgentCard describing this agent."""

    @abstractmethod
    async def handle_task(self, task_req: SendTaskRequest) -> Task:
        """
        Process an incoming task and return the completed Task.
        Must be async — use asyncio.to_thread for blocking LLM/MCP calls.
        """

    def run(self):
        """Start the uvicorn server (blocking)."""
        card = self.get_agent_card()
        print(f"[{card.name}] A2A server starting on {self.host}:{self.port}")
        uvicorn.run(self.app, host=self.host, port=self.port, log_level="warning")


# ── Helper builders ─────────────────────────────────────────────────────────────

def build_completed_task(
    task_id: str,
    text_output: str,
    data_output: dict,
    artifact_name: str = "result",
) -> Task:
    """Build a completed Task with both text and data artifacts."""
    artifacts = []

    if text_output:
        artifacts.append(Artifact(
            name  = f"{artifact_name}_text",
            index = 0,
            parts = [TextPart(type="text", text=text_output)],
        ))

    if data_output:
        artifacts.append(Artifact(
            name  = artifact_name,
            index = 1,
            parts = [DataPart(type="data", data=data_output)],
        ))

    return Task(
        id        = task_id,
        status    = TaskStatus(state=TaskState.COMPLETED),
        artifacts = artifacts,
    )


def build_failed_task(task_id: str, error_message: str) -> Task:
    return Task(
        id     = task_id,
        status = TaskStatus(
            state   = TaskState.FAILED,
            message = Message(role="agent", parts=[make_text_part(error_message)]),
        ),
    )
