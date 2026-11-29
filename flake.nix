{
  description = "Agent Box: エージェントを動かすための、権限を絞った隔離環境";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";

    # Claude Code の新しい版を、公式の配布物から入れる。版は flake.lock で固定される。
    claude-code = {
      url = "github:sadjow/claude-code-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Codex も同じく、新しい版を公式の配布物から入れる。
    codex-cli = {
      url = "github:sadjow/codex-cli-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      claude-code,
      codex-cli,
    }:
    let
      # EC2 は x86_64 を使う。イメージの作成に、仮想マシンを速く動かせるビルド環境が要るため。
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      mkSystem =
        module:
        nixpkgs.lib.nixosSystem {
          inherit system;
          specialArgs = {
            claudeCode = claude-code.packages.${system}.claude-code;
            codexCli = codex-cli.packages.${system}.codex;
          };
          modules = [
            module
            ./nix/ec2.nix
          ];
        };

      # 検証のスクリプトは、手元の Mac からも実行する。
      devSystems = [
        system
        "aarch64-darwin"
      ];
      dev = nixpkgs.lib.genAttrs devSystems (
        devSystem:
        import ./nix/dev.nix {
          pkgs = nixpkgs.legacyPackages.${devSystem};
          claudeCode = claude-code.packages.${devSystem}.claude-code;
          codexCli = codex-cli.packages.${devSystem}.codex;
        }
      );
    in
    {
      nixosConfigurations = {
        box = mkSystem ./nix/box.nix;
        proxy = mkSystem ./nix/proxy.nix;
      };

      packages = nixpkgs.lib.mapAttrs (_: d: { inherit (d) agentbox; }) dev // {
        ${system} = {
          inherit (dev.${system}) agentbox;
          # AWS に取り込むマシンイメージ。
          box-image = self.nixosConfigurations.box.config.system.build.images.amazon;
          proxy-image = self.nixosConfigurations.proxy.config.system.build.images.amazon;
        };
      };

      apps = nixpkgs.lib.mapAttrs (_: d: d.apps) dev;

      devShells = nixpkgs.lib.mapAttrs (_: d: { default = d.shell; }) dev;

      checks = nixpkgs.lib.mapAttrs (_: d: { unit-tests = d.unit-tests; }) dev // {
        ${system} = {
          unit-tests = dev.${system}.unit-tests;
          box = self.nixosConfigurations.box.config.system.build.toplevel;
          proxy = self.nixosConfigurations.proxy.config.system.build.toplevel;
          # プロキシと Agent Box を仮想マシンで動かし、指示から答えまでを通しで確かめる。
          e2e = pkgs.testers.runNixOSTest (
            import ./nix/tests/e2e.nix {
              inherit pkgs;
              claudeCode = claude-code.packages.${system}.claude-code;
              codexCli = codex-cli.packages.${system}.codex;
            }
          );
        };
      };
    };
}
