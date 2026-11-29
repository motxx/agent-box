# プロキシと Agent Box を仮想マシンで動かし、指示から答えまでを通しで確かめる。
#
# AWS と Anthropic の API は、代用品を使う。
#   - aws       : AWS の代用品 (moto)。本物と同じホスト名と TLS で待ち受ける。
#   - anthropic : Anthropic の API の代用品。本物のトークンが届いたときだけ答える。
#   - proxy     : 本番と同じ設定のプロキシ。
#   - box       : 本番と同じ設定の Agent Box。Claude Code は本物を動かす。
#
# AWS への要求は、本番と同じく、プロキシが署名し直す。Agent Box が持つのは、仮の認証情報だけ。
#
# 確かめられないこと: 権限の絞り込み、AWS のネットワークの設定、EC2 の停止と起動、
# 取り込んだイメージの起動。これらは、実際の AWS で確かめる。
{
  pkgs,
  claudeCode,
  codexCli,
}:

let
  region = "us-east-1";
  account = "123456789012"; # moto の既定の値
  realToken = "real-token-for-test";
  placeholder = "agent-box-placeholder";
  session = "t1";

  awsHosts = map (service: "${service}.${region}.amazonaws.com") [
    "dynamodb"
    "ec2"
    "logs"
    "sqs"
    "ssm"
    "sts"
  ];
  sqsUrl = name: "https://sqs.${region}.amazonaws.com/${account}/${name}";
  tokenParameter = "/agentbox/anthropic-token";
  queuePrefix = "agentbox-s";
  boxRole = "arn:aws:iam::${account}:role/agentbox-box";

  # プロキシの規則。本番では、OpenTofu が同じ形のものを起動時の情報に入れる。
  proxyRules = {
    mode = "enforce";
    destinations = [
      {
        host = "api.anthropic.com";
        signer = "bearer";
        header = "authorization";
        prefix = "Bearer ";
        placeholder = placeholder;
        secret_parameter = tokenParameter;
      }
      {
        host = "sqs.${region}.amazonaws.com";
        signer = "aws";
        service = "sqs";
        role = "box";
      }
      {
        host = "ec2.${region}.amazonaws.com";
        signer = "aws";
        service = "ec2";
        role = "box";
      }
      # ロールを固定しない宛先。Agent Box が、プロファイルで選ぶ。
      {
        host = "logs.${region}.amazonaws.com";
        signer = "aws";
        service = "logs";
      }
    ];
    passthrough = [ ];
    aws = {
      inherit region;
      presets.default = [ "dev" ];
      default_preset = "default";
      roles.dev = {
        arn = "arn:aws:iam::${account}:role/agentbox-dev";
        services = [ "logs" ];
      };
      roles.prod = {
        arn = "arn:aws:iam::${account}:role/agentbox-prod";
        services = [ "logs" ];
      };
      roles.box = {
        arn = boxRole;
        session_policy = {
          Version = "2012-10-17";
          Statement = [
            {
              Effect = "Allow";
              Action = "sqs:*";
              Resource = "arn:aws:sqs:${region}:${account}:${queuePrefix}-\${session}.fifo";
            }
            {
              Effect = "Allow";
              Action = "ec2:*";
              Resource = "arn:aws:ec2:${region}:${account}:instance/\${instance_id}";
            }
          ];
        };
      };
    };
  };

  agentbox = pkgs.callPackage ../package.nix { };
  opsPython = pkgs.python3.withPackages (ps: [ agentbox ]);
  motoPython = pkgs.python3.withPackages (ps: [ ps.moto ] ++ ps.moto.optional-dependencies.server);

  # テスト用の認証局と、代用品のサーバー証明書。
  certs =
    pkgs.runCommand "agentbox-test-certs"
      {
        nativeBuildInputs = [ pkgs.openssl ];
      }
      ''
        mkdir -p $out
        openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
          -subj "/CN=agentbox test CA" -keyout $out/ca.key -out $out/ca.pem

        issue() {
          local name=$1 san=$2
          openssl req -newkey rsa:2048 -nodes -subj "/CN=$name" \
            -keyout $out/$name.key -out $name.csr
          printf 'subjectAltName=%s\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n' "$san" > $name.ext
          openssl x509 -req -in $name.csr -CA $out/ca.pem -CAkey $out/ca.key \
            -CAcreateserial -days 3650 -extfile $name.ext -out $out/$name.pem
        }
        issue aws "DNS:*.${region}.amazonaws.com,DNS:sts.amazonaws.com"
        issue anthropic "DNS:api.anthropic.com"
      '';

  # 通常の認証局に、テスト用の認証局を足した束。
  caBundle = pkgs.runCommand "agentbox-test-ca-bundle" { } ''
    cat ${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt ${certs}/ca.pem > $out
  '';

  # EC2 のインスタンス情報の窓口の代用品を、仮想マシンの中に置く。
  imds = userData: {
    environment.etc."fake-imds/user-data".text = builtins.toJSON userData;
    systemd.services.fake-imds = {
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" ];
      serviceConfig = {
        ExecStartPre = "${pkgs.iproute2}/bin/ip addr replace 169.254.169.254/32 dev lo";
        ExecStart = "${pkgs.python3}/bin/python3 ${./fake_imds.py}";
        Restart = "always";
      };
    };
  };

  awsEnv = "AWS_CA_BUNDLE=${caBundle} AWS_DEFAULT_REGION=${region} AWS_ACCESS_KEY_ID=testing AWS_SECRET_ACCESS_KEY=testing";
  opsEnv = "${awsEnv} AGENTBOX_INBOX_URL=${sqsUrl "agentbox-inbox.fifo"} AGENTBOX_OUTBOX_URL=${sqsUrl "agentbox-outbox.fifo"} AGENTBOX_SESSIONS_TABLE=agentbox-sessions AGENTBOX_QUEUE_PREFIX=${queuePrefix}";
in
{
  name = "agentbox-e2e";

  node.specialArgs = { inherit claudeCode codexCli; };

  nodes = {
    aws =
      { pkgs, ... }:
      {
        networking.firewall.allowedTCPPorts = [ 443 ];
        networking.extraHosts = "127.0.0.1 ${builtins.concatStringsSep " " awsHosts}";
        environment.systemPackages = [
          pkgs.awscli2
          agentbox
        ];
        systemd.services.moto = {
          wantedBy = [ "multi-user.target" ];
          after = [ "network.target" ];
          serviceConfig.ExecStart = "${motoPython}/bin/python -m moto.server -H 0.0.0.0 -p 443 -c ${certs}/aws.pem -k ${certs}/aws.key";
        };
      };

    anthropic =
      { pkgs, ... }:
      {
        networking.firewall.allowedTCPPorts = [ 443 ];
        systemd.services.fake-anthropic = {
          wantedBy = [ "multi-user.target" ];
          after = [ "network.target" ];
          serviceConfig.ExecStart = "${pkgs.python3}/bin/python3 ${./fake_anthropic.py} --port 443 --token ${realToken} --log /var/log/fake-anthropic.jsonl --cert ${certs}/anthropic.pem --key ${certs}/anthropic.key";
        };
      };

    proxy =
      { nodes, ... }:
      {
        imports = [
          ../proxy.nix
          (imds {
            inherit region;
            rules = proxyRules;
          })
        ];
        # 本物のホスト名を、代用品に向ける。
        networking.extraHosts = ''
          ${nodes.aws.networking.primaryIPAddress} ${builtins.concatStringsSep " " awsHosts}
          ${nodes.anthropic.networking.primaryIPAddress} api.anthropic.com
        '';
        systemd.services.agentbox-proxy = {
          after = [ "fake-imds.service" ];
          wants = [ "fake-imds.service" ];
          environment = {
            AWS_CA_BUNDLE = "${caBundle}";
            # 代用品の証明書を、テスト用の認証局で検証する。検証は無効にしない。
            AGENTBOX_MITMDUMP_EXTRA_ARGS = "--set ssl_verify_upstream_trusted_ca=${certs}/ca.pem";
          };
        };
      };

    box =
      { lib, nodes, ... }:
      {
        imports = [
          ../box.nix
          (imds {
            inherit region;
            # プロキシは、送り元のアドレスで Agent Box を見分ける。アドレスの種類を1つに決める。
            proxy_url = "http://${nodes.proxy.networking.primaryIPAddress}:8080";
            queue_prefix = queuePrefix;
            outbox_url = sqsUrl "agentbox-outbox.fifo";
            idle_seconds = 45;
          })
        ];
        virtualisation.memorySize = 3072;
        virtualisation.cores = 2;

        # テストの中で、準備が整ってから手動で起動する。
        systemd.services.agentbox-setup = {
          wantedBy = lib.mkForce [ ];
          after = [ "fake-imds.service" ];
        };
        systemd.services.agentbox-agent.wantedBy = lib.mkForce [ ];
      };
  };

  testScript =
    { nodes, ... }:
    ''
    import json

    AWS = "${awsEnv} "
    OPS = "${opsEnv} "
    SESSION = "${session}"
    PROXY = "http://${nodes.proxy.networking.primaryIPAddress}:8080"
    PROXY_IP = "${nodes.proxy.networking.primaryIPAddress}"

    def aws_cli(command):
        return aws.succeed(AWS + "aws " + command).strip()

    def instance_field(instance, query):
        return aws_cli(
            f"ec2 describe-instances --instance-ids {instance} --query \"{query}\" --output text"
        )

    def message_requests():
        """API の代用品が受け取った、応答の生成のリクエスト。"""
        lines = anthropic.succeed("cat /var/log/fake-anthropic.jsonl").splitlines()
        return [r for r in map(json.loads, lines) if r["path"] == "/v1/messages"]

    def run_control():
        """受信箱の件を、管理の関数に渡す。"""
        return aws.succeed(
            OPS + f"AGENTBOX_LAUNCH_TEMPLATE_ID={template} ${opsPython}/bin/python3 ${./control_once.py}"
        )

    def start_agent():
        """EC2 の起動にあたる操作。インスタンスの情報を置き、中継を起動する。"""
        box.wait_for_unit("fake-imds.service")
        # プロキシは、送り元のアドレスから EC2 を探す。代用品の中の EC2 が持つアドレスを、
        # この仮想マシンにも付け、プロキシへの通信の送り元にする。
        address = instance_field(instance, "Reservations[0].Instances[0].PrivateIpAddress")
        box.succeed(
            f"ip addr replace {address}/32 dev eth1"
            f" && ip route replace {PROXY_IP}/32 dev eth1 src {address}"
        )
        proxy.succeed(f"ip route replace {address}/32 dev eth1")
        box.succeed(
            "mkdir -p /run/fake-imds"
            f" && echo -n {instance} > /run/fake-imds/instance-id"
            f" && echo -n {SESSION} > /run/fake-imds/session"
        )
        box.succeed("systemctl start agentbox-agent.service")

    def wait_for_answer(seq):
        answer = aws.wait_until_succeeds(OPS + "timeout 40 agentbox watch --once", timeout=300)
        print(answer)
        assert f"--- {SESSION} #{seq}" in answer, answer
        assert "HELLO-FROM-FAKE" in answer, answer
        assert "(error)" not in answer, answer
        assert "usage: {" in answer, answer

    def wait_for_state(state):
        aws.wait_until_succeeds(
            AWS + f"aws ec2 describe-instances --instance-ids {instance}"
            f" --query \"Reservations[0].Instances[0].State.Name\" --output text | grep -qx {state}",
            timeout=180,
        )

    with subtest("代用品を起動する"):
        aws.start()
        anthropic.start()
        aws.wait_for_unit("moto.service")
        aws.wait_for_open_port(443)
        anthropic.wait_for_unit("fake-anthropic.service")
        anthropic.wait_for_open_port(443)

    with subtest("土台にあたるものを、代用品の中に作る"):
        aws_cli("ssm put-parameter --name ${tokenParameter} --type SecureString --value ${realToken}")
        aws_cli(
            "dynamodb create-table --table-name agentbox-sessions --billing-mode PAY_PER_REQUEST"
            " --attribute-definitions AttributeName=session,AttributeType=S"
            " --key-schema AttributeName=session,KeyType=HASH"
        )
        aws_cli("sqs create-queue --queue-name agentbox-inbox.fifo --attributes FifoQueue=true")
        aws_cli("sqs create-queue --queue-name agentbox-outbox.fifo --attributes FifoQueue=true")
        image = aws_cli("ec2 describe-images --query \"Images[0].ImageId\" --output text")
        template = aws_cli(
            "ec2 create-launch-template --launch-template-name agentbox"
            f" --launch-template-data ImageId={image},InstanceType=t3.medium"
            " --query LaunchTemplate.LaunchTemplateId --output text"
        )

    with subtest("プロキシが起動し、証明書の公開部分を配る"):
        proxy.start()
        proxy.wait_for_unit("agentbox-proxy.service")
        proxy.wait_for_open_port(8080)
        certificate = aws.wait_until_succeeds(
            f"curl -sf -x {PROXY} http://ca.agentbox.internal/ca.pem", timeout=120
        )
        assert "BEGIN CERTIFICATE" in certificate, certificate
        assert "PRIVATE KEY" not in certificate, certificate

    with subtest("指示を入れると、管理が Agent Box を作る"):
        aws.succeed(OPS + f"agentbox send -s {SESSION} \"Say hello\"")
        print(run_control())
        instance = aws_cli(
            f"ec2 describe-instances --filters Name=tag:agentbox:session,Values={SESSION}"
            " --query \"Reservations[0].Instances[0].InstanceId\" --output text"
        )
        assert instance.startswith("i-"), instance
        assert instance_field(instance, "Reservations[0].Instances[0].State.Name") == "running"

    with subtest("Agent Box が起動し、答えが届く"):
        box.start()
        start_agent()
        wait_for_answer(1)

    # 待機時間が過ぎると、エージェントは自分で停止する。動いているうちに確かめる。
    with subtest("Claude Code は、権限のない利用者で動く"):
        box.succeed("pgrep -u agent -f claude")
        box.succeed("test -s /var/lib/agentbox/journal.jsonl")
        box.fail("su -s /bin/sh agent -c \"cat /var/lib/agentbox/journal.jsonl\"")

    with subtest("本物のトークンは、プロキシの先にだけ届く"):
        requests = anthropic.succeed("cat /var/log/fake-anthropic.jsonl")
        print(requests)
        assert "\"path\": \"/v1/messages\", \"authorized\": true" in requests
        assert "\"path\": \"/v1/messages\", \"authorized\": false" not in requests
        box.succeed("grep -q ${placeholder} /run/agentbox/env")
        box.fail("grep -rqs ${realToken} /run/agentbox /home/agent /var/lib/agentbox /etc/fake-imds")

    with subtest("AWS の認証情報も、Agent Box には仮の値しかない"):
        box.succeed("grep -qx AWS_ACCESS_KEY_ID=${placeholder} /run/agentbox/env")
        box.succeed("grep -qx AWS_SECRET_ACCESS_KEY=${placeholder} /run/agentbox/env")
        flows = proxy.succeed("cat /var/lib/agentbox-proxy/flows.jsonl")
        resigned = [r for r in map(json.loads, flows.splitlines()) if r.get("resigned")]
        operations = {(r["service"], r["operation"]) for r in resigned}
        print(operations)
        assert ("sqs", "ReceiveMessage") in operations, operations
        assert ("sqs", "SendMessage") in operations, operations
        assert ("ec2", "CreateTags") in operations, operations
        # プロキシは、送り元のアドレスから、セッションと EC2 を特定している。
        assert {(r["session"], r["instance"], r["role"]) for r in resigned} == {
            (SESSION, instance, "box")
        }, resigned
        assert "${placeholder}" not in flows, flows
        assert "${realToken}" not in flows, flows

    with subtest("ほかのロールは、プロファイルで選ぶ。定型にないロールは、使えない"):
        box.succeed("grep -qxF '[profile dev]' /run/agentbox/aws-config")
        box.fail("grep -qF prod /run/agentbox/aws-config")
        box.succeed("grep -qx AWS_CONFIG_FILE=/run/agentbox/aws-config /run/agentbox/env")
        in_box = "set -a; . /run/agentbox/env; set +a; "
        box.succeed(in_box + "aws --profile dev logs create-log-group --log-group-name /demo/app")
        groups = box.succeed(
            in_box + "aws --profile dev logs describe-log-groups --query 'logGroups[].logGroupName' --output text"
        )
        assert "/demo/app" in groups, groups
        # プロファイルを選ばない要求と、定型にないロールは、プロキシが通さない。
        box.fail(in_box + "aws logs describe-log-groups")
        box.fail(in_box + "AWS_ACCESS_KEY_ID=agentbox-prod aws logs describe-log-groups")
        flows = proxy.succeed("cat /var/lib/agentbox-proxy/flows.jsonl")
        chosen = [r for r in map(json.loads, flows.splitlines()) if r.get("role") == "dev"]
        assert {(r["session"], r["service"]) for r in chosen} == {(SESSION, "logs")}, chosen
        assert "role prod is not available in this session" in flows, flows

    with subtest("許可していない宛先は、拒否される"):
        for url in ["https://example.com", "https://ssm.${region}.amazonaws.com"]:
            code = box.succeed(
                f"curl -s -o /dev/null -w \"%{{http_connect}}\" -x {PROXY} {url} || true"
            ).strip()
            assert code == "403", (url, code)
        # 署名のない要求には、プロキシの認証情報を付けない。
        code = box.succeed(
            f"curl -s -o /dev/null -w \"%{{http_code}}\" --cacert /run/agentbox/ca-bundle.crt"
            f" -x {PROXY} https://sqs.${region}.amazonaws.com/"
        ).strip()
        assert code == "403", code

    with subtest("使わないときは、状態を知らせてから自分で停止する"):
        wait_for_state("stopped")
        tags = instance_field(
            instance,
            "Reservations[0].Instances[0].Tags[?starts_with(Key, 'agentbox:')].[Key,Value]",
        )
        print(tags)
        assert "agentbox:recv\t1" in tags, tags
        assert "agentbox:busy\tfalse" in tags, tags
        box.wait_until_fails("systemctl is-active agentbox-agent.service", timeout=60)
        box.fail("systemctl is-failed agentbox-agent.service")

    with subtest("次の指示で起こされ、再起動の後も、会話とファイルが残っている"):
        box.succeed("su -s /bin/sh agent -c \"echo keep > /home/agent/workspace/proof.txt\"")
        before = len(message_requests())

        aws.succeed(OPS + f"agentbox send -s {SESSION} \"Say hello again\"")
        print(run_control())
        wait_for_state("running")
        count = aws_cli(
            f"ec2 describe-instances --filters Name=tag:agentbox:session,Values={SESSION}"
            " --query \"length(Reservations[].Instances[])\" --output text"
        )
        assert count == "1", count

        # EC2 の停止と起動にあたる操作。ディスクは残り、メモリーの中身は消える。
        box.shutdown()
        box.start()
        start_agent()
        wait_for_answer(2)

        assert box.succeed("cat /home/agent/workspace/proof.txt").strip() == "keep"
        box.succeed("pgrep -u agent -af claude | grep -q -- --resume")
        after = message_requests()
        print(after)
        assert len(after) > before, after
        # 前の会話を引き継いでいれば、リクエストに含まれる発言の数が増える。
        assert after[-1]["messages"] > after[0]["messages"], after
        assert not after[-1]["recovery"], after

    with subtest("作業の途中で落ちても、復旧して答える"):
        aws.succeed(OPS + f"agentbox send -s {SESSION} \"SLOW:25 Say hello slowly\"")
        print(run_control())
        # Claude Code が API の答えを待っている間に、中継と Claude Code をまとめて落とす。
        anthropic.wait_until_succeeds("grep -q \"delay.: 25\" /var/log/fake-anthropic.jsonl", timeout=120)
        box.succeed("grep -q \"seq.: 3\" /var/lib/agentbox/journal.jsonl")
        box.succeed("systemctl kill --signal=KILL agentbox-agent.service")
        wait_for_answer(3)

        slow = [r for r in message_requests() if r["delay"] == 25]
        print(slow)
        assert len(slow) >= 2, slow
        assert not slow[0]["recovery"], slow
        assert slow[-1]["recovery"], slow
        journal = box.succeed("cat /var/lib/agentbox/journal.jsonl")
        assert journal.count("\"type\": \"received\"") == 3, journal

    with subtest("最後に、もう一度自分で停止する"):
        wait_for_state("stopped")
        tags = instance_field(
            instance,
            "Reservations[0].Instances[0].Tags[?starts_with(Key, 'agentbox:')].[Key,Value]",
        )
        print(tags)
        assert "agentbox:recv\t3" in tags, tags
        assert "agentbox:busy\tfalse" in tags, tags
  '';
}
