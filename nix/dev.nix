# 手元と CI で使う、単体テスト、開発用のシェル、nix run で実行するコマンド。
{
  pkgs,
  claudeCode,
  codexCli,
}:

let
  inherit (pkgs) lib;

  # プロキシのイメージ (proxy.nix) と同じ nixpkgs から取り、テストする mitmproxy の版を、配る版に揃える。
  python = pkgs.python3.withPackages (
    ps:
    [
      ps.boto3
      ps.mitmproxy
      ps.moto
    ]
    ++ ps.moto.optional-dependencies.server
  );

  agentbox = pkgs.callPackage ./package.nix { };

  tools = [
    python
    agentbox
    claudeCode
    codexCli
    pkgs.awscli2
    pkgs.opentofu
    pkgs.jq
    pkgs.gh
    pkgs.curl
  ];

  # スクリプトは、結果と OpenTofu の状態をリポジトリの中に書く。
  # そのため、Nix ストアに複製したものではなく、作業中のリポジトリにあるものを実行する。
  mkApp =
    name:
    {
      script,
      description,
      extraTools ? [ ],
    }:
    {
      type = "app";
      meta = { inherit description; };
      program = lib.getExe (
        pkgs.writeShellApplication {
          inherit name;
          runtimeInputs = tools ++ extraTools ++ [ pkgs.gitMinimal ];
          text = ''
            root=$(git rev-parse --show-toplevel 2>/dev/null || true)
            if [ ! -f "$root/${script}" ]; then
              echo "agent-box のリポジトリの中で実行してください" >&2
              exit 1
            fi
            exec bash "$root/${script}" "$@"
          '';
        }
      );
    };

  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../agentbox
      ../proxy
      ../tests
    ];
  };
in
{
  unit-tests =
    pkgs.runCommand "agentbox-unit-tests"
      {
        nativeBuildInputs = [ python ];
        # プロキシと AWS の代用品を、127.0.0.1 で起動する。
        __darwinAllowLocalNetworking = true;
      }
      ''
        cp -r ${src} src
        chmod -R u+w src
        cd src
        export HOME=$TMPDIR
        python -m unittest -v
        touch $out
      '';

  inherit agentbox;

  shell = pkgs.mkShell { packages = tools; };

  apps =
    lib.mapAttrs mkApp {
      accounts = {
        script = "verify/aws/accounts.sh";
        description = "動作確認に使う AWS アカウントを、組織に作る";
      };
      preflight = {
        script = "verify/aws/preflight.sh";
        description = "AWS で動作を確かめる前の下調べ。読み取りだけを行う";
      };
      image = {
        script = "verify/aws/image.sh";
        description = "GitHub Actions でマシンイメージを作り、AWS に取り込む";
      };
      infra = {
        script = "verify/aws/infra.sh";
        description = "土台 (ネットワーク、プロキシ、待ち行列、管理と見回り) を作る";
      };
      session = {
        script = "verify/aws/session.sh";
        description = "セッションに指示を送り、答えを待つ";
      };
      deny = {
        script = "verify/aws/deny.sh";
        description = "隔離が効いていることを、確認用の EC2 で確かめる";
      };
      demo = {
        script = "verify/aws/demo.sh";
        description = "確認用の、ダミーの開発環境と本番環境を作る";
      };
      cross = {
        script = "verify/aws/cross.sh";
        description = "ほかのアカウントのロールを、Agent Box と同じ条件で使えることを確かめる";
      };
      verify-proxy = {
        script = "verify/proxy/verify.sh";
        description = "仮の値だけを持つ Claude Code が、プロキシ経由で応答を返すことを確かめる";
      };
      verify-proxy-codex = {
        script = "verify/proxy/verify-codex.sh";
        description = "仮の値だけを持つ Codex が、プロキシ経由で応答を返すことを確かめる";
      };
      verify-session = {
        script = "verify/session/verify-session.sh";
        description = "対話を続ける形式の Claude Code を、プロキシ経由で動かして確かめる";
      };
      verify-runner = {
        script = "verify/runner/verify-runner.sh";
        description = "agentbox.claude_runner が、プロキシ経由で Claude Code を動かせることを確かめる";
      };
      verify-awssign = {
        script = "verify/awssign/verify.sh";
        description = "署名の付け直しを、実際の AWS で確かめる";
      };
      verify-awssign-local = {
        script = "verify/awssign/local.sh";
        description = "署名の付け直しを、AWS を使わずに手元で確かめる";
      };
    }
    # イメージのビルドには、Linux (x86_64) と KVM が要る。
    // lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux {
      upload-image = mkApp "upload-image" {
        script = "scripts/upload-image.sh";
        description = "マシンイメージを作り、AWS に取り込む";
        extraTools = [
          pkgs.qemu-utils
          pkgs.coldsnap
        ];
      };
    };
}
