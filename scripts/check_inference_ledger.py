"""Verify a run_inference_acceptance.py sandbox, optionally adding two real batch calls."""
import argparse
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

import pg8000.dbapi
import requests

HOST = "127.0.0.1"
API = f"http://{HOST}:15851/api"


def post(path, body, authorization=None):
    result = requests.post(API + path, json=body, timeout=8, allow_redirects=False,
                           headers={"Authorization": authorization} if authorization else {})
    result.raise_for_status()
    return result.json()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("--paid-batch", action="store_true")
    args = parser.parse_args()
    keys = json.loads((args.state / "verify.json").read_text())
    conn = pg8000.dbapi.connect(host=HOST, port=15471, database="inference_accept",
                                user="review", password=keys["db_password"])
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("select id from users where username='inference-tester'")
    owner, = cur.fetchone()
    token = post("/login", {"username": "inference-tester", "password": re.search(
        r"^Password: (.+)$", (args.state / "login.txt").read_text(), re.M)[1]})["data"]["access_token"]

    if args.paid_batch:
        os.environ.update(RDS_HOST=HOST, RDS_PORT="15471", RDS_DATABASE="inference_accept",
                          RDS_USERNAME="review", RDS_PASSWORD=keys["db_password"], RDS_SECRET_ARN="",
                          USE_MOCK_RDS="false", USE_MOCK_DYNAMO="true", STIMULIZE_API_URL=API[:-4],
                          CHATROOM_BALANCE_ENFORCEMENT_ENABLED="true", STIMULIZE_API_TOKEN=keys["service_token"])
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
        from chatroom_api.ai_batch import worker
        batch_id = "accept-" + uuid4().hex
        ai = {"role": "ai", "ai_participant_id": "ai_A", "nickname": "Ada", "model_id": "openai/gpt-6.1-terra"}
        setting = {"model_id": ai["model_id"], "human_count": 0, "ai_count": 2, "mimic_human": False,
                   "max_turns": 2, "max_total_chars": 2000, "max_duration_seconds": 45,
                   "topic_instruction": "Discuss city transport. " + "Synthetic reference about the railway timetable. " * 450}
        batch = {"owner_id": owner, "chatroom_id": "scid_accept_luna", "batch_job_id": batch_id,
                 "settings_snapshot": setting, "deadline_at": int(time.time() * 1000) + 45000}
        for turn in range(2):
            decision = worker._invoke_candidate_once(batch, {"conversation_id": batch_id,
                "participants": [ai], "next_turn": turn}, ai, [], require_message=True, attempt=0)
            assert decision.action == "speech"
        cur.execute("SELECT raw_usage_json FROM chatroom_usage WHERE conversation_id=%s", (batch_id,))
        raw = [r[0] for r in cur.fetchall()]
        assert len(raw) == 2 and all(x["ai_batch"] for x in raw)
        print("Batch cache (write, read):", [(x["cache_write_input_tokens"], x["cache_read_input_tokens"]) for x in raw])

    cur.execute("""SELECT u.usage_event_id, u.provider, u.model_id, u.estimated_cost_usd,
                       count(t.id), min(t.amount_micros), min(t.user_id),
                       bool_and(t.status='settled' and t.transaction_type='debit')
                   FROM chatroom_usage u LEFT JOIN credit_transactions t
                     ON t.source='chatroom_usage' AND t.reference_id=u.usage_event_id
                   WHERE u.owner_id=%s GROUP BY u.id ORDER BY u.id""", (owner,))
    rows = cur.fetchall()
    assert {r[1] for r in rows} == {"openai", "bedrock"}, "Run both live preview tests first"
    for event, provider, model, cost, count, amount, user, settled in rows:
        expected = int((cost * 1000000).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
        assert (count, amount, user, settled) == (1, -expected, owner, True)
    def snapshot():
        cur.execute("SELECT balance_micros, (SELECT count(*) FROM credit_transactions WHERE user_id=%s) "
                    "FROM credit_wallets WHERE user_id=%s", (owner, owner))
        return cur.fetchone()
    before = snapshot()
    event, _, _, cost, *_ = rows[0]
    replay = post("/internal/credits/debit", {"usage_event_id": event, "owner_id": owner,
                  "estimated_cost_usd": str(cost)}, "Bearer " + keys["service_token"])
    assert replay["idempotent_replay"] and before == snapshot()
    for suffix in ("luna", "sonnet"):
        room = "scid_accept_" + suffix
        cur.execute("""SELECT sum(input_tokens + output_tokens
                      + coalesce((raw_usage_json->>'cache_read_input_tokens')::int,0)
                      + coalesce((raw_usage_json->>'cache_write_input_tokens')::int,0)),
                      sum(estimated_cost_usd) FROM chatroom_usage WHERE chatroom_id=%s""", (room,))
        total, cost = cur.fetchone()
        for period in ("day", "week", "month"):
            usage = post("/getChatroomUsage/" + room, {"period": period}, token)["data"]["usage"]
            assert usage["totals"]["total_tokens"] == sum(r["total_tokens"] for r in usage["series"]) == total
            assert Decimal(str(usage["totals"]["estimated_cost_usd"])) == cost
    print(f"{len(rows)} usage rows matched exactly one settled debit; replay preserved balance and count; report totals matched SQL.")


if __name__ == "__main__":
    main()
