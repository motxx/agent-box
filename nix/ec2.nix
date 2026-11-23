# EC2 で動かすための設定。プロキシと Agent Box のイメージに共通。
{ lib, modulesPath, ... }:

{
  imports = [ "${modulesPath}/virtualisation/amazon-image.nix" ];

  # 起動時に、外から渡された設定で作り直す仕組みは使わない。
  # 設定は、このリポジトリで決めて、イメージに焼き込む。
  virtualisation.amazon-init.enable = false;

  # 外からログインする入口は置かない。
  services.openssh.enable = lib.mkForce false;
}
