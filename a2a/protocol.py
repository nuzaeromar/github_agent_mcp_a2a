"""
a2a/protocol.py
─────────────────────────────────────────────────────────────────────────────
Agent-to-Agent (A2A) Protocol data models.

Based on the A2A specification (https://google.github.io/A2A):
  - AgentCard     → capability declaration (/.well-known/agent.json)
  - Task          → unit of work sent between agents
  - TaskStatus    → lifecycle state (submitted → working → completed / failed)
  - Message       → role + content parts (user / agent)
  - Part          → typed content: text | data
  - Artifact      → final structured output from an agent
"""
from __future__ import annotations
from enum import Enum
from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, Field


# ── Task lifecycle ──────────────────────────────────────────────────────────────

class TaskState(str, Enum):
    SUBMITTED  = "submitted"
    WORKING    = "working"
    COMPLETED  = "completed"
    FAILED     = "failed"
    CANCELED   = "canceled"
    INPUT_REQUIRED = "input-required"


# ── Content parts ───────────────────────────────────────────────────────────────

class TextPart(BaseModel):
    type: str = "text"
    text: str


class DataPart(BaseModel):
    """Carries structured JSON data between agents."""
    type: str  = "data"
    data: Dict[str, Any] = Field(default_factory=dict)


Part = Union[TextPart, DataPart]


def make_text_part(text: str) -> TextPart:
    return TextPart(type="text", text=text)


def make_data_part(data: dict) -> DataPart:
    return DataPart(type="data", data=data)


# ── Messages ────────────────────────────────────────────────────────────────────

class Message(BaseModel):
    role:  str        = "user"       # "user" | "agent"
    parts: List[Part] = Field(default_factory=list)

    def text(self) -> str:
        return "\n".join(p.text for p in self.parts if isinstance(p, TextPart))

    def data(self) -> Optional[Dict[str, Any]]:
        for p in self.parts:
            if isinstance(p, DataPart):
                return p.data
        return None

    def model_dump(self, **kwargs):
        return {
            "role":  self.role,
            "parts": [p.model_dump() for p in self.parts],
        }


# ── Artifacts ───────────────────────────────────────────────────────────────────

class Artifact(BaseModel):
    """Final output produced by an agent task."""
    name:  Optional[str] = None
    parts: List[Part]    = Field(default_factory=list)
    index: int           = 0

    def text(self) -> str:
        return "\n".join(p.text for p in self.parts if isinstance(p, TextPart))

    def data(self) -> Optional[Dict[str, Any]]:
        for p in self.parts:
            if isinstance(p, DataPart):
                return p.data
        return None

    def model_dump(self, **kwargs):
        return {
            "name":  self.name,
            "index": self.index,
            "parts": [p.model_dump() for p in self.parts],
        }


# ── Task ─────────────────────────────────────────────────────────────────────────

class TaskStatus(BaseModel):
    state:   TaskState = TaskState.SUBMITTED
    message: Optional[Message] = None

    def model_dump(self, **kwargs):
        d: Dict[str, Any] = {"state": self.state.value}
        if self.message:
            d["message"] = self.message.model_dump()
        return d


class Task(BaseModel):
    id:         str
    session_id: Optional[str]    = None
    status:     TaskStatus       = Field(default_factory=TaskStatus)
    messages:   List[Message]    = Field(default_factory=list)
    artifacts:  List[Artifact]   = Field(default_factory=list)
    metadata:   Dict[str, Any]   = Field(default_factory=dict)

    def model_dump(self, **kwargs):
        return {
            "id":         self.id,
            "sessionId":  self.session_id,
            "status":     self.status.model_dump(),
            "messages":   [m.model_dump() for m in self.messages],
            "artifacts":  [a.model_dump() for a in self.artifacts],
            "metadata":   self.metadata,
        }


# ── Agent Card ───────────────────────────────────────────────────────────────────

class AgentCapabilities(BaseModel):
    streaming:         bool = False
    push_notifications: bool = False
    state_transition_history: bool = False


class AgentSkill(BaseModel):
    id:          str
    name:        str
    description: str
    tags:        List[str]       = Field(default_factory=list)
    examples:    List[str]       = Field(default_factory=list)


class AgentCard(BaseModel):
    """
    Describes an A2A agent — returned at GET /.well-known/agent.json.
    Enables agent discovery and capability negotiation.
    """
    name:           str
    description:    str
    url:            str
    version:        str                = "1.0.0"
    capabilities:   AgentCapabilities  = Field(default_factory=AgentCapabilities)
    skills:         List[AgentSkill]   = Field(default_factory=list)
    default_input_modes:  List[str]    = Field(default_factory=lambda: ["text", "data"])
    default_output_modes: List[str]    = Field(default_factory=lambda: ["text", "data"])


# ── Request / Response models ─────────────────────────────────────────────────────

class SendTaskRequest(BaseModel):
    """POST body for /tasks/send and /tasks/sendSubscribe."""
    id:             str
    session_id:     Optional[str] = None
    message:        Message
    history_length: Optional[int] = None
    metadata:       Dict[str, Any] = Field(default_factory=dict)

    class Config:
        populate_by_name = True


class SendTaskResponse(BaseModel):
    task: Task
