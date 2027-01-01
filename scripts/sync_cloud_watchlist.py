"""将 data/watchlist_sync_payload.json 全量同步到已发布网站应用的云数据库 watchlist 表。

通过 WorkBuddy 本地 MCP 端点调用与 Agent 相同的
mcp__genie-baas__workbuddy_cloudservice_db_exec_sql 工具：
  1) 先按新清单 code 删除不再存在的旧行；
  2) 再逐批 UPSERT 全部 stocks。
"""
import json
import os
import sys
import urllib.request

APP_ID = "wbapp_wUVUEEAZ7gQ6K17bLxGaEz"
BATCH_SIZE = 50
FIELDS = [
    "code", "name", "board", "concept",
    "price", "pct", "turnover_rate", "vol_ratio", "market_cap_yi",
    "added_date", "added_price", "added_return_pct",
]
UPSERT_COLS = FIELDS + ["sync_source", "updated_at"]
UPDATE_COLS = FIELDS + ["sync_source"]


def call_sql(mode, sql, parameters=None):
    cfg = json.loads(os.environ["CODEBUDDY_MCP_CONFIG"])
    srv = cfg["mcpServers"]["genie-baas"]
    headers = dict(srv["headers"])
    headers["Accept"] = "application/json, text/event-stream"
    headers["Content-Type"] = "application/json"
    args = {"applicationId": APP_ID, "mode": mode, "sql": sql}
    if parameters is not None:
        args["parameters"] = parameters
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "workbuddy_cloudservice_db_exec_sql",
            "arguments": args,
        },
    }
    req = urllib.request.Request(
        srv["url"], data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if "error" in body:
        raise RuntimeError(f"MCP error: {body['error']}")
    result = body.get("result", {})
    if result.get("isError"):
        raise RuntimeError(f"SQL error: {result.get('content')}")
    text = result.get("content", [{}])[0].get("text", "")
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return text


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    payload_path = os.path.join(root, "data", "watchlist_sync_payload.json")
    with open(payload_path, encoding="utf-8") as f:
        payload = json.load(f)
    if payload.get("status") != "ok":
        raise RuntimeError(f"payload status != ok: {payload.get('status')}")
    stocks = payload["stocks"]
    codes = [s["code"] for s in stocks]
    if not codes or len(set(codes)) != len(codes):
        raise RuntimeError("empty or duplicated codes")

    # 1) 删除不在新清单中的旧行
    placeholders = ",".join(f"${i}" for i in range(1, len(codes) + 1))
    del_sql = f"DELETE FROM public.watchlist WHERE code NOT IN ({placeholders})"
    res = call_sql("write", del_sql, codes)
    print(f"[DELETE] removed={res}")

    # 2) 分批 UPSERT
    total = 0
    for start in range(0, len(stocks), BATCH_SIZE):
        batch = stocks[start:start + BATCH_SIZE]
        rows = []
        params = []
        for s in batch:
            vals = [s.get(k) for k in FIELDS] + ["ths_auto"]
            if any(v is None for v in vals[:2]):  # code, name 必填
                raise RuntimeError(f"missing code/name: {s}")
            rows.append("(" + ",".join(f"${len(params) + i + 1}" for i in range(len(vals))) + ",now())")
            params.extend(vals)
        set_clause = ", ".join(f"{c}=EXCLUDED.{c}" for c in UPDATE_COLS) + ", updated_at=now()"
        sql = (
            "INSERT INTO public.watchlist (" + ", ".join(UPSERT_COLS) + ") VALUES "
            + ",".join(rows)
            + " ON CONFLICT (code) DO UPDATE SET " + set_clause
        )
        res = call_sql("write", sql, params)
        total += len(batch)
        print(f"[UPSERT] batch {start // BATCH_SIZE + 1}: {len(batch)} rows -> {res}")

    # 3) 校验
    chk = call_sql("read", "SELECT count(*) AS n, count(*) FILTER (WHERE sync_source='ths_auto') AS ths, max(updated_at) AS max_upd FROM public.watchlist")
    print(f"[VERIFY] count={total} db={chk}")


if __name__ == "__main__":
    main()
