"""
config.py
Central configuration for the GitHub Review Agent (MCP + A2A edition).
All values can be overridden via environment variables.
"""
import os


class Config:
    # ── LLM ───────────────────────────────────────────────────────────────────
    # Provider: "anthropic" or "ollama"
    LLM_PROVIDER:    str = os.getenv("LLM_PROVIDER", "anthropic")

    # Anthropic (used when LLM_PROVIDER=anthropic)
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
    ANTHROPIC_MODEL:   str = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5")

    # Ollama (used when LLM_PROVIDER=ollama)
    OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    OLLAMA_MODEL:    str = os.getenv("OLLAMA_MODEL", "llama3.2:3b")

    # ── GitHub ─────────────────────────────────────────────────────────────────
    GITHUB_TOKEN: str = os.getenv("GITHUB_TOKEN", "")
    GITHUB_OWNER: str = os.getenv("GITHUB_OWNER", "")
    GITHUB_REPO:  str = os.getenv("GITHUB_REPO", "")

    # ── Git repo ───────────────────────────────────────────────────────────────
    REPO_PATH: str = os.getenv("REPO_PATH", ".")

    # ── Agent behaviour ────────────────────────────────────────────────────────
    DRY_RUN:        bool = os.getenv("DRY_RUN", "true").lower() != "false"
    AUTO_APPROVE:   bool = os.getenv("AUTO_APPROVE", "false").lower() == "true"
    MAX_DIFF_CHARS: int  = int(os.getenv("MAX_DIFF_CHARS", "8000"))

    # ── MCP Server ─────────────────────────────────────────────────────────────
    MCP_HOST: str = os.getenv("MCP_HOST", "127.0.0.1")
    MCP_PORT: int = int(os.getenv("MCP_PORT", "8500"))

    @property
    def MCP_URL(self) -> str:
        return f"http://{self.MCP_HOST}:{self.MCP_PORT}"

    # ── A2A Agent ports ────────────────────────────────────────────────────────
    A2A_HOST:            str = os.getenv("A2A_HOST", "127.0.0.1")
    REVIEWER_PORT:       int = int(os.getenv("REVIEWER_PORT", "8001"))
    PLANNER_PORT:        int = int(os.getenv("PLANNER_PORT", "8002"))
    WRITER_PORT:         int = int(os.getenv("WRITER_PORT", "8003"))
    GATEKEEPER_PORT:     int = int(os.getenv("GATEKEEPER_PORT", "8004"))
    ORCHESTRATOR_PORT:   int = int(os.getenv("ORCHESTRATOR_PORT", "8000"))

    @property
    def REVIEWER_URL(self)     -> str: return f"http://{self.A2A_HOST}:{self.REVIEWER_PORT}"
    @property
    def PLANNER_URL(self)      -> str: return f"http://{self.A2A_HOST}:{self.PLANNER_PORT}"
    @property
    def WRITER_URL(self)       -> str: return f"http://{self.A2A_HOST}:{self.WRITER_PORT}"
    @property
    def GATEKEEPER_URL(self)   -> str: return f"http://{self.A2A_HOST}:{self.GATEKEEPER_PORT}"
    @property
    def ORCHESTRATOR_URL(self) -> str: return f"http://{self.A2A_HOST}:{self.ORCHESTRATOR_PORT}"

    # ── Persistence ────────────────────────────────────────────────────────────
    STATE_FILE: str = os.getenv("STATE_FILE", ".agent_state.json")
    LOG_FILE:   str = os.getenv("LOG_FILE",   "agent.log")
