#!/usr/bin/env python3
"""
Reproducible Cross-Platform Free ZAV Player Packager (P1 Block 6).
Builds clean distribution packages for:
  - macOS   : ZAV-Player-macOS.zip  (ZAV Player.app bundle + Install-ZAV-Player-macOS.command + trusted_keys.json)
  - Windows : ZAV-Player-Windows.zip (zav-player.bat + zav-player.ps1 + install-windows.ps1 + trusted_keys.json)
  - Linux   : ZAV-Player-Linux.tar.gz (zav-player.sh + zav-player.desktop + install-linux.sh + trusted_keys.json)
Guarantees ONLY public Ed25519 keys are bundled (NEVER private keys) and writes SHA256SUMS.txt + release_manifest.json.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import tarfile
from typing import Any, Dict, Optional
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

PLAYER_SRC = Path(__file__).resolve().parent / "zav_player" / "zav_player.py"
PLAYER_GUI_SRC = Path(__file__).resolve().parent / "zav_player" / "zav_player_gui.py"

MACOS_INFO_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>ZAV Player</string>
  <key>CFBundleDisplayName</key><string>OMA ZAV Player</string>
  <key>CFBundleIdentifier</key><string>com.pianodivino.oma.zavplayer</string>
  <key>CFBundleVersion</key><string>1.0.0</string>
  <key>CFBundleShortVersionString</key><string>1.0.0</string>
  <key>CFBundleExecutable</key><string>zav-player</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleDocumentTypes</key>
  <array>
    <dict>
      <key>CFBundleTypeExtensions</key>
      <array><string>zav</string><string>zavlight</string><string>zavdelta</string></array>
      <key>CFBundleTypeName</key><string>OMA ZAV Archive</string>
      <key>CFBundleTypeRole</key><string>Viewer</string>
    </dict>
  </array>
</dict>
</plist>
"""

MACOS_LAUNCHER = """#!/usr/bin/env bash
set -euo pipefail
APP_RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
exec python3 "$APP_RES/zav_player.py" --keys "$APP_RES/trusted_keys.json" --config "$APP_RES/player_config.json" "$@"
"""

MACOS_INSTALLER = """#!/usr/bin/env bash
set -euo pipefail
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
TARGET="$HOME/Applications/ZAV Player.app"
mkdir -p "$HOME/Applications"
rm -rf "$TARGET"
cp -R "$SRC_DIR/ZAV Player.app" "$TARGET"
mkdir -p "$HOME/Library/Application Support/OMA-ZAV-Player"
cp "$SRC_DIR/ZAV Player.app/Contents/Resources/trusted_keys.json" "$HOME/Library/Application Support/OMA-ZAV-Player/trusted_keys.json"
cp "$SRC_DIR/ZAV Player.app/Contents/Resources/player_config.json" "$HOME/Library/Application Support/OMA-ZAV-Player/player_config.json"
echo "Installed OMA ZAV Player to $TARGET with trusted public keys and player_config.json."
"""

WINDOWS_BAT = """@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
  python "%SCRIPT_DIR%zav_player.py" --keys "%SCRIPT_DIR%trusted_keys.json" --config "%SCRIPT_DIR%player_config.json" %*
) else (
  py -3 "%SCRIPT_DIR%zav_player.py" --keys "%SCRIPT_DIR%trusted_keys.json" --config "%SCRIPT_DIR%player_config.json" %*
)
"""

WINDOWS_PS1 = """param([Parameter(ValueFromRemainingArguments=$true)][string[]]$Rest)
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
& python "$ScriptDir\\zav_player.py" --keys "$ScriptDir\\trusted_keys.json" --config "$ScriptDir\\player_config.json" @Rest
"""

WINDOWS_INSTALLER = """$ErrorActionPreference = "Stop"
$Src = Split-Path -Parent $MyInvocation.MyCommand.Path
$InstallDir = Join-Path $env:LOCALAPPDATA "OMA-ZAV-Player"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Copy-Item -Force "$Src\\zav_player.py" "$InstallDir\\zav_player.py"
Copy-Item -Force "$Src\\zav_player_gui.py" "$InstallDir\\zav_player_gui.py"
Copy-Item -Force "$Src\\zav-player.bat" "$InstallDir\\zav-player.bat"
Copy-Item -Force "$Src\\zav-player.ps1" "$InstallDir\\zav-player.ps1"
Copy-Item -Force "$Src\\trusted_keys.json" "$InstallDir\\trusted_keys.json"
Copy-Item -Force "$Src\\player_config.json" "$InstallDir\\player_config.json"
New-Item -Path "HKCU:\\Software\\Classes\\OMA.ZAV.Archive" -Force | Out-Null
Set-ItemProperty -Path "HKCU:\\Software\\Classes\\OMA.ZAV.Archive" -Name "(Default)" -Value "OMA ZAV Archive"
foreach ($ext in @(".zav", ".zavlight", ".zavdelta")) {
    New-Item -Path "HKCU:\\Software\\Classes\\$ext" -Force | Out-Null
    Set-ItemProperty -Path "HKCU:\\Software\\Classes\\$ext" -Name "(Default)" -Value "OMA.ZAV.Archive"
}
New-Item -Path "HKCU:\\Software\\Classes\\OMA.ZAV.Archive\\shell\\open\\command" -Force | Out-Null
Set-ItemProperty -Path "HKCU:\\Software\\Classes\\OMA.ZAV.Archive\\shell\\open\\command" -Name "(Default)" -Value "`"$InstallDir\\zav-player.bat`" open `"%1`""
Write-Host "Installed OMA ZAV Player to $InstallDir (with trusted_keys.json & player_config.json) and registered .zav/.zavlight/.zavdelta associations."
"""

