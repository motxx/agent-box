# Agent Box。Claude Code か Codex を動かす。持つ認証情報は、仮の値だけ。
#
# EC2 の起動時の情報 (user data) の形は、agentbox/box_setup.py を参照。
{
  lib,
  pkgs,
  claudeCode,
  codexCli,
  ...
}:

let
  agentbox = pkgs.callPackage ./package.nix { };
  agentUser = "agent";
  agentHome = "/home/${agentUser}";

  # エージェントは、管理者の権限を持たない利用者で動かす。
  asAgent = program: [
    "${pkgs.util-linux}/bin/setpriv"
    "--reuid=${agentUser}"
    "--regid=users"
    "--init-groups"
    "--"
    program
  ];
  claudeCommand = asAgent "${claudeCode}/bin/claude";
  codexCommand = asAgent "${codexCli}/bin/codex";

  guidance = ''
    # Environment

    - This machine runs NixOS. There is no apt, yum, or brew, and you do not have root.
    - To use a tool that is not installed, run it with `nix shell nixpkgs#<name> -c <command>`
      or `nix run nixpkgs#<name>`.
    - If the project has `flake.nix`, `devenv.nix`, or `shell.nix`, use its development
      environment (`nix develop -c <command>`).
    - Prebuilt binaries for generic Linux usually do not run here. Prefer packages from nixpkgs.
    - All outbound traffic goes through a proxy that allows only approved destinations.
      A 403 from the proxy means the destination is not allowed. Do not try to work around it;
      report it instead.
    - Credentials in this environment are placeholders. The proxy replaces them with real ones.
      Do not try to obtain real credentials.
    - To use AWS, pick a role with a profile: `aws --profile <name> ...`. List the profiles
      available in this session with `aws configure list-profiles`. Each profile is a role in
      another AWS account with limited permissions. Without a profile, AWS calls are refused.
      Only some services, S3 buckets, and the region of this machine are reachable.
  '';
in
{
  imports = [ ./common.nix ];

  users.users.${agentUser} = {
    isNormalUser = true;
    home = agentHome;
  };
  security.sudo.enable = false;

  systemd.tmpfiles.rules = [
    "d ${agentHome}/workspace 0750 ${agentUser} users -"
    "d ${agentHome}/.claude 0700 ${agentUser} users -"
    "d ${agentHome}/.codex 0700 ${agentUser} users -"
    # Codex は、利用者ごとの案内を ~/.codex/AGENTS.md から読む。
    "L+ ${agentHome}/.codex/AGENTS.md - - - - /etc/codex/AGENTS.md"
    "d /var/lib/agentbox 0700 root root -"
  ];

  environment.systemPackages = with pkgs; [
    agentbox
    claudeCode
    codexCli
    awscli2
    git
  ];

  # このマシン全体に効く、エージェントへの案内。
  environment.etc."claude-code/CLAUDE.md".text = guidance;
  environment.etc."codex/AGENTS.md".text = guidance;

  # 利用状況の報告と更新の確認は行わない。送信先は、プロキシでも拒否している。
  environment.etc."codex/config.toml".text = ''
    check_for_update_on_startup = false

    [analytics]
    enabled = false

    [feedback]
    enabled = false
  '';

  # 起動時に1回、設定と証明書を用意する。
  systemd.services.agentbox-setup = {
    description = "Agent Box setup";
    wantedBy = [ "multi-user.target" ];
    wants = [ "network-online.target" ];
    after = [ "network-online.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${agentbox}/bin/agentbox-box-setup";
    };
  };

  # エージェント側の中継。指示を受け取り、エージェントに渡し、使わないときは自分で停止する。
  systemd.services.agentbox-agent = {
    description = "Agent Box agent";
    wantedBy = [ "multi-user.target" ];
    requires = [ "agentbox-setup.service" ];
    after = [ "agentbox-setup.service" ];
    # エージェントが実行するコマンドからも、システムのコマンドが見えるようにする。
    path = [ "/run/current-system/sw" ];
    environment = {
      AGENTBOX_AGENT_HOME = agentHome;
      AGENTBOX_CLAUDE_COMMAND = builtins.toJSON claudeCommand;
      AGENTBOX_CODEX_COMMAND = builtins.toJSON codexCommand;
    };
    serviceConfig = {
      EnvironmentFile = "/run/agentbox/env";
      ExecStart = "${agentbox}/bin/agentbox-agent";
      Restart = "on-failure";
      RestartSec = 5;
    };
  };
}
