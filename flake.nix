{
  description = "Agent Box: エージェントを動かすための、権限を絞った隔離環境";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";

  outputs =
    { self, nixpkgs }:
    let
      # EC2 は arm64 (Graviton) を使う。
      system = "aarch64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      mkSystem =
        module:
        nixpkgs.lib.nixosSystem {
          inherit system;
          modules = [ module ];
        };
    in
    {
      nixosConfigurations = {
        box = mkSystem ./nix/box.nix;
        proxy = mkSystem ./nix/proxy.nix;
      };

      packages.${system} = {
        agentbox = pkgs.callPackage ./nix/package.nix { };
        # AWS に取り込むマシンイメージ。
        box-image = self.nixosConfigurations.box.config.system.build.images.amazon;
        proxy-image = self.nixosConfigurations.proxy.config.system.build.images.amazon;
      };

      checks.${system} = {
        box = self.nixosConfigurations.box.config.system.build.toplevel;
        proxy = self.nixosConfigurations.proxy.config.system.build.toplevel;
      };
    };
}
