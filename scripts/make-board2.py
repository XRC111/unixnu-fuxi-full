#!/usr/bin/env python3
"""Pack the WCN7850 board data this phone carries into ath12k's board-2.bin.

Usage: make-board2.py <bdwlan-dir> <out board-2.bin> [--chip-id N]

Android ships the board data file as one ELF per board variant: /vendor/firmware_mnt/image/kiwi/bdwlan.e01 ...
bdwlan.e36, where the two hex digits of the name are the board id. ath12k instead reads a single
board-2.bin container and picks the entry whose name matches the board id the firmware reports over QMI:

    "QCA-ATH12K-BOARD\\0" padded to 4
    then a sequence of struct ath12k_fw_ie { __le32 id; __le32 len; u8 data[len]; } padded to 4

The outer IE is ATH12K_BD_IE_BOARD (0) and holds nested IEs of enum ath12k_bd_ie_board_type:
ATH12K_BD_IE_BOARD_NAME (0) followed by ATH12K_BD_IE_BOARD_DATA (1). The parser only accepts a data IE
that follows a name IE it matched, so the pairs have to stay adjacent.

The board data itself is the .data section of the ELF, not the whole file: the ELF wrapper is a
relocatable object whose only loadable content is that section (0x400..0x15400 for every variant here).
Copying the container bytes would hand ath12k an ELF header where it expects the first calibration
structure.
"""
import json
import struct
import sys
from pathlib import Path

BOARD_MAGIC = b"QCA-ATH12K-BOARD\x00"
ATH12K_BD_IE_BOARD = 0
ATH12K_BD_IE_BOARD_NAME = 0
ATH12K_BD_IE_BOARD_DATA = 1

# The board name ath12k builds when ab->id.bdf_search is the default (bus type only):
#   bus=%s,qmi-chip-id=%d,qmi-board-id=%d
# The bus is "pci" for this part. chip id comes from the firmware's QMI chip_info; WCN7850 reports
# 0x2d. Both are checked against the device before the file is written.
BUS = "pci"
DEFAULT_CHIP_ID = 0x2D
# The bdwlan variant the board-id-255 fallback entry carries. e01 is the first of the set and the file the
# vendor image pairs with the reference configuration; it is a starting point, not a measurement.
DEFAULT_VARIANT = 0x01


def align4(data):
    return data + bytes(-len(data) % 4)


def elf_data_section(blob):
    """Return the .data section of a 32-bit little-endian relocatable ELF."""
    if blob[:4] != b"\x7fELF":
        raise SystemExit("not an ELF file")
    if blob[4] != 1 or blob[5] != 1:
        raise SystemExit("expected ELF32 little-endian")
    e_shoff = struct.unpack_from("<I", blob, 0x20)[0]
    e_shentsize = struct.unpack_from("<H", blob, 0x2E)[0]
    e_shnum = struct.unpack_from("<H", blob, 0x30)[0]
    e_shstrndx = struct.unpack_from("<H", blob, 0x32)[0]
    str_off = struct.unpack_from("<I", blob, e_shoff + e_shstrndx * e_shentsize + 0x10)[0]

    def name_at(offset):
        end = blob.index(b"\x00", offset)
        return blob[offset:end].decode()

    for i in range(e_shnum):
        head = e_shoff + i * e_shentsize
        if name_at(str_off + struct.unpack_from("<I", blob, head)[0]) == ".data":
            off = struct.unpack_from("<I", blob, head + 0x10)[0]
            size = struct.unpack_from("<I", blob, head + 0x14)[0]
            return blob[off:off + size]
    raise SystemExit("no .data section")


def ie(ie_id, payload):
    return struct.pack("<II", ie_id, len(payload)) + align4(payload)


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        raise SystemExit(2)
    source = Path(sys.argv[1])
    out = Path(sys.argv[2])
    chip_id = DEFAULT_CHIP_ID
    if "--chip-id" in sys.argv:
        chip_id = int(sys.argv[sys.argv.index("--chip-id") + 1], 0)
    # Which variant the board-id-255 fallback entry carries. The per-variant entries only match if the
    # kernel reports the same board id the vendor name encodes, which cannot be read off the device; this
    # one is what actually gets used when it does not. Override it once a run shows which calibration set
    # associates.
    default_variant = DEFAULT_VARIANT
    if "--default-variant" in sys.argv:
        default_variant = int(sys.argv[sys.argv.index("--default-variant") + 1], 0)

    variants = []
    for path in sorted(source.glob("bdwlan.e[0-9a-f][0-9a-f]")):
        board_id = int(path.name[-2:], 16)
        data = elf_data_section(path.read_bytes())
        variants.append((board_id, data, path.name))
    if not variants:
        raise SystemExit(f"no bdwlan.eNN files under {source}")
    known = {v[0] for v in variants}
    if default_variant not in known:
        raise SystemExit(
            f"--default-variant {default_variant} is not one of the variants in {source}: "
            + ", ".join(str(x) for x in sorted(known))
        )

    # One outer IE holding every NAME/DATA pair. Keeping them in a single IE is what lets the parser
    # walk the whole set: it stops at the first NAME it matches and takes the DATA that follows.
    #
    # Two kinds of entry. The per-variant ones key on the board id the kernel reports over QMI, which is
    # not readable from here: it comes out of the firmware at runtime, and nothing in the vendor tree
    # states it. The ATH12K_BOARD_ID_DEFAULT (255) ones are what makes the file work anyway -
    # ath12k_core_fetch_bdf retries with ath12k_core_create_fallback_board_name after the exact name
    # misses, so a default entry is found for any board id. The first variant is the one that default
    # points at; put the board's main one first, since a wrong calibration set links and boots and then
    # never associates.
    nested = b""
    for board_id, data, _ in variants:
        name = f"bus={BUS},qmi-chip-id={chip_id},qmi-board-id={board_id}".encode()
        nested += ie(ATH12K_BD_IE_BOARD_NAME, name)
        nested += ie(ATH12K_BD_IE_BOARD_DATA, data)
    # board.bin: the same data with no name attached. ath12k_core_fetch_bdf falls back to
    # ath12k_core_fetch_board_data_api_1, which loads this file as-is, after both named lookups miss.
    # Both of those substitute the chip id and board id the firmware reports, and neither value can be
    # read off the device - so the named entries are a best guess and this file is what actually carries
    # the board data. Writing both means the named path still works if the guess is right.
    chosen = next(v for v in variants if v[0] == default_variant)
    board_bin = chosen[1]

    image = align4(BOARD_MAGIC) + ie(ATH12K_BD_IE_BOARD, nested)
    out.write_bytes(image)

    print(f"{out}: {len(image)} bytes, {len(variants)} board variants")
    for board_id, data, name in variants:
        print(f"  board-id {board_id:>3} (0x{board_id:02x})  {len(data):>6} bytes  from {name}")

    board_path = out.with_name("board.bin")
    board_path.write_bytes(board_bin)
    print(f"  {board_path.name}: {len(board_bin)} bytes (from bdwlan.e{default_variant:02x}, unnamed fallback)")

    manifest = {
        "board-2.bin": {
            "bytes": len(image),
            "board_bin_bytes": len(board_bin),
            "board_bin_source": f"bdwlan.e{default_variant:02x}",
            "variants": [{"board_id": b, "bytes": len(d), "source": n} for b, d, n in variants],
            "bus": BUS,
            "chip_id": chip_id,
        }
    }
    sidecar = out.with_suffix(out.suffix + ".json")
    sidecar.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"  sidecar {sidecar}")


if __name__ == "__main__":
    main()
