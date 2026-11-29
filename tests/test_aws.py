"""AWS に触る部分を、moto (AWS の代用品) に向けて確かめます。

moto と boto3 がない環境では、このテストは飛ばされます。
moto は EC2 を実際には起動しません。状態と目印の記録だけを確かめます。
"""

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

try:
    import boto3
    from moto import mock_aws

    from agentbox import cli, lambda_handlers
    from agentbox.aws import (
        TAG_BUSY,
        TAG_RECV,
        Ec2Self,
        SqsInstructionReceiver,
        SqsOutbox,
        queue_name,
    )
except ImportError:  # pragma: no cover
    boto3 = None

from agentbox.agent import Agent
from tests.fakes import FakeRunner, World

REGION = "us-east-1"


@unittest.skipIf(boto3 is None, "moto と boto3 が必要")
class AwsTest(unittest.TestCase):
    def setUp(self):
        credentials = {
            "AWS_ACCESS_KEY_ID": "testing",
            "AWS_SECRET_ACCESS_KEY": "testing",
            "AWS_DEFAULT_REGION": REGION,
        }
        patcher = mock.patch.dict(os.environ, credentials)
        patcher.start()
        self.addCleanup(patcher.stop)
        aws = mock_aws()
        aws.start()
        self.addCleanup(aws.stop)

        self.sqs = boto3.client("sqs")
        self.ec2 = boto3.client("ec2")
        dynamodb = boto3.client("dynamodb")
        dynamodb.create_table(
            TableName="sessions",
            KeySchema=[{"AttributeName": "session", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "session", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        fifo = {"FifoQueue": "true"}
        self.inbox = self.sqs.create_queue(QueueName="inbox.fifo", Attributes=fifo)["QueueUrl"]
        self.outbox = self.sqs.create_queue(QueueName="outbox.fifo", Attributes=fifo)["QueueUrl"]
        image = self.ec2.describe_images()["Images"][0]["ImageId"]
        template = self.ec2.create_launch_template(
            LaunchTemplateName="agentbox",
            LaunchTemplateData={"ImageId": image, "InstanceType": "t3.small"},
        )["LaunchTemplate"]["LaunchTemplateId"]
        settings = {
            "AGENTBOX_SESSIONS_TABLE": "sessions",
            "AGENTBOX_INBOX_URL": self.inbox,
            "AGENTBOX_OUTBOX_URL": self.outbox,
            "AGENTBOX_QUEUE_PREFIX": "agentbox-s",
            "AGENTBOX_LAUNCH_TEMPLATE_ID": template,
        }
        patcher = mock.patch.dict(os.environ, settings)
        patcher.start()
        self.addCleanup(patcher.stop)

    # --- 補助 ---

    def run_control(self):
        """受信箱の件を、関数に渡す。成功した件は消す。"""
        messages = self.sqs.receive_message(
            QueueUrl=self.inbox, MaxNumberOfMessages=10, VisibilityTimeout=0
        ).get("Messages", [])
        if not messages:
            return 0
        event = {"Records": [{"messageId": m["MessageId"], "body": m["Body"]} for m in messages]}
        failed = {
            item["itemIdentifier"]
            for item in lambda_handlers.control_handler(event, None)["batchItemFailures"]
        }
        for message in messages:
            if message["MessageId"] not in failed:
                self.sqs.delete_message(QueueUrl=self.inbox, ReceiptHandle=message["ReceiptHandle"])
        return len(messages) - len(failed)

    def instances(self):
        response = self.ec2.describe_instances()
        return [i for r in response["Reservations"] for i in r["Instances"]]

    def agent_for(self, session, instance_id):
        world = World()  # 記録簿と Claude Code だけ、代用品を使う
        url = self.sqs.get_queue_url(QueueName=queue_name("agentbox-s", session))["QueueUrl"]
        this_instance = Ec2Self(self.ec2, instance_id)

        class Clock:
            time = 0.0

            def now(self):
                return self.time

        clock = Clock()
        agent = Agent(
            SqsInstructionReceiver(self.sqs, url, wait_seconds=0),
            world,
            FakeRunner(world),
            SqsOutbox(self.sqs, self.outbox, session),
            this_instance,
            this_instance,
            clock,
            idle_seconds=5,
        )
        return agent, world, clock

    # --- テスト ---

    def test_instruction_flows_from_cli_to_answer_and_the_box_sleeps_and_wakes(self):
        session = cli.send(None, "一つ目の指示")
        self.assertEqual(self.run_control(), 1)

        (instance,) = self.instances()
        tags = {t["Key"]: t["Value"] for t in instance["Tags"]}
        self.assertEqual(tags["agentbox:session"], session)
        self.assertEqual(instance["State"]["Name"], "running")
        agent, world, clock = self.agent_for(session, instance["InstanceId"])
        while agent.step():
            clock.time += 1
        self.assertEqual(world.transcript, [(1, False)])
        self.assertEqual(world.journal[1].text, "一つ目の指示")

        (instance,) = self.instances()
        tags = {t["Key"]: t["Value"] for t in instance["Tags"]}
        self.assertEqual((tags[TAG_RECV], tags[TAG_BUSY]), ("1", "false"))
        self.assertEqual(instance["State"]["Name"], "stopped")

        output = io.StringIO()
        with redirect_stdout(output):
            cli.watch(once=True)
        self.assertIn(f"--- {session} #1", output.getvalue())

        # 見回りだけでは起きない。
        self.assertEqual(lambda_handlers.patrol_handler({}, None), {"sessions": 1})
        self.assertEqual(self.run_control(), 1)
        self.assertEqual(self.instances()[0]["State"]["Name"], "stopped")

        # 次の指示で起きる。新しいEC2は作らない。
        cli.send(session, "二つ目の指示")
        self.assertEqual(self.run_control(), 1)
        (instance,) = self.instances()
        self.assertEqual(instance["State"]["Name"], "running")

    def test_deleted_session_leaves_no_box_queue_or_record_and_its_name_can_be_reused(self):
        session = cli.send(None, "指示")
        self.assertEqual(self.run_control(), 1)

        cli.delete(session)
        self.assertEqual(self.run_control(), 1)
        self.assertEqual([i["State"]["Name"] for i in self.instances()], ["terminated"])

        # 続きは、見回りが進める。
        self.assertEqual(lambda_handlers.patrol_handler({}, None), {"sessions": 1})
        self.assertEqual(self.run_control(), 1)
        with self.assertRaises(self.sqs.exceptions.QueueDoesNotExist):
            self.sqs.get_queue_url(QueueName=queue_name("agentbox-s", session))
        self.assertEqual(lambda_handlers.patrol_handler({}, None), {"sessions": 0})

        cli.send(session, "作り直した後の指示")
        self.assertEqual(self.run_control(), 1)
        states = sorted(i["State"]["Name"] for i in self.instances())
        self.assertEqual(states, ["running", "terminated"])

    def test_redelivered_inbox_event_does_not_create_a_second_instruction_or_box(self):
        session = cli.send(None, "指示")
        message = self.sqs.receive_message(QueueUrl=self.inbox, VisibilityTimeout=0)["Messages"][0]
        event = {"Records": [{"messageId": message["MessageId"], "body": message["Body"]}]}
        for _ in range(2):
            self.assertEqual(
                lambda_handlers.control_handler(event, None), {"batchItemFailures": []}
            )
        self.assertEqual(len(self.instances()), 1)
        url = self.sqs.get_queue_url(QueueName=queue_name("agentbox-s", session))["QueueUrl"]
        count = self.sqs.get_queue_attributes(
            QueueUrl=url, AttributeNames=["ApproximateNumberOfMessages"]
        )["Attributes"]["ApproximateNumberOfMessages"]
        self.assertEqual(count, "1")

    def test_failed_record_and_everything_after_it_are_reported_as_failed(self):
        good = json.dumps({"kind": "instruction", "session": "a", "event_id": "e1", "text": "x"})
        bad = "not json"
        event = {
            "Records": [
                {"messageId": "m1", "body": good},
                {"messageId": "m2", "body": bad},
                {"messageId": "m3", "body": good},
            ]
        }
        with redirect_stdout(io.StringIO()):
            result = lambda_handlers.control_handler(event, None)
        self.assertEqual(
            result, {"batchItemFailures": [{"itemIdentifier": "m2"}, {"itemIdentifier": "m3"}]}
        )


if __name__ == "__main__":
    unittest.main()
