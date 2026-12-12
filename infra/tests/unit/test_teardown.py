"""
Tests for the auto-teardown: synthesizes the real app.py and checks the templates,
then unit-tests the Lambda's decisions with botocore's Stubber (no AWS calls).

Run:  source .venv/bin/activate && pip install -r requirements-dev.txt boto3 && pytest -q
"""

import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

ROOT = Path(__file__).resolve().parents[2]


def synth(tmp_path, **overrides):
    ctx = json.loads((ROOT / "cdk.json").read_text())["context"]
    ctx.update(overrides)
    env = {**os.environ,
           "CDK_CONTEXT_JSON": json.dumps(ctx), "CDK_OUTDIR": str(tmp_path),
           "CDK_DEFAULT_ACCOUNT": "111111111111", "CDK_DEFAULT_REGION": "ap-southeast-2"}
    subprocess.run([sys.executable, "app.py"], cwd=ROOT, env=env, check=True, capture_output=True)
    load = lambda name: json.loads((tmp_path / f"{name}.template.json").read_text())
    return load("LegalbotTeardown"), load("LegalbotService")


def resources(template, rtype):
    return [r["Properties"] for r in template["Resources"].values() if r["Type"] == rtype]


# ---------------- templates ----------------

def test_schedule_enabled_by_default_and_runs_23_00_ist(tmp_path):
    teardown, _ = synth(tmp_path)
    [sched] = resources(teardown, "AWS::Scheduler::Schedule")
    assert sched["State"] == "ENABLED"
    assert sched["ScheduleExpression"] == "cron(0 23 * * ? *)"
    assert sched["ScheduleExpressionTimezone"] == "Asia/Kolkata"


def test_switches_turn_both_triggers_off(tmp_path):
    # strings, exactly as `-c key=false` passes them on the command line
    teardown, service = synth(tmp_path, teardown_schedule_enabled="false", teardown_on_idle="false")
    assert resources(teardown, "AWS::Scheduler::Schedule")[0]["State"] == "DISABLED"
    assert resources(service, "AWS::CloudWatch::Alarm")[0]["ActionsEnabled"] is False


def test_idle_alarm_treats_no_traffic_as_idle_and_calls_the_lambda(tmp_path):
    _, service = synth(tmp_path)
    [alarm] = resources(service, "AWS::CloudWatch::Alarm")
    assert alarm["AlarmName"] == "legalbot-idle-teardown"
    assert alarm["MetricName"] == "RequestCount" and alarm["Period"] == 300
    assert alarm["EvaluationPeriods"] == 24                 # 24 x 5 min = 120 min
    assert alarm["TreatMissingData"] == "breaching"        # no datapoints == idle
    assert alarm["ActionsEnabled"] is True
    assert "function:legalbot-teardown" in json.dumps(alarm["AlarmActions"])


def test_no_cross_stack_references_between_teardown_and_service(tmp_path):
    # An import either way would block deleting LegalbotService
    teardown, service = synth(tmp_path)
    assert "Fn::ImportValue" not in json.dumps(teardown)
    assert "LegalbotTeardown" not in json.dumps(service)


def test_lambda_may_only_delete_the_two_stacks(tmp_path):
    teardown, _ = synth(tmp_path)
    statements = [s for p in resources(teardown, "AWS::IAM::Policy") for s in p["PolicyDocument"]["Statement"]]
    delete = next(s for s in statements if s.get("Sid") == "DeleteOnlyTheseStacks")
    targets = json.dumps(delete["Resource"])
    assert "stack/LegalbotService/*" in targets and "stack/LegalbotEndpoints/*" in targets
    assert "LegalbotNetwork" not in targets and "LegalbotRegistry" not in targets
    via = next(s for s in statements if s.get("Sid") == "LetCloudFormationDeleteTheirResources")
    assert via["Condition"] == {"ForAnyValue:StringEquals": {"aws:CalledVia": ["cloudformation.amazonaws.com"]}}


def test_only_the_named_alarm_can_invoke_the_lambda(tmp_path):
    teardown, _ = synth(tmp_path)
    perms = resources(teardown, "AWS::Lambda::Permission")
    alarm_perm = next(p for p in perms if p["Principal"] == "lambda.alarms.cloudwatch.amazonaws.com")
    assert "alarm:legalbot-idle-teardown" in json.dumps(alarm_perm["SourceArn"])


def test_lambda_knows_the_idle_window_and_can_rearm_the_alarm(tmp_path):
    teardown, service = synth(tmp_path, idle_minutes=60)
    [alarm] = resources(service, "AWS::CloudWatch::Alarm")
    fn = next(f for f in resources(teardown, "AWS::Lambda::Function") if f.get("FunctionName") == "legalbot-teardown")
    assert fn["Environment"]["Variables"]["IDLE_MINUTES"] == "60" == str(alarm["EvaluationPeriods"] * 5)
    statements = [s for p in resources(teardown, "AWS::IAM::Policy") for s in p["PolicyDocument"]["Statement"]]
    rearm = next(s for s in statements if s.get("Sid") == "RearmIdleAlarm")
    assert rearm["Action"] == "cloudwatch:SetAlarmState"
    assert "alarm:legalbot-idle-teardown" in json.dumps(rearm["Resource"])


# ---------------- lambda handler ----------------

