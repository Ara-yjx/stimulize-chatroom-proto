"""Opt-in paid cloud smoke: a new function, no triggers, no DB or wallet IAM.

Pass the complete ARN of a development OpenAI key in us-east-2. The function
and its execution role are temporary. The supplied secret is never modified.
"""
import argparse
from importlib.util import find_spec
import io
import json
from pathlib import Path
import time
from uuid import uuid4
import zipfile

import boto3

SONNET = "global.anthropic.claude-sonnet-4-6"
HANDLER = """
import os
from chatroom_api import mock_dynamo, mock_rds, tick_handler
from chatroom_api.errors import InferenceError
from chatroom_api.inferencer import invoke_speak_tool
import time

def handler(event, context):
    route = event["model"]
    os.environ["NATIVE_OPENAI_DISABLED"] = str(event["disabled"]).lower()
    if event["disabled"] and route.startswith("openai/"):
        try:
            invoke_speak_tool(route, "Test", [], temperature=0.0)
        except InferenceError as e:
            return {"code": e.error_type}
        raise AssertionError("OpenAI should be disabled")
    mock_dynamo.reset()
    mock_rds._usage_records.clear()
    setting = {"model_id":route, "human_count":1, "ai_count":1, "mimic_human":False,
               "max_duration_seconds":45, "simulate_pairing_seconds":0}
    mock_rds._chatrooms["smoke"] = {"owner_id":1, "setting":setting}
    mock_dynamo.append_events("isolated", "smoke", [{"type":"message", "role":"human",
        "session_id":"h", "sender":"Reviewer", "content":"Give one advantage of train travel.",
        "timestamp":int(time.time()*1000)-5000}], chatroom_setting=setting,
        participants=[{"role":"human","session_id":"h","nickname":"Reviewer"},
                      {"role":"ai","ai_participant_id":"ai_test","nickname":"Guide"}])
    result = tick_handler.handle_tick({"conversation_id":"isolated"})
    rows = mock_rds._usage_records
    return {"status":result["status"], "provider":rows[0]["provider"] if rows else None,
            "output_tokens":rows[0]["output_tokens"] if rows else 0,
            "published":any(e.get("role") == "ai" for e in mock_dynamo.get_events("isolated")),
            "error_type": result.get("error_type")}
"""


def bundle():
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("smoke.py", HANDLER)
        root = Path(__file__).resolve().parents[1] / "backend"
        for p in (root / "chatroom_api").rglob("*.py"):
            z.write(p, str(p.relative_to(root)))
        for name in ("requests", "certifi", "charset_normalizer", "idna", "urllib3", "jwt"):
            package = Path(find_spec(name).origin).parent
            for p in package.rglob("*"):
                if p.is_file() and p.suffix in {".py", ".pem"}:
                    z.write(p, str(p.relative_to(package.parent)))
    return output.getvalue()


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("dev_secret_arn")
    arn = args.parse_args().dev_secret_arn
    s = boto3.Session(region_name="us-east-2")
    account = s.client("sts").get_caller_identity()["Account"]
    if not arn.startswith(f"arn:aws:secretsmanager:us-east-2:{account}:secret:stimulize/inference/dev/openai-"):
        raise SystemExit("Expected the same-account dev secret only")
    code = bundle()
    iam, fn = s.client("iam"), s.client("lambda")
    name = "stimulize-inference-smoke-" + uuid4().hex[:12]
    print("Temporary dev resources:", name, flush=True)
    policy = {"Version":"2012-10-17","Statement":[
        {"Effect":"Allow","Action":"secretsmanager:GetSecretValue","Resource":arn},
        {"Effect":"Allow","Action":"bedrock:InvokeModel","Resource":[
            f"arn:aws:bedrock:us-east-2:{account}:inference-profile/{SONNET}",
            "arn:aws:bedrock:*::foundation-model/anthropic.claude-sonnet-4-6"]}]}
    role = iam.create_role(RoleName=name, Tags=[{"Key":"Environment","Value":"dev"}],
        AssumeRolePolicyDocument=json.dumps({"Version":"2012-10-17","Statement":[{"Effect":"Allow",
        "Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}))["Role"]
    have_policy = have_fn = False
    try:
        iam.put_role_policy(RoleName=name, PolicyName="bounded-smoke", PolicyDocument=json.dumps(policy))
        have_policy = True
        for i in range(12):
            try:
                fn.create_function(FunctionName=name, Runtime="python3.12", Role=role["Arn"],
                    Handler="smoke.handler", Timeout=55, MemorySize=256, Code={"ZipFile":code},
                    Tags={"Environment":"dev"}, Environment={"Variables":{"OPENAI_API_KEY_SECRET_ARN":arn,
                        "USE_MOCK_DYNAMO":"true","USE_MOCK_RDS":"true","USE_MOCK_LOBBY":"true",
                        "STIMULIZE_API_URL":"","BEDROCK_REGION":"us-east-2"}})
                have_fn = True
                break
            except fn.exceptions.InvalidParameterValueException as e:
                if i == 11 or "assumed" not in str(e):
                    raise
                time.sleep(3)
        fn.get_waiter("function_active_v2").wait(FunctionName=name)
        for model, disabled in [("openai/gpt-6-luna",False), ("openai/gpt-6-luna",True), (SONNET,True)]:
            resp = fn.invoke(FunctionName=name, Payload=json.dumps({"model":model,"disabled":disabled}).encode())
            result = json.load(resp["Payload"])
            if resp.get("FunctionError"):
                raise RuntimeError("Lambda failed: " + str(result.get("errorType")) + ": " + str(result.get("errorMessage"))[:220])
            print(model, result, flush=True)
            if model.startswith("openai/") and disabled:
                assert result == {"code":"OpenAIDisabled"}
            else:
                assert result["status"] == "spoke" and result["published"] and result["output_tokens"] > 0
                assert result["provider"] == ("openai" if model.startswith("openai/") else "bedrock")
    finally:
        if have_fn:
            fn.delete_function(FunctionName=name)
        if have_policy:
            iam.delete_role_policy(RoleName=name, PolicyName="bounded-smoke")
        iam.delete_role(RoleName=name)
        try:
            fn.get_function_configuration(FunctionName=name)
        except fn.exceptions.ResourceNotFoundException:
            pass
        else:
            raise RuntimeError("Temporary function still exists: " + name)
        print("Deleted temporary Lambda and role:", name, flush=True)


if __name__ == "__main__":
    main()
