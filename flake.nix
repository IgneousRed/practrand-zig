{
  description = "Locked development tools for practrand-zig";

  inputs.nix-deps.url = "github:IgneousRed/nix-deps/edc0d5056a495abe2a5600940b1be4be203a5431";
  inputs.nixpkgs.follows = "nix-deps/nixpkgs";

  outputs = { nixpkgs, nix-deps, ... }:
    let
      systems = [ "aarch64-darwin" "aarch64-linux" "x86_64-linux" ];
      forSystems = nixpkgs.lib.genAttrs systems;
      # The shared root exports Darwin/x86 Linux. Keep the existing ARM Linux
      # evaluation target on that same catalog without inventing a new provider.
      pkgsFor = system: nix-deps.lib.pkgs.${system} or nixpkgs.legacyPackages.${system};
      # Linux keeps this consumer's existing LLVM 23 boundary, not Odin's LLVM 22.
      toolchainFor = system: if system == "aarch64-darwin"
        then nix-deps.lib.toolchain.${system} else null;
      environments = forSystems (system: import ./nix/environment.nix {
        pkgs = pkgsFor system;
        toolchain = toolchainFor system;
        nixpkgsRev = nixpkgs.rev;
        sharedRevision = nix-deps.rev;
        maintenance = builtins.attrValues (nix-deps.packages.${system} or {});
      });
      vulkanEnvironments = forSystems (system: import ./nix/environment.nix {
        pkgs = pkgsFor system;
        toolchain = toolchainFor system;
        nixpkgsRev = nixpkgs.rev;
        sharedRevision = nix-deps.rev;
        maintenance = builtins.attrValues (nix-deps.packages.${system} or {});
        withVulkan = true;
      });
    in {
      devShells = forSystems (system: {
        default = environments.${system}.shell;
        vulkan = vulkanEnvironments.${system}.shell;
      });
      packages = forSystems (system: {
        dev-environment = environments.${system}.package;
        vulkan-environment = vulkanEnvironments.${system}.package;
        vulkan-sdk = environments.${system}.vulkanSdk;
        practrand-source = import ./nix/practrand.nix { pkgs = pkgsFor system; };
      });
      dependencyVersions = forSystems (system: environments.${system}.versions);
      vulkanDependencyVersions = forSystems (system: vulkanEnvironments.${system}.versions);
    };
}
