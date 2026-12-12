#!/usr/bin/env python3
"""Check that the three consumers of the Wi-Fi firmware agree with the manifest a device produces.

Every step of this subsystem names the same files in its own list: the packer
(scripts/collect-device-wifi-fw.py), the header generator (scripts/make-wifi-fw-header.py), the two
kernel-side readers (package/FuxiWifiFwStore.cpp, package/FuxiWifiFwPart.cpp), and the two container
writers (scripts/make-wifi-fw.py, scripts/add-wifi-fw-to-addon.py). Each used to carry its own literal
sizes, and two of them carried a shorter file list than the others. This asserts they match now, so a
name added on one side does not silently become a lookup that can never succeed.

usage: check-wifi-fw-contract.py <wifi-firmware dir>
"""
import json
import re
import sys
from pathlib import Path

if len(sys.argv) < 2:
    print(__doc__)
    raise SystemExit(2)

fw_dir = Path(sys.argv[1])
root = Path(__file__).resolve().parents[1]
manifest = json.loads((fw_dir / "manifest.json").read_text())["files"]
manifest_names = set(manifest)

failures = []


def check(what, names):
    if set(names) != manifest_names:
        missing = manifest_names - set(names)
        extra = set(names) - manifest_names
        failures.append(f"{what}: missing {sorted(missing)} extra {sorted(extra)}")
    else:
        print(f"  ok  {what}: {len(names)} files")


def read(path):
    return (root / path).read_text()


# The header generator's own list is the contract the two kernel readers compile against.
header_source = read("scripts/make-wifi-fw-header.py")
order = re.search(r"^ORDER = \[(.*?)\]", header_source, re.S | re.M)
check("make-wifi-fw-header.py ORDER", re.findall(r'"([^"]+)"', order.group(1)))

# FuxiWifiFwStore.cpp names each file and the macro its length comes from.
store = read("package/FuxiWifiFwStore.cpp")
store_names = re.findall(r'\{"([^"]+)",fuxi_wifi_\w+_z_start', store)
check("FuxiWifiFwStore.cpp gEmbedded", store_names)

# FuxiWifiFwPart.cpp names them too, through the same macros.
part = read("package/FuxiWifiFwPart.cpp")
part_table = re.search(r"PartFw gPartFw\[\] = \{(.*?)\};", part, re.S)
check("FuxiWifiFwPart.cpp gPartFw", re.findall(r'\{"([^"]+)"', part_table.group(1)))

# The two container writers.
for path in ("scripts/make-wifi-fw.py", "scripts/add-wifi-fw-to-addon.py"):
    source = read(path)
    m = re.search(r"^(?:order|ORDER) = \[(.*?)\]", source, re.M | re.S)
    check(f"{path} file list", re.findall(r"'([^']+)'", m.group(1)))

# The assembly template has one .incbin placeholder per file.
asm = read("package/FuxiWifiFirmware.S")
placeholders = re.findall(r'\.incbin "@(\w+)@"', asm)
if len(placeholders) != len(manifest_names):
    failures.append(f"FuxiWifiFirmware.S: {len(placeholders)} incbin placeholders for {len(manifest_names)} files")
else:
    print(f"  ok  FuxiWifiFirmware.S: {len(placeholders)} placeholders")

# The generated header must define one macro per file, with the manifest's value.
header = (fw_dir / "FuxiWifiFirmwareSizes.h")
if not header.is_file():
    failures.append(f"{header} is missing; run scripts/make-wifi-fw-header.py first")
else:
    text = header.read_text()
    for name, meta in manifest.items():
        macro = "FUXI_WIFI_" + name.split(".")[0].upper().replace("-", "_") + "_BYTES"
        found = re.search(rf"#define {macro} (\d+)u", text)
        if not found:
            failures.append(f"{header.name}: no {macro}")
        elif int(found.group(1)) != meta["bytes"]:
            failures.append(f"{header.name}: {macro} is {found.group(1)}, manifest says {meta['bytes']}")
    print(f"  ok  {header.name}: {len(manifest)} macros match the manifest")

if failures:
    print("\nFAILED")
    for line in failures:
        print("  " + line)
    raise SystemExit(1)
print("\nall consumers agree with the manifest")
