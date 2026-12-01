#!/bin/sh
# Builds bitakora-audiotap (system audio capture for the macOS backend) as a universal binary in build/.
# Needs the Xcode command line tools (xcode-select --install). Run by `npm run dist:mac` and install-mac.sh.
set -e
cd "$(dirname "$0")"
mkdir -p build
for arch in arm64 x86_64; do
  swiftc -O -target "$arch-apple-macos13.0" -o "build/audiotap-$arch" audiotap.swift
done
lipo -create -output build/bitakora-audiotap build/audiotap-arm64 build/audiotap-x86_64
rm -f build/audiotap-arm64 build/audiotap-x86_64
# Ad-hoc signature (Apple Silicon only runs signed code); electron-builder re-signs it inside the app.
codesign --force --sign - build/bitakora-audiotap
echo "build/bitakora-audiotap listo"
