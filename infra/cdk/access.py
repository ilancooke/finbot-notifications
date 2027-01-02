"""What GitHub may do in AWS. Updated by hand with the user's approval, never by the pipeline."""
from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam, aws_s3 as s3

from .stack import release_bucket

# GitHub's permanent IDs for the owner and repository, so a recreated name cannot sign in.
SUBJECT = "repo:ilancooke@8453151/finbot-notifications@1484113697"
ENVIRONMENTS = ("production", "production-infrastructure")
# The topic the emails came from before. Only needed to remove its subscription. Drop this after the switch.
OLD_SOURCE = "finbot-earnings-prod-validated"


class AccessStack(Stack):
    def __init__(self, scope, construct_id, *, settings, **kwargs):
        super().__init__(scope, construct_id, termination_protection=True, **kwargs)
        account, region, name = settings.account, settings.region, settings.stack_name

        def arn(service, resource):
            return f"arn:aws:{service}:{region}:{account}:{resource}"

        def allow(role, actions, *resources, **conditions):
            role.add_to_policy(iam.PolicyStatement(actions=actions, resources=list(resources), conditions=conditions or None))

        # "Archive" and "RuntimeBoundary" keep their names: both are in use.
        releases = s3.Bucket(self, "Archive", bucket_name=release_bucket(account), versioned=True,
            encryption=s3.BucketEncryption.S3_MANAGED, block_public_access=s3.BlockPublicAccess.BLOCK_ALL, enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED, removal_policy=RemovalPolicy.RETAIN,
            lifecycle_rules=[s3.LifecycleRule(prefix="assets/", expiration=Duration.days(365))])
        # Records of releases made by the earlier pipeline are never overwritten.
        releases.add_to_resource_policy(iam.PolicyStatement(sid="RequireCreateOnlyWrites", effect=iam.Effect.DENY,
            principals=[iam.AnyPrincipal()], actions=["s3:PutObject"], conditions={"Null": {"s3:if-none-match": "true"}},
            resources=[releases.arn_for_objects(prefix + "/*") for prefix in ("authorization", "releases", "candidates")]))
        queue, email, table = arn("sqs", name + "-earnings"), arn("sns", name + "-email"), arn("dynamodb", "table/" + name)
        group = arn("logs", "log-group:/finbot/" + name)
        # The most the email worker can ever do.
        boundary = iam.ManagedPolicy(self, "RuntimeBoundary", managed_policy_name="finbot-notifications-runtime-boundary", statements=[
            iam.PolicyStatement(actions=["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"], resources=[table]),
            iam.PolicyStatement(actions=["dynamodb:Query"], resources=[table + "/index/DueWork"]),
            iam.PolicyStatement(actions=["sns:Publish", "sns:ListSubscriptionsByTopic"], resources=[email]),
            iam.PolicyStatement(actions=["sqs:ReceiveMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueUrl",
                                         "sqs:DeleteMessage", "sqs:GetQueueAttributes"], resources=[queue]),
            iam.PolicyStatement(actions=["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"], resources=[group + ":*"]),
            iam.PolicyStatement(actions=["s3:GetObject"],
                resources=[f"arn:aws:s3:::{settings.report_bucket}/reports/*/run/briefing.md"])])

        # CloudFormation uses this role to update the service stack. It reaches only things named after that stack.
        builder = iam.Role(self, "Builder", role_name="finbot-notifications-builder",
            assumed_by=iam.ServicePrincipal("cloudformation.amazonaws.com"))
        function = arn("lambda", "function:" + name)
        allow(builder, ["lambda:*"], function, function + ":*")
        allow(builder, ["lambda:CreateEventSourceMapping", "lambda:UpdateEventSourceMapping", "lambda:DeleteEventSourceMapping"],
              "*", ArnEquals={"lambda:FunctionArn": [function, function + ":production"]})
        allow(builder, ["sqs:*"], arn("sqs", name + "-*"))
        allow(builder, ["sns:*"], arn("sns", name + "-*"))
        # The worker's topic belongs to another package. Only this queue can be connected to it.
        allow(builder, ["sns:Subscribe"], settings.source_topic_arn, StringEquals={"sns:Endpoint": queue})
        subscriptions = [settings.source_topic_arn, settings.source_topic_arn + ":*", arn("sns", OLD_SOURCE), arn("sns", OLD_SOURCE + ":*")]
        allow(builder, ["sns:GetSubscriptionAttributes", "sns:SetSubscriptionAttributes", "sns:ListSubscriptionsByTopic",
                        "sns:Unsubscribe"], *subscriptions)
        allow(builder, ["dynamodb:*"], table)
        allow(builder, ["events:*"], arn("events", f"rule/{name}-recovery"))
        allow(builder, ["logs:*"], group, group + ":*")
        allow(builder, ["cloudwatch:*"], arn("cloudwatch", f"alarm:{name}-*"))
        # These calls only read settings, and AWS does not let them be limited to one resource.
        allow(builder, ["lambda:GetEventSourceMapping", "lambda:ListEventSourceMappings", "logs:DescribeLogGroups",
                        "cloudwatch:DescribeAlarms"], "*")
        # Versions too, so a failed update can go back to code the earlier pipeline stored.
        allow(builder, ["s3:GetObject", "s3:GetObjectVersion"], releases.arn_for_objects("*"))
        worker = f"arn:aws:iam::{account}:role/{name}-WorkerRole*"
        allow(builder, ["iam:CreateRole", "iam:PutRolePolicy", "iam:DeleteRolePolicy"], worker,
              ArnEquals={"iam:PermissionsBoundary": boundary.managed_policy_arn})
        allow(builder, ["iam:GetRole", "iam:GetRolePolicy", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies",
                        "iam:DeleteRole", "iam:UpdateAssumeRolePolicy", "iam:TagRole", "iam:UntagRole"], worker)
        allow(builder, ["iam:PassRole"], worker, StringEquals={"iam:PassedToService": "lambda.amazonaws.com"})
        # Updating the stack never needs to read alerts, delete them or send email.
        builder.add_to_policy(iam.PolicyStatement(effect=iam.Effect.DENY, resources=["*"], actions=[
            "dynamodb:GetItem", "dynamodb:Query", "dynamodb:Scan", "dynamodb:DeleteItem", "dynamodb:DeleteTable", "sns:Publish"]))

        provider = iam.OpenIdConnectProvider.from_open_id_connect_provider_arn(self, "GitHub",
            f"arn:aws:iam::{account}:oidc-provider/token.actions.githubusercontent.com")
        github = iam.Role(self, "Deploy", role_name="finbot-notifications-deploy", max_session_duration=Duration.hours(1),
            assumed_by=iam.OpenIdConnectPrincipal(provider, conditions={"StringEquals": {
                "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                "token.actions.githubusercontent.com:sub": [f"{SUBJECT}:environment:{e}" for e in ENVIRONMENTS]}}))
        allow(github, ["cloudformation:CreateChangeSet", "cloudformation:DescribeChangeSet", "cloudformation:ExecuteChangeSet",
                       "cloudformation:DeleteChangeSet", "cloudformation:DescribeStacks", "cloudformation:DescribeStackEvents",
                       "cloudformation:GetTemplate", "cloudformation:GetTemplateSummary", "cloudformation:ListStackResources",
                       "cloudformation:UpdateTerminationProtection"], arn("cloudformation", f"stack/{name}/*"))
        allow(github, ["s3:GetObject", "s3:PutObject"], releases.arn_for_objects("assets/*"))
        allow(github, ["s3:ListBucket", "s3:GetBucketLocation", "s3:GetEncryptionConfiguration"], releases.bucket_arn)
        allow(github, ["iam:PassRole"], builder.role_arn, StringEquals={"iam:PassedToService": "cloudformation.amazonaws.com"})
        CfnOutput(self, "DeployRoleArn", value=github.role_arn)
        CfnOutput(self, "BuilderRoleArn", value=builder.role_arn)
