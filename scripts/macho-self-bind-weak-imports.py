#!/usr/bin/env python3
"""Bind the weak imports of a Mach-O image to the image itself, in place.

  macho-self-bind-weak-imports.py IMAGE

Mesa's entry point tables name every Vulkan entry point through weak declarations, and the ones Turnip
leaves out stay undefined weak imports. In a dylib those are bound through the flat namespace: in every
process that opens a device dyld searches all loaded images for them, and a process that carries another
Vulkan driver binds Turnip's table to that driver's entry points. Bound to the image itself the entries
Turnip leaves out resolve to NULL, without the search.

A weak import's bind target is one field (chained fixups: lib_ordinal, SELF = 0) or one opcode (dyld info:
SET_DYLIB_ORDINAL_IMM 0, or SET_DYLIB_SPECIAL_IMM 0). Both are rewritten in place, so the image keeps its
size, its segment layout and the room its signature occupies - the build signs these bytes afterwards, and
a rewrite that moved __LINKEDIT would invalidate every offset in the load commands.

Formats: LC_DYLD_CHAINED_FIXUPS, and the LC_DYLD_INFO(_ONLY) bind and lazy bind streams. A threaded bind
stream is refused rather than half patched: its ordinal table is shared between entries, so a per-entry
rewrite is not size neutral.
"""
import struct
import sys
from pathlib import Path

MH_MAGIC_64 = 0xFEEDFACF
LC_SYMTAB = 0x2
LC_DYLD_INFO = 0x22
LC_DYLD_INFO_ONLY = 0x80000022
LC_DYLD_CHAINED_FIXUPS = 0x80000034
N_UNDF, N_TYPE, N_WEAK_REF = 0x0, 0x0E, 0x40
# BIND_SPECIAL_DYLIB_SELF; -1 (main executable) and -2 (flat lookup) keep their own encodings below.
SELF = 0
IMMEDIATE_MASK = 0x0F
WEAK_IMPORT = 0x1                     # BIND_SYMBOL_FLAGS_WEAK_IMPORT, the low nibble of SET_SYMBOL


def fail(message):
    sys.exit('macho-self-bind-weak-imports: ' + message)


def cstring(data, at):
    end = data.find(b'\0', at)
    if end < 0:
        fail('unterminated string at file offset %d' % at)
    return data[at:end].decode('utf-8', 'replace')


def uleb(data, at):
    value = shift = 0
    while True:
        if at >= len(data):
            fail('a ULEB128 field runs past its stream')
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, at
        shift += 7


