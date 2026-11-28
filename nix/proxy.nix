# プロキシ。宛先を制限し、本物の認証情報を付ける。Agent Box が持つのは、仮の値だけ。
#
# EC2 の起動時の情報 (user data) は、次の形の JSON。
#   {
#     "region": "ap-northeast-1",
#     "rules": { ... }
#   }
# rules は、プロキシの規則。形は proxy/agentbox_proxy.py を参照。宛先や付け方を変えるときは、
# 起動時の情報を変える。イメージは作り直さない。
#
# 本物の認証情報は、プロキシのプロセスが AWS から読み、メモリーにだけ持つ。ディスクには書かない。
{ pkgs, ... }:

let
  port = 8080;

  # mitmproxy と、アドオンが使う AWS のライブラリを、同じ Python に入れる。
  python = pkgs.python3.withPackages (ps: [
    ps.mitmproxy
    ps.boto3
  ]);

  # アドオン。同じ場所にある部品 (agentbox_signers.py) も、一緒に置く。
  addons = pkgs.lib.fileset.toSource {
    root = ../proxy;
    fileset = pkgs.lib.fileset.fileFilter (file: file.hasExt "py") ../proxy;
  };

  start = pkgs.writeShellScript "agentbox-proxy-start" ''
    set -euo pipefail
    token=$(curl -sf -X PUT http://169.254.169.254/latest/api/token \
      -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
    config=$(curl -sf -H "X-aws-ec2-metadata-token: $token" \
      http://169.254.169.254/latest/user-data)
    AWS_DEFAULT_REGION=$(jq -er .region <<<"$config")
    export AWS_DEFAULT_REGION
    jq -e .rules <<<"$config" > "$RUNTIME_DIRECTORY/rules.json"

    exec ${python}/bin/python -c \
      'import sys; from mitmproxy.tools.main import mitmdump; sys.exit(mitmdump())' \
      -q --listen-host 0.0.0.0 -p ${toString port} \
      --set confdir="$STATE_DIRECTORY/mitm" \
      --set onboarding=false \
      -s ${addons}/agentbox_proxy.py \
      --set agentbox_rules="$RUNTIME_DIRECTORY/rules.json" \
      --set agentbox_log="$STATE_DIRECTORY/flows.jsonl" \
      ''${AGENTBOX_MITMDUMP_EXTRA_ARGS:-}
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
      coreutils
      curl
      jq
    ];
    # プロキシ自身が AWS を呼ぶときは、リージョンごとの窓口を使う。
    environment.AWS_STS_REGIONAL_ENDPOINTS = "regional";
    serviceConfig = {
      User = "agentbox-proxy";
      Group = "agentbox-proxy";
      StateDirectory = "agentbox-proxy";
      StateDirectoryMode = "0700";
      RuntimeDirectory = "agentbox-proxy";
      RuntimeDirectoryMode = "0700";
      ExecStart = start;
      Restart = "always";
      RestartSec = 5;
    };
  };
}