@pytest.fixture
def handler(monkeypatch):
    monkeypatch.setenv("STACKS", "LegalbotService,LegalbotEndpoints")
    monkeypatch.setenv("IDLE_MINUTES", "120")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-southeast-2")
    spec = importlib.util.spec_from_file_location("handler", ROOT / "teardown_lambda" / "handler.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    creds = dict(region_name="ap-southeast-2", aws_access_key_id="x", aws_secret_access_key="x")
    mod.cfn = boto3.client("cloudformation", **creds)
    mod.cloudwatch = boto3.client("cloudwatch", **creds)
    return mod


def _status(stub, name, status, age_minutes=600):
    stub.add_response("describe_stacks",
                      {"Stacks": [{"StackName": name, "StackStatus": status,
                                   "CreationTime": datetime.now(timezone.utc) - timedelta(minutes=age_minutes)}]},
                      {"StackName": name})


def _missing(stub, name):
    stub.add_client_error("describe_stacks", "ValidationError",
                          f"Stack with id {name} does not exist", expected_params={"StackName": name})


ALARM = {"alarmData": {"alarmName": "legalbot-idle-teardown", "state": {"value": "ALARM"}}}


def test_schedule_deletes_running_stacks_and_skips_missing(handler):
    with Stubber(handler.cfn) as stub:
        _status(stub, "LegalbotService", "CREATE_COMPLETE", age_minutes=5)   # schedule ignores age
        stub.add_response("delete_stack", {}, {"StackName": "LegalbotService"})
        _missing(stub, "LegalbotEndpoints")
        out = handler.handler({"trigger": "schedule"}, None)
        stub.assert_no_pending_responses()
    assert out["results"]["LegalbotService"].startswith("delete started")
    assert out["results"]["LegalbotEndpoints"] == "not deployed"


def test_alarm_during_first_deploy_is_ignored_and_rearmed(handler):
    # The bug you hit: brand-new ALB, no data yet -> alarm fires while the stack is still creating
    with Stubber(handler.cfn) as cfn, Stubber(handler.cloudwatch) as cw:
        _status(cfn, "LegalbotService", "CREATE_IN_PROGRESS", age_minutes=3)
        cw.add_response("set_alarm_state", {}, {"AlarmName": "legalbot-idle-teardown", "StateValue": "OK",
                                                "StateReason": "Teardown skipped: LegalbotService is CREATE_IN_PROGRESS"})
        out = handler.handler(ALARM, None)
        cfn.assert_no_pending_responses(); cw.assert_no_pending_responses()   # no delete_stack call
    assert out["skipped"] == "LegalbotService is CREATE_IN_PROGRESS"


def test_alarm_soon_after_deploy_is_ignored_and_rearmed(handler):
    with Stubber(handler.cfn) as cfn, Stubber(handler.cloudwatch) as cw:
        _status(cfn, "LegalbotService", "CREATE_COMPLETE", age_minutes=30)
        cw.add_response("set_alarm_state", {})
        out = handler.handler(ALARM, None)
        cfn.assert_no_pending_responses(); cw.assert_no_pending_responses()
    assert "grace" in out["skipped"]


def test_alarm_after_full_idle_window_deletes_both(handler):
    with Stubber(handler.cfn) as cfn:
        _status(cfn, "LegalbotService", "CREATE_COMPLETE", age_minutes=180)    # grace check
        _status(cfn, "LegalbotService", "CREATE_COMPLETE", age_minutes=180)    # delete loop
        cfn.add_response("delete_stack", {}, {"StackName": "LegalbotService"})
        _status(cfn, "LegalbotEndpoints", "CREATE_COMPLETE", age_minutes=185)
        cfn.add_response("delete_stack", {}, {"StackName": "LegalbotEndpoints"})
        out = handler.handler(ALARM, None)
        cfn.assert_no_pending_responses()
    assert all(v.startswith("delete started") for v in out["results"].values())


def test_both_triggers_together_is_harmless(handler):
    # schedule already started deleting; the alarm fires a minute later
    with Stubber(handler.cfn) as cfn, Stubber(handler.cloudwatch) as cw:
        _status(cfn, "LegalbotService", "DELETE_IN_PROGRESS")    # grace check: deleting -> no grace
        _status(cfn, "LegalbotService", "DELETE_IN_PROGRESS")    # delete loop
        _missing(cfn, "LegalbotEndpoints")
        out = handler.handler(ALARM, None)
        cfn.assert_no_pending_responses(); cw.assert_no_pending_responses()   # no delete, no rearm
    assert out["results"] == {"LegalbotService": "already deleting", "LegalbotEndpoints": "not deployed"}


def test_alarm_returning_to_ok_does_nothing(handler):
    with Stubber(handler.cfn) as stub:
        out = handler.handler({"alarmData": {"state": {"value": "OK"}}}, None)
        stub.assert_no_pending_responses()
    assert out == {"trigger": "idle-alarm", "skipped": "alarm state is OK"}


def test_one_stack_failing_does_not_stop_the_other(handler):
    with Stubber(handler.cfn) as stub:
        _status(stub, "LegalbotService", "UPDATE_IN_PROGRESS")
        stub.add_client_error("delete_stack", "ValidationError", "Stack is in UPDATE_IN_PROGRESS state",
                              expected_params={"StackName": "LegalbotService"})
        _status(stub, "LegalbotEndpoints", "CREATE_COMPLETE")
        stub.add_response("delete_stack", {}, {"StackName": "LegalbotEndpoints"})
        out = handler.handler({}, None)
    assert out["trigger"] == "manual"
    assert out["results"]["LegalbotService"].startswith("error: ValidationError")
    assert out["results"]["LegalbotEndpoints"].startswith("delete started")
