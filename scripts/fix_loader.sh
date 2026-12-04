#!/bin/bash
# fix_loader.sh v1.00 — usage: fix_loader.sh SDK_LIB_DIR (needs VULKAN_SDK from the Vulkan SDK's setup-env.sh)
# The SDK install leaves libvulkan.1.dylib as a symlink to itself and libMoltenVK.dylib as a static archive;
# replace both with the real dylibs from the Vulkan SDK so the game can load Vulkan.
set -euo pipefail
O=$1
V=$VULKAN_SDK/lib
if [ -L "$O/libvulkan.1.dylib" ] && [ "$(readlink "$O/libvulkan.1.dylib")" = libvulkan.1.dylib ]; then
  rm "$O/libvulkan.1.dylib"; cp -L "$V/libvulkan.1.dylib" "$O/libvulkan.1.dylib"; echo "replaced libvulkan.1.dylib"
fi
if file "$O/libMoltenVK.dylib" | grep -q "ar archive"; then
  rm "$O/libMoltenVK.dylib"; cp "$V/libMoltenVK.dylib" "$O/libMoltenVK.dylib"; echo "replaced libMoltenVK.dylib"
fi
