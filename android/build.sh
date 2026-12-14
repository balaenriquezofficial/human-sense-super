#!/bin/bash
# Builds HumanSense.apk without Gradle: aapt2 -> javac -> d8 -> zipalign -> apksigner
set -euo pipefail
cd "$(dirname "$0")"
SDK=$HOME/AndroidSDK/sdk; BT=$SDK/build-tools/34.0.0; JAR=$SDK/platforms/android-34/android.jar
export JAVA_HOME=$HOME/AndroidSDK/jdk; export PATH=$JAVA_HOME/bin:$PATH
rm -rf build && mkdir -p build/gen build/classes build/dex
cp ../index.html assets/index.html
cp ../hud.html assets/hud.html
cp "$HOME/Applications/WhobeeFPV/bee.svg" assets/whobee.svg
$BT/aapt2 compile --dir res -o build/res.zip
$BT/aapt2 link -o build/base.apk -I "$JAR" --manifest AndroidManifest.xml -R build/res.zip -A assets --java build/gen --auto-add-overlay
javac -nowarn -Xlint:none --release 11 -classpath "$JAR" -d build/classes $(find src build/gen -name '*.java') 2>&1 | grep -v "^Note:" || true
[ -n "$(find build/classes -name MainActivity.class)" ] || { echo "javac failed"; exit 1; }
$BT/d8 --release --min-api 26 --lib "$JAR" --output build/dex $(find build/classes -name '*.class')
cp build/base.apk build/unsigned.apk
(cd build/dex && zip -q -j ../unsigned.apk classes.dex)
$BT/zipalign -f -p 4 build/unsigned.apk build/aligned.apk
KS=$HOME/AndroidSDK/humansense.keystore
[ -f "$KS" ] || keytool -genkeypair -keystore "$KS" -storepass humansense -keypass humansense -alias hs \
  -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=Human Sense" >/dev/null 2>&1
$BT/apksigner sign --ks "$KS" --ks-pass pass:humansense --key-pass pass:humansense --out HumanSense.apk build/aligned.apk
$BT/apksigner verify HumanSense.apk && echo "BUILT $(du -h HumanSense.apk | cut -f1)"
