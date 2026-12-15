#!/usr/bin/env python3
"""Hangar MCP server: gives Claude Code, Cursor or Le Chat micro VMs hosted in France.

Install:      python3 -m venv .venv && .venv/bin/pip install "mcp[cli]"
Variables:    MICROVM_URL (e.g. http://SERVER_IP:8080), MICROVM_API_KEY (customer key, see microvm_api.py client add)
Claude Code:  claude mcp add vm-france -e MICROVM_URL=... -e MICROVM_API_KEY=... -- /path/.venv/bin/python /path/mcp_server.py
"""
import json
import os
import urllib.error
import urllib.request

from mcp.server.fastmcp import FastMCP

URL = os.environ.get("MICROVM_URL", "http://127.0.0.1:8080").rstrip("/")
API_KEY = os.environ.get("MICROVM_API_KEY", "")
mcp = FastMCP("vm-france")


def call(method, path, body=None, timeout=120):
    req = urllib.request.Request(URL + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        # Surface the API's message (quota reached, unknown VM...) rather than a bare "HTTP Error 429".
        try:
            detail = json.loads(e.read()).get("error", "")
        except ValueError:
            detail = ""
        raise RuntimeError(f"Hangar API: {e.code} {detail}".strip()) from None


@mcp.tool()
def create_vm(mem_mib: int = 1024, internet: bool = False) -> dict:
    """Create a Linux micro VM (Ubuntu, Python 3, git) hosted in France. Internet access is off by default."""
    return call("POST", "/vms", {"mem_mib": mem_mib, "internet": internet})


@mcp.tool()
def run_command(vm_id: str, cmd: str, timeout: int = 60) -> dict:
    """Run a shell command in the micro VM and return exit_code, stdout and stderr."""
    return call("POST", f"/vms/{vm_id}/exec", {"cmd": cmd, "timeout": timeout}, timeout=timeout + 10)


@mcp.tool()
def list_vms() -> list:
    """List active micro VMs."""
    return call("GET", "/vms")


@mcp.tool()
def destroy_vm(vm_id: str) -> dict:
    """Destroy the micro VM and wipe its disk."""
    return call("DELETE", f"/vms/{vm_id}")


if __name__ == "__main__":
    mcp.run()
