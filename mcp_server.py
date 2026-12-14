#!/usr/bin/env python3
"""Serveur MCP « VM en France » : donne à Claude Code, Cursor ou Le Chat des micro VM hébergées chez nous.

Installation :  python3 -m venv .venv && .venv/bin/pip install "mcp[cli]"
Variables :     MICROVM_URL (ex. http://IP_DU_SERVEUR:8080), MICROVM_API_KEY (clé du client, voir microvm_api.py client add)
Claude Code :   claude mcp add vm-france -e MICROVM_URL=... -e MICROVM_API_KEY=... -- /chemin/.venv/bin/python /chemin/mcp_server.py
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
        # Le message de l'API (quota atteint, VM inconnue...) plutôt qu'un « HTTP Error 429 » muet.
        try:
            detail = json.loads(e.read()).get("error", "")
        except ValueError:
            detail = ""
        raise RuntimeError(f"API Hangar : {e.code} {detail}".strip()) from None


@mcp.tool()
def create_vm(mem_mib: int = 1024, internet: bool = False) -> dict:
    """Crée une micro VM Linux (Ubuntu, Python 3, git) hébergée en France. Internet coupé par défaut."""
    return call("POST", "/vms", {"mem_mib": mem_mib, "internet": internet})


@mcp.tool()
def run_command(vm_id: str, cmd: str, timeout: int = 60) -> dict:
    """Exécute une commande shell dans la micro VM et renvoie exit_code, stdout et stderr."""
    return call("POST", f"/vms/{vm_id}/exec", {"cmd": cmd, "timeout": timeout}, timeout=timeout + 10)


@mcp.tool()
def list_vms() -> list:
    """Liste les micro VM actives."""
    return call("GET", "/vms")


@mcp.tool()
def destroy_vm(vm_id: str) -> dict:
    """Détruit la micro VM et efface son disque."""
    return call("DELETE", f"/vms/{vm_id}")


if __name__ == "__main__":
    mcp.run()
