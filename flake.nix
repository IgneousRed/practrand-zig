{
  description = "Locked development tools for practrand-zig";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/9de57ddbd4f8f6001f08020a2db0187e2e499888";

  outputs = { nixpkgs, ... }:
    let
      systems = [ "aarch64-darwin" "aarch64-linux" "x86_64-linux" ];
      forSystems = nixpkgs.lib.genAttrs systems;
      pkgsFor = system: import nixpkgs { inherit system; };
      environmentsFor = withVulkan: forSystems (system: import ./nix/environment.nix {
        inherit withVulkan;
        pkgs = pkgsFor system;
        inherit nixpkgs;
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
      dependencyChecks = forSystems (system: environments.${system}.dependencies);
      dependencyVersions = forSystems (system: environments.${system}.versions);
      vulkanDependencyVersions = forSystems (system: vulkanEnvironments.${system}.versions);
    };
}