LINUX_SH = """#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SHARE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/oma-zav-player"
if [ -f "$SCRIPT_DIR/zav_player.py" ]; then
  PLAYER_DIR="$SCRIPT_DIR"
else
  PLAYER_DIR="$SHARE_DIR"
fi
exec python3 "$PLAYER_DIR/zav_player.py" --keys "$PLAYER_DIR/trusted_keys.json" --config "$PLAYER_DIR/player_config.json" "$@"
"""

LINUX_DESKTOP = """[Desktop Entry]
Type=Application
Name=OMA ZAV Player
Comment=Free ZAV Cryptographic Archive Verifier and Player
Exec=%h/.local/bin/zav-player open %f
Terminal=true
Categories=AudioVideo;Audio;
MimeType=application/x-oma-zav;
"""

LINUX_INSTALLER = """#!/usr/bin/env bash
set -euo pipefail
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
SHARE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/oma-zav-player"
BIN_DIR="$HOME/.local/bin"
mkdir -p "$SHARE_DIR" "$BIN_DIR" "${XDG_DATA_HOME:-$HOME/.local/share}/applications"
cp "$SRC_DIR/zav_player.py" "$SHARE_DIR/zav_player.py"
cp "$SRC_DIR/zav_player_gui.py" "$SHARE_DIR/zav_player_gui.py"
cp "$SRC_DIR/trusted_keys.json" "$SHARE_DIR/trusted_keys.json"
cp "$SRC_DIR/player_config.json" "$SHARE_DIR/player_config.json"
cp "$SRC_DIR/zav-player.sh" "$BIN_DIR/zav-player"
chmod 755 "$BIN_DIR/zav-player" "$SHARE_DIR/zav_player.py"
cp "$SRC_DIR/zav-player.desktop" "${XDG_DATA_HOME:-$HOME/.local/share}/applications/zav-player.desktop"
echo "Installed OMA ZAV Player to $BIN_DIR/zav-player with trusted public keys and player_config.json in $SHARE_DIR."
"""


def _sanitize_public_keyring(keyring: Dict[str, Any]) -> bytes:
    """Guarantees ZERO private keys can ever be bundled in player distributions."""
    raw_str = json.dumps(keyring)
    if "private_raw_b64" in raw_str or "PRIVATE KEY" in raw_str:
        raise ValueError("Refusing to bundle private key material in public player distribution")
    clean = {
        "schema": "oma.trusted_public_keys.v1",
        "active_key_id": keyring.get("active_key_id"),
        "keys": {
            kid: {
                "key_id": kid,
                "algorithm": meta.get("algorithm", "Ed25519"),
                "public_key_b64": meta["public_key_b64"],
                "public_key_hex": meta.get("public_key_hex", ""),
                "created_at": meta.get("created_at"),
                "is_revoked": bool(meta.get("is_revoked", False)),
            }
            for kid, meta in (keyring.get("keys") or {}).items()
            if not meta.get("is_revoked")
        },
    }
    return json.dumps(clean, indent=2, sort_keys=True).encode("utf-8")


def _add_zip_file(zf: ZipFile, arcname: str, data: bytes, executable: bool = False):
    zi = ZipInfo(arcname, date_time=(2026, 12, 8, 12, 0, 0))
    zi.compress_type = ZIP_DEFLATED
    zi.external_attr = (0o100755 if executable else 0o100644) << 16
    zf.writestr(zi, data)