def encode_uleb(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def load_commands(data):
    """The load commands of a thin 64-bit little-endian image, by command, in file order."""
    if len(data) < 32 or struct.unpack_from('<I', data, 0)[0] != MH_MAGIC_64:
        fail('the image is not a thin 64-bit little-endian Mach-O (fat and 32-bit images are not read)')
    ncmds = struct.unpack_from('<I', data, 16)[0]
    commands, at = {}, 32
    for _ in range(ncmds):
        if at + 8 > len(data):
            fail('the load commands run past the end of the image')
        cmd, size = struct.unpack_from('<II', data, at)
        if size < 8 or at + size > len(data):
            fail('the load command at offset %d runs past the end of the image' % at)
        commands.setdefault(cmd, []).append(at)
        at += size
    return commands


def weak_import_names(data, symtab):
    """The undefined symbols the image declares as weak references, by name."""
    symoff, nsyms, stroff, _ = struct.unpack_from('<IIII', data, symtab + 8)
    if symoff + 16 * nsyms > len(data) or stroff > len(data):
        fail('the symbol table runs past the end of the image')
    names = set()
    for index in range(nsyms):
        strx, ntype, _, ndesc, _ = struct.unpack_from('<IBBhQ', data, symoff + 16 * index)
        if (ntype & N_TYPE) == N_UNDF and ndesc & N_WEAK_REF:
            names.add(cstring(data, stroff + strx))
    return names


def chained_imports(data, header):
    """(file offset, format, ordinal, weak, name) of each entry of a chained import table."""
    version, _, imports_offset, symbols_offset, count, fmt, symbols_format = struct.unpack_from('<7I', data, header)
    if version != 0:
        fail('unknown chained fixups version %d' % version)
    if symbols_format != 0:
        fail('the chained fixups carry a compressed symbol pool (format %d), which this tool does not read'
             % symbols_format)
    width = {1: 4, 2: 8, 3: 16}.get(fmt)
    if width is None:
        fail('unknown chained imports format %d' % fmt)
    pool = header + symbols_offset
    entries = []
    for index in range(count):
        at = header + imports_offset + index * width
        if at + width > len(data):
            fail('the chained import table runs past the end of the image')
        if fmt == 3:
            field = struct.unpack_from('<Q', data, at)[0]
            ordinal, weak, name_offset = field & 0xFFFF, (field >> 16) & 0x1, field >> 32
        else:
            field = struct.unpack_from('<I', data, at)[0]
            ordinal, weak, name_offset = field & 0xFF, (field >> 8) & 0x1, field >> 9
        entries.append((at, fmt, ordinal, weak, cstring(data, pool + name_offset)))
    return entries


def patch_chained_fixups(data, header, weak):
    """Point the weak imports of a chained fixups table at the image itself; returns (weak, patched)."""
    total = patched = 0
    for at, fmt, ordinal, is_weak, name in chained_imports(data, header):
        # The import's own weak bit, or the N_WEAK_REF the linker did not carry into it.
        if not is_weak and name not in weak:
            continue
        total += 1
        if ordinal == SELF and is_weak:
            continue
        if fmt == 3:
            field, addend = struct.unpack_from('<QQ', data, at)
            struct.pack_into('<QQ', data, at, SELF | (1 << 16) | ((field >> 32) << 32), addend)
        else:
            field = struct.unpack_from('<I', data, at)[0]
            struct.pack_into('<I', data, at, SELF | (1 << 8) | ((field >> 9) << 9))
        patched += 1
    return total, patched


def split_stream(buf, lazy=False):
    """The items of a bind stream: ('ordinal', value), ('symbol', name, flags), ('bind',) and ('done',).

    Every opcode whose immediate fits the low nibble is one byte (BIND_IMMEDIATE_MASK); the symbol opcode
    carries its BIND_SYMBOL_FLAGS_* there and the name follows it, null terminated.
    """
    items, at = [], 0
    while at < len(buf):
        start, op, high = at, buf[at], buf[at] & 0xF0
        if high == 0x00:                                            # DONE
            at += 1
            items.append(('done', start, at))
            if not lazy:
                break                                               # the stream ends here; the rest is padding
        elif high == 0x10:                                          # SET_DYLIB_ORDINAL_IMM
            at += 1
            items.append(('ordinal', op & IMMEDIATE_MASK, start, at))
        elif high == 0x20:                                          # SET_DYLIB_ORDINAL_ULEB
            value, at = uleb(buf, at + 1)
            items.append(('ordinal', value, start, at))
        elif high == 0x30:                                          # SET_DYLIB_SPECIAL_IMM
            at += 1
            imm = op & IMMEDIATE_MASK
            items.append(('ordinal', 0 if imm == 0 else imm - 16, start, at))
        elif high == 0x40:                                          # SET_SYMBOL_TRAILING_FLAGS_IMM
            end = buf.find(b'\0', at + 1)
            if end < 0:
                fail('a bind stream has an unterminated symbol name')
            items.append(('symbol', buf[at + 1:end].decode('utf-8', 'replace'), op & IMMEDIATE_MASK, start, end + 1))
            at = end + 1
        elif high == 0x50:                                          # SET_TYPE_IMM
            at += 1
            items.append(('other', start, at))
        elif high == 0x60:                                          # SET_ADDEND_SLEB
            _, at = uleb(buf, at + 1)                               # the same length signed or not
            items.append(('other', start, at))
        elif high == 0x70:                                          # SET_SEGMENT_AND_OFFSET_ULEB
            _, at = uleb(buf, at + 1)
            items.append(('other', start, at))
        elif high == 0x80:                                          # ADD_ADDR_ULEB
            _, at = uleb(buf, at + 1)
            items.append(('other', start, at))
        elif high == 0x90:                                          # DO_BIND
            at += 1
            items.append(('bind', start, at))
        elif high == 0xA0:                                          # DO_BIND_ADD_ADDR_ULEB
            _, at = uleb(buf, at + 1)
            items.append(('bind', start, at))
        elif high == 0xB0:                                          # DO_BIND_ADD_ADDR_IMM_SCALED
            at += 1
            items.append(('bind', start, at))
        elif high == 0xC0:                                          # DO_BIND_ULEB_TIMES_SKIPPING_ULEB
            _, at = uleb(buf, at + 1)
            _, at = uleb(buf, at)
            items.append(('bind', start, at))
        elif high == 0xD0:                                          # THREADED
            fail('the bind stream is threaded; its ordinal table is shared between entries, so it cannot be '
                 'rewritten in place')
        else:
            fail('unknown bind opcode 0x%02x at +0x%x' % (op, start))
        if at > len(buf):
            fail('a bind stream ends inside the opcode at +0x%x' % start)
    return items


def records(items):
    """The stream as bind records: each runs to its DO_BIND (or to a DONE that closes a lazy entry)."""
    out, current = [], []
    for item in items:
        current.append(item)
        if item[0] in ('bind', 'done'):
            out.append(current)
            current = []
    if current:
        out.append(current)
    return out


def stream_state(buf, weak, lazy=False):
    """(symbol, ordinal, weak) for every bind record of a stream, as dyld reads it."""
    state, carried = [], 0
    for record in records(split_stream(buf, lazy)):
        ordinal, symbol = carried, None
        for item in record:
            if item[0] == 'ordinal':
                ordinal = item[1]
            elif item[0] == 'symbol':
                symbol = item
        carried = ordinal
        if symbol is None:
            continue
        state.append((symbol[1], ordinal, bool(symbol[2] & WEAK_IMPORT or symbol[1] in weak)))
    return state


def encode_ordinal(ordinal):
    """The bind opcode that sets `ordinal` the way dyld reads it."""
    if ordinal == SELF:
        return bytes([0x30])                                        # SET_DYLIB_SPECIAL_IMM 0: the image itself
    if ordinal < 0:
        if ordinal < -8:
            fail('library ordinal %d has no special encoding' % ordinal)
        return bytes([0x30 | (ordinal & IMMEDIATE_MASK)])           # sign extended nibble
    if ordinal <= IMMEDIATE_MASK:
        return bytes([0x10 | ordinal])                              # SET_DYLIB_ORDINAL_IMM
    return bytes([0x20]) + encode_uleb(ordinal)                     # SET_DYLIB_ORDINAL_ULEB


def rewrite_stream(data, offset, size, weak, lazy=False):
    """Bind the weak records of one stream to the image itself, in place; returns (weak, patched)."""
    buf = bytes(data[offset:offset + size])
    out, carried, emitted = bytearray(), 0, None
    total = patched = 0
    for record in records(split_stream(buf, lazy)):
        ordinal, is_weak = carried, False
        for item in record:
            if item[0] == 'ordinal':
                ordinal = item[1]
            elif item[0] == 'symbol' and (item[2] & WEAK_IMPORT or item[1] in weak):
                is_weak = True                                   # the last symbol of the record is the bound one
        carried = ordinal
        if is_weak:
            total += 1
        want = SELF if is_weak else ordinal
        if want != emitted:
            out += encode_ordinal(want)
            emitted = want
            if is_weak and ordinal != SELF:
                patched += 1
        for item in record:
            if item[0] == 'ordinal':
                continue
            if item[0] == 'symbol':
                out += bytes([0x40 | (item[2] | (WEAK_IMPORT if is_weak else 0))]) + item[1].encode() + b'\0'
            else:
                out += buf[item[1]:item[2]]
    if len(out) > size:
        fail('binding the weak imports of the stream at +0x%x needs %d bytes and the stream has %d'
             % (offset, len(out), size))
    data[offset:offset + len(out)] = out
    for at in range(offset + len(out), offset + size):
        data[at] = 0x00                                             # the rest of the stream is DONE
    return total, patched


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    image = Path(sys.argv[1])
    original = image.read_bytes()
    data = bytearray(original)
    commands = load_commands(data)
    if LC_SYMTAB not in commands:
        fail('%s has no symbol table' % image.name)
    weak = weak_import_names(data, commands[LC_SYMTAB][0])
    total = patched = 0
    if LC_DYLD_CHAINED_FIXUPS in commands:
        kind = 'chained fixups'
        for header in commands[LC_DYLD_CHAINED_FIXUPS]:
            dataoff, datasize = struct.unpack_from('<II', data, header + 8)
            if dataoff + datasize > len(data):
                fail('the chained fixups run past the end of the image')
            count, changed = patch_chained_fixups(data, dataoff, weak)
            total, patched = total + count, patched + changed
            left = sum(1 for _, _, ordinal, is_weak, name in chained_imports(data, dataoff)
                       if (is_weak or name in weak) and not (ordinal == SELF and is_weak))
            if left:
                fail('%d weak imports of the chained table are still bound elsewhere' % left)
    elif LC_DYLD_INFO in commands or LC_DYLD_INFO_ONLY in commands:
        kind = 'dyld info'
        command = commands.get(LC_DYLD_INFO_ONLY, commands.get(LC_DYLD_INFO))[0]
        # (offset, size, lazy): a lazy stream separates its entries with DONE, the bind stream ends at it.
        streams = [(*struct.unpack_from('<II', data, command + 16), False),
                   (*struct.unpack_from('<II', data, command + 32), True)]
        for offset, size, lazy in streams:
            if not size:
                continue
            count, changed = rewrite_stream(data, offset, size, weak, lazy)
            total, patched = total + count, patched + changed
        for offset, size, lazy in streams:
            if not size:
                continue
            left = [name for name, ordinal, is_weak in stream_state(data[offset:offset + size], weak, lazy)
                    if is_weak and ordinal != SELF]
            if left:
                fail('the stream at +0x%x still binds %d weak imports elsewhere, starting with %s'
                     % (offset, len(left), left[0]))
    else:
        fail('%s carries neither chained fixups nor dyld info, so it binds nothing this tool can read'
             % image.name)
    if not patched:
        # Every weak import already points at the image itself; the file keeps the bytes it came with.
        print('PASS: %s: %d weak imports bound to the image itself, none to change (%s, %d bytes)'
              % (image.name, total, kind, len(original)))
        return
    image.write_bytes(data)
    print('PASS: %s: %d weak imports bound to the image itself, %d changed now (%s, %d bytes)'
          % (image.name, total, patched, kind, len(data)))


main()
