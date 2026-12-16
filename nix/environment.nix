{ pkgs, nixpkgs, withVulkan ? false }:
let
  inherit (pkgs) lib git bash curl;
  zig = pkgs.zig_0_17;
  darwin = pkgs.stdenv.hostPlatform.isDarwin;
  python = pkgs.python315;
  native = pkgs.llvmPackages_23;
  appleSdk = pkgs.apple-sdk;
  vulkan = if darwin then pkgs.callPackage ./lunarg-sdk.nix { } else
    pkgs.symlinkJoin {
      name = "practrand-vulkan-sdk";
      version = pkgs.vulkan-headers.version;
      paths = [ pkgs.vulkan-headers pkgs.vulkan-loader pkgs.vulkan-loader.dev pkgs.shaderc pkgs.spirv-tools ];
    };
  vulkanRoot = if darwin then vulkan.sdkRoot else "${vulkan}";
  tools = [
    # The compiler wrapper already exposes its matching binutils.
    zig python native.clang
    bash pkgs.coreutils git curl
    (pkgs.writeShellScriptBin "check-deps" ''
      exec ${python}/bin/python3 -B ${./check_updates.py} "$@"
    '')
    (pkgs.writeShellScriptBin "check-publication" ''
      exec ${python}/bin/python3 -B "$PROJECT_ROOT/tool/check-publication" "$@"
    '')
  ] ++ lib.optional darwin native.llvm;
  platformInputs = lib.optional darwin appleSdk;
  variables = {
    PRACTRAND_ZIG_VERSION = zig.version;
    SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
    CURL_CA_BUNDLE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
    NIX_SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
  } // lib.optionalAttrs darwin {
    DEVELOPER_DIR = "${appleSdk}";
    SDKROOT = appleSdk.sdkroot;
    PRACTRAND_SYSTEM_CXX_LIB = "${native.clang.libcxx}/lib";
  } // lib.optionalAttrs withVulkan {
    VULKAN_SDK = vulkanRoot;
  } // lib.optionalAttrs (darwin && withVulkan) {
    DYLD_LIBRARY_PATH = "${vulkanRoot}/lib";
    VK_DRIVER_FILES = "${vulkanRoot}/share/vulkan/icd.d/libkosmickrisp_icd.json:${vulkanRoot}/share/vulkan/icd.d/MoltenVK_icd.json";
    VK_LAYER_PATH = "${vulkanRoot}/share/vulkan/explicit_layer.d";
  };
  environmentMetadata = pkgs.writeTextDir "share/project-environment.json" (builtins.toJSON {
    schema = 1;
    inherit variables;
    unset = lib.optionals (!withVulkan) [ "VULKAN_SDK" "VK_DRIVER_FILES" "VK_LAYER_PATH" ]
      ++ lib.optionals darwin [ "VK_ICD_FILENAMES" "DYLD_FALLBACK_LIBRARY_PATH" ]
      ++ lib.optionals (darwin && !withVulkan) [ "DYLD_LIBRARY_PATH" ];
  });
  dependencies = [{
    name = "nixpkgs";
    current = nixpkgs.rev;
    kind = "revision";
    url = "https://channels.nixos.org/nixpkgs-unstable/git-revision";
  } {
    name = "llvm";
    current = "llvmorg-${native.clang.version}";
    kind = "github-release";
    url = "https://github.com/llvm/llvm-project/releases/latest";
  } {
    name = "zig";
    current = zig.version;
    kind = "zig";
  }] ++ lib.optionals darwin [
    (vulkan.updateSource // { name = "vulkan-sdk"; current = vulkan.version; })
    {
      name = "moltenvk";
      current = "v${vulkan.moltenVersion}";
      kind = "github-release";
      url = "https://github.com/KhronosGroup/MoltenVK/releases/latest";
    }
  ];
  updateMetadata = pkgs.writeTextDir "share/dependency-updates.json" (builtins.toJSON {
    # Store references keep the catalog and any selected SDK archive reachable
    # from the same persistent roots as the corresponding compiler environment.
    catalog = nixpkgs.outPath;
    sdkArchives = lib.optionals (darwin && withVulkan) [ vulkan.src vulkan.moltenArchive ];
    schema = 1;
    inherit dependencies;
  });
in
assert lib.assertMsg (zig.version == "0.17.1") "practrand-zig requires its approved Zig 0.17.1 lock";
{
  # The closure owns tools only; callers keep source, fixtures and writable state.
  package = pkgs.buildEnv {
    name = "practrand-zig-dev-environment";
    paths = tools ++ platformInputs ++ lib.optional withVulkan vulkanRoot
      ++ [ environmentMetadata updateMetadata ];
  };
  shell = pkgs.mkShellNoCC (variables // {
    packages = tools;
    buildInputs = platformInputs ++ lib.optional withVulkan vulkanRoot;
  });
  versions = {
    zig = zig.version;
    python = python.version;
    git = git.version;
    curl = curl.version;
    bash = bash.version;
    coreutils = pkgs.coreutils.version;
    clang = native.clang.version;
    binutils = native.clang.bintools.version;
  } // lib.optionalAttrs withVulkan { vulkan-sdk = vulkan.version; }
    // lib.optionalAttrs (withVulkan && !darwin) {
    vulkan-headers = pkgs.vulkan-headers.version;
    vulkan-loader = pkgs.vulkan-loader.version;
    shaderc = pkgs.shaderc.version;
    spirv-tools = pkgs.spirv-tools.version;
  }
    // lib.optionalAttrs darwin {
    apple-sdk = appleSdk.version;
  };
  inherit dependencies variables python;
  vulkanSdk = vulkan;
}
