import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import node_monitor as nm


@pytest.fixture
def node():
    """A fake node. Set replies[method] to a result, or to an Exception for an RPC error."""
    replies = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            method = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["method"]
            answer = replies.get(method, Exception())
            key = "error" if isinstance(answer, Exception) else "result"
            body = json.dumps({key: {"code": -1} if key == "error" else answer}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield replies, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def run(kind, url):
    return nm.check({"name": "n", "type": kind, "url": url})


def test_evm(node):
    replies, url = node
    replies["eth_getBlockByNumber"] = {"number": "0x10", "timestamp": hex(int(time.time()) - 30)}
    replies.update(eth_syncing=False, net_peerCount="0x5")
    status = run("evm", url)
    assert (status.synced, status.height, status.peers) == (True, 16, 5)
    assert 29 <= status.age_seconds <= 35
    replies["eth_syncing"] = {"currentBlock": "0x1"}
    assert run("evm", url).synced is False


def test_evm_without_peer_access(node):
    replies, url = node
    replies.update(eth_getBlockByNumber={"number": "0x1", "timestamp": "0x1"}, eth_syncing=False)
    status = run("evm", url)
    assert status.up and status.peers is None


@pytest.mark.parametrize(("state", "synced"), [("full", True), ("connected", False)])
def test_xrpl(node, state, synced):
    replies, url = node
    ledger = {"seq": 90, "age": 3}
    replies["server_info"] = {
        "info": {"server_state": state, "peers": 20, "validated_ledger": ledger}
    }
    status = run("xrpl", url)
    assert (status.synced, status.height, status.peers, status.age_seconds) == (synced, 90, 20, 3)


@pytest.mark.parametrize(("age", "synced"), [(7, True), (300, False)])
def test_xrpl_clio_server_has_no_state(node, age, synced):
    replies, url = node
    replies["server_info"] = {"info": {"validated_ledger": {"seq": 91, "age": age}}}
    status = run("xrpl", url)
    assert (status.up, status.synced, status.height, status.peers) == (True, synced, 91, None)


def test_solana_behind_is_up_but_not_synced(node):
    replies, url = node
    replies.update(getHealth="ok", getSlot=77)
    assert run("solana", url).synced
    replies["getHealth"] = Exception()
    status = run("solana", url)
    assert (status.up, status.synced, status.height) == (True, False, 77)


def test_bittensor(node):
    replies, url = node
    replies["system_health"] = {"isSyncing": False, "peers": 12}
    replies["chain_getHeader"] = {"number": "0xff"}
    status = run("bittensor", url)
    assert (status.synced, status.height, status.peers) == (True, 255, 12)


def test_down_node_does_not_leak_its_url():
    status = run("evm", "http://127.0.0.1:1/secret-api-key")
    assert not status.up
    assert "secret-api-key" not in status.error


def test_malformed_reply_counts_as_down(node):
    replies, url = node
    replies["server_info"] = {"unexpected": 1}
    assert run("xrpl", url) == nm.Status(error="unexpected reply")


def test_metrics_skip_unknown_values():
    text = nm.metrics([({"name": 'a"b', "type": "solana"}, nm.Status(True, True, 5))])
    assert 'web3_node_height{node="a\\"b",type="solana"} 5' in text
    assert "web3_node_peers{" not in text


@pytest.mark.parametrize(
    "nodes",
    [
        [{"name": "a", "type": "nope", "url": "http://x"}],
        [{"name": "a", "type": "evm", "url": "file:///etc/passwd"}],
        [{"name": "a", "type": "evm", "url": "http://x"}] * 2,
    ],
)
def test_bad_config_is_rejected(tmp_path, nodes):
    path = tmp_path / "nodes.json"
    path.write_text(json.dumps({"nodes": nodes}))
    assert nm.main(["check", "--config", str(path)]) == 2
