"""Checks on template.yaml: the AWS safety settings that no Python test would otherwise notice.

Locally, InMemoryQueue dead-letters a message after 3 failed tries (see test_dfm_worker). On AWS
the same rule lives in the SQS redrive policy below, so a typo there would only show up in
production. These tests read the template as data; they don't call AWS.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

TEMPLATE = Path(__file__).parent.parent / "template.yaml"


class _CloudFormationLoader(yaml.SafeLoader):
    """SafeLoader that accepts CloudFormation tags like !Ref and !GetAtt, keeping them as plain values."""


def _tag(loader: yaml.SafeLoader, _suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)  # type: ignore[arg-type]


_CloudFormationLoader.add_multi_constructor("!", _tag)


@pytest.fixture(scope="module")
def template() -> dict[str, Any]:
    result: dict[str, Any] = yaml.load(TEMPLATE.read_text(), Loader=_CloudFormationLoader)
    return result


@pytest.fixture(scope="module")
def resources(template: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = template["Resources"]
    return result


def of_type(resources: dict[str, Any], kind: str) -> dict[str, Any]:
    return {name: r for name, r in resources.items() if r["Type"] == kind}


@pytest.mark.parametrize("queue, dlq", [("FileQueue", "FileDeadLetterQueue"), ("QuoteQueue", "QuoteDeadLetterQueue")])
def test_each_queue_dead_letters_after_three_tries(resources: dict[str, Any], queue: str, dlq: str) -> None:
    redrive = resources[queue]["Properties"]["RedrivePolicy"]
    assert redrive["maxReceiveCount"] == 3  # same as InMemoryQueue.max_receives
    assert redrive["deadLetterTargetArn"] == f"{dlq}.Arn"
    assert resources[dlq]["Type"] == "AWS::SQS::Queue"


def test_sqs_triggers_retry_only_failed_messages(resources: dict[str, Any]) -> None:
    triggers = [
        event["Properties"]
        for resource in resources.values()
        if resource["Type"] == "AWS::Serverless::Function"
        for event in resource["Properties"].get("Events", {}).values()
        if event["Type"] == "SQS"
    ]
    assert len(triggers) == 2
    assert all(t["FunctionResponseTypes"] == ["ReportBatchItemFailures"] for t in triggers)


def test_upload_bucket_is_private_encrypted_and_short_lived(resources: dict[str, Any]) -> None:
    bucket = resources["UploadsBucket"]["Properties"]
    assert all(bucket["PublicAccessBlockConfiguration"].values())
    assert bucket["BucketEncryption"]["ServerSideEncryptionConfiguration"]
    assert [rule["ExpirationInDays"] for rule in bucket["LifecycleConfiguration"]["Rules"]] == [1]


def test_every_function_has_a_concurrency_cap(resources: dict[str, Any]) -> None:
    """SQS workers are capped by their trigger; everything else (API, S3 upload trigger) by reserved concurrency."""
    for name, function in of_type(resources, "AWS::Serverless::Function").items():
        props = function["Properties"]
        sqs = [e["Properties"] for e in props.get("Events", {}).values() if e["Type"] == "SQS"]
        if sqs:
            assert all(e["ScalingConfig"]["MaximumConcurrency"] == 2 for e in sqs), name
        else:
            assert props["ReservedConcurrentExecutions"] == ["ReserveConcurrency", "ReservedConcurrency", "AWS::NoValue"], name


def test_tables_are_on_demand_and_short_lived_records_expire(resources: dict[str, Any]) -> None:
    tables = of_type(resources, "AWS::DynamoDB::Table")
    assert all(t["Properties"]["BillingMode"] == "PAY_PER_REQUEST" for t in tables.values())
    with_ttl = {name for name, t in tables.items() if t["Properties"].get("TimeToLiveSpecification", {}).get("Enabled")}
    assert with_ttl == {"FilesTable", "QuotesTable", "IdempotencyTable"}  # analyses are kept: reused by file hash


def test_alarms_stay_within_the_free_tier_and_notify_the_topic(resources: dict[str, Any]) -> None:
    alarms = of_type(resources, "AWS::CloudWatch::Alarm")
    assert len(alarms) == 5  # 10 standard alarms are free per account
    for name, alarm in alarms.items():
        props = alarm["Properties"]
        assert props["AlarmActions"] == ["AlertsTopic"], name
        assert props["Period"] >= 60, name  # standard resolution; high-resolution alarms are not free
        assert props["TreatMissingData"] == "notBreaching", name


@pytest.mark.parametrize("alarm, dlq", [("FileDeadLetterQueueAlarm", "FileDeadLetterQueue"), ("QuoteDeadLetterQueueAlarm", "QuoteDeadLetterQueue")])
def test_each_dead_letter_queue_has_an_alarm(resources: dict[str, Any], alarm: str, dlq: str) -> None:
    props = resources[alarm]["Properties"]
    assert props["Dimensions"] == [{"Name": "QueueName", "Value": f"{dlq}.QueueName"}]
    assert (props["Threshold"], props["ComparisonOperator"]) == (1, "GreaterThanOrEqualToThreshold")


def test_alarm_email_is_optional_and_hidden(template: dict[str, Any], resources: dict[str, Any]) -> None:
    """The address comes from api/.env at deploy time; it is never in the template or the repo."""
    parameter = template["Parameters"]["AlarmEmail"]
    assert parameter["Default"] == "" and parameter["NoEcho"] is True
    subscription = resources["AlertsEmailSubscription"]
    assert subscription["Condition"] == "HasAlarmEmail"
    assert subscription["Properties"]["Endpoint"] == "AlarmEmail"
