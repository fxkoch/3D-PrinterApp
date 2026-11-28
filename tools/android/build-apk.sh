#!/bin/bash
# Builds the Android app as an installable APK (to pass on to someone else).
#
#   tools/android/build-apk.sh            # release APK, signed with the key in ~/.android/makerslice-release.jks
#   tools/android/build-apk.sh --test     # first the unit tests (and virtual printers, when they run)
#
# Needs: JDK 17 (brew install openjdk@17), the Android SDK in ~/Library/Android/sdk with platforms;android-37.2.
# The signing key stays outside the repository; keep ~/.android/makerslice-release.* safe – later versions only install
# as an update when they carry the same signature.
set -euo pipefail
cd "$(dirname "$0")/../../android"
export JAVA_HOME=${JAVA_HOME:-/opt/homebrew/opt/openjdk@17}
export ANDROID_HOME=${ANDROID_HOME:-$HOME/Library/Android/sdk}
[ -f local.properties ] || echo "sdk.dir=$ANDROID_HOME" > local.properties
if [ "${1:-}" = "--test" ]; then ./gradlew -q :app:testDebugUnitTest; fi
./gradlew -q :app:assembleRelease
version=$(sed -n 's/.*versionName = "\(.*\)".*/\1/p' app/build.gradle.kts)
out="$PWD/build/MakerSlice-Android-$version.apk"
mkdir -p build
cp app/build/outputs/apk/release/app-release.apk "$out"
echo "APK: $out"
