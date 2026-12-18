"""Build only the disposable Android WebView instrument. No emulator or upload needed."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import zipfile

HERE = Path(__file__).resolve().with_name("android_touch")
APP_ID = "dev.chimera.lab.webview"
GESTURE_APP = "dev.chimera.lab.gestures"
TEST_IME = "dev.chimera.lab.keyboard/.FixedInput"
ACTIVITY = APP_ID + "/.ChimeraTouchLab"


def sdk_directory(path=None) -> Path:
    where = path or os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT")
    if where:
        return Path(where).resolve(strict=True)
    if os.name == "nt":
        for folder in (Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk",
                       Path(os.environ["ProgramFiles(x86)"]) / "Android" / "android-sdk"):
            if (folder / "platform-tools" / "adb.exe").is_file():
                return folder
    raise FileNotFoundError("Pass --sdk or set ANDROID_HOME")


def compile_apk(output: Path, sdk: Path, jdk: Path | None = None, version: str = "36.0.0",
                *, keyboard=False, gestures=False):
    """Use the installed SDK, a single debug key and no downloaded dependencies."""
    if keyboard and gestures:
        raise ValueError("conflicting fixture packages")
    if output.suffix != ".apk" or output.exists():
        raise ValueError("pass a fresh .apk destination")
    if not all(part.isdigit() for part in version.split(".")):
        raise ValueError("expected numeric build-tools version")
    if jdk is None:
        javac = shutil.which("javac")
        if not javac:
            raise FileNotFoundError("pass --jdk or put javac on PATH")
        jdk = Path(javac).resolve().parents[1]
    source_dir = HERE / "offline_keyboard" if keyboard else HERE
    java_bin = jdk / "bin"
    build = sdk / "build-tools" / version
    platforms = [p for p in (sdk / "platforms").glob("android-*/android.jar")
                 if p.parent.name[8:].isdigit() and int(p.parent.name[8:]) >= 35]
    if not platforms:
        raise FileNotFoundError("Android SDK platform 35 or newer required")
    platform = min(platforms, key=lambda p: int(p.parent.name[8:]))
    env = dict(os.environ, CHIMERA_APK_TEST_PASS=secrets.token_hex(20))
    output.parent.mkdir(exist_ok=True, parents=True)

    def run(program, *args):
        executable = program.with_suffix(".exe") if os.name == "nt" else program
        subprocess.run([str(executable), *map(str, args)], check=True, timeout=60, env=env)

    with tempfile.TemporaryDirectory(prefix="android-fixture-", dir=output.parent) as tmp:
        root = Path(tmp)
        classes = root / "classes"
        classes.mkdir()
        resources = root / "resources.zip"
        bare = root / "test-unsigned.apk"
        aligned = root / "test-aligned.apk"
        signed = root / "test.apk"
        keystore = root / "fixture.p12"
        run(build / "aapt2", "compile", "--dir", source_dir / "res", "-o", resources)
        # A separate package keeps the single-contact reference instrument
        # intact, including its WebView data and original signing identity.
        extra = ("--rename-manifest-package", GESTURE_APP) if gestures else ()
        run(build / "aapt2", "link", "-I", platform, "--manifest", source_dir / "AndroidManifest.xml",
            *extra, "-o", bare, resources)
        run(java_bin / "javac", "--release", "11", "-encoding", "UTF-8", "-cp", platform,
            "-d", classes, *sorted(source_dir.glob("*.java")))
        run(java_bin / "java", "-cp", build / "lib" / "d8.jar", "com.android.tools.r8.D8",
            "--min-api", "28", "--lib", platform, "--output", root, *sorted(classes.rglob("*.class")))
        with zipfile.ZipFile(bare, "a", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(root / "classes.dex", "classes.dex")
        run(build / "zipalign", "4", bare, aligned)
        run(java_bin / "keytool", "-genkeypair", "-keystore", keystore, "-alias", "fixture",
            "-dname", "CN=Chimera local WebView fixture", "-validity", "2", "-keyalg", "RSA",
            "-keysize", "2048", "-storetype", "PKCS12", "-storepass:env", "CHIMERA_APK_TEST_PASS")
        signer = ("-jar", build / "lib" / "apksigner.jar")
        run(java_bin / "java", *signer, "sign", "--ks", keystore, "--ks-pass", "env:CHIMERA_APK_TEST_PASS",
            "--out", signed, aligned)
        run(java_bin / "java", *signer, "verify", "--verbose", signed)
        with signed.open("rb") as source, output.open("xb") as dest:
            shutil.copyfileobj(source, dest)
    return hashlib.sha256(output.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--jdk", type=Path)
    parser.add_argument("--build-tools", default="36.0.0")
    parser.add_argument("--out", type=Path, required=True)
    variant = parser.add_mutually_exclusive_group()
    variant.add_argument("--keyboard", action="store_true", help="build the offline test IME")
    variant.add_argument("--gestures", action="store_true", help="build the multi-contact WebView")
    args = parser.parse_args()
    digest = compile_apk(args.out, sdk_directory(args.sdk), args.jdk, args.build_tools,
                         keyboard=args.keyboard, gestures=args.gestures)
    print("Keyboard" if args.keyboard else "WebView", "fixture SHA256", digest)


if __name__ == "__main__":
    main()
