"""Checks on template.yaml: the AWS safety settings that no Python test would otherwise notice.

Locally, InMemoryQueue dead-letters a message after 3 failed tries (see test_dfm_worker). On AWS
the same rule lives in the SQS redrive policy below, so a typo there would only show up in
production. These tests read the template as data; they don't call AWS.
"""

import re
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
    """SQS workers are capped by their trigger; the API and the S3 upload trigger by reserved concurrency.

    The one exception is the Cognito sign-in trigger: only Cognito can invoke it (its permission names
    the user pool), at sign-in and token refresh, which Cognito rate-limits itself.
    """
    cognito_trigger = resources["UserPool"]["Properties"]["LambdaConfig"]["PreTokenGenerationConfig"]["LambdaArn"]
    for name, function in of_type(resources, "AWS::Serverless::Function").items():
        props = function["Properties"]
        sqs = [e["Properties"] for e in props.get("Events", {}).values() if e["Type"] == "SQS"]
        if cognito_trigger == f"{name}.Arn":
            assert "Events" not in props, name  # no public or queue trigger
            assert resources["PreTokenGenerationPermission"]["Properties"]["Principal"] == "cognito-idp.amazonaws.com"
        elif sqs:
            assert all(e["ScalingConfig"]["MaximumConcurrency"] == 2 for e in sqs), name
        else:
            assert props["ReservedConcurrentExecutions"] == ["ReserveConcurrency", "ReservedConcurrency", "AWS::NoValue"], name


def test_tables_are_on_demand_and_short_lived_records_expire(resources: dict[str, Any]) -> None:
    tables = of_type(resources, "AWS::DynamoDB::Table")
    assert all(t["Properties"]["BillingMode"] == "PAY_PER_REQUEST" for t in tables.values())
    with_ttl = {name for name, t in tables.items() if t["Properties"].get("TimeToLiveSpecification", {}).get("Enabled")}
    assert with_ttl == {"FilesTable", "QuotesTable", "IdempotencyTable", "UsageTable"}  # analyses are kept: reused by file hash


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


def test_monthly_budget_leaves_credits_out_and_emails_the_alarm_address(resources: dict[str, Any]) -> None:
    budget = resources["MonthlyCostBudget"]
    assert budget["Condition"] == "HasAlarmEmail"
    props = budget["Properties"]
    assert (props["Budget"]["BudgetType"], props["Budget"]["TimeUnit"]) == ("COST", "MONTHLY")
    assert props["Budget"]["CostTypes"]["IncludeCredit"] is False  # Free-plan credits would hide all spend
    kinds = {(n["Notification"]["NotificationType"], n["Notification"]["Threshold"]) for n in props["NotificationsWithSubscribers"]}
    assert kinds == {("ACTUAL", 80), ("FORECASTED", 100)}
    for n in props["NotificationsWithSubscribers"]:
        assert n["Subscribers"] == [{"SubscriptionType": "EMAIL", "Address": "AlarmEmail"}]


# ---- Google sign-in (Cognito) ----


def test_v1_routes_need_a_cognito_token_and_the_rest_is_public(resources: dict[str, Any]) -> None:
    events = resources["ApiFunction"]["Properties"]["Events"]
    assert events["V1Api"]["Properties"] == {"Path": "/v1/{proxy+}", "Method": "ANY", "Auth": {"Authorizer": "CognitoJwt"}}
    # CORS preflight carries no token, so OPTIONS gets its own route without the JWT check (AWS docs: http-api-cors).
    assert events["V1Preflight"]["Properties"] == {"Path": "/v1/{proxy+}", "Method": "OPTIONS"}
    assert "Properties" not in events["Public"]  # the $default catch-all: /health (no docs in aws mode)
    assert set(events) == {"V1Api", "V1Preflight", "Public"}


def test_authorizer_checks_the_user_pool_and_app_client(template: dict[str, Any]) -> None:
    api = template["Globals"]["HttpApi"]
    authorizer = api["Auth"]["Authorizers"]["CognitoJwt"]
    assert authorizer["IdentitySource"] == "$request.header.Authorization"
    assert authorizer["JwtConfiguration"] == {
        "issuer": "https://cognito-idp.${AWS::Region}.amazonaws.com/${UserPool}",
        "audience": ["WebClient"],
    }
    assert api["DefaultRouteSettings"] == {"ThrottlingRateLimit": 5, "ThrottlingBurstLimit": 10}  # unchanged, every route


def test_user_pool_is_lite_google_only_without_self_sign_up(resources: dict[str, Any]) -> None:
    pool = resources["UserPool"]["Properties"]
    assert pool["UserPoolTier"] == "LITE"  # 10,000 MAU free
    assert pool["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"] is True
    assert pool["LambdaConfig"]["PreTokenGenerationConfig"]["LambdaVersion"] == "V1_0"  # the version Lite supports
    assert resources["GoogleIdentityProvider"]["Properties"]["ProviderType"] == "Google"
    assert resources["UserPoolDomain"]["Properties"]["ManagedLoginVersion"] == 1  # classic hosted UI, not an Essentials feature


