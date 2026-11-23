# プロキシ。宛先を制限し、仮の認証情報を本物に差し替える。
#
# EC2 の起動時の情報 (user data) は、次の形の JSON。
#   {
#     "region": "ap-northeast-1",
#     "token_parameter": "/agentbox/anthropic-token",
#     "ca_parameter": "/agentbox/proxy-ca"
#   }
#
# 本物のトークンは、起動時に Parameter Store から読み、プロキシのプロセスの
# 環境変数にだけ置く。ディスクには書かない。
{ pkgs, ... }:

let
  port = 8080;
  addon = ../proxy/agentbox_proxy.py;

  # 起動時の情報から、項目を1つ読む。
  readConfig = ''
    read_config() {
      local token
      token=$(curl -sf -X PUT http://169.254.169.254/latest/api/token \
        -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
      curl -sf -H "X-aws-ec2-metadata-token: $token" \
        http://169.254.169.254/latest/user-data | jq -er ".$1"
    }
  '';

  start = pkgs.writeShellScript "agentbox-proxy-start" ''
    set -euo pipefail
    ${readConfig}
    region=$(read_config region)
    token_parameter=$(read_config token_parameter)
    export AWS_DEFAULT_REGION="$region"

    # 宛先の規則。Anthropic は差し替え、AWS は復号せずに通し、ほかは拒否する。
    jq -n --arg region "$region" '{
      mode: "enforce",
      inject: [{
        host: "api.anthropic.com",
        header: "authorization",
        prefix: "Bearer ",
        secret_env: "AGENTBOX_REAL_TOKEN",
        placeholder: "agent-box-placeholder"
      }],
      allow: [],
      passthrough: ["*.\($region).amazonaws.com", "sts.amazonaws.com"]
    }' > "$RUNTIME_DIRECTORY/rules.json"

    AGENTBOX_REAL_TOKEN=$(aws ssm get-parameter --name "$token_parameter" \
      --with-decryption --query Parameter.Value --output text)
    export AGENTBOX_REAL_TOKEN

    exec mitmdump -q --listen-host 0.0.0.0 -p ${toString port} \
      --set confdir="$STATE_DIRECTORY/mitm" \
      -s ${addon} \
      --set agentbox_rules="$RUNTIME_DIRECTORY/rules.json" \
      --set agentbox_log="$STATE_DIRECTORY/flows.jsonl" \
      ''${AGENTBOX_MITMDUMP_EXTRA_ARGS:-}
  '';

  # プロキシの証明書 (公開してよい部分) を、Agent Box が読める場所に置く。
  publishCa = pkgs.writeShellScript "agentbox-proxy-publish-ca" ''
    set -euo pipefail
    ${readConfig}
    region=$(read_config region)
    ca_parameter=$(read_config ca_parameter)
    cert="$STATE_DIRECTORY/mitm/mitmproxy-ca-cert.pem"
    for _ in $(seq 1 60); do
      [ -s "$cert" ] && break
      sleep 1
    done
    aws ssm put-parameter --region "$region" --name "$ca_parameter" \
      --type String --overwrite --value "file://$cert"
  '';
in
{
  imports = [ ./common.nix ];

  networking.firewall.allowedTCPPorts = [ port ];

  users.groups.agentbox-proxy = { };
  users.users.agentbox-proxy = {
    isSystemUser = true;
    group = "agentbox-proxy";
  };

  systemd.services.agentbox-proxy = {
    description = "Agent Box proxy";
    wantedBy = [ "multi-user.target" ];
    wants = [ "network-online.target" ];
    after = [ "network-online.target" ];
    path = with pkgs; [
      awscli2
      coreutils
      curl
      jq
      mitmproxy
    ];
    serviceConfig = {
      User = "agentbox-proxy";
      Group = "agentbox-proxy";
      StateDirectory = "agentbox-proxy";
      StateDirectoryMode = "0700";
      RuntimeDirectory = "agentbox-proxy";
      RuntimeDirectoryMode = "0700";
      ExecStart = start;
      ExecStartPost = publishCa;
      Restart = "always";
      RestartSec = 5;
    };
  };
}
