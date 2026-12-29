#!/usr/bin/env bash
# Gera o credi-control.apk sem Gradle/Android Studio.
# Precisa de: JDK 17 (java, javac, keytool) e Android SDK com
#   build-tools 34.0.0 + platforms android-34
# Uso:  JAVA_HOME=~/jdk17 ANDROID_HOME=~/android-sdk ./build-apk.sh
set -euo pipefail
cd "$(dirname "$0")"

JAVA_HOME="${JAVA_HOME:-$HOME/jdk17}"
ANDROID_HOME="${ANDROID_HOME:-$HOME/android-sdk}"
BT="$ANDROID_HOME/build-tools/34.0.0"
JAR="$ANDROID_HOME/platforms/android-34/android.jar"
export PATH="$JAVA_HOME/bin:$PATH"
export TMPDIR="${TMPDIR:-$HOME/android-sdk/tmp}"
mkdir -p "$TMPDIR" build/classes

# HTML do app = cópia idêntica da versão Android em arquivo único
cp ./credi-control-android.html assets/index.html

echo "== recursos =="
"$BT/aapt2" compile --dir res -o build/res.zip
"$BT/aapt2" link -o build/unsigned.apk -I "$JAR" \
  --manifest AndroidManifest.xml -A assets build/res.zip \
  --min-sdk-version 26 --target-sdk-version 34 \
  --version-code 2 --version-name 1.1

echo "== Java -> dex =="
javac -encoding UTF-8 -source 8 -target 8 -cp "$JAR" -d build/classes \
  $(find src -name '*.java')
"$BT/d8" --lib "$JAR" --min-api 26 --output build/dex.zip \
  $(find build/classes -name '*.class')
python3 - <<'PY'
import zipfile, shutil
shutil.copy('build/unsigned.apk', 'build/with-dex.apk')
with zipfile.ZipFile('build/dex.zip') as z:
    dex = z.read('classes.dex')
with zipfile.ZipFile('build/with-dex.apk', 'a', zipfile.ZIP_DEFLATED) as z:
    z.writestr('classes.dex', dex)
PY

echo "== alinhar + assinar (chave debug) =="
if [ ! -f debug.keystore ]; then
  keytool -genkeypair -keystore debug.keystore -storepass android \
    -keypass android -alias androiddebugkey -keyalg RSA -keysize 2048 \
    -validity 10000 -dname "CN=Credi Control Debug,O=Credi Control,C=BR"
fi
"$BT/zipalign" -f -p 4 build/with-dex.apk build/aligned.apk
"$BT/apksigner" sign --ks debug.keystore --ks-pass pass:android \
  --key-pass pass:android --out ./credi-control.apk build/aligned.apk

echo "== conferir =="
"$BT/apksigner" verify --verbose ./credi-control.apk | head -5
"$BT/aapt2" dump badging ./credi-control.apk | head -8
ls -lh ./credi-control.apk
echo "OK: ./credi-control.apk"
