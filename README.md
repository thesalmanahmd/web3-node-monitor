![web3-node-monitor](assets/banner.svg)

[![test](https://github.com/thesalmanahmd/web3-node-monitor/actions/workflows/test.yml/badge.svg)](https://github.com/thesalmanahmd/web3-node-monitor/actions/workflows/test.yml)

One health check for nodes on different blockchains. It answers the questions that matter on call: is the node up, has it caught up, and is it still moving?

It is a single Python file with no dependencies, and it exports Prometheus metrics.

## Try it

Needs Python 3.10 or newer. The sample config uses free public endpoints.

```bash
git clone https://github.com/thesalmanahmd/web3-node-monitor.git
cd web3-node-monitor
python node_monitor.py check
```

```
NODE                 STATE          HEIGHT  PEERS    AGE
ethereum             synced       26714537     28      3
xdc                  synced      110761515     37      3
xrpl                 synced      109250812      -      7
solana               synced      486197715      -      -
bittensor            synced        9806984    149      -
```

The command exits with 1 if any node is down or behind, so it also works in scripts. A dash means the network or endpoint does not share that value.

## Supported networks

| Type | Networks | Synced means |
|---|---|---|
| `evm` | Ethereum, XDC and other Ethereum-compatible chains | `eth_syncing` is false |
| `xrpl` | XRP Ledger, including Clio servers | The server is full, or its last ledger is under a minute old |
| `solana` | Solana | `getHealth` is ok |
| `bittensor` | Bittensor and other Substrate chains | `system_health` is not syncing |

Add your own nodes to `nodes.json`.

## Run it with Prometheus

```bash
docker compose up --build
```

Prometheus opens on http://localhost:9090. The rules in `deploy/alerts.yml` cover four problems:

| Alert | Fires when |
|---|---|
| NodeDown | The node does not answer for 2 minutes |
| NodeBehind | The node is out of sync for 10 minutes |
| NodeStalled | The height has not changed for about 7 minutes |
| NodeFewPeers | Fewer than 3 peers for 10 minutes |

To send alerts to Slack, email or PagerDuty, connect Prometheus to Alertmanager.

## Good to know

- A node decides for itself whether it is synced. For important nodes, also compare its height with a second provider.
- Provider URLs often contain API keys. The monitor never prints URLs, but keep a config with keys out of Git.
- CI runs the monitor against a real Ethereum node, then stops the node and checks that it is reported as down.
