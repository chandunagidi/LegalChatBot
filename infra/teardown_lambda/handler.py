"""
Deletes the hourly-billed legalbot stacks.

Invoked by:
  - EventBridge Scheduler  -> event {"trigger": "schedule"}       (always deletes)
  - CloudWatch idle alarm  -> event with "alarmData"               (deletes only after a grace period)
  - you, by hand           -> aws lambda invoke --function-name legalbot-teardown out.json

Why the grace period: a brand-new ALB has no RequestCount history, and the alarm
treats "no data" as idle. So the alarm goes to ALARM within minutes of the service
being (re)deployed. While the service is younger than IDLE_MINUTES (or still
deploying), the Lambda ignores the alarm and resets it to OK. The alarm then
re-evaluates every 5 minutes, and only fires for real once the service has
existed for a full idle window without traffic.

Safe to call repeatedly: stacks that are gone or already deleting are skipped.
"""

import json
import logging
import os
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

log = logging.getLogger()
log.setLevel(logging.INFO)

cfn = boto3.client("cloudformation")
cloudwatch = boto3.client("cloudwatch")

STACKS = [s for s in os.environ.get("STACKS", "").split(",") if s]
GUARD_STACK = os.environ.get("GUARD_STACK", "LegalbotService")   # the stack that owns the ALB + alarm
IDLE_MINUTES = int(os.environ.get("IDLE_MINUTES", "120"))


def _trigger(event: dict) -> str:
    if "alarmData" in event:
        return "idle-alarm"
    return event.get("trigger", "manual")


def _describe(stack: str) -> dict | None:
    try:
        return cfn.describe_stacks(StackName=stack)["Stacks"][0]
    except ClientError as e:
        if "does not exist" in e.response["Error"].get("Message", ""):
            return None
        raise


def _grace_reason(now: datetime) -> str | None:
    """Return why the idle alarm must be ignored right now, or None if it may act."""
    stack = _describe(GUARD_STACK)
    if stack is None:
        return None
    status = stack["StackStatus"]
    if status.startswith("DELETE"):
        return None                      # already going away: let the delete loop report it
    if status.endswith("_IN_PROGRESS"):
        return f"{GUARD_STACK} is {status}"
    changed = stack.get("LastUpdatedTime") or stack["CreationTime"]
    age_min = (now - changed).total_seconds() / 60
    if age_min < IDLE_MINUTES:
        return f"{GUARD_STACK} changed {age_min:.0f} min ago (< {IDLE_MINUTES} min grace)"
    return None


def _rearm(alarm_name: str, reason: str) -> None:
    """Reset to OK so the alarm can fire again once the grace period is over."""
    try:
        cloudwatch.set_alarm_state(AlarmName=alarm_name, StateValue="OK",
                                   StateReason=f"Teardown skipped: {reason}"[:1023])
    except ClientError as e:
        log.warning(json.dumps({"rearm_failed": e.response["Error"].get("Code")}))


def handler(event, context):
    event = event or {}
    trigger = _trigger(event)

    if trigger == "idle-alarm":
        alarm = event["alarmData"]
        state = alarm.get("state", {}).get("value")
        if state != "ALARM":
            log.info(json.dumps({"trigger": trigger, "skipped": f"alarm state is {state}"}))
            return {"trigger": trigger, "skipped": f"alarm state is {state}"}
        reason = _grace_reason(datetime.now(timezone.utc))
        if reason:
            _rearm(alarm["alarmName"], reason)
            log.info(json.dumps({"trigger": trigger, "skipped": reason}))
            return {"trigger": trigger, "skipped": reason}

    results = {}
    for stack in STACKS:
        try:
            info = _describe(stack)
            if info is None:
                results[stack] = "not deployed"
            elif info["StackStatus"] == "DELETE_IN_PROGRESS":
                results[stack] = "already deleting"
            else:
                cfn.delete_stack(StackName=stack)
                results[stack] = f"delete started (was {info['StackStatus']})"
        except ClientError as e:
            # e.g. stack is mid-update; report it and carry on with the next stack
            results[stack] = f"error: {e.response['Error'].get('Code')}: {e.response['Error'].get('Message')}"

    log.info(json.dumps({"trigger": trigger, "results": results}))
    return {"trigger": trigger, "results": results}
