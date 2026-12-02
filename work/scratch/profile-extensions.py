"""Report which extensions the wensu browser profile has loaded.

Reads the profile's Preferences/Secure Preferences and prints every extension setting
that carries a filesystem path, because an unpacked copy lives outside the profile and
two copies mean two background service workers with separate storage.session.
"""
import json
import sys
from pathlib import Path

profile = Path(sys.argv[1] if len(sys.argv) > 1 else r"E:\LiteratureEdgeProfile")

for name in ("Preferences", "Secure Preferences"):
    path = profile / "Default" / name
    if not path.is_file():
        print(f"{name}: missing")
        continue
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except ValueError as error:
        print(f"{name}: unreadable ({error})")
        continue
    settings = (data.get("extensions") or {}).get("settings") or {}
    print(f"{name}: {len(settings)} extension settings")
    for ext_id, entry in settings.items():
        path_value = entry.get("path") or ""
        manifest = entry.get("manifest") or {}
        if not path_value:
            continue
        print(
            f"  id={ext_id} version={manifest.get('version')} "
            f"state={entry.get('state')} location={entry.get('location')}"
        )
        print(f"    path={path_value}")
        if "scholar" in path_value.lower() or "scholar" in str(manifest.get("name", "")).lower():
            print(f"    name={manifest.get('name')} key={'yes' if entry.get('manifest', {}).get('key') else 'no'}")
