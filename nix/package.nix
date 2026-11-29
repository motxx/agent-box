# セッションの状態管理 (agentbox/) のパッケージ。
{ lib, python3Packages }:

python3Packages.buildPythonPackage {
  pname = "agentbox";
  version = "0.0.1";
  pyproject = true;

  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../agentbox
      ../pyproject.toml
    ];
  };

  build-system = [ python3Packages.setuptools ];
  dependencies = [ python3Packages.boto3 ];

  # テストは、flake の check (unit-tests) で実行する。
  doCheck = false;

  meta.mainProgram = "agentbox";
}
