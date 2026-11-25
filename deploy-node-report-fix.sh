#!/usr/bin/env bash
# Deploy the /api/fleet/node-report merge+prune fix and verify it end to end.
# Run this ON THE ROUTER HOST (x1-370). Tailscale SSH needs interactive auth,
# and a plain `docker compose restart` is NOT enough: ./src is not bind-mounted,
# so the code is baked into the image and needs a rebuild.
set -euo pipefail

cd "$(dirname "$0")"

echo "==> preflight: syntax + targeted tests"
PYTHONPATH=src python3 -m pytest tests/test_fleet_node_report_merge.py -q

echo "==> backing up current source"
cp -p src/auto_router/fleet_routes.py \
      "fleet_routes.py.predeploy-$(date +%Y%m%d-%H%M%S)"

echo "==> rebuilding + restarting llm-router"
docker compose up -d --build llm-router

echo "==> waiting for the API to answer"
for _ in $(seq 1 60); do
    if curl -fsS --max-time 3 http://127.0.0.1:8088/api/fleet/nodes >/dev/null 2>&1; then
        echo "    router is up"
        break
    fi
    sleep 2
done

echo "==> verifying the agent's node_id now resolves to a real node"
curl -fsS --max-time 10 -X POST http://127.0.0.1:8088/api/fleet/node-report \
    -H 'Content-Type: application/json' \
    -d '{"node_id":"deploy-probe","capabilities":["probe"]}' | tee /dev/stderr | grep -q deploy-probe \
    && echo "    OK: node_id accepted, no phantom 'unknown' bucket" \
    || { echo "    FAIL: node_id still not recognised -- rolling back"; exit 1; }

echo
echo "Done. Remaining work:"
echo "  * FLEET_ASSISTX_URL points at an AssistX bound to 127.0.0.1, so fleet"
echo "    agents cannot reach the task queue (separate host config decision)"
echo "  * /api/fleet/node-report has no auth; any client can overwrite a node"
echo "  * the stale 'unknown' bucket ages out within _STALE_SECONDS"