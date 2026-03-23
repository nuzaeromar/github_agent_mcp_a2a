"""
agents/base_agent.py
─────────────────────────────────────────────────────────────────────────────
Base class for all A2A agents.

Provides:
  - MCPClient   → calls tools on the MCP server (git, github)
  - LLMClient   → calls Anthropic API or Ollama for reasoning
  - parse_json  → safe JSON extraction from LLM output
"""
from __future__ import annotations
import json
import re
import sys
import os
from typing import Any, Dict, List, Optional

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from config import Config


# ── MCP Client ──────────────────────────────────────────────────────────────────

class MCPClient:
    """
    Synchronous JSON-RPC 2.0 client for the MCP server.
    Agents call this to invoke git/github tools without knowing their impl.
    """

    def __init__(self, mcp_url: str):
        self.mcp_url  = mcp_url.rstrip("/")
        self._counter = 0
        self._initialized = False

    def _next_id(self) -> int:
        self._counter += 1
        return self._counter

    def _call(self, method: str, params: dict) -> Any:
        payload = {
            "jsonrpc": "2.0",
            "id":      self._next_id(),
            "method":  method,
            "params":  params,
        }
        try:
            resp = requests.post(
                f"{self.mcp_url}/mcp",
                json    = payload,
                timeout = 30,
            )
            resp.raise_for_status()
            body = resp.json()
        except requests.exceptions.ConnectionError:
            raise RuntimeError(
                f"Cannot reach MCP server at {self.mcp_url}. "
                f"Is it running? (python -m mcp_server.server)"
            )
        except Exception as e:
            raise RuntimeError(f"MCP call failed ({method}): {e}")

        if "error" in body:
            raise RuntimeError(f"MCP error: {body['error']['message']}")
        return body.get("result")

    def initialize(self):
        """Perform MCP handshake (idempotent)."""
        if not self._initialized:
            self._call("initialize", {
                "protocolVersion": "2024-11-05",
                "clientInfo":      {"name": "github-agent", "version": "1.0.0"},
                "capabilities":    {},
            })
            self._initialized = True

    def list_tools(self) -> List[dict]:
        self.initialize()
        result = self._call("tools/list", {})
        return result.get("tools", [])

    def call_tool(self, tool_name: str, arguments: dict = {}) -> dict:
        """
        Call a named tool on the MCP server.
        Returns the parsed result dict.
        """
        self.initialize()
        result = self._call("tools/call", {
            "name":      tool_name,
            "arguments": arguments,
        })
        if result.get("isError"):
            content = result.get("content", [{}])
            text    = content[0].get("text", "Tool error") if content else "Tool error"
            raise RuntimeError(f"Tool '{tool_name}' returned error: {text}")

        content = result.get("content", [])
        if content:
            raw = content[0].get("text", "{}")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return {"raw": raw}
        return {}


# ── LLM Client ──────────────────────────────────────────────────────────────────

class LLMClient:
    """
    Thin LLM wrapper supporting Anthropic API and Ollama.
    Select via config.LLM_PROVIDER = "anthropic" | "ollama".
    """

    def __init__(self, cfg: Config):
        self.cfg = cfg

    def chat(
        self,
        messages:    List[Dict[str, str]],
        system:      str  = "",
        temperature: float = 0.3,
        max_tokens:  int   = 4096,
    ) -> str:
        if self.cfg.LLM_PROVIDER == "anthropic":
            return self._anthropic_chat(messages, system, temperature, max_tokens)
        else:
            return self._ollama_chat(messages, system, temperature)

    def _anthropic_chat(self, messages, system, temperature, max_tokens) -> str:
        import anthropic
        client = anthropic.Anthropic(api_key=self.cfg.ANTHROPIC_API_KEY)
        kwargs = dict(
            model       = self.cfg.ANTHROPIC_MODEL,
            max_tokens  = max_tokens,
            messages    = messages,
            temperature = temperature,
        )
        if system:
            kwargs["system"] = system

        response = client.messages.create(**kwargs)
        return response.content[0].text

    def _ollama_chat(self, messages, system, temperature) -> str:
        if system:
            messages = [{"role": "system", "content": system}] + messages
        payload = {
            "model":    self.cfg.OLLAMA_MODEL,
            "messages": messages,
            "stream":   False,
            "options":  {"temperature": temperature},
        }
        try:
            resp = requests.post(
                f"{self.cfg.OLLAMA_BASE_URL}/api/chat",
                json=payload, timeout=120,
            )
            resp.raise_for_status()
            return resp.json()["message"]["content"]
        except Exception as e:
            raise RuntimeError(f"Ollama error: {e}")


# ── Base Agent ───────────────────────────────────────────────────────────────────

class BaseAgent:
    """
    Base class for all logical agents (Reviewer, Planner, Writer, Gatekeeper).
    Provides:
      - self.mcp → MCPClient (tool use via MCP protocol)
      - self.llm → LLMClient (reasoning)
      - self.parse_json() → safe JSON parsing of LLM output
    """

    def __init__(self, cfg: Config, name: str):
        self.cfg  = cfg
        self.name = name
        self.mcp  = MCPClient(cfg.MCP_URL)
        self.llm  = LLMClient(cfg)

    def chat(
        self,
        messages:    List[Dict[str, str]],
        system:      str   = "",
        temperature: float = 0.3,
    ) -> str:
        return self.llm.chat(messages, system=system, temperature=temperature)

    def parse_json(self, raw: str) -> Optional[dict]:
        """Extract JSON from LLM output, tolerating markdown code fences."""
        raw = raw.strip()
        # Strip markdown fences
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        raw = raw.strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            # Try to find JSON object within the text
            m = re.search(r"\{.*\}", raw, re.DOTALL)
            if m:
                try:
                    return json.loads(m.group(0))
                except json.JSONDecodeError:
                    pass
        return None

    def log(self, message: str):
        """Structured log with agent name prefix."""
        print(f"[{self.name}] {message}", flush=True)
