"""プロキシのアドオンのテスト。mitmproxy と moto が要ります。

通信は行いません。mitmproxy の試験用の部品で要求を作り、アドオンの処理を直接呼びます。
AWS は、代用品 (moto) を使います。
"""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import boto3
from mitmproxy.test import taddons, tflow
from moto import mock_aws

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "proxy"))

import agentbox_aws  # noqa: E402
import agentbox_proxy  # noqa: E402
import agentbox_signers  # noqa: E402

REGION = "us-east-1"
ACCOUNT = "123456789012"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/agentbox-box"
BOX_IP = "10.90.1.25"
SQS_HOST = f"sqs.{REGION}.amazonaws.com"
LOGS_HOST = f"logs.{REGION}.amazonaws.com"
S3_HOST = f"s3.{REGION}.amazonaws.com"
DEV_ARN = "arn:aws:iam::111111111111:role/agentbox-dev"
PROD_ARN = "arn:aws:iam::222222222222:role/agentbox-prod-readonly"
PLACEHOLDER = "agent-box-placeholder"
REAL_TOKEN = "real-token-for-test"
AUTH = (
    "AWS4-HMAC-SHA256 Credential={key}/20261129/{region}/{service}/aws4_request, "
    "SignedHeaders=host;x-amz-date, Signature=" + "0" * 64
)


def rules(vpc_id=None):
    return {
        "mode": "enforce",
        "destinations": [
            {
                "host": "api.anthropic.com",
                "signer": "bearer",
                "header": "authorization",
                "prefix": "Bearer ",
                "placeholder": PLACEHOLDER,
                "secret_parameter": "/agentbox/anthropic-token",
            },
            {"host": SQS_HOST, "signer": "aws", "service": "sqs", "role": "box"},
            {"host": "plain.example.com"},
            {"host": LOGS_HOST, "signer": "aws", "service": "logs"},
            {"host": S3_HOST, "signer": "aws", "service": "s3"},
            {"host": "*." + S3_HOST, "signer": "aws", "service": "s3"},
        ],
        "passthrough": [],
        "aws": {
            "region": REGION,
            "vpc_id": vpc_id,
            "presets": {"default": ["dev", "prod"], "readonly": ["prod"]},
            "default_preset": "default",
            "roles": {
                "dev": {"arn": DEV_ARN, "services": ["logs", "s3"], "s3_buckets": ["dev-data"]},
                "prod": {"arn": PROD_ARN, "services": ["logs"]},
                "box": {
                    "arn": ROLE_ARN,
                    "session_policy": {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Action": "sqs:ReceiveMessage",
                                "Resource": f"arn:aws:sqs:{REGION}:{ACCOUNT}:agentbox-s-${{session}}.fifo",
                            },
                            {
                                "Effect": "Allow",
                                "Action": "ec2:StopInstances",
                                "Resource": f"arn:aws:ec2:{REGION}:{ACCOUNT}:instance/${{instance_id}}",
                            },
                        ],
                    },
                }
            },
        },
    }


def request_flow(host, *, scheme="https", port=443, path="/", method="POST", headers=None,
                 content=b"{}", client_ip=BOX_IP, host_header=None):
    flow = tflow.tflow()
    flow.client_conn.peername = (client_ip, 40000)
    request = flow.request
    request.scheme = scheme
    request.host = host
    request.port = port
    request.path = path
    request.method = method
    request.headers.clear()
    request.headers["host"] = host_header or host
    for name, value in (headers or {}).items():
        request.headers[name] = value
    request.raw_content = content
    return flow


