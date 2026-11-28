"""手元の試験用。仮の認証情報で、プロキシ越しに AWS の代表的な操作を呼ぶ。応答の中身は見ない。"""

import hashlib
import os
import sys

import boto3
from botocore.config import Config

region = os.environ["AWS_DEFAULT_REGION"]
config = Config(retries={"max_attempts": 1}, s3={"addressing_style": sys.argv[1]})
big = os.urandom(20 * 1024 * 1024)
small = b"hello agent box\n" * 100
print("small", hashlib.sha256(small).hexdigest())
print("part", hashlib.sha256(big[: 8 * 1024 * 1024]).hexdigest())


def attempt(name, call):
    try:
        call()
        print("called", name)
    except Exception as error:  # 応答は偽物なので、解釈に失敗してよい
        print("called", name, "->", type(error).__name__, str(error)[:80])


sts = boto3.client("sts", config=config)
logs = boto3.client("logs", config=config)
cloudwatch = boto3.client("cloudwatch", config=config)
sqs = boto3.client("sqs", config=config)
ec2 = boto3.client("ec2", config=config)
ssm = boto3.client("ssm", config=config)
s3 = boto3.client("s3", config=config)

attempt("sts", sts.get_caller_identity)
attempt("logs-describe", lambda: logs.describe_log_groups(logGroupNamePrefix="/aws/lambda/x y+z"))
attempt("logs-filter", lambda: logs.filter_log_events(
    logGroupName="/app/prod", filterPattern='{ $.level = "ERROR" && $.msg = "日本語 *" }'))
attempt("logs-query", lambda: logs.start_query(
    logGroupName="/app/prod", startTime=1, endTime=2,
    queryString="fields @timestamp, @message | filter @message like /ERROR/ | limit 20"))
attempt("metrics-list", lambda: cloudwatch.list_metrics(Namespace="AWS/Lambda"))
attempt("metrics-data", lambda: cloudwatch.get_metric_statistics(
    Namespace="AWS/Lambda", MetricName="Errors", StartTime=1, EndTime=2, Period=60,
    Statistics=["Sum"], Dimensions=[{"Name": "FunctionName", "Value": "a b/c"}]))
attempt("sqs-send", lambda: sqs.send_message(
    QueueUrl=f"https://sqs.{region}.amazonaws.com/000000000000/agentbox-outbox.fifo",
    MessageBody="答え {\"a\": 1}", MessageGroupId="s", MessageDeduplicationId="d"))
attempt("sqs-receive", lambda: sqs.receive_message(
    QueueUrl=f"https://sqs.{region}.amazonaws.com/000000000000/agentbox-s-x.fifo",
    WaitTimeSeconds=0))
attempt("ec2-tags", lambda: ec2.create_tags(
    Resources=["i-00000000000000000"], Tags=[{"Key": "agentbox:recv", "Value": "3"}]))
attempt("ssm-get", lambda: ssm.get_parameter(Name="/agentbox/proxy-ca"))
attempt("s3-list", lambda: s3.list_objects_v2(Bucket="demo-bucket", Prefix="logs/2026 11/a+b&c=d/"))
attempt("s3-put-small", lambda: s3.put_object(
    Bucket="demo-bucket", Key="dir with space/日本語 +&=?.txt", Body=small))
attempt("s3-get", lambda: s3.get_object(Bucket="demo-bucket", Key="dir with space/日本語 +&=?.txt"))
attempt("s3-head", lambda: s3.head_object(Bucket="demo-bucket", Key="a/b.txt"))
attempt("s3-delete", lambda: s3.delete_object(Bucket="demo-bucket", Key="a/b.txt"))
with open("/tmp/agentbox-big.bin", "wb") as output:
    output.write(big)
attempt("s3-upload-multipart", lambda: s3.upload_file("/tmp/agentbox-big.bin", "demo-bucket", "big/file.bin"))
