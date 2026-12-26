"""Health checks and Prometheus metrics for blockchain nodes. Standard library only."""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TIMEOUT_SECONDS = 8
XRPL_MAX_LEDGER_AGE = 60


class NodeError(Exception):
    """The node did not give a usable answer."""


@dataclass
class Status:
    up: bool = False
    synced: bool = False
    height: int | None = None
    peers: int | None = None
    age_seconds: float | None = None
    error: str = ""


def rpc(url: str, method: str, params: list | None = None) -> dict:
    """Send one JSON-RPC request and return the whole reply."""
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}
    request = urllib.request.Request(
        url,
        json.dumps(payload).encode(),
        {"Content-Type": "application/json", "User-Agent": "web3-node-monitor"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            reply = json.load(response)
    except urllib.error.HTTPError as error:
        raise NodeError(f"HTTP {error.code}") from error
    except (OSError, ValueError) as error:
        # The URL can hold an API key, so it never goes into the message.
        raise NodeError(type(error).__name__) from error
    if not isinstance(reply, dict):
        raise NodeError("unexpected reply")
    return reply


def result(url: str, method: str, params: list | None = None):
    reply = rpc(url, method, params)
    if reply.get("error") or "result" not in reply:
        raise NodeError(f"{method} failed")
    return reply["result"]


def optional(url: str, method: str):
    """Hosted endpoints often block admin methods. Treat those as unknown."""
    try:
        return result(url, method)
    except NodeError:
        return None


def check_evm(url: str) -> Status:
    """Ethereum and every network that speaks its JSON-RPC, such as XDC."""
    block = result(url, "eth_getBlockByNumber", ["latest", False])
    peers = optional(url, "net_peerCount")
    return Status(
        up=True,
        synced=result(url, "eth_syncing") is False,
        height=int(block["number"], 16),
        peers=int(peers, 16) if isinstance(peers, str) else None,
        age_seconds=max(0.0, time.time() - int(block["timestamp"], 16)),
    )


def check_xrpl(url: str) -> Status:
    info = result(url, "server_info", [{}])["info"]
    ledger = info.get("validated_ledger", {})
    if "server_state" in info:
        synced = info["server_state"] in {"full", "validating", "proposing"} and bool(ledger)
    else:
        # Clio API servers do not report a state. A new ledger closes every few seconds.
        synced = ledger["age"] <= XRPL_MAX_LEDGER_AGE
    return Status(
        up=True,
        synced=synced,
        height=ledger.get("seq"),
        peers=info.get("peers"),
        age_seconds=ledger.get("age"),
    )


def check_solana(url: str) -> Status:
    # A node that is behind answers getHealth with an error, so read it directly.
    return Status(
        up=True,
        synced=rpc(url, "getHealth").get("result") == "ok",
        height=result(url, "getSlot"),
    )


def check_bittensor(url: str) -> Status:
    """Bittensor's chain is built on Substrate."""
    health = result(url, "system_health")
    return Status(
        up=True,
        synced=not health["isSyncing"],
        height=int(result(url, "chain_getHeader")["number"], 16),
        peers=health["peers"],
    )


CHECKS = {
    "evm": check_evm,
    "xrpl": check_xrpl,
    "solana": check_solana,
    "bittensor": check_bittensor,
}


def check(node: dict) -> Status:
    try:
        return CHECKS[node["type"]](node["url"])
    except NodeError as error:
        return Status(error=str(error))
    except (KeyError, TypeError, ValueError):
        return Status(error="unexpected reply")


def check_all(nodes: list[dict]) -> list[tuple[dict, Status]]:
    with ThreadPoolExecutor(max_workers=16) as pool:
        return list(zip(nodes, pool.map(check, nodes), strict=True))


def load(path: Path) -> list[dict]:
    nodes = json.loads(path.read_text(encoding="utf-8"))["nodes"]
    names = [node["name"] for node in nodes]
    if len(set(names)) != len(names):
        raise ValueError("node names must be unique")
    for node in nodes:
        if node["type"] not in CHECKS:
            raise ValueError(f"unknown node type: {node['type']}")
        if not node["url"].startswith(("http://", "https://")):
            raise ValueError(f"{node['name']}: url must start with http:// or https://")
    return nodes


def metrics(results: list[tuple[dict, Status]]) -> str:
    fields = {
        "web3_node_up": ("Node answers requests", lambda s: int(s.up)),
        "web3_node_synced": ("Node has caught up with the network", lambda s: int(s.synced)),
        "web3_node_height": ("Latest block, ledger or slot", lambda s: s.height),
        "web3_node_peers": ("Connected peers", lambda s: s.peers),
        "web3_node_head_age_seconds": ("Age of the latest block", lambda s: s.age_seconds),
    }
    lines = []
    for metric, (description, read) in fields.items():
        lines += [f"# HELP {metric} {description}", f"# TYPE {metric} gauge"]
        for node, status in results:
            if (value := read(status)) is not None:
                name = node["name"].replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
                lines.append(f'{metric}{{node="{name}",type="{node["type"]}"}} {value}')
    return "\n".join(lines) + "\n"


def table(results: list[tuple[dict, Status]]) -> str:
    def show(value) -> str:
        return "-" if value is None else f"{value:.0f}"

    lines = [f"{'NODE':<20} {'STATE':<8} {'HEIGHT':>12} {'PEERS':>6} {'AGE':>6}"]
    for node, status in results:
        state = "synced" if status.synced else "behind" if status.up else "down"
        lines.append(
            f"{node['name']:<20} {state:<8} {show(status.height):>12} "
            f"{show(status.peers):>6} {show(status.age_seconds):>6}  {status.error}".rstrip()
        )
    return "\n".join(lines)


def serve(nodes: list[dict], host: str, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
                return
            body = metrics(check_all(nodes)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    print(f"metrics on http://{host}:{port}/metrics", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check", "serve"])
    parser.add_argument("--config", type=Path, default=Path("nodes.json"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9400)
    args = parser.parse_args(argv)
    try:
        nodes = load(args.config)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"config error: {error}", file=sys.stderr)
        return 2
    if args.command == "serve":
        serve(nodes, args.host, args.port)
        return 0
    results = check_all(nodes)
    print(table(results))
    return 0 if all(status.synced for _, status in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