class ProxyTest(unittest.TestCase):
    def setUp(self):
        self.mock = mock_aws()
        self.mock.start()
        self.addCleanup(self.mock.stop)
        for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
            patch = mock.patch.dict(os.environ, {name: "testing"})
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.dict(os.environ, {"AWS_DEFAULT_REGION": REGION})
        patch.start()
        self.addCleanup(patch.stop)

        self.ec2 = boto3.client("ec2", region_name=REGION)
        self.vpc = self.ec2.create_vpc(CidrBlock="10.90.0.0/16")["Vpc"]["VpcId"]
        self.subnet = self.ec2.create_subnet(VpcId=self.vpc, CidrBlock="10.90.1.0/24")["Subnet"][
            "SubnetId"
        ]
        self.image = self.ec2.describe_images()["Images"][0]["ImageId"]
        boto3.client("ssm", region_name=REGION).put_parameter(
            Name="/agentbox/anthropic-token", Type="SecureString", Value=REAL_TOKEN
        )

        self.log = tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False)
        self.addCleanup(os.unlink, self.log.name)
        self.addon = agentbox_proxy.AgentBoxProxy()
        self.addon.log_path = self.log.name
        self.addon.apply_rules(rules(self.vpc))

    def box(self, session="s1", ip=BOX_IP, subnet=None, preset=None):
        tags = [{"Key": "agentbox:session", "Value": session}] if session else []
        if preset:
            tags.append({"Key": "agentbox:preset", "Value": preset})
        arguments = {"TagSpecifications": [{"ResourceType": "instance", "Tags": tags}]} if tags else {}
        return self.ec2.run_instances(
            ImageId=self.image, MinCount=1, MaxCount=1, SubnetId=subnet or self.subnet,
            PrivateIpAddress=ip, **arguments,
        )["Instances"][0]["InstanceId"]

    def run_request(self, flow):
        asyncio.run(self.addon.request(flow))
        return flow

    def records(self):
        return [json.loads(line) for line in Path(self.log.name).read_text().splitlines()]

    def signed_request(self, **kwargs):
        headers = {
            "authorization": AUTH.format(key=PLACEHOLDER, region=REGION, service="sqs"),
            "x-amz-date": "20261129T000000Z",
            "x-amz-security-token": "token-from-the-box",
            "x-amz-target": "AmazonSQS.ReceiveMessage",
            "content-type": "application/x-amz-json-1.0",
        }
        headers.update(kwargs.pop("headers", {}))
        return request_flow(kwargs.pop("host", SQS_HOST), headers=headers, **kwargs)

    # --- aws ------------------------------------------------------------

    def test_aws_request_is_resigned_with_credentials_scoped_to_the_session(self):
        instance = self.box("s1")
        with mock.patch.object(
            agentbox_aws.RoleCredentials, "_assume", autospec=True,
            side_effect=agentbox_aws.RoleCredentials._assume,
        ) as assume:
            flow = self.run_request(self.signed_request())
        self.assertIsNone(flow.response)
        authorization = flow.request.headers["authorization"]
        self.assertNotIn(PLACEHOLDER, authorization)
        self.assertIn(f"/{REGION}/sqs/aws4_request", authorization)
        self.assertNotEqual(flow.request.headers["x-amz-security-token"], "token-from-the-box")
        self.assertEqual(assume.call_count, 1)

        meta = flow.metadata["agentbox"]
        self.assertEqual(
            {key: meta[key] for key in ("session", "instance", "role", "service", "operation")},
            {"session": "s1", "instance": instance, "role": "box", "service": "sqs",
             "operation": "ReceiveMessage"},
        )

    def test_session_policy_names_only_the_senders_session_and_instance(self):
        instance = self.box("s1")
        captured = {}
        signer = self.addon.signers["aws"]
        client = agentbox_aws._aws_client("sts", REGION)
        original = client.assume_role

        def assume_role(**arguments):
            captured.update(arguments)
            return original(**arguments)

        client.assume_role = assume_role
        signer._credentials._client = client
        self.run_request(self.signed_request())
        policy = json.loads(captured["Policy"])
        resources = [statement["Resource"] for statement in policy["Statement"]]
        self.assertEqual(
            resources,
            [f"arn:aws:sqs:{REGION}:{ACCOUNT}:agentbox-s-s1.fifo",
             f"arn:aws:ec2:{REGION}:{ACCOUNT}:instance/{instance}"],
        )
        self.assertEqual(captured["RoleSessionName"], "agentbox-s1")
        self.assertEqual(captured["RoleArn"], ROLE_ARN)

    def test_credentials_are_reused_per_session_and_separate_between_sessions(self):
        self.box("s1")
        self.box("s2", ip="10.90.1.26")
        with mock.patch.object(
            agentbox_aws.RoleCredentials, "_assume", autospec=True,
            side_effect=agentbox_aws.RoleCredentials._assume,
        ) as assume:
            first = self.run_request(self.signed_request())
            again = self.run_request(self.signed_request())
            other = self.run_request(self.signed_request(client_ip="10.90.1.26"))
        self.assertEqual(assume.call_count, 2)
        self.assertEqual(first.request.headers["x-amz-security-token"],
                         again.request.headers["x-amz-security-token"])
        self.assertNotEqual(first.request.headers["x-amz-security-token"],
                            other.request.headers["x-amz-security-token"])
        self.assertEqual(other.metadata["agentbox"]["session"], "s2")

    def assert_refused(self, flow, status=403, contains=""):
        self.assertIsNotNone(flow.response)
        self.assertEqual(flow.response.status_code, status)
        self.assertIn(contains, flow.response.get_text())
        # 通さなかった要求に、プロキシの認証情報を付けていないこと。
        self.assertNotIn("agentbox", flow.metadata)

    def test_sender_without_a_session_is_refused(self):
        self.box(session=None)
        flow = self.run_request(self.signed_request())
        self.assert_refused(flow, contains="not a known Agent Box")
        self.assertIn(PLACEHOLDER, flow.request.headers["authorization"])

    def test_unknown_sender_is_refused(self):
        self.assert_refused(self.run_request(self.signed_request()), contains="not a known Agent Box")

    def test_sender_in_another_network_is_refused(self):
        other_vpc = self.ec2.create_vpc(CidrBlock="10.90.0.0/16")["Vpc"]["VpcId"]
        other_subnet = self.ec2.create_subnet(VpcId=other_vpc, CidrBlock="10.90.1.0/24")["Subnet"][
            "SubnetId"
        ]
        self.box("s9", subnet=other_subnet)
        self.assert_refused(self.run_request(self.signed_request()), contains="not a known Agent Box")

    def test_stopped_box_is_not_a_sender(self):
        instance = self.box("s1")
        self.ec2.stop_instances(InstanceIds=[instance])
        self.assert_refused(self.run_request(self.signed_request()), contains="not a known Agent Box")

    def test_unsigned_request_is_refused(self):
        self.box("s1")
        flow = self.run_request(request_flow(SQS_HOST))
        self.assert_refused(flow, contains="not signed")

    def test_request_signed_in_the_url_is_refused(self):
        self.box("s1")
        flow = self.run_request(self.signed_request(path="/?X-Amz-Signature=abc"))
        self.assert_refused(flow, contains="signed in the URL")

    def test_other_service_or_region_in_the_signature_is_refused(self):
        self.box("s1")
        for region, service in ((REGION, "iam"), ("eu-west-1", "sqs")):
            flow = self.run_request(self.signed_request(
                headers={"authorization": AUTH.format(key=PLACEHOLDER, region=region, service=service)}))
            self.assert_refused(flow, contains="is not allowed")

    def test_credentials_are_not_added_to_plaintext_or_other_ports(self):
        self.box("s1")
        for arguments in ({"scheme": "http", "port": 80}, {"scheme": "http"}, {"port": 8443}):
            flow = self.run_request(self.signed_request(**arguments))
            self.assert_refused(flow, contains="TLS")
        flow = self.run_request(request_flow(
            "api.anthropic.com", scheme="http", headers={"authorization": f"Bearer {PLACEHOLDER}"}))
        self.assert_refused(flow, contains="TLS")
        self.assertNotIn(REAL_TOKEN, flow.request.headers["authorization"])

    def test_host_header_must_match_the_destination(self):
        self.box("s1")
        flow = self.run_request(self.signed_request(host_header="example.com"))
        self.assert_refused(flow, contains="Host header")

    def test_failure_to_obtain_credentials_fails_closed(self):
        self.box("s1")
        signer = self.addon.signers["aws"]
        client = agentbox_aws._aws_client("sts", REGION)

        def assume_role(**arguments):
            raise agentbox_aws.ClientError({"Error": {"Code": "AccessDenied"}}, "AssumeRole")

        client.assume_role = assume_role
        signer._credentials._client = client
        flow = self.run_request(self.signed_request())
        self.assert_refused(flow, status=502, contains="credentials could not be obtained")
        self.assertIn(PLACEHOLDER, flow.request.headers["authorization"])
        record = self.records()[-1]
        self.assertEqual((record["session"], record["error"]), ("s1", "ClientError"))

    def test_aws_chunked_body_is_decoded_before_signing(self):
        self.box("s1")
        chunked = b"5;chunk-signature=abc\r\nhello\r\n0;chunk-signature=def\r\nx-amz-checksum-crc32:AAAA\r\n\r\n"
        flow = self.run_request(self.signed_request(
            content=chunked,
            headers={"content-encoding": "aws-chunked", "x-amz-decoded-content-length": "5",
                     "x-amz-content-sha256": "STREAMING-UNSIGNED-PAYLOAD-TRAILER",
                     "x-amz-trailer": "x-amz-checksum-crc32", "transfer-encoding": "chunked"}))
        self.assertIsNone(flow.response)
        self.assertEqual(flow.request.raw_content, b"hello")
        self.assertEqual(flow.request.headers["content-length"], "5")
        self.assertEqual(flow.request.headers["x-amz-checksum-crc32"], "AAAA")
        for name in ("content-encoding", "transfer-encoding", "x-amz-trailer",
                     "x-amz-decoded-content-length"):
            self.assertNotIn(name, flow.request.headers)

    # --- ロールの選択 -----------------------------------------------------

    def chosen_request(self, alias, host=LOGS_HOST, service="logs", **kwargs):
        key = f"agentbox-{alias}" if alias else PLACEHOLDER
        headers = {
            "authorization": AUTH.format(key=key, region=REGION, service=service),
            "x-amz-date": "20261129T000000Z",
            "x-amz-target": "Logs_20140328.FilterLogEvents",
            "content-type": "application/x-amz-json-1.1",
        }
        return request_flow(host, headers=headers, **kwargs)

    def capture_assume_role(self):
        captured = []
        client = agentbox_aws._aws_client("sts", REGION)
        original = client.assume_role

        def assume_role(**arguments):
            captured.append(arguments)
            return original(**arguments)

        client.assume_role = assume_role
        self.addon.signers["aws"]._credentials._client = client
        return captured

    def test_profile_selects_the_role_within_the_sessions_preset(self):
        self.box("s1")
        captured = self.capture_assume_role()
        dev = self.run_request(self.chosen_request("dev"))
        prod = self.run_request(self.chosen_request("prod"))
        self.assertIsNone(dev.response)
        self.assertIsNone(prod.response)
        self.assertEqual([c["RoleArn"] for c in captured], [DEV_ARN, PROD_ARN])
        self.assertEqual({c["RoleSessionName"] for c in captured}, {"agentbox-s1"})
        self.assertNotIn("Policy", captured[0])
        self.assertEqual(dev.metadata["agentbox"]["role"], "dev")
        self.assertNotEqual(dev.request.headers["x-amz-security-token"],
                            prod.request.headers["x-amz-security-token"])

    def test_role_outside_the_preset_is_refused(self):
        self.box("s1", preset="readonly")
        captured = self.capture_assume_role()
        self.assert_refused(self.run_request(self.chosen_request("dev")),
                            contains="role dev is not available in this session")
        self.assertIsNone(self.run_request(self.chosen_request("prod")).response)
        self.assertEqual([c["RoleArn"] for c in captured], [PROD_ARN])
        self.assertEqual(self.records()[0]["session"], "s1")

    def test_request_without_a_profile_cannot_choose_a_role(self):
        self.box("s1")
        self.assert_refused(self.run_request(self.chosen_request(None)), contains="aws --profile")

    def test_role_fixed_to_a_destination_or_unknown_cannot_be_chosen(self):
        self.box("s1")
        for alias in ("box", "admin", "DEV", "dev/../prod"):
            self.assert_refused(self.run_request(self.chosen_request(alias)))

    def test_sender_with_an_undefined_preset_is_refused(self):
        self.box("s1", preset="other")
        self.assert_refused(self.run_request(self.chosen_request("prod")),
                            contains="preset other is not defined")

    def test_role_is_limited_to_its_services(self):
        self.box("s1")
        flow = self.run_request(self.chosen_request("prod", host="bucket." + S3_HOST, service="s3"))
        self.assert_refused(flow, contains="service s3 is not allowed for role prod")

    def test_s3_is_limited_to_the_buckets_of_the_role(self):
        self.box("s1")
        allowed = [
            {"host": "dev-data." + S3_HOST, "path": "/key"},
            {"host": S3_HOST, "path": "/dev-data/key?x=1"},
            {"host": S3_HOST, "path": "/dev-data"},
        ]
        refused = [
            {"host": "other." + S3_HOST, "path": "/key"},
            {"host": "dev-data.evil." + S3_HOST, "path": "/key"},
            {"host": S3_HOST, "path": "/other/dev-data"},
            {"host": S3_HOST, "path": "/"},
            {"host": S3_HOST, "path": "/dev%2Ddata2/key"},
            {"host": S3_HOST, "path": "//dev-data/key"},
        ]
        for arguments in allowed:
            flow = self.run_request(self.chosen_request("dev", service="s3", method="GET", **arguments))
            self.assertIsNone(flow.response, arguments)
        for arguments in refused:
            flow = self.run_request(self.chosen_request("dev", service="s3", method="GET", **arguments))
            self.assert_refused(flow, contains="S3 bucket is not allowed")

    def test_s3_copy_source_is_limited_to_the_buckets_of_the_role(self):
        self.box("s1")

        def copy(source):
            flow = self.chosen_request("dev", host="dev-data." + S3_HOST, service="s3",
                                       method="PUT", path="/copy")
            flow.request.headers["x-amz-copy-source"] = source
            return self.run_request(flow)

        for source in ("/dev-data/key", "dev-data/key", "dev%2Ddata/key?versionId=1"):
            self.assertIsNone(copy(source).response, source)
        for source in ("/other/key", "other/dev-data", "//dev-data/key", "",
                       "arn:aws:s3:ap-northeast-1:111111111111:accesspoint/dev-data/object/key"):
            self.assert_refused(copy(source), contains="S3 bucket is not allowed")

    def test_proxy_tells_the_box_which_profiles_to_prepare(self):
        self.box("s1")
        self.box("s2", ip="10.90.1.26", preset="readonly")
        for ip, expected in ((BOX_IP, ["dev", "prod"]), ("10.90.1.26", ["prod"])):
            flow = self.run_request(request_flow(
                agentbox_proxy.CA_HOST, scheme="http", port=80, path="/aws-profiles",
                method="GET", client_ip=ip))
            self.assertEqual(flow.response.status_code, 200)
            self.assertEqual(json.loads(flow.response.get_text()),
                             {"region": REGION, "profiles": expected})
        unknown = self.run_request(request_flow(
            agentbox_proxy.CA_HOST, scheme="http", port=80, path="/aws-profiles",
            method="GET", client_ip="10.90.1.99"))
        self.assertEqual(unknown.response.status_code, 403)

    # --- bearer ---------------------------------------------------------

    def test_placeholder_is_replaced_with_the_real_token(self):
        flow = self.run_request(request_flow(
            "api.anthropic.com", headers={"authorization": f"Bearer {PLACEHOLDER}"}))
        self.assertIsNone(flow.response)
        self.assertEqual(flow.request.headers["authorization"], f"Bearer {REAL_TOKEN}")
        self.assertEqual(flow.metadata["agentbox"]["injected"], ["authorization"])

    def test_request_without_the_placeholder_is_left_alone(self):
        for headers in ({}, {"authorization": "Bearer something-else"}):
            flow = self.run_request(request_flow("api.anthropic.com", headers=headers))
            self.assertIsNone(flow.response)
            self.assertEqual(flow.request.headers.get("authorization"), headers.get("authorization"))
            self.assertEqual(flow.metadata["agentbox"]["injected"], [])

    def test_token_is_added_only_to_the_listed_paths(self):
        addon = agentbox_proxy.AgentBoxProxy()
        addon.apply_rules({
            "mode": "enforce",
            "destinations": [{
                "host": "chatgpt.com", "signer": "bearer", "header": "authorization",
                "prefix": "Bearer ", "placeholder": PLACEHOLDER, "secret_env": "TEST_REAL_TOKEN",
                "paths": ["/backend-api/codex/", "/whoami"],
            }],
        })
        addon.log_path = self.log.name
        self.addon = addon
        headers = {"authorization": f"Bearer {PLACEHOLDER}"}
        with mock.patch.dict(os.environ, {"TEST_REAL_TOKEN": REAL_TOKEN}):
            for path in ("/backend-api/codex/responses?x=1", "/whoami"):
                flow = self.run_request(request_flow("chatgpt.com", path=path, headers=headers))
                self.assertEqual(flow.request.headers["authorization"], f"Bearer {REAL_TOKEN}")
            for path in (
                "/backend-api/conversations",
                "/backend-api/codex",
                "/whoami/more",
                "/backend-api/codex/../me",
                "/backend-api/codex/%2e%2e/me",
                "/backend-api/codex//me",
                "/backend-api/codex/a;x=1",
                "/backend-api/codex/a%20b",
                "/backend-api/codex/a#b",
                "/backend-api/codex/a\\b",
                "/backend-api/codex/./me",
                "/backend-api/codex/..",
            ):
                flow = self.run_request(request_flow("chatgpt.com", path=path, headers=headers))
                self.assert_refused(flow, contains="not added to this path")
                self.assertNotIn(REAL_TOKEN, str(flow.request.headers))
            other = self.run_request(request_flow(
                "chatgpt.com", path="/backend-api/conversations",
                headers={"authorization": "Bearer something-else"}))
            self.assertIsNone(other.response)

    def test_unreadable_real_token_fails_closed(self):
        boto3.client("ssm", region_name=REGION).delete_parameter(Name="/agentbox/anthropic-token")
        flow = self.run_request(request_flow(
            "api.anthropic.com", headers={"authorization": f"Bearer {PLACEHOLDER}"}))
        self.assert_refused(flow, status=502, contains="could not be read")

    # --- 宛先、証明書、記録 -----------------------------------------------

    def test_unlisted_destination_is_blocked(self):
        flow = self.run_request(request_flow("example.com"))
        self.assertEqual(flow.response.status_code, 403)
        connect = request_flow("example.com")
        self.addon.http_connect(connect)
        self.assertEqual(connect.response.status_code, 403)
        listed = request_flow(SQS_HOST)
        self.addon.http_connect(listed)
        self.assertIsNone(listed.response)

    def test_destination_without_a_signer_passes_unchanged(self):
        flow = self.run_request(request_flow("plain.example.com", headers={"authorization": "x"}))
        self.assertIsNone(flow.response)
        self.assertEqual(flow.request.headers["authorization"], "x")

    def test_proxy_serves_its_certificate_over_plain_http_only(self):
        with tempfile.TemporaryDirectory() as confdir, taddons.context(self.addon) as context:
            Path(confdir, "mitmproxy-ca-cert.pem").write_text("-----BEGIN CERTIFICATE-----\nx\n")
            Path(confdir, "mitmproxy-ca.pem").write_text("-----BEGIN PRIVATE KEY-----\n")
            context.options.confdir = confdir
            flow = self.run_request(request_flow(
                agentbox_proxy.CA_HOST, scheme="http", port=80, path="/ca.pem", method="GET"))
            self.assertEqual(flow.response.status_code, 200)
            self.assertIn("BEGIN CERTIFICATE", flow.response.get_text())
            self.assertNotIn("PRIVATE KEY", flow.response.get_text())
            for path in ("/mitmproxy-ca.pem", "/../mitmproxy-ca.pem", "/ca.pem?x=1"):
                other = self.run_request(request_flow(
                    agentbox_proxy.CA_HOST, scheme="http", port=80, path=path, method="GET"))
                self.assertEqual(other.response.status_code, 404)
        connect = request_flow(agentbox_proxy.CA_HOST)
        self.addon.http_connect(connect)
        self.assertEqual(connect.response.status_code, 403)

    def test_log_has_no_credentials_or_bodies(self):
        self.box("s1")
        flow = self.run_request(self.signed_request(content=b'{"secret-body": 1}'))
        token = flow.request.headers["x-amz-security-token"]
        signature = flow.request.headers["authorization"]
        flow.response = agentbox_proxy.http.Response.make(
            400, b'{"message": "secret-response"}', {"x-amzn-errortype": "AccessDenied:http://x"})
        self.addon.response(flow)
        anthropic = self.run_request(request_flow(
            "api.anthropic.com", headers={"authorization": f"Bearer {PLACEHOLDER}"}))
        anthropic.response = agentbox_proxy.http.Response.make(200, b"ok")
        self.addon.response(anthropic)

        text = Path(self.log.name).read_text()
        for secret in (token, signature, REAL_TOKEN, "secret-body", "secret-response"):
            self.assertNotIn(secret, text)
        record = self.records()[0]
        self.assertEqual(
            {key: record[key] for key in ("session", "role", "service", "operation", "status", "error_type")},
            {"session": "s1", "role": "box", "service": "sqs", "operation": "ReceiveMessage",
             "status": 400, "error_type": "AccessDenied"},
        )

    # --- 規則ファイル -----------------------------------------------------

    def test_rules_without_aws_destinations_do_not_need_aws_settings(self):
        addon = agentbox_proxy.AgentBoxProxy()
        addon.apply_rules({
            "mode": "enforce",
            "destinations": [{
                "host": "api.anthropic.com", "signer": "bearer", "header": "authorization",
                "prefix": "Bearer ", "placeholder": PLACEHOLDER, "secret_env": "TEST_REAL_TOKEN",
            }],
        })
        addon.log_path = self.log.name
        self.addon = addon
        with mock.patch.dict(os.environ, {"TEST_REAL_TOKEN": REAL_TOKEN}):
            flow = self.run_request(request_flow(
                "api.anthropic.com", headers={"authorization": f"Bearer {PLACEHOLDER}"}))
        self.assertEqual(flow.request.headers["authorization"], f"Bearer {REAL_TOKEN}")
        missing = self.run_request(request_flow(
            "api.anthropic.com", headers={"authorization": f"Bearer {PLACEHOLDER}"}))
        self.assert_refused(missing, status=502, contains="not configured")

    def test_paths_of_a_bearer_rule_must_be_a_list_of_paths(self):
        for paths in ([], "/x", ["x"]):
            with self.assertRaises(agentbox_proxy.RulesError):
                agentbox_proxy.AgentBoxProxy().apply_rules({"destinations": [{
                    "host": "chatgpt.com", "signer": "bearer", "header": "authorization",
                    "placeholder": PLACEHOLDER, "secret_env": "TEST_REAL_TOKEN", "paths": paths,
                }]})

    def test_mistakes_in_the_rules_are_errors(self):
        broken = [
            lambda r: r.update(inject=[]),
            lambda r: r.update(mode="enforced"),
            lambda r: r["destinations"].append({"host": "x", "signer": "basic"}),
            lambda r: r["destinations"][1].update(role="other"),
            lambda r: r["destinations"][1].pop("service"),
            lambda r: r["destinations"][0].pop("secret_parameter"),
            lambda r: r["destinations"][0].update(secret_env="X"),
            lambda r: r["aws"].pop("region"),
            lambda r: r["aws"]["roles"]["box"].pop("arn"),
            lambda r: r["aws"]["presets"]["default"].append("box"),
            lambda r: r["aws"]["presets"]["default"].append("missing"),
            lambda r: r["aws"].update(default_preset="missing"),
            lambda r: r["aws"]["roles"].update({"Bad Name": {"arn": DEV_ARN}}),
            lambda r: r["destinations"].append(
                {"host": f"sts.{REGION}.amazonaws.com", "signer": "aws", "service": "sts"}),
            lambda r: r["destinations"].append(
                {"host": "iam.amazonaws.com", "signer": "aws", "service": "iam"}),
            lambda r: r["destinations"].append(
                {"host": "lambda.eu-west-1.amazonaws.com", "signer": "aws", "service": "lambda"}),
        ]
        for change in broken:
            candidate = rules()
            change(candidate)
            with self.assertRaises(agentbox_signers.RulesError):
                agentbox_proxy.AgentBoxProxy().apply_rules(candidate)


if __name__ == "__main__":
    unittest.main()
