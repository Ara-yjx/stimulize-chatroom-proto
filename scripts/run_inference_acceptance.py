"""Serve a fresh loopback-only PostgreSQL, management, runtime and built main editor.

Set MANAGEMENT_DIR, EDITOR_BUILD, RUNTIME_PYTHON and OPENAI_API_KEY in the
launching shell. Nothing except model requests should leave this environment.
The main editor must be built for the loopback ports below. Ctrl-C stops all
four services. The private temp directory is retained for inspection.
"""
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time


HOST = "127.0.0.1"
PG, MGMT, RUNTIME, UI = 15471, 15851, 15852, 15850
ROOT = Path(__file__).resolve().parents[1]


def main():
    management = Path(os.environ["MANAGEMENT_DIR"]).resolve()
    editor = Path(os.environ["EDITOR_BUILD"]).resolve()
    runtime_python = os.environ["RUNTIME_PYTHON"]
    mgmt_python = str(management / ".venv/bin/python")
    if not (editor / "index.html").is_file() or not (ROOT / "frontend/dist/chatroom.min.js").is_file():
        sys.exit("Build both the acceptance editor and the widget first")
    for port in (PG, MGMT, RUNTIME, UI):
        with socket.socket() as sock:
            sock.bind((HOST, port))
    os.umask(0o077)
    state = Path(tempfile.mkdtemp(prefix="stimulize-inference-"))
    print(f"Private acceptance directory: {state}", flush=True)
    pg_bin = Path(os.environ.get("PG_BINDIR") or subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    data = state / "pgdata"
    password = secrets.token_hex(18)
    login = secrets.token_urlsafe(12)
    service_token = secrets.token_hex(24)
    (state / "pgpass").write_text(password + "\n")
    (state / "login.txt").write_text("Username: inference-tester\nPassword: " + login + "\n")
    minimal = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    pg_env = dict(minimal, PGPASSWORD=password, PGUSER="review", PGHOST=HOST, PGPORT=str(PG))
    subprocess.run([pg_bin / "initdb", "-D", data, "-U", "review", "--auth=scram-sha-256",
                    "--pwfile", state / "pgpass", "--encoding=UTF8", "--no-locale"],
                   env=pg_env, check=True, stdout=subprocess.DEVNULL)
    subprocess.run([pg_bin / "pg_ctl", "-D", data, "-l", state / "postgres.log", "-o",
                    f"-h {HOST} -p {PG} -k {state}", "-w", "start"], env=pg_env, check=True)
    children = []

    def start(args, cwd, env, name):
        with (state / (name + ".log")).open("w") as log:
            children.append(subprocess.Popen(args, cwd=cwd, env=env, stdout=log, stderr=log))

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        subprocess.run(["createdb", "inference_accept"], env=pg_env, check=True)
        mgmt_env = dict(minimal, DB_WRITER_HOST=HOST, DB_READER_HOST=HOST, DB_NAME="inference_accept",
                        DB_USER="review", DB_PASSWORD=password, DB_PORT=str(PG), SECRET_KEY=secrets.token_hex(32),
                        CHATROOM_SERVICE_TOKEN=service_token, AWS_EC2_METADATA_DISABLED="true",
                        AWS_ACCESS_KEY_ID="local-only", AWS_SECRET_ACCESS_KEY="local-only",
                        AWS_ENDPOINT_URL="http://127.0.0.1:9", AWS_DEFAULT_REGION="us-east-2",
                        PYTHON_DOTENV_DISABLED="1", ACCEPTANCE_PASSWORD=login)
        if (management / ".env").exists():
            sys.exit("Use a clean management worktree without .env")
        subprocess.run([mgmt_python, "-c", SEED], cwd=management, env=mgmt_env, check=True)
        start([mgmt_python, "-m", "flask", "--app", "app:create_app", "run", "--host", HOST,
               "--port", str(MGMT)], management, mgmt_env, "management")
        runtime_env = dict(minimal, AWS_DEFAULT_REGION="us-east-2", BEDROCK_REGION="us-east-2",
                           RDS_HOST=HOST, RDS_PORT=str(PG), RDS_DATABASE="inference_accept",
                           RDS_USERNAME="review", RDS_PASSWORD=password, USE_MOCK_RDS="false",
                           USE_MOCK_DYNAMO="true", USE_MOCK_LOBBY="true", EVENT_STORAGE_ENABLED="true",
                           STIMULIZE_API_URL=f"http://{HOST}:{MGMT}", STIMULIZE_API_TOKEN=service_token,
                           CHATROOM_BALANCE_ENFORCEMENT_ENABLED="true", JWT_SECRET=secrets.token_hex(32),
                           ADMIN_TOKEN=secrets.token_hex(32), OPENAI_API_KEY=os.environ["OPENAI_API_KEY"],
                           DEV_DUMP_CONVERSATIONS_DIR="", HEARTBEAT_INTERVAL_SEC="3")
        start([runtime_python, "-m", "flask", "--app", "dev_server:app", "run", "--host", HOST,
               "--port", str(RUNTIME)], ROOT / "backend", runtime_env, "runtime")
        start([sys.executable, "-m", "http.server", str(UI), "--bind", HOST], editor, minimal, "editor")
        # Only the local verifier needs these values; never give the browser a service token.
        (state / "verify.json").write_text(json.dumps({"db_password": password, "service_token": service_token}))
        print(f"Editor: http://{HOST}:{UI}/#/chatroom ; credentials: {state}/login.txt", flush=True)
        while all(p.poll() is None for p in children):
            time.sleep(1)
        raise RuntimeError(f"A service stopped; see {state}")
    finally:
        for p in children:
            p.terminate()
        for p in children:
            p.wait(timeout=10)
        subprocess.run([pg_bin / "pg_ctl", "-D", data, "-m", "fast", "-w", "stop"], env=pg_env)


SEED = """
import os, secrets
from datetime import datetime, timezone
from flask_security import hash_password
from sqlalchemy import text
from app import create_app
from app.database import db
from app.models import User, Role, Chatroom
from app.services.wallet_service import grant_signup_bonus
app = create_app()
with app.app_context():
    db.create_all()
    user = User(username='inference-tester', email='reviewer@example.invalid', active=True,
                fs_uniquifier=secrets.token_hex(16), confirmed_at=datetime.now(timezone.utc),
                password=hash_password(os.environ['ACCEPTANCE_PASSWORD']), roles=[Role(name='user')])
    db.session.add(user)
    db.session.commit()
    grant_signup_bonus(user)
    db.session.execute(text('''CREATE FUNCTION acceptance_duration() RETURNS trigger AS $$
    BEGIN NEW.setting := jsonb_set(NEW.setting::jsonb, '{max_duration_seconds}', '45')::json;
    RETURN NEW; END $$ LANGUAGE plpgsql'''))
    db.session.execute(text('CREATE TRIGGER duration_limit BEFORE INSERT OR UPDATE ON chatroom FOR EACH ROW EXECUTE FUNCTION acceptance_duration()'))
    for suffix, model in [('luna','openai/gpt-6-luna'), ('sonnet','global.anthropic.claude-sonnet-4-6')]:
        db.session.add(Chatroom(id='scid_accept_'+suffix, owner_id=user.id, name='Acceptance: '+suffix,
            status='active', setting={'model_id':model,'mimic_human':False,'human_count':1,
            'target_human_count':1,'ai_count':1,'temperature':0.7,'simulate_pairing_seconds':0,
            'timer_min_minutes':None,'timer_max_minutes':0,'topic_instruction':'Discuss train travel.'}))
    db.session.commit()
"""


if __name__ == "__main__":
    main()
