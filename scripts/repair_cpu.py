"""Runs ON the Colab VM: repairs wrong maths in the Android emulator's software CPU.

The emulator is built on QEMU 2.12. There, phaddw/phaddd/phaddsw and phsubw/phsubd/phsubsw give a wrong upper half when
both operands are the same register: the routine overwrites its first input before it has read the second. Flutter's
engine uses that form when it checks PNG data, so images fail to load. QEMU fixed phadd* in 2020 and phsub* in 2022.
This replaces those 12 small routines in the copy on the VM. Safe to repeat. vm.sh tests the result in Android.

Usage: repair_cpu.py <qemu-system-x86_64-headless>
"""

import os
import re
import struct
import sys

OPERATIONS = {"phaddw": 1, "phaddd": 2, "phaddsw": 3, "phsubw": 5, "phsubd": 6, "phsubsw": 7}
RET = b"\xc3"


def new_code(name, kind):
    """rsi points to the first input, which is also the output, and rdx to the second input."""
    operation = b"\x66\x0f\x38" + bytes([OPERATIONS[name]])
    if kind == "xmm":  # movdqu (rsi),xmm0; movdqu (rdx),xmm1; <operation> xmm1,xmm0; movdqu xmm0,(rsi)
        return b"\xf3\x0f\x6f\x06\xf3\x0f\x6f\x0a" + operation + b"\xc1\xf3\x0f\x7f\x06" + RET
    # These two have room for 14 bytes only. Second input to eax first, then the first input in place.
    if name == "phaddd":  # mov 4(rdx),eax; add (rdx),eax; mov 4(rsi),ecx; add ecx,(rsi); mov eax,4(rsi)
        return b"\x8b\x42\x04\x03\x02\x8b\x4e\x04\x01\x0e\x89\x46\x04" + RET
    if name == "phsubd":  # mov (rdx),eax; sub 4(rdx),eax; mov 4(rsi),ecx; sub ecx,(rsi); mov eax,4(rsi)
        return b"\x8b\x02\x2b\x42\x04\x8b\x4e\x04\x29\x0e\x89\x46\x04" + RET
    # movq (rsi),xmm0; movhps (rdx),xmm0; <operation> xmm0,xmm0; movq xmm0,(rsi)
    return b"\xf3\x0f\x7e\x06\x66\x0f\x16\x02" + operation + b"\xc0\x66\x0f\xd6\x06" + RET


def repair(data):
    def read(fmt, at):
        return struct.unpack_from("<" + fmt, data, at)

    def to_offset(address):
        return next(address - s[3] + s[2] for s in segments if s[3] <= address < s[3] + s[5])

    def to_address(offset):
        return next(offset - s[2] + s[3] for s in segments if s[2] <= offset < s[2] + s[5])

    headers = (read("IIQQQQQQ", read("Q", 0x20)[0] + 56 * i) for i in range(read("H", 0x38)[0]))
    segments = [h for h in headers if h[0] == 1]  # PT_LOAD
    sections = [read("IIQQQQIIQQ", read("Q", 0x28)[0] + 64 * i) for i in range(read("H", 0x3C)[0])]
    pointers = {}
    for section in sections:
        if section[1] == 4:  # SHT_RELA
            for at in range(section[4], section[4] + section[5], 24):
                where, kind, target = read("QQq", at)
                if kind == 8:  # R_X86_64_RELATIVE
                    pointers[where] = target
    pointer_to = {target: where for where, target in pointers.items()}

    # QEMU has a table of these routines, {function, name, ...}, so each one can be found through its name.
    for name in OPERATIONS:
        for kind in ("xmm", "mmx"):
            label = f"{name}_{kind}"
            texts = [m.start() + 1 for m in re.finditer(b"\0" + label.encode() + b"\0", data)]
            entries = [pointer_to[to_address(t)] for t in texts if to_address(t) in pointer_to]
            if len(entries) != 1:
                sys.exit(f"{label} not found: this emulator is built differently")
            at, code = to_offset(pointers[entries[0] - 8]), new_code(name, kind)
            if data[at:at + len(code)] == code:
                continue
            if data.find(RET, at) + 1 - at < len(code):
                sys.exit(f"{label} is too short to replace")
            data[at:at + len(code)] = code


def main():
    path = sys.argv[1]
    with open(path, "rb") as file:
        data = bytearray(file.read())
    before = bytes(data)
    repair(data)
    if data != before:  # a new file, because a running emulator keeps the old one open
        with open(path + ".new", "wb") as file:
            file.write(data)
        os.chmod(path + ".new", 0o755)
        os.replace(path + ".new", path)


main()
