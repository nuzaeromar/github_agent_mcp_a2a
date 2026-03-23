"""
launch.py
─────────────────────────────────────────────────────────────────────────────
Launcher — starts all services in parallel subprocesses.

Services started (in order):
  1. MCP Server     (port 8500)  — git/github tool gateway
  2. Reviewer Agent (port 8001)  — A2A agent
  3. Planner Agent  (port 8002)  — A2A agent
  4. Writer Agent   (port 8003)  — A2A agent
  5. Gatekeeper     (port 8004)  — A2A agent

Usage:
  python launch.py              # start all
  python launch.py --only mcp   # start MCP server only
  python launch.py --skip mcp   # skip MCP server (already running)

Press Ctrl+C to stop all services.
"""
import os
import sys
import time
import signal
import argparse
import subprocess
from typing import Dict, List, Optional

import requests


# ── Service definitions ─────────────────────────────────────────────────────────

SERVICES = [
    {
        "name":    "MCP Server",
        "key":     "mcp",
        "module":  "mcp_server.server",
        "port":    int(os.getenv("MCP_PORT", "8500")),
        "health":  "/",
        "color":   "\033[36m",   # cyan
    },
    {
        "name":    "Reviewer Agent",
        "key":     "reviewer",
        "module":  "agents.reviewer",
        "port":    int(os.getenv("REVIEWER_PORT", "8001")),
        "health":  "/health",
        "color":   "\033[34m",   # blue
    },
    {
        "name":    "Planner Agent",
        "key":     "planner",
        "module":  "agents.planner",
        "port":    int(os.getenv("PLANNER_PORT", "8002")),
        "health":  "/health",
        "color":   "\033[35m",   # magenta
    },
    {
        "name":    "Writer Agent",
        "key":     "writer",
        "module":  "agents.writer",
        "port":    int(os.getenv("WRITER_PORT", "8003")),
        "health":  "/health",
        "color":   "\033[32m",   # green
    },
    {
        "name":    "Gatekeeper Agent",
        "key":     "gatekeeper",
        "module":  "agents.gatekeeper",
        "port":    int(os.getenv("GATEKEEPER_PORT", "8004")),
        "health":  "/health",
        "color":   "\033[33m",   # yellow
    },
]

RESET = "\033[0m"
BOLD  = "\033[1m"


def log(color: str, name: str, msg: str):
    print(f"{color}[{name}]{RESET} {msg}", flush=True)


def wait_for_service(name: str, port: int, health: str, timeout: int = 30) -> bool:
    url = f"http://127.0.0.1:{port}{health}"
    for _ in range(timeout * 2):
        try:
            r = requests.get(url, timeout=1)
            if r.ok:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def start_services(only: Optional[str] = None, skip: Optional[List[str]] = None) -> List[subprocess.Popen]:
    skip = skip or []
    processes: List[subprocess.Popen] = []

    for svc in SERVICES:
        key = svc["key"]

        if only and key != only:
            continue
        if key in skip:
            log(svc["color"], svc["name"], f"SKIPPED (port {svc['port']})")
            continue

        cmd = [sys.executable, "-m", svc["module"]]
        proc = subprocess.Popen(
            cmd,
            stdout = subprocess.PIPE,
            stderr = subprocess.STDOUT,
            text   = True,
            bufsize= 1,
        )
        processes.append(proc)
        log(svc["color"], svc["name"], f"Starting on port {svc['port']} (pid {proc.pid})…")

    return processes


def wait_for_all(only: Optional[str] = None, skip: Optional[List[str]] = None):
    skip = skip or []
    print()
    print(f"{BOLD}Waiting for services to become healthy…{RESET}")
    all_ok = True
    for svc in SERVICES:
        key = svc["key"]
        if only and key != only:
            continue
        if key in skip:
            continue
        ok = wait_for_service(svc["name"], svc["port"], svc["health"])
        if ok:
            log(svc["color"], svc["name"], f"✓ healthy on port {svc['port']}")
        else:
            log(svc["color"], svc["name"], f"✗ did not become healthy within 30s")
            all_ok = False
    return all_ok


def main():
    parser = argparse.ArgumentParser(description="GitHub Agent MCP+A2A Launcher")
    parser.add_argument("--only", help="Start only this service key (e.g. mcp, reviewer)")
    parser.add_argument("--skip", nargs="+", default=[], help="Skip these service keys")
    args = parser.parse_args()

    print()
    print(f"{BOLD}GitHub Review Agent — MCP + A2A Launcher{RESET}")
    print("─" * 50)
    print(f"  Services: {len(SERVICES)}")
    print(f"  MCP Port: {SERVICES[0]['port']}")
    print(f"  A2A Ports: {', '.join(str(s['port']) for s in SERVICES[1:])}")
    print("─" * 50)
    print()

    procs = start_services(only=args.only, skip=args.skip)

    if not procs:
        print("No services started.")
        return

    # Give processes a moment to boot
    time.sleep(2)

    ok = wait_for_all(only=args.only, skip=args.skip)

    if ok:
        print()
        print(f"{BOLD}✓ All services ready.{RESET}")
        print()
        print("Run the agent:")
        print("  python cli.py status")
        print("  python cli.py review --base main")
        print("  python cli.py draft issue --instruction 'Add rate limiting'")
        print()
        print("Press Ctrl+C to stop all services.")
        print()
    else:
        print()
        print("Some services failed to start. Check logs above.")

    # Handle Ctrl+C gracefully
    def shutdown(sig, frame):
        print()
        print(f"{BOLD}Shutting down all services…{RESET}")
        for proc in procs:
            try:
                proc.terminate()
            except Exception:
                pass
        time.sleep(1)
        for proc in procs:
            try:
                proc.kill()
            except Exception:
                pass
        print("Done.")
        sys.exit(0)

    signal.signal(signal.SIGINT,  shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    # Forward subprocess output
    import threading

    def stream_output(proc: subprocess.Popen, svc: dict):
        color = svc["color"]
        name  = svc["name"]
        try:
            for line in proc.stdout:
                line = line.rstrip()
                if line:
                    print(f"  {color}[{name}]{RESET} {line}", flush=True)
        except Exception:
            pass

    for proc, svc in zip(procs, [s for s in SERVICES
                                  if (not args.only or s["key"] == args.only)
                                  and s["key"] not in args.skip]):
        t = threading.Thread(target=stream_output, args=(proc, svc), daemon=True)
        t.start()

    # Wait for all to finish (they won't unless killed)
    for proc in procs:
        proc.wait()


if __name__ == "__main__":
    main()
