#!/usr/bin/env python3
"""Assemble this phone's WCN7850 firmware into the three files ath12k asks for.

Usage: collect-device-wifi-fw.py <raw dir> <out dir>

<raw dir> holds what was pulled from /vendor/firmware_mnt/image/kiwi/ on the device:

  amss.bin          the main firmware image, used as is
  phy_ucode.elf     the PHY microcode, published to ath12k as m3.bin
  bdwlan.eNN        one board data file per board id, packed into board-2.bin

The names ath12k asks for and the names Android ships are not the same, which is why this mapping has to
exist at all: ath12k wants m3.bin and board-2.bin, the vendor tree carries phy_ucode.elf and a bdwlan
per variant. board-2.bin is built by scripts/make-board2.py from the bdwlan files.

The result is a directory that scripts/make-wifi-fw-header.py and build-native-legacy-display.py read
directly: manifest.json with the sha256 and length of each file.
"""
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

if len(sys.argv) < 3:
    print(__doc__)
    raise SystemExit(2)

raw, out = Path(sys.argv[1]), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)

# amss.bin travels unchanged.
amss = raw / "amss.bin"
if not amss.is_file():
    raise SystemExit(f"{amss} is missing")
shutil.copyfile(amss, out / "amss.bin")

# The PHY microcode is what ath12k calls m3.bin.
phy = raw / "phy_ucode.elf"
if not phy.is_file():
    raise SystemExit(f"{phy} is missing")
shutil.copyfile(phy, out / "m3.bin")

# The board data file, packed from every bdwlan variant this phone carries.
board2 = out / "board-2.bin"
here = Path(__file__).resolve().parent
subprocess.run([sys.executable, str(here / "make-board2.py"), str(raw), str(board2)], check=True)

files = {}
for name in ("amss.bin", "m3.bin", "board-2.bin", "board.bin"):
    data = (out / name).read_bytes()
    files[name] = {
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
    }

manifest = {
    "note": "Collected from this phone's /vendor/firmware_mnt/image/kiwi/. Not interchangeable with "
            "linux-firmware's ath12k/WCN7850/hw2.0: board-2.bin carries this board's calibration data.",
    "files": files,
}
(out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

print(f"{out}/manifest.json")
for name, meta in files.items():
    print(f"  {name:<12} {meta['bytes']:>8} bytes  {meta['sha256']}")
