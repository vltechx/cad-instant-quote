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
def resources() -> dict[str, Any]:
    template = yaml.load(TEMPLATE.read_text(), Loader=_CloudFormationLoader)
    result: dict[str, Any] = template["Resources"]
    return result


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