def build_all_distributions(
    output_dir: Path,
    public_keyring: Dict[str, Any],
    default_server_url: str = "https://www.pianodivino.com/OMA",
) -> Dict[str, Any]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    player_bytes = PLAYER_SRC.read_bytes()
    player_gui_bytes = PLAYER_GUI_SRC.read_bytes()
    keys_bytes = _sanitize_public_keyring(public_keyring)
    config_bytes = json.dumps({"default_server_url": default_server_url}, indent=2).encode("utf-8")

    artifacts: Dict[str, Dict[str, Any]] = {}

    # 1. macOS bundle (.zip with ZAV Player.app + .command installer)
    mac_zip = out / "ZAV-Player-macOS.zip"
    with ZipFile(mac_zip, "w") as zf:
        _add_zip_file(zf, "ZAV Player.app/Contents/Info.plist", MACOS_INFO_PLIST.encode("utf-8"))
        _add_zip_file(zf, "ZAV Player.app/Contents/MacOS/zav-player", MACOS_LAUNCHER.encode("utf-8"), executable=True)
        _add_zip_file(zf, "ZAV Player.app/Contents/Resources/zav_player.py", player_bytes, executable=True)
        _add_zip_file(zf, "ZAV Player.app/Contents/Resources/zav_player_gui.py", player_gui_bytes, executable=True)
        _add_zip_file(zf, "ZAV Player.app/Contents/Resources/trusted_keys.json", keys_bytes)
        _add_zip_file(zf, "ZAV Player.app/Contents/Resources/player_config.json", config_bytes)
        _add_zip_file(zf, "Install-ZAV-Player-macOS.command", MACOS_INSTALLER.encode("utf-8"), executable=True)
    artifacts["macos"] = {
        "filename": mac_zip.name,
        "path": str(mac_zip),
        "bytes": mac_zip.stat().st_size,
        "sha256": hashlib.sha256(mac_zip.read_bytes()).hexdigest(),
    }

    # 2. Windows bundle (.zip with .bat, .ps1, installer + trusted_keys.json)
    win_zip = out / "ZAV-Player-Windows.zip"
    with ZipFile(win_zip, "w") as zf:
        _add_zip_file(zf, "zav_player.py", player_bytes)
        _add_zip_file(zf, "zav_player_gui.py", player_gui_bytes)
        _add_zip_file(zf, "zav-player.bat", WINDOWS_BAT.encode("utf-8"))
        _add_zip_file(zf, "zav-player.ps1", WINDOWS_PS1.encode("utf-8"))
        _add_zip_file(zf, "install-windows.ps1", WINDOWS_INSTALLER.encode("utf-8"))
        _add_zip_file(zf, "trusted_keys.json", keys_bytes)
        _add_zip_file(zf, "player_config.json", config_bytes)
    artifacts["windows"] = {
        "filename": win_zip.name,
        "path": str(win_zip),
        "bytes": win_zip.stat().st_size,
        "sha256": hashlib.sha256(win_zip.read_bytes()).hexdigest(),
    }

    # 3. Linux bundle (.tar.gz with .sh, .desktop, installer + trusted_keys.json)
    lin_tgz = out / "ZAV-Player-Linux.tar.gz"
    with tarfile.open(lin_tgz, "w:gz") as tf:
        for name, data, mode in (
            ("zav-player-linux/zav_player.py", player_bytes, 0o755),
            ("zav-player-linux/zav_player_gui.py", player_gui_bytes, 0o755),
            ("zav-player-linux/zav-player.sh", LINUX_SH.encode("utf-8"), 0o755),
            ("zav-player-linux/zav-player.desktop", LINUX_DESKTOP.encode("utf-8"), 0o644),
            ("zav-player-linux/install-linux.sh", LINUX_INSTALLER.encode("utf-8"), 0o755),
            ("zav-player-linux/trusted_keys.json", keys_bytes, 0o644),
            ("zav-player-linux/player_config.json", config_bytes, 0o644),
        ):
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            ti.mode = mode
            ti.mtime = 1765195200
            tf.addfile(ti, io.BytesIO(data))
    artifacts["linux"] = {
        "filename": lin_tgz.name,
        "path": str(lin_tgz),
        "bytes": lin_tgz.stat().st_size,
        "sha256": hashlib.sha256(lin_tgz.read_bytes()).hexdigest(),
    }

    # Checksums & manifest
    sums_lines = [f"{info['sha256']}  {info['filename']}" for info in artifacts.values()]
    (out / "SHA256SUMS.txt").write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
    manifest = {
        "version": "1.0.0",
        "default_server_url": default_server_url,
        "active_key_id": public_keyring.get("active_key_id"),
        "artifacts": artifacts,
    }
    (out / "release_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Build macOS, Windows, and Linux OMA ZAV Player distributions")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--public-keys-json", type=Path, required=True)
    parser.add_argument("--server-url", default="https://www.pianodivino.com/OMA")
    args = parser.parse_args()
    keyring = json.loads(args.public_keys_json.read_text(encoding="utf-8"))
    res = build_all_distributions(args.output_dir, keyring, default_server_url=args.server_url)
    print(json.dumps(res, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
