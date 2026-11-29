"""プロキシを実際に起動して確かめるテスト。mitmproxy と moto (server) が要ります。

Agent Box 側の部品 (証明書の受け取り、指示の受信、答えの送信、目印の更新) を、仮の認証情報で、
起動したプロキシ越しに動かします。AWS は、代用品 (moto) のサーバーを使います。
プロキシが署名した後の送り先だけを、テスト用のアドオンで代用品に向け直します。
"""

import json
import logging
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import boto3
from botocore.config import Config
from moto.server import ThreadedMotoServer

from agentbox import box_setup
from agentbox.aws import Ec2Self, SqsInstructionReceiver, SqsOutbox, queue_name
from agentbox.ports import Completion

ROOT = Path(__file__).resolve().parent.parent
REGION = "us-east-1"
ACCOUNT = "123456789012"
REAL_TOKEN = "real-token-for-test"
MITMDUMP = "import sys; from mitmproxy.tools.main import mitmdump; sys.exit(mitmdump())"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def rules(vpc_id: str) -> dict:
    return {
        "mode": "enforce",
        "destinations": [
            {"host": f"sqs.{REGION}.amazonaws.com", "signer": "aws", "service": "sqs", "role": "box"},
            {"host": f"ec2.{REGION}.amazonaws.com", "signer": "aws", "service": "ec2", "role": "box"},
            {"host": f"logs.{REGION}.amazonaws.com", "signer": "aws", "service": "logs"},
        ],
        "passthrough": [],
        "aws": {
            "region": REGION,
            "vpc_id": vpc_id,
            "presets": {"default": ["dev"]},
            "default_preset": "default",
            "roles": {
                "box": {"arn": f"arn:aws:iam::{ACCOUNT}:role/agentbox-box"},
                "dev": {"arn": f"arn:aws:iam::{ACCOUNT}:role/agentbox-dev", "services": ["logs"]},
                "prod": {"arn": f"arn:aws:iam::{ACCOUNT}:role/agentbox-prod", "services": ["logs"]},
            },
        },
    }


class ProxyProcessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # このテストの通信は、すべて手元で完結する。周りのプロキシの設定を持ち込まない。
        environment = mock.patch.dict(os.environ)
        environment.start()
        cls.addClassCleanup(environment.stop)
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            os.environ.pop(name, None)
        cls.work = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.work, ignore_errors=True)

        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        moto_port = free_port()
        cls.moto = ThreadedMotoServer(ip_address="127.0.0.1", port=moto_port, verbose=False)
        cls.moto.start()
        cls.addClassCleanup(cls.moto.stop)
        cls.endpoint = f"http://127.0.0.1:{moto_port}"
        direct = {"region_name": REGION, "endpoint_url": cls.endpoint,
                  "aws_access_key_id": "testing", "aws_secret_access_key": "testing"}
        cls.ec2 = boto3.client("ec2", **direct)
        cls.sqs = boto3.client("sqs", **direct)

        # Agent Box にあたる EC2。送り元のアドレスを、このテストの送り元 (127.0.0.1) に合わせる。
        vpc = cls.ec2.create_vpc(CidrBlock="127.0.0.0/16")["Vpc"]["VpcId"]
        subnet = cls.ec2.create_subnet(VpcId=vpc, CidrBlock="127.0.0.0/24")["Subnet"]["SubnetId"]
        image = cls.ec2.describe_images()["Images"][0]["ImageId"]
        cls.instance = cls.ec2.run_instances(
            ImageId=image, MinCount=1, MaxCount=1, SubnetId=subnet, PrivateIpAddress="127.0.0.1",
            TagSpecifications=[{"ResourceType": "instance",
                                "Tags": [{"Key": "agentbox:session", "Value": "s1"}]}],
        )["Instances"][0]["InstanceId"]
        cls.queue = cls.sqs.create_queue(
            QueueName=queue_name("agentbox-s", "s1"), Attributes={"FifoQueue": "true"})["QueueUrl"]
        cls.outbox = cls.sqs.create_queue(
            QueueName="agentbox-outbox.fifo", Attributes={"FifoQueue": "true"})["QueueUrl"]

        cls.port = free_port()
        cls.proxy_url = f"http://127.0.0.1:{cls.port}"
        cls.log = cls.work / "flows.jsonl"
        (cls.work / "rules.json").write_text(json.dumps(rules(vpc)))
        cls.proxy = cls.start_proxy(cls.work / "rules.json")
        cls.addClassCleanup(cls.stop, cls.proxy)

        # Agent Box 側の準備。証明書を、プロキシ自身から受け取る。
        deadline = time.time() + 60
        while True:
            try:
                ca = box_setup.fetch_proxy_ca({"proxy_url": cls.proxy_url}, attempts=1)
                break
            except RuntimeError:
                if time.time() > deadline or cls.proxy.poll() is not None:
                    raise
                time.sleep(0.5)
        cls.ca = cls.work / "ca.pem"
        cls.ca.write_text(ca)

    @classmethod
    def start_proxy(cls, rules_file: Path) -> subprocess.Popen:
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(cls.work),
            # プロキシ自身が AWS を呼ぶときの宛先と、認証情報。本番では、EC2 のロールから得る。
            "AWS_ENDPOINT_URL": cls.endpoint,
            "AWS_ACCESS_KEY_ID": "testing",
            "AWS_SECRET_ACCESS_KEY": "testing",
            "AWS_EC2_METADATA_DISABLED": "true",
            "AGENTBOX_TEST_UPSTREAM": cls.endpoint.removeprefix("http://"),
        }
        return subprocess.Popen(
            [sys.executable, "-c", MITMDUMP, "-q", "--listen-host", "127.0.0.1",
             "-p", str(cls.port), "--set", f"confdir={cls.work}/mitm",
             "--set", "onboarding=false", "--set", "connection_strategy=lazy",
             "-s", str(ROOT / "proxy" / "agentbox_proxy.py"),
             "-s", str(ROOT / "tests" / "proxy_redirect.py"),
             "--set", f"agentbox_rules={rules_file}", "--set", f"agentbox_log={cls.log}"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )

    @staticmethod
    def stop(process: subprocess.Popen) -> None:
        process.terminate()
        process.wait(timeout=20)
        process.stdout.close()

    def client(self, service: str):
        """Agent Box の中と同じ条件のクライアント。仮の認証情報で、プロキシを通す。"""
        return boto3.client(
            service, region_name=REGION,
            aws_access_key_id=box_setup.PLACEHOLDER, aws_secret_access_key=box_setup.PLACEHOLDER,
            verify=str(self.ca),
            config=Config(proxies={"https": self.proxy_url}, retries={"max_attempts": 1}),
        )

    def records(self) -> list[dict]:
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_box_side_parts_work_with_placeholder_credentials(self):
        sqs = self.client("sqs")
        url = sqs.get_queue_url(QueueName=queue_name("agentbox-s", "s1"))["QueueUrl"]
        self.sqs.send_message(QueueUrl=self.queue, MessageBody=json.dumps({"seq": 1, "event_id": "e1", "text": "hi"}),
                              MessageGroupId="s1", MessageDeduplicationId="1")
        receiver = SqsInstructionReceiver(sqs, url)
        received = receiver.receive()
        self.assertEqual(len(received), 1)
        receiver.delete(received[0].receipt)

        SqsOutbox(sqs, self.outbox, "s1").post(
            Completion(seqs=(1,), answer="答え", usage=(("input_tokens", 12),)))
        answers = self.sqs.receive_message(QueueUrl=self.outbox).get("Messages", [])
        self.assertEqual(len(answers), 1)
        answer = json.loads(answers[0]["Body"])
        self.assertEqual((answer["answer"], answer["usage"]), ("答え", {"input_tokens": 12}))

        this = Ec2Self(self.client("ec2"), self.instance)
        this.publish(recv=1, busy=False)
        this.stop_self()
        described = self.ec2.describe_instances(InstanceIds=[self.instance])
        instance = described["Reservations"][0]["Instances"][0]
        tags = {tag["Key"]: tag["Value"] for tag in instance["Tags"]}
        self.assertEqual((tags["agentbox:recv"], tags["agentbox:busy"]), ("1", "false"))
        self.assertIn(instance["State"]["Name"], ("stopping", "stopped"))
        self.ec2.start_instances(InstanceIds=[self.instance])

        operations = [(r.get("service"), r.get("operation"), r.get("session"), r.get("status"))
                      for r in self.records() if r.get("resigned")]
        for expected in (("sqs", "GetQueueUrl", "s1", 200), ("sqs", "ReceiveMessage", "s1", 200),
                         ("sqs", "SendMessage", "s1", 200), ("ec2", "CreateTags", "s1", 200),
                         ("ec2", "StopInstances", "s1", 200)):
            self.assertIn(expected, operations)
        self.assertNotIn(box_setup.PLACEHOLDER, self.log.read_text())

    def test_profiles_from_the_proxy_select_roles_within_the_preset(self):
        config = {"proxy_url": self.proxy_url}
        profiles = box_setup.fetch_profiles(config, attempts=1)
        self.assertEqual(profiles, ["dev"])
        aws_config = self.work / "aws-config"
        aws_config.write_text(box_setup.render_aws_config(REGION, profiles + ["prod"]))

        def logs(profile):
            session = boto3.Session(profile_name=profile)
            return session.client(
                "logs", verify=str(self.ca),
                config=Config(proxies={"https": self.proxy_url}, retries={"max_attempts": 1}),
            )

        # Agent Box の中と同じく、環境変数にも仮の認証情報がある。プロファイルの指定が優先される。
        box_env = {
            "AWS_CONFIG_FILE": str(aws_config),
            "AWS_ACCESS_KEY_ID": box_setup.PLACEHOLDER,
            "AWS_SECRET_ACCESS_KEY": box_setup.PLACEHOLDER,
        }
        with mock.patch.dict(os.environ, box_env):
            logs("dev").create_log_group(logGroupName="/demo/app")
            names = [g["logGroupName"] for g in logs("dev").describe_log_groups()["logGroups"]]
            self.assertEqual(names, ["/demo/app"])
            # 定型にないロールと、プロファイルを選ばない要求は、通らない。
            with self.assertRaises(Exception) as caught:
                logs("prod").describe_log_groups()
            self.assertIn("role prod is not available in this session", str(caught.exception))
            with self.assertRaises(Exception) as caught:
                self.client("logs").describe_log_groups()
            self.assertIn("aws --profile", str(caught.exception))

        resigned = [(r["role"], r["service"], r["operation"]) for r in self.records() if r.get("resigned")]
        self.assertIn(("dev", "logs", "CreateLogGroup"), resigned)
        self.assertNotIn("prod", [role for role, _, _ in resigned])

    def test_destinations_outside_the_rules_are_blocked(self):
        calls = {"sts": "get_caller_identity", "ssm": "describe_parameters",
                 "iam": "list_roles"}
        for service, call in calls.items():
            with self.assertRaises(Exception):
                getattr(self.client(service), call)()
        blocked = {r["host"] for r in self.records() if r["event"] == "connect" and r["blocked"]}
        self.assertEqual(
            blocked,
            {f"sts.{REGION}.amazonaws.com", f"ssm.{REGION}.amazonaws.com", "iam.amazonaws.com"},
        )

    def test_unsigned_request_to_an_aws_destination_is_refused(self):
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"https": self.proxy_url}),
            urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=str(self.ca))),
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            opener.open(f"https://sqs.{REGION}.amazonaws.com/", data=b"{}", timeout=20)
        self.assertEqual(caught.exception.code, 403)
        self.assertIn("not signed", caught.exception.read().decode())

    def test_service_in_the_signature_must_match_the_destination(self):
        ec2_signed_to_sqs = boto3.client(
            "ec2", region_name=REGION, endpoint_url=f"https://sqs.{REGION}.amazonaws.com",
            aws_access_key_id=box_setup.PLACEHOLDER, aws_secret_access_key=box_setup.PLACEHOLDER,
            verify=str(self.ca),
            config=Config(proxies={"https": self.proxy_url}, retries={"max_attempts": 1}),
        )
        with self.assertRaises(Exception) as caught:
            ec2_signed_to_sqs.describe_instances()
        self.assertIn("service ec2 is not allowed for this destination", str(caught.exception))

    def test_broken_rules_keep_the_proxy_from_starting(self):
        broken = self.work / "broken.json"
        broken.write_text(json.dumps({"mode": "enforce", "inject": []}))
        port, self.__class__.port = self.port, free_port()
        try:
            process = self.start_proxy(broken)
        finally:
            self.__class__.port = port
        try:
            self.assertNotEqual(process.wait(timeout=60), 0)
            self.assertIn("unknown keys", process.stdout.read().decode())
        finally:
            if process.poll() is None:
                self.stop(process)
            else:
                process.stdout.close()


if __name__ == "__main__":
    unittest.main()