def test_web_client_is_public_code_flow_google_only(resources: dict[str, Any]) -> None:
    client = resources["WebClient"]["Properties"]
    assert client["GenerateSecret"] is False  # nothing secret in the browser; PKCE protects the code exchange
    assert client["AllowedOAuthFlows"] == ["code"]
    assert client["SupportedIdentityProviders"] == ["Google"]
    assert client["ExplicitAuthFlows"] == ["ALLOW_REFRESH_TOKEN_AUTH"]  # no password sign-in
    _condition, with_web_app, localhost_only = client["CallbackURLs"]
    assert localhost_only == ["http://localhost:5173/"]
    assert client["LogoutURLs"] == client["CallbackURLs"]  # sign-out returns to the same places
    # WebAppOrigin may list several origins (e.g. the Vercel URL and a custom domain); each gets its own "/" URL.
    assert _callback_urls(with_web_app, "https://a.example") == ["http://localhost:5173/", "https://a.example/"]
    assert _callback_urls(with_web_app, "https://a.example,https://b.example") == [
        "http://localhost:5173/",
        "https://a.example/",
        "https://b.example/",
    ]


def _callback_urls(value: Any, web_app_origin: str) -> list[str]:
    """Replays !Split [",", !Sub [pattern, {Origins: !Join ["/,", !Split [",", !Ref WebAppOrigin]]}]] in Python."""
    split_on, (pattern, variables) = value
    join_with, (inner_split_on, ref) = variables["Origins"]
    assert ref == "WebAppOrigin"
    origins = join_with.join(web_app_origin.split(inner_split_on))
    result: list[str] = pattern.replace("${Origins}", origins).split(split_on)
    return result


def test_web_app_origin_accepts_a_list_of_https_origins_only(template: dict[str, Any]) -> None:
    pattern = re.compile(template["Parameters"]["WebAppOrigin"]["AllowedPattern"])
    assert pattern.fullmatch("")
    assert pattern.fullmatch("https://a.example")
    assert pattern.fullmatch("https://a.example,https://b.example")
    for bad in ("http://a.example", "https://a.example/", "https://a.example,", "https://a.example, https://b.example", "*"):
        assert not pattern.fullmatch(bad), bad


def test_google_secret_and_allowlist_are_hidden_and_dev_tokens_are_gone(template: dict[str, Any]) -> None:
    parameters = template["Parameters"]
    assert all(parameters[name]["NoEcho"] is True for name in ("GoogleClientId", "GoogleClientSecret", "AllowedEmails"))
    assert "Default" not in parameters["GoogleClientSecret"]  # never a value in the repo
    assert "DevTokens" not in parameters
    assert "DEV_TOKENS" not in resources_text(template)


def test_cors_never_allows_every_origin(template: dict[str, Any], resources: dict[str, Any]) -> None:
    api_origins = template["Globals"]["HttpApi"]["CorsConfiguration"]["AllowOrigins"]
    bucket_origins = resources["UploadsBucket"]["Properties"]["CorsConfiguration"]["CorsRules"][0]["AllowedOrigins"]
    assert api_origins == bucket_origins  # one list: ClientOrigins, plus the WebAppOrigin list when set
    assert "*" not in str(api_origins)
    assert template["Parameters"]["ClientOrigins"]["Default"] == "http://localhost:5173"
    assert template["Parameters"]["WebAppOrigin"]["Default"] == ""  # no hosted client yet


def resources_text(template: dict[str, Any]) -> str:
    return str(template["Resources"])


def test_daily_limits_are_on_by_default_and_only_the_api_can_count(template: dict[str, Any], resources: dict[str, Any]) -> None:
    parameters = template["Parameters"]
    assert parameters["DailyFileLimit"]["Default"] == 20
    assert parameters["DailyQuoteLimit"]["Default"] == 50
    api_env = resources["ApiFunction"]["Properties"]["Environment"]["Variables"]
    assert api_env["DAILY_FILE_LIMIT"] == "DailyFileLimit" and api_env["DAILY_QUOTE_LIMIT"] == "DailyQuoteLimit"
    assert api_env["USAGE_TABLE"] == "UsageTable"
    assert api_env["UNLIMITED_TENANTS"] == "UnlimitedTenants"
    assert parameters["UnlimitedTenants"]["NoEcho"] is True and parameters["UnlimitedTenants"]["Default"] == ""
    usage_statements = [
        statement
        for name, resource in resources.items()
        if resource["Type"] == "AWS::Serverless::Function"
        for policy in resource["Properties"].get("Policies", [])
        if isinstance(policy, dict)
        for statement in policy.get("Statement", [])
        if "UsageTable" in str(statement["Resource"])
    ]
    assert [s["Action"] for s in usage_statements] == [["dynamodb:UpdateItem"]]  # the API's atomic add, nothing else
