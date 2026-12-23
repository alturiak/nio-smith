{
  description = "nio-smith, a modular Matrix bot";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  outputs =
    { self, nixpkgs }:
    let
      inherit (nixpkgs) lib;
      forAllSystems =
        f: lib.genAttrs [ "x86_64-linux" "aarch64-linux" ] (system: f nixpkgs.legacyPackages.${system});
    in
    {
      packages = forAllSystems (pkgs: rec {
        nio-smith = pkgs.callPackage ./packaging/nix/package.nix {
          # the commit, shown by !help
          revision = self.shortRev or self.dirtyShortRev or null;
        };
        default = nio-smith;
      });

      nixosModules = rec {
        nio-smith =
          { pkgs, ... }:
          {
            imports = [ ./packaging/nix/module.nix ];
            services.nio-smith.package =
              lib.mkDefault
                self.packages.${pkgs.stdenv.hostPlatform.system}.nio-smith;
          };
        default = nio-smith;
      };

      # the module on NixOS in a virtual machine, with a homeserver: nix flake check
      checks = forAllSystems (pkgs: {
        nixos = pkgs.testers.runNixOSTest (import ./packaging/nix/test.nix self.nixosModules.default);
      });
    };
}
