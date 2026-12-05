import boto3
from botocore.stub import Stubber

from kahiye.core.email import ConsoleEmailBackend, Email, SesEmailBackend, email_backend
from kahiye.core.settings import Settings

INVITE = Email(to="ops@example.test", subject="Your kahiye invite", text="Open https://app.example.test/invite/abc")


def test_console_backend_prints_the_message(capsys):
    ConsoleEmailBackend("no-reply@localhost").send(INVITE)
    assert capsys.readouterr().out == (
        "From: no-reply@localhost\nTo: ops@example.test\nSubject: Your kahiye invite\n\n"
        "Open https://app.example.test/invite/abc\n"
    )


def test_ses_backend_sends_simple_content():
    client = boto3.client("sesv2", region_name="ap-south-1", aws_access_key_id="test", aws_secret_access_key="test")
    stub = Stubber(client)
    stub.add_response(
        "send_email",
        {"MessageId": "m-1"},
        {
            "FromEmailAddress": "no-reply@example.test",
            "Destination": {"ToAddresses": ["ops@example.test"]},
            "Content": {
                "Simple": {
                    "Subject": {"Data": "Your kahiye invite"},
                    "Body": {"Text": {"Data": "Open https://app.example.test/invite/abc"}},
                }
            },
        },
    )
    with stub:
        SesEmailBackend("no-reply@example.test", client).send(INVITE)
    stub.assert_no_pending_responses()


def test_email_backend_follows_settings():
    console = email_backend(Settings.model_validate({"env": "test"}))
    ses = email_backend(Settings.model_validate({"env": "staging", "base_domain": "example.test"}))
    assert isinstance(console, ConsoleEmailBackend) and console.sender == "no-reply@localhost"
    assert isinstance(ses, SesEmailBackend) and ses.sender == "no-reply@example.test"
