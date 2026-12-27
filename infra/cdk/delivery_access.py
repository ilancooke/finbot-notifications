"""Separately administered delivery access/archive stack; never deployed by CI.

Workflow API actions originate in the checked Autopilot catalogue and are narrowed
here to the phase-0 capability matrix. CloudFormation provider permissions are a
separate explicit service capability contract, not inferred application policies.
"""
import json
from pathlib import Path

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam, aws_s3 as s3

PREFIX = "finbot-notifications"
SUBJECT = "repo:ilancooke@8453151/finbot-notifications@1484113697"


class DeliveryAccessStack(Stack):
    def __init__(self, scope, construct_id, *, setup, **kwargs):
        super().__init__(scope, construct_id, termination_protection=True, **kwargs)
        account, region, name = setup["account"], setup["region"], setup["stack"]
        stack_arn = f"arn:aws:cloudformation:{region}:{account}:stack/{name}/*"
        worker_arn = f"arn:aws:lambda:{region}:{account}:function:{name}"
        worker_role = setup["worker_role_arn"]
        mapping_arn = f"arn:aws:lambda:{region}:{account}:event-source-mapping:{setup['mapping_uuid']}"
        queue_arns = [f"arn:aws:sqs:{region}:{account}:{name}{suffix}" for suffix in
                      ("-earnings", "-failed-work", "-source-delivery-failed", "-email-delivery-failed")]
        topic_arn = f"arn:aws:sns:{region}:{account}:{name}-email"
        table_arn = f"arn:aws:dynamodb:{region}:{account}:table/{name}"
        logs_arn = f"arn:aws:logs:{region}:{account}:log-group:/finbot/{name}"
        rule_arn = f"arn:aws:events:{region}:{account}:rule/{name}-recovery"
        catalogue = json.loads((Path(__file__).parents[1] / "delivery/sdk-actions.json").read_text())
        generated_actions = set(catalogue["actions"])
        def allow(role, actions, resources, **options):
            role.add_to_policy(iam.PolicyStatement(actions=actions, resources=resources, **options))
        def sdk(role, actions, resources, **options):
            if not set(actions) <= generated_actions:
                raise ValueError("Regenerate and review the Autopilot SDK action catalogue")
            allow(role, actions, resources, **options)
        archive = s3.Bucket(self, "Archive", bucket_name=setup["archive_bucket"], versioned=True,
            encryption=s3.BucketEncryption.S3_MANAGED, block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True, object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED, removal_policy=RemovalPolicy.RETAIN)
        archive.add_to_resource_policy(iam.PolicyStatement(sid="RequireCreateOnlyWrites", effect=iam.Effect.DENY,
            principals=[iam.AnyPrincipal()], actions=["s3:PutObject"], resources=[
                archive.arn_for_objects(prefix + "/*") for prefix in ("authorization", "releases", "candidates")],
            conditions={"Null": {"s3:if-none-match": "true"}}))
        archive.add_to_resource_policy(iam.PolicyStatement(sid="RequireExplicitEncryption", effect=iam.Effect.DENY,
            principals=[iam.AnyPrincipal()], actions=["s3:PutObject"], resources=[archive.arn_for_objects("*")],
            conditions={"StringNotEquals": {"s3:x-amz-server-side-encryption": "AES256"}}))
        pointer = archive.arn_for_objects("current.json")
        archive.add_to_resource_policy(iam.PolicyStatement(sid="RequireConditionalPointer", effect=iam.Effect.DENY,
            principals=[iam.AnyPrincipal()], actions=["s3:PutObject"], resources=[pointer],
            conditions={"Null": {"s3:if-match": "true", "s3:if-none-match": "true"}}))
        provider = iam.OpenIdConnectProvider.from_open_id_connect_provider_arn(self, "GitHub",
            f"arn:aws:iam::{account}:oidc-provider/token.actions.githubusercontent.com")
        roles = {}
        for kind, environment in (("plan", "production-plan"), ("application", "production"), ("infrastructure", "production-infrastructure")):
            roles[kind] = iam.Role(self, kind.title(), role_name=f"{PREFIX}-delivery-{kind}",
                assumed_by=iam.OpenIdConnectPrincipal(provider, conditions={"StringEquals": {
                    "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                    "token.actions.githubusercontent.com:sub": SUBJECT + ":environment:" + environment}}))
        executors = {kind: iam.Role(self, kind.title() + "Executor", role_name=f"{PREFIX}-{kind}-executor",
                    assumed_by=iam.ServicePrincipal("cloudformation.amazonaws.com"))
                    for kind in ("application", "infrastructure")}
        # This maximum runtime policy is administered outside the service deployment.
        boundary = iam.ManagedPolicy(self, "RuntimeBoundary", managed_policy_name=PREFIX + "-runtime-boundary", statements=[
            iam.PolicyStatement(actions=["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"], resources=[table_arn]),
            iam.PolicyStatement(actions=["dynamodb:Query"], resources=[table_arn + "/index/DueWork"]),
            iam.PolicyStatement(actions=["sns:Publish", "sns:ListSubscriptionsByTopic"], resources=[topic_arn]),
            iam.PolicyStatement(actions=["sqs:ReceiveMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueUrl",
                                         "sqs:DeleteMessage", "sqs:GetQueueAttributes"], resources=[queue_arns[0]]),
            iam.PolicyStatement(actions=["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"], resources=[logs_arn + ":*"])
        ])
        # Drift detection needs provider read permissions for the stack resources.
        # Grant them to the callers and both possible associated service roles so
        # the next plan still works after a constrained executor becomes associated.
        metadata_reads = [
            (["iam:GetRole", "iam:ListAttachedRolePolicies", "iam:ListRolePolicies", "iam:GetRolePolicy"], [worker_role]),
            (["lambda:GetFunction", "lambda:GetPolicy", "lambda:GetFunctionConfiguration", "lambda:GetAlias",
              "lambda:GetProvisionedConcurrencyConfig", "lambda:GetRuntimeManagementConfig", "lambda:GetFunctionCodeSigningConfig",
              "lambda:GetFunctionRecursionConfig", "lambda:GetFunctionScalingConfig", "lambda:ListTags"], [worker_arn, worker_arn + ":*"]),
            (["lambda:GetEventSourceMapping", "lambda:ListTags"], [mapping_arn]),
            (["events:DescribeRule", "events:ListTargetsByRule", "events:ListTagsForResource"], [rule_arn]),
            (["sqs:GetQueueAttributes", "sqs:ListQueueTags"], queue_arns),
            (["dynamodb:DescribeTable", "dynamodb:DescribeContinuousBackups", "dynamodb:DescribeTimeToLive",
              "dynamodb:DescribeContributorInsights", "dynamodb:DescribeKinesisStreamingDestination", "dynamodb:ListTagsOfResource",
              "dynamodb:GetResourcePolicy"], [table_arn]),
            (["sns:GetTopicAttributes", "sns:ListTagsForResource", "sns:ListSubscriptionsByTopic", "sns:GetDataProtectionPolicy"], [topic_arn]),
            (["sns:GetSubscriptionAttributes"], [setup["source_subscription_arn"], setup["email_subscription_arn"]]),
            (["logs:DescribeMetricFilters", "logs:ListTagsForResource", "logs:GetDataProtectionPolicy", "logs:DescribeIndexPolicies"], [logs_arn, logs_arn + ":*"]),
            (["cloudwatch:DescribeAlarms", "cloudwatch:ListTagsForResource"], [f"arn:aws:cloudwatch:{region}:{account}:alarm:{name}-*"]),
            # These metadata APIs do not support resource-level authorization.
            (["cloudformation:BatchDescribeTypeConfigurations", "logs:DescribeLogGroups", "logs:DescribeResourcePolicies"], ["*"]),
        ]
        for identity in [*roles.values(), *executors.values()]:
            for read_actions, read_resources in metadata_reads:
                allow(identity, read_actions, read_resources)
        role_arns = [worker_role] + [r.role_arn for r in roles.values()] + [r.role_arn for r in executors.values()]
        for kind, role in roles.items():
            sdk(role, ["cloudformation:DescribeStacks", "cloudformation:GetTemplate", "cloudformation:ListStackResources",
                       "cloudformation:DetectStackDrift", "cloudformation:DetectStackResourceDrift"], [stack_arn])
            sdk(role, ["cloudformation:DescribeStackDriftDetectionStatus"], ["*"])
            sdk(role, ["lambda:GetAlias", "lambda:GetFunctionConfiguration"], [worker_arn, worker_arn + ":*"])
            sdk(role, ["lambda:GetEventSourceMapping"], [mapping_arn])
            sdk(role, ["events:DescribeRule", "events:ListTargetsByRule"], [rule_arn])
            sdk(role, ["iam:GetRole", "iam:ListRolePolicies", "iam:GetRolePolicy", "iam:ListAttachedRolePolicies"], role_arns)
            sdk(role, ["iam:GetPolicy", "iam:GetPolicyVersion"], [boundary.managed_policy_arn])
            sdk(role, ["s3:GetObject", "s3:GetObjectVersion"], [archive.arn_for_objects(prefix + "/*") for prefix in ("candidates", "releases", "authorization")])
            sdk(role, ["s3:GetObject"], [pointer])
            if kind != "plan":
                sdk(role, ["s3:PutObject"], [pointer], conditions={
                    "StringEquals": {"s3:x-amz-server-side-encryption": "AES256"},
                    "Null": {"s3:if-match": "false"}})
            sdk(role, ["s3:PutObject"], [archive.arn_for_objects(("candidates" if kind == "plan" else "releases") + "/*")],
                conditions={"StringEquals": {"s3:x-amz-server-side-encryption": "AES256"}, "Null": {"s3:if-none-match": "false"}})
            role.add_to_policy(iam.PolicyStatement(effect=iam.Effect.DENY, actions=["sts:AssumeRole", "cloudformation:ExecuteChangeSet",
                "cloudformation:CreateChangeSet", "cloudformation:CreateStack", "cloudformation:DeleteStack", "cloudformation:SetStackPolicy",
                "iam:CreateRole", "iam:PutRolePolicy", "iam:AttachRolePolicy", "iam:PutRolePermissionsBoundary"], resources=["*"]))
            if kind != "plan":
                executor = executors[kind]
                sdk(role, ["cloudformation:UpdateStack"], [stack_arn], conditions={"ArnEquals": {"cloudformation:RoleArn": executor.role_arn},
                    "Null": {"cloudformation:RoleArn": "false"}})
                sdk(role, ["iam:PassRole"], [executor.role_arn], conditions={"StringEquals": {"iam:PassedToService": "cloudformation.amazonaws.com"}})
                role.add_to_policy(iam.PolicyStatement(effect=iam.Effect.DENY, actions=["cloudformation:UpdateStack"], resources=["*"],
                    conditions={"ArnNotEquals": {"cloudformation:RoleArn": executor.role_arn}}))
                role.add_to_policy(iam.PolicyStatement(effect=iam.Effect.DENY, actions=["cloudformation:UpdateStack"], resources=["*"],
                    conditions={"Null": {"cloudformation:RoleArn": "true"}}))
        # Provider capabilities: only this function, its versions/alias, and necessary reads.
        function_reads = ["lambda:GetFunction", "lambda:GetFunctionConfiguration", "lambda:GetAlias", "lambda:ListAliases",
            "lambda:ListVersionsByFunction", "lambda:GetProvisionedConcurrencyConfig", "lambda:GetRuntimeManagementConfig",
            "lambda:GetFunctionCodeSigningConfig", "lambda:GetFunctionRecursionConfig", "lambda:GetFunctionScalingConfig", "lambda:ListTags"]
        for executor in executors.values():
            allow(executor, function_reads + ["lambda:UpdateFunctionCode", "lambda:PublishVersion", "lambda:UpdateAlias"], [worker_arn, worker_arn + ":*"])
            allow(executor, ["s3:GetObject", "s3:GetObjectVersion"], [archive.arn_for_objects("candidates/assets/*"), setup["legacy_asset_arn"]])
        app = executors["application"]
        app.add_to_policy(iam.PolicyStatement(effect=iam.Effect.DENY, actions=["lambda:UpdateFunctionConfiguration", "lambda:PutFunctionConcurrency",
            "lambda:DeleteFunctionConcurrency", "lambda:DeleteFunction", "lambda:AddPermission", "lambda:RemovePermission",
            "iam:Create*", "iam:Delete*", "iam:Put*", "iam:Update*", "iam:Attach*", "iam:Detach*", "iam:Add*", "iam:Remove*",
            "iam:Set*", "iam:Tag*", "iam:Untag*", "iam:Upload*", "iam:PassRole"], resources=["*"]))
        infra = executors["infrastructure"]
        allow(infra, ["lambda:UpdateFunctionConfiguration", "lambda:CreateAlias", "lambda:DeleteAlias", "lambda:AddPermission",
            "lambda:RemovePermission", "lambda:GetPolicy", "lambda:TagResource", "lambda:UntagResource"], [worker_arn, worker_arn + ":*"])
        allow(infra, ["lambda:UpdateEventSourceMapping"], [mapping_arn])
        allow(infra, ["iam:PassRole"], [worker_role], conditions={"StringEquals": {"iam:PassedToService": "lambda.amazonaws.com"}})
        allow(infra, ["iam:PutRolePolicy",
                      "iam:DeleteRolePolicy", "iam:TagRole", "iam:UntagRole", "iam:UpdateRoleDescription"], [worker_role])
        allow(infra, ["iam:PutRolePermissionsBoundary"], [worker_role], conditions={"ArnEquals": {"iam:PermissionsBoundary": boundary.managed_policy_arn}})
        allow(infra, ["events:PutRule", "events:PutTargets",
                      "events:RemoveTargets", "events:TagResource", "events:UntagResource"], [rule_arn])
        allow(infra, ["sqs:SetQueueAttributes", "sqs:TagQueue", "sqs:UntagQueue"], queue_arns)
        allow(infra, ["dynamodb:UpdateContinuousBackups", "dynamodb:TagResource", "dynamodb:UntagResource"], [table_arn])
        allow(infra, ["sns:SetTopicAttributes", "sns:TagResource", "sns:UntagResource"], [topic_arn])
        allow(infra, ["logs:PutMetricFilter", "logs:PutRetentionPolicy"], [logs_arn, logs_arn + ":*"])
        allow(infra, ["cloudwatch:PutMetricAlarm", "cloudwatch:TagResource",
                      "cloudwatch:UntagResource"], [f"arn:aws:cloudwatch:{region}:{account}:alarm:{name}-*"])
        # No create/delete of storage, SNS Subscribe/Publish, business data APIs,
        # managed policy changes, access-stack updates, or shared bootstrap access.
        for kind, role in roles.items():
            CfnOutput(self, kind.title() + "RoleArn", value=role.role_arn)
        for kind, role in executors.items():
            CfnOutput(self, kind.title() + "ExecutorArn", value=role.role_arn)
        CfnOutput(self, "ArchiveBucket", value=archive.bucket_name)
        CfnOutput(self, "RuntimeBoundaryArn", value=boundary.managed_policy_arn)
