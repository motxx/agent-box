# 手元と CI で使う、単体テストと開発用のシェル。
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

  shell = pkgs.mkShell {
    packages = [
      python
      claudeCode
      codexCli
      pkgs.awscli2
      pkgs.opentofu
      pkgs.jq
      pkgs.gh
      pkgs.curl
    ];
  };
}
