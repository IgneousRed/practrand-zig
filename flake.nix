{
  description = "Locked development tools for practrand-zig";

  inputs.nix-deps.url = "github:IgneousRed/nix-deps/6033280e46530337ea0b4725a3a6ab3d351e15b2";
  inputs.nixpkgs.follows = "nix-deps/nixpkgs";

  outputs = { nixpkgs, nix-deps, ... }:
    let
      systems = [ "aarch64-darwin" "aarch64-linux" "x86_64-linux" ];
      forSystems = nixpkgs.lib.genAttrs systems;
      pkgsFor = system: nix-deps.lib.pkgs.${system};
      # Linux keeps this consumer's existing LLVM 23 boundary, not Odin's LLVM 22.
      toolchainFor = system: if system == "aarch64-darwin"
        then nix-deps.lib.toolchain.${system} else null;
      environmentsFor = withVulkan: forSystems (system: import ./nix/environment.nix {
        inherit withVulkan;
        pkgs = pkgsFor system;
        toolchain = toolchainFor system;
        nixpkgsRev = nixpkgs.rev;
        sharedRevision = nix-deps.rev;
        maintenance = with nix-deps.packages.${system}; [ check-deps check-publication ];
      });
      environments = environmentsFor false;
      vulkanEnvironments = environmentsFor true;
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
