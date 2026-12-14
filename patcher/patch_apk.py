#!/usr/bin/env python3
"""
Bloxels Builder APK Patcher
---------------------------
Unpacks an original Bloxels Builder Android APK with apktool, patches
assets/bin/Data/Managed/Assembly-CSharp.dll using Mono.Cecil (via dotnet)
to redirect all legacy API/Socket.IO/S3 endpoints to your replacement server,
enables android:usesCleartextTraffic="true" in AndroidManifest.xml (for HTTP/WS),
rebuilds, and signs/zipaligns the patched APK using uber-apk-signer.jar in the
same folder (with PATH uber-apk-signer or zipalign+apksigner as fallbacks).
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ANDROID_NS = "http://schemas.android.com/apk/res/android"
ET.register_namespace("android", ANDROID_NS)


def run(cmd, cwd=None):
    print(f"+ {' '.join(str(c) for c in cmd)}")
    subprocess.run([str(c) for c in cmd], cwd=cwd, check=True)


def require_tool(name: str, hint: str = "") -> str:
    path = shutil.which(name)
    if not path:
        msg = f"Required tool '{name}' not found in PATH."
        if hint:
            msg += f" {hint}"
        sys.exit(msg)
    return path


def enable_cleartext_traffic(manifest_path: Path) -> None:
    raw = manifest_path.read_bytes()
    if raw.startswith(b"\x03\x00\x08\x00"):
        print(f"Skipping {manifest_path}: file is binary AXML (not decoded).")
        return

    tree = ET.parse(manifest_path)
    root = tree.getroot()
    app = root.find("application")
    if app is None:
        sys.exit(f"Could not find <application> in {manifest_path}")

    attr = f"{{{ANDROID_NS}}}usesCleartextTraffic"
    current = app.get(attr)
    if current != "true":
        app.set(attr, "true")
        tree.write(manifest_path, encoding="utf-8", xml_declaration=True)
        print(f"Updated {manifest_path}: android:usesCleartextTraffic=\"true\"")
    else:
        print(f"{manifest_path} already has android:usesCleartextTraffic=\"true\"")


def ensure_debug_keystore(keystore_path: Path) -> None:
    if keystore_path.exists():
        return
    keytool_bin = require_tool("keytool", "Install a JDK (OpenJDK 17+) to generate a signing key.")
    print(f"Generating debug signing keystore at {keystore_path} ...")
    run([
        keytool_bin, "-genkeypair", "-v",
        "-keystore", str(keystore_path),
        "-storepass", "android",
        "-alias", "bloxelsrevival",
        "-keypass", "android",
        "-keyalg", "RSA",
        "-keysize", "2048",
        "-validity", "10000",
        "-dname", "CN=BloxelsRevival,O=Community,C=US",
    ])


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Patch a legacy Bloxels Builder APK to use a custom replacement server."
    )
    parser.add_argument("input_apk", type=Path, help="Path to original Bloxels Builder APK")
    parser.add_argument(
        "-o", "--output", type=Path, default=None,
        help="Output patched APK path (default: <input>_patched.apk)"
    )
    parser.add_argument(
        "--host", required=True,
        help="Server hostname or LAN IP (e.g. 192.168.1.50 or 127.0.0.1 for adb reverse)"
    )
    parser.add_argument("--port", type=int, default=5000, help="Server port (default: 5000)")
    parser.add_argument(
        "--scheme", choices=["http", "https"], default="http",
        help="URL scheme (default: http; use https if behind a TLS reverse proxy)"
    )
    parser.add_argument(
        "--keystore", type=Path, default=None,
        help="Optional PKCS12/JKS keystore for signing (defaults to uber-apk-signer debug key)"
    )
    parser.add_argument("--storepass", default="android", help="Keystore password (default: android)")
    parser.add_argument("--alias", default="bloxelsrevival", help="Key alias (default: bloxelsrevival)")
    parser.add_argument("--keep-temp", action="store_true", help="Keep unpacked working directory")
    args = parser.parse_args()

    input_apk = args.input_apk.resolve()
    if not input_apk.is_file():
        sys.exit(f"Input APK not found: {input_apk}")

    output_apk = (
        args.output.resolve()
        if args.output
        else input_apk.with_name(f"{input_apk.stem}_patched.apk")
    )

    script_dir = Path(__file__).resolve().parent
    csproj = script_dir / "PatchAssembly.csproj"
    if not csproj.is_file():
        sys.exit(f"Missing {csproj}")

    # Resolve full executable paths (required on Windows for .bat/.cmd wrappers like apktool.bat)
    apktool_jar = script_dir / "apktool.jar"
    apktool_bin = shutil.which("apktool")
    if apktool_jar.is_file():
        java_bin = require_tool("java", "Install Java (JRE/JDK) to run apktool.jar.")
        apktool_cmd = [java_bin, "-jar", str(apktool_jar)]
    elif apktool_bin:
        apktool_cmd = [apktool_bin]
    else:
        sys.exit(
            f"Required tool 'apktool' not found in PATH (and {apktool_jar.name} not in {script_dir}). "
            "Install apktool (https://apktool.org/)."
        )

    dotnet_bin = require_tool("dotnet", "Install .NET 8 SDK (https://dotnet.microsoft.com/).")

    uber_jar = script_dir / "uber-apk-signer.jar"
    uber_bin = shutil.which("uber-apk-signer")
    zipalign_bin = shutil.which("zipalign")
    apksigner_bin = shutil.which("apksigner")

    java_bin = None
    if uber_jar.is_file():
        java_bin = require_tool("java", "Install Java (JRE/JDK) to run uber-apk-signer.jar.")
    elif not uber_bin and not (zipalign_bin and apksigner_bin):
        sys.exit(
            f"Signing tools missing: place uber-apk-signer.jar in {script_dir}, "
            "install uber-apk-signer on PATH, or install Android SDK build-tools (zipalign + apksigner)."
        )

    tmpdir_obj = tempfile.TemporaryDirectory(prefix="bloxels_patch_")
    tmpdir = Path(tmpdir_obj.name)
    if args.keep_temp:
        tmpdir_obj._finalizer.detach()
        print(f"Working directory (kept): {tmpdir}")

    unpacked_dir = tmpdir / "unpacked"
    rebuilt_apk = tmpdir / "rebuilt_unsigned.apk"
    aligned_apk = tmpdir / "rebuilt_aligned.apk"

    # 1. Decode APK (-s skips classes.dex smali disassembly while decoding AndroidManifest.xml)
    run([*apktool_cmd, "d", "-f", "-s", "-o", str(unpacked_dir), str(input_apk)])

    # 2. Patch Assembly-CSharp.dll
    dll_path = unpacked_dir / "assets" / "bin" / "Data" / "Managed" / "Assembly-CSharp.dll"
    if not dll_path.is_file():
        sys.exit(
            f"Could not find {dll_path}. This patcher targets Mono Unity APKs containing Assembly-CSharp.dll."
        )

    patched_dll = tmpdir / "Assembly-CSharp.patched.dll"
    run([
        dotnet_bin, "run", "--project", str(csproj), "--",
        str(dll_path), str(patched_dll), args.host, str(args.port), args.scheme,
    ])
    shutil.copy2(patched_dll, dll_path)

    # 3. Allow cleartext HTTP/WS in AndroidManifest.xml when using http://
    manifest_path = unpacked_dir / "AndroidManifest.xml"
    if args.scheme == "http" and manifest_path.is_file():
        enable_cleartext_traffic(manifest_path)

    # 4. Rebuild APK
    run([*apktool_cmd, "b", "-o", str(rebuilt_apk), str(unpacked_dir)])

    # 5. Align & Sign (prefer uber-apk-signer.jar in the same folder)
    if uber_jar.is_file() or uber_bin:
        out_dir = tmpdir / "signed"
        out_dir.mkdir(parents=True, exist_ok=True)
        cmd = (
            [java_bin, "-jar", str(uber_jar)]
            if uber_jar.is_file()
            else [uber_bin]
        )
        cmd += ["--apks", str(rebuilt_apk), "--out", str(out_dir)]
        if args.keystore:
            keystore = args.keystore.resolve()
            cmd += [
                "--ks", str(keystore),
                "--ksPass", args.storepass,
                "--ksAlias", args.alias,
                "--ksKeyPass", args.storepass,
            ]
        run(cmd)
        signed_files = sorted(out_dir.glob("*.apk"))
        if not signed_files:
            sys.exit("uber-apk-signer did not produce a signed APK.")
        shutil.copy2(signed_files[0], output_apk)
    else:
        keystore = args.keystore.resolve() if args.keystore else (script_dir / "debug.keystore")
        if not args.keystore:
            ensure_debug_keystore(keystore)
        run([zipalign_bin, "-f", "-p", "4", str(rebuilt_apk), str(aligned_apk)])
        run([
            apksigner_bin, "sign",
            "--ks", str(keystore),
            "--ks-pass", f"pass:{args.storepass}",
            "--ks-key-alias", args.alias,
            "--out", str(output_apk),
            str(aligned_apk),
        ])

    print(f"\nPatched APK ready: {output_apk}")
    print(f"Install via: adb install -r \"{output_apk}\"")
    if args.host in ("127.0.0.1", "localhost"):
        print(f"Forward USB port: adb reverse tcp:{args.port} tcp:{args.port}")


if __name__ == "__main__":
    main()
