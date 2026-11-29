{
  description = "Locked development tools for practrand-zig";

  inputs.nix-deps.url = "github:IgneousRed/nix-deps/9c5fa45ce0e713b14e0b8bcde6bec9c666f67478";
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
      });
      vulkanEnvironments = forSystems (system: import ./nix/environment.nix {
        pkgs = pkgsFor system;
        toolchain = toolchainFor system;
        nixpkgsRev = nixpkgs.rev;
        sharedRevision = nix-deps.rev;
        withVulkan = true;
      });
    in {
      devShells = forSystems (system: {
        default = environments.${system}.shell;
        vulkan = vulkanEnvironments.${system}.shell;
      });
      lib.dependencyCheck = forSystems (system: import ./nix/dependency-check.nix {
        pkgs = pkgsFor system;
        preferredPython = environments.${system}.python;
      }
        { schema = 1; dependencies = vulkanEnvironments.${system}.dependencies; });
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
