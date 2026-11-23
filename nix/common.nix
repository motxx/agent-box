# プロキシと Agent Box に共通の設定。
{ lib, modulesPath, ... }:

{
  imports = [ "${modulesPath}/virtualisation/amazon-image.nix" ];

  # 起動時に、外から渡された設定で作り直す仕組みは使わない。
  # 設定は、このリポジトリで決めて、イメージに焼き込む。
  virtualisation.amazon-init.enable = false;

  # 外からログインする入口は置かない。
  services.openssh.enable = lib.mkForce false;

  nix.settings.experimental-features = [
    "nix-command"
    "flakes"
  ];

  system.stateVersion = "26.05";
}
