"""Personal pilot infrastructure. Synthesis is offline and never deploys."""
from dataclasses import asdict
import json

from aws_cdk import DefaultStackSynthesizer, CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cw, aws_cloudwatch_actions as actions
from aws_cdk import aws_dynamodb as ddb, aws_events as events, aws_events_targets as targets
from aws_cdk import aws_iam as iam, aws_lambda as function, aws_lambda_event_sources as sources
from aws_cdk import aws_logs as logs, aws_sns as sns, aws_sqs as sqs, aws_s3 as s3


class NotificationsStack(Stack):
    def __init__(self, scope, construct_id, *, settings, asset_path=None, asset_location=None,
                 code_sha256=None, runtime_boundary_arn=None, consumption_enabled=False, **kwargs):
        if asset_location is not None:
            kwargs.setdefault("synthesizer", DefaultStackSynthesizer(generate_bootstrap_version_rule=False))
        super().__init__(scope, construct_id, termination_protection=True, **kwargs)
        prefix = settings.stack_name
        table = ddb.Table(self, "Dispatches", table_name=prefix,
            partition_key=ddb.Attribute(name="pk", type=ddb.AttributeType.STRING),
            billing_mode=ddb.BillingMode.PAY_PER_REQUEST, deletion_protection=True,
            removal_policy=RemovalPolicy.RETAIN,
            point_in_time_recovery_specification=ddb.PointInTimeRecoverySpecification(point_in_time_recovery_enabled=True))
        table.add_global_secondary_index(index_name="DueWork",
            partition_key=ddb.Attribute(name="recoverable", type=ddb.AttributeType.STRING),
            sort_key=ddb.Attribute(name="due", type=ddb.AttributeType.NUMBER),
            projection_type=ddb.ProjectionType.KEYS_ONLY)
        def queue(ident, suffix, **options):
            return sqs.Queue(self, ident, queue_name=prefix + suffix, retention_period=Duration.days(14),
                encryption=sqs.QueueEncryption.SQS_MANAGED, enforce_ssl=True,
                removal_policy=RemovalPolicy.RETAIN, **options)
        failed = queue("FailedWork", "-failed-work")
        delivery_failed = queue("FailedSourceDelivery", "-source-delivery-failed")
        email_failed = queue("FailedEmailDelivery", "-email-delivery-failed")
        incoming = queue("Input", "-earnings", visibility_timeout=Duration.seconds(360),
            receive_message_wait_time=Duration.seconds(20),
            dead_letter_queue=sqs.DeadLetterQueue(queue=failed, max_receive_count=5))
        email = sns.Topic(self, "EmailAlerts", topic_name=prefix + "-email", enforce_ssl=True)
        for destination, arn in ((incoming, settings.source_topic_arn), (delivery_failed, settings.source_topic_arn), (email_failed, email.topic_arn)):
            destination.add_to_resource_policy(iam.PolicyStatement(actions=["sqs:SendMessage"],
                principals=[iam.ServicePrincipal("sns.amazonaws.com")], resources=[destination.queue_arn],
                conditions={"ArnEquals": {"aws:SourceArn": arn}, "StringEquals": {"aws:SourceAccount": settings.account}}))
        source_subscription = sns.CfnSubscription(self, "EarningsSubscription", protocol="sqs",
            endpoint=incoming.queue_arn, topic_arn=settings.source_topic_arn, raw_message_delivery=False,
            redrive_policy={"deadLetterTargetArn": delivery_failed.queue_arn})
        source_subscription.node.add_dependency(incoming, delivery_failed)
        recipient = sns.CfnSubscription(self, "PersonalEmail", protocol="email", endpoint=settings.recipient,
            topic_arn=email.topic_arn, redrive_policy={"deadLetterTargetArn": email_failed.queue_arn})
        recipient.node.add_dependency(email_failed)
        group = logs.LogGroup(self, "Logs", log_group_name="/finbot/" + prefix,
            retention=logs.RetentionDays.ONE_MONTH, removal_policy=RemovalPolicy.RETAIN)
        boundary = None if runtime_boundary_arn is None else iam.ManagedPolicy.from_managed_policy_arn(
            self, "RuntimeBoundary", runtime_boundary_arn)
        role = iam.Role(self, "WorkerRole", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"), permissions_boundary=boundary)
        group.grant_write(role)
        role.add_to_policy(iam.PolicyStatement(actions=["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"], resources=[table.table_arn]))
        role.add_to_policy(iam.PolicyStatement(actions=["dynamodb:Query"], resources=[table.table_arn + "/index/DueWork"]))
        role.add_to_policy(iam.PolicyStatement(actions=["sns:Publish", "sns:ListSubscriptionsByTopic"], resources=[email.topic_arn]))
        if asset_location is None:
            code = function.Code.from_asset(str(asset_path))
        else:
            bucket = s3.Bucket.from_bucket_name(self, "ReleaseArchive", asset_location["S3Bucket"])
            code = function.Code.from_bucket(bucket, asset_location["S3Key"], object_version=asset_location["S3ObjectVersion"])
        worker = function.Function(self, "Worker", function_name=prefix, runtime=function.Runtime.PYTHON_3_13,
            architecture=function.Architecture.X86_64,
            code=code,
            handler="finbot_notifications.handler.handler", role=role, memory_size=256, timeout=Duration.seconds(60),
            logging_format=function.LoggingFormat.JSON, log_group=group,
            application_log_level_v2=function.ApplicationLogLevel.INFO,
            environment={"NOTIFICATIONS_SETTINGS": json.dumps(asdict(settings)), "NOTIFICATIONS_TABLE": table.table_name,
                         "NOTIFICATIONS_EMAIL_TOPIC": email.topic_arn, "NOTIFICATIONS_INPUT_QUEUE_ARN": incoming.queue_arn})
        if code_sha256 is not None:
            worker.invalidate_version_based_on(code_sha256)
        version = worker.current_version
        version.apply_removal_policy(RemovalPolicy.RETAIN)
        if code_sha256 is not None:
            version.node.default_child.add_property_override("CodeSha256", code_sha256)
        live = function.Alias(self, "Production", alias_name="production", version=version)
        # Keep the existing mapping construct path/logical ID while changing its target.
        worker.add_event_source(sources.SqsEventSource(incoming, batch_size=1, report_batch_item_failures=True,
            max_concurrency=2, enabled=consumption_enabled))
        for child in worker.node.children:
            if isinstance(child, function.EventSourceMapping):
                child.node.default_child.add_property_override("FunctionName", live.function_arn)
        events.Rule(self, "Recovery", rule_name=prefix + "-recovery", schedule=events.Schedule.rate(Duration.minutes(1)),
            enabled=consumption_enabled, targets=[targets.LambdaFunction(live, event=events.RuleTargetInput.from_object({"action": "drain"}), retry_attempts=0)])
        review = logs.MetricFilter(self, "ReviewRequired", log_group=group,
            filter_pattern=logs.FilterPattern.any(logs.FilterPattern.string_value("$.outcome", "=", "uncertain"),
                logs.FilterPattern.string_value("$.outcome", "=", "failed"),
                logs.FilterPattern.string_value("$.outcome", "=", "recovery_failed")),
            metric_namespace=prefix, metric_name="ReviewRequired", metric_value="1", default_value=0)
        for name, metric, threshold in (
            ("FailedWork", failed.metric_approximate_number_of_messages_visible(), 1),
            ("SourceDeliveryFailed", delivery_failed.metric_approximate_number_of_messages_visible(), 1),
            ("EmailDeliveryFailed", email_failed.metric_approximate_number_of_messages_visible(), 1),
            ("InputAge", incoming.metric_approximate_age_of_oldest_message(), 300),
            ("WorkerErrors", worker.metric_errors(statistic="Sum", period=Duration.minutes(5)), 1),
            ("ReviewRequired", review.metric(statistic="Sum", period=Duration.minutes(5)), 1),
        ):
            alarm = cw.Alarm(self, name + "Alarm", alarm_name=prefix + "-" + name, metric=metric,
                threshold=threshold, evaluation_periods=1, treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
                comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD)
            email.add_to_resource_policy(iam.PolicyStatement(actions=["sns:Publish"],
                principals=[iam.ServicePrincipal("cloudwatch.amazonaws.com")], resources=[email.topic_arn],
                conditions={"StringEquals": {"aws:SourceAccount": settings.account},
                            "ArnEquals": {"aws:SourceArn": alarm.alarm_arn}}))
            alarm.add_alarm_action(actions.SnsAction(email))
        for name, value in {"ProcessingTable": table.table_name, "InputQueueUrl": incoming.queue_url,
            "InputQueueArn": incoming.queue_arn, "EmailTopicArn": email.topic_arn, "LogGroup": group.log_group_name,
            "WorkerName": worker.function_name, "ProductionAliasArn": live.function_arn,
            "ConsumptionEnabled": str(consumption_enabled).lower()}.items():
            CfnOutput(self, name, value=value)
