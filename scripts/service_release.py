# Service-specific inputs to the shared Lambda coordinator.
SERVICE = "notifications"
RUNTIME_LOCK = "requirements-runtime.lock"
VERIFIER = "scripts/verify_lambda.py"
APPLICATION_TESTS = {"tests/test_events.py", "tests/test_handler.py", "tests/test_service.py", "tests/test_aws.py"}
