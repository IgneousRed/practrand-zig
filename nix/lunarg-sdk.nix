{ lib, stdenvNoCC, fetchurl, unzip }:
let
  # LunarG 1.4.370.0 moved this driver to a network-only optional installer
  # component. Its VERSIONS.txt selects the Khronos v1.4.2 release.
  moltenVersion = "1.4.2";
  moltenArchive = fetchurl {
    url = "https://github.com/KhronosGroup/MoltenVK/releases/download/v${moltenVersion}/MoltenVK-macos.tar";
    sha256 = "f95765a6229cb7b915990a2890ce12ebe36a730b021545d3d52ae69ce4c4024e";
  };
in stdenvNoCC.mkDerivation (finalAttrs: {
  pname = "lunarg-vulkan-sdk";
  version = "1.4.370.0";

  src = fetchurl {
    url = "https://sdk.lunarg.com/sdk/download/${finalAttrs.version}/mac/vulkan_sdk.zip";
    sha256 = "9129b49478ec1712354b67b48bc862875cde6616eb8477a994c41b3d8aac8348";
  };

  nativeBuildInputs = [ unzip ];
  dontUnpack = true;
  dontFixup = true;
  installPhase = ''
    runHook preInstall
    # Qt's bundled metadata cache needs a writable home in the Nix sandbox.
    export HOME="$TMPDIR/installer-home"
    export CFFIXED_USER_HOME="$HOME"
    mkdir -p "$HOME"
    unzip -q "$src"
    installer="vulkansdk-macOS-${finalAttrs.version}.app/Contents/MacOS/vulkansdk-macOS-${finalAttrs.version}"
    # LunarG's copy-only mode installs core payloads without /usr/local writes
    # or administrator access. Do not run the optional system-wide installer.
    "$installer" --root "$out" --no-default-installations --accept-licenses --default-answer \
      --confirm-command install com.lunarg.vulkan.core copy_only=1
    # Only the command-line shader tools and dynamic Vulkan stack are used.
    # Keep the original ZIP, licences, headers, drivers and validation layers.
    rm -f "$out"/macOS/lib/*.a
    # Use the matching upstream dynamic driver, not an app-bundled copy.
    grep -q '^db66022459ffb663aa2b50f6b018bc2e124f5edf .*KhronosGroup/MoltenVK' "$out/VERSIONS.txt"
    driver=MoltenVK/MoltenVK/dynamic/dylib/macOS
    tar -xf ${moltenArchive} MoltenVK/LICENSE "$driver/libMoltenVK.dylib" "$driver/MoltenVK_icd.json"
    install -Dm644 MoltenVK/LICENSE "$out/Licenses/MoltenVK/LICENSE"
    install -m755 "$driver/libMoltenVK.dylib" "$out/macOS/lib/"
    substitute "$driver/MoltenVK_icd.json" "$out/macOS/share/vulkan/icd.d/MoltenVK_icd.json" \
      --replace-fail '"./libMoltenVK.dylib"' '"../../../lib/libMoltenVK.dylib"'
    test -f "$out/macOS/lib/libvulkan.dylib"
    test -f "$out/macOS/lib/libVkLayer_khronos_validation.dylib"
    test -x "$out/macOS/bin/glslc"
    test -x "$out/macOS/bin/spirv-val"
    test -f "$out/macOS/lib/libvulkan_kosmickrisp.dylib"
    test -f "$out/macOS/lib/libMoltenVK.dylib"
    runHook postInstall
  '';

  passthru = {
    inherit moltenArchive moltenVersion;
    sdkRoot = "${finalAttrs.finalPackage}/macOS";
    updateSource = {
      kind = "json-version";
      url = "https://vulkan.lunarg.com/sdk/latest/mac.json";
      path = [ "mac" ];
    };
  };
  meta = {
    description = "Exact LunarG SDK with MoltenVK and KosmicKrisp";
    homepage = "https://vulkan.lunarg.com/sdk/home/";
    platforms = [ "aarch64-darwin" ];
  };
})
