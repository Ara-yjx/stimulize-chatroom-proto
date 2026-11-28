# Native inference 1.1 acceptance

**Local:** use the real main editor, widget, Flask API, runtime tick, PostgreSQL
usage/wallet and model endpoints. Only conversation/lobby state is in memory.
No Stripe calls, mail, shared RDS or deployed management endpoints are needed.
The local wallet is synthetic; model calls still cost money. A local-only DB
trigger caps every saved live room at 45 seconds.

1. Build the widget in `frontend/` and the main editor with
   `REACT_APP_NATIVE_OPENAI=true`. Point `REACT_APP_API_BASE`,
   `REACT_APP_API_BASE_URL` and `REACT_APP_CHATROOM_MANAGEMENT_API_BASE` at
   `http://127.0.0.1:15851`; set `REACT_APP_CHATROOM_RUNTIME_API_BASE` to
   `http://127.0.0.1:15852` and `REACT_APP_CHATROOM_WIDGET_URL` to
   `http://127.0.0.1:15852/chatroom.min.js`.
2. Set `MANAGEMENT_DIR` to the management worktree with its dependencies in
   `.venv` (no .env file), `EDITOR_BUILD` to the editor build directory,
   `RUNTIME_PYTHON` to the runtime virtualenv Python, and supply the dev
   `OPENAI_API_KEY` privately. Requires local Postgres server/client binaries
   and Bedrock credentials. Optional `PG_BINDIR` overrides `pg_config --bindir`.
   Run `python3 scripts/run_inference_acceptance.py`. It refuses occupied
   ports and creates a fresh private temp directory.
3. Open [Chatrooms](http://127.0.0.1:15850/#/chatroom). Log in with the generated
   `login.txt` in that directory. Open **Acceptance: luna**, inspect the model
   selector, click **Save, Activate, and Launch Preview**, then ask a short
   question. When a reply appears, use **Token usage**. Repeat on **Acceptance:
   sonnet** for the Bedrock control. No other tab or researcher account is needed.
4. With both rooms exercised, run the runtime Python on
   `scripts/check_inference_ledger.py <private-directory>`. Optional
   `--paid-batch` adds two real batch-worker calls on a stable synthetic prefix;
   it does not start a cloud batch workflow. The verifier checks both providers,
   every usage/debit pair, a duplicate debit replay, and the actual API's day,
   week and month totals against SQL. Do not replay model calls to repair debits.
   The management repo's `scripts/reconcile_chatroom_usage.sql` is read-only.
5. Stop the local launcher with Ctrl-C when finished. It stops only its own
   child processes and DB. The private directory retains local credentials,
   logs and test data; never commit it.

**Isolated cloud smoke:** `scripts/check_isolated_inference_lambda.py <dev-secret-ARN>`
requires explicit operator intent. It uses a new short-lived function and role
in us-east-2, with access only to the specified dev key and the Sonnet model.
It tests an actual published Luna reply, the OpenAI kill switch, and a real
Sonnet reply with the switch still on. There are no triggers, tables, wallet
routes, or connections to existing stacks. It removes its own Lambda and role;
the dev secret remains. The cloud smoke validates AWS wiring, not production
storage, invoice reconciliation, or a production deployment.

**Verified on 2026-11-22:** Windows reached the editor on loopback. Browser
tests saved and launched both live rooms and received real Luna and Sonnet
replies. Two Terra batch-worker calls wrote then read a 3,341-token prefix.
The inclusive room statistic matched SQL; so did batch usage and the room and
owner day/week/month reports. All 17 local usage rows matched settled debits;
replaying a debit changed neither row count nor balance. The temporary AWS
Lambda passed all three cases above and was removed. The us-east-2 dev Secret
is separate from other AWS resources, but its OpenAI project key is shared:
these tests are not isolated from that provider's spending or quota.

**Model expansion, 2026-11-28:** GPT-6 Sol and GPT-5.6 Luna, Terra and Sol
each returned one valid `speak` action through the same native adapter
(`effort=none`, temperature 0.7, explicit cache boundary). Four short
synthetic calls were estimated at $0.00211 combined using the then-configured
rates (including the Sol promotion), not an invoice. This checks request and
tool compatibility, not cache hit rates or chat quality for these four models.
