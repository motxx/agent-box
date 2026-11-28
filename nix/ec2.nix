# EC2 で動かすための設定。プロキシと Agent Box のイメージに共通。
{ lib, modulesPath, ... }:

{
  imports = [ "${modulesPath}/virtualisation/amazon-image.nix" ];

  # 起動時に、外から渡された設定で作り直す仕組みは使わない。
  # 設定は、このリポジトリで決めて、イメージに焼き込む。
  virtualisation.amazon-init.enable = false;

  # 外からログインする入口は置かない。
  services.openssh.enable = lib.mkForce false;

  # AWS から EC2 に入って操作するための常駐プログラム (SSM Agent) は、動かさない。
  # Amazon 用の設定が、既定で有効にしている。
  services.amazon-ssm-agent.enable = lib.mkForce false;
}
