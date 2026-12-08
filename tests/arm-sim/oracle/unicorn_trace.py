#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# unicorn_trace.py — second oracle: runs corpus-<cpu>.bin on unicorn's
# Cortex-M model and writes trace-<cpu>.uc.trc in the SAME format as
# qemu_trace.sh (entering state per instruction: r0..r15 + N/Z/C/V).
#
#   unicorn_trace.py <cpu>            # cpu = m0 | m3 | m4 | m7
#
# Faithful equivalent of the qemu board run:
#   - code: the very same corpus-<cpu>.bin (built by run_oracle.sh) at flash 0
#   - start: pc = vector table [4] & ~1, sp = vector table [0], lr = 0xFFFFFFFF
#   - ram:   0x20000000..0x20001000 mapped (qemu board RAM starts 0)
#
# DESIGN NOTE: one emu_start() for the whole program, a UC_HOOK_CODE
# records each instruction's ENTERING state and stops at _stop. Do NOT
# call emu_start per instruction: the engine re-derives the state from
# the start address's parity on EVERY call, so an even start after a
# bl/bx return traps with INSNS_INVALID even though the core is in
# Thumb state. (Hook callback state = entering state of that insn,
# verified: hook at pc N shows the result of insn N-1, not N.)
#
# MODEL GAPS: none observed against this corpus — unicorn's M0/M3/M4/M7
# models agree with qemu instruction-for-instruction (see
# crosscheck_uc.py). M0 does NOT trap on Thumb-2: the M0 corpus body is
# a Thumb-1-only subset, so both oracles run it identically.
#
# KEY GOTCHAS of the installed unicorn 2.1.4 wheel:
#   - emu_start's start address MUST BE ODD to enter Thumb state.
#   - register enums DIFFER from the classic unicorn 2.0 docs
#     (R0=66, PC=11, SP/R13=12, CPSR=3) — always import from
#     unicorn.arm_const, never hardcode classic values.
#   - Uc.mem_write wants bytes, not bytearray.
#
import os
import re
import sys
import struct
import subprocess

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE
from unicorn.unicorn import UcError
from unicorn import arm_const

HERE = os.path.dirname(os.path.abspath(__file__))

MODELS = {
    "m0": arm_const.UC_CPU_ARM_CORTEX_M0,
    "m3": arm_const.UC_CPU_ARM_CORTEX_M3,
    "m4": arm_const.UC_CPU_ARM_CORTEX_M4,
    "m7": arm_const.UC_CPU_ARM_CORTEX_M7,
}
CPUNAMES = { "m0": "cortex-m0", "m3": "cortex-m3",
             "m4": "cortex-m4", "m7": "cortex-m7" }

FLASH = 0x0
RAM = 0x20000000
CAP = 400


def main( cpu ):
    if cpu not in MODELS:
        print("usage: unicorn_trace.py m0|m3|m4|m7"); return 2
    elf = os.path.join(HERE, "corpus-%s.elf" % cpu)
    binf = os.path.join(HERE, "corpus-%s.bin" % cpu)
    trc = os.path.join(HERE, "trace-%s.uc.trc" % cpu)
    if not os.path.exists(binf):
        print("no " + binf + " (run run_oracle.sh first)"); return 2

    code = open(binf, "rb").read()
    out = subprocess.check_output(
        [ "arm-none-eabi-nm", elf ]).decode()
    stop = int([ l for l in out.splitlines()
                 if re.search(r"\b_stop$", l) ][0].split()[0], 16)

    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB, cpu=MODELS[cpu])
    uc.mem_map(FLASH, 0x1000)
    uc.mem_write(FLASH, code)
    uc.mem_map(RAM, 0x2000)

    vsp = struct.unpack( "<I", code[0:4] )[0]
    vreset = struct.unpack( "<I", code[4:8] )[0]
    start = vreset & ~1
    uc.reg_write(arm_const.UC_ARM_REG_SP, vsp)
    uc.reg_write(arm_const.UC_ARM_REG_LR, 0xFFFFFFFF)

    out_f = open(trc, "w")
    out_f.write("# cpu=%s oracle=unicorn stop=%#x\n" % (
        CPUNAMES[cpu], stop))
    # same .mem file as qemu_trace.sh: 0x20000040..0x80 initial contents.
    # must match the VFP data area seeded by qemu_trace.sh (f32 4.0, 5.5, -2.0)
    # so both oracles read the same values from the vldr corpus lines.
    mem = bytearray(64)
    struct.pack_into("<III", mem, 0, 0x40800000, 0x40b00000, 0xc0000000)
    uc.mem_write(RAM + 0x40, bytes(mem))
    open(trc + ".mem", "wb").write(bytes(mem))

    n = 0
    trap = None
    try:
        def code_hook( u, addr, size, ud ):
            nonlocal n
            if addr == stop and n > 0:
                u.emu_stop()
                return
            if n >= CAP:
                u.emu_stop()
                return
            cpsr = u.reg_read(arm_const.UC_ARM_REG_CPSR)
            regs = " ".join(
                "r%d=%08x" % (i, u.reg_read(getattr(
                    arm_const, "UC_ARM_REG_R%d" % i)))
                for i in range(16))
            sregs = []
            for i in range(16):
                try:
                    sregs.append("s%d=%08x" % (
                        i, u.reg_read(getattr(
                            arm_const, "UC_ARM_REG_S%d" % i))))
                except Exception:
                    break  # model has no VFP registers
            if sregs:
                regs += " " + " ".join(sregs)
            fl = "N=%d Z=%d C=%d V=%d" % ((cpsr >> 31) & 1,
                                          (cpsr >> 30) & 1,
                                          (cpsr >> 29) & 1,
                                          (cpsr >> 28) & 1)
            out_f.write("pc=%08x  %-30s %s  %s\n" % (
                addr, " ".join(
                    "%02x" % b for b in code[addr:addr + size]),
                regs, fl))
            n += 1
        uc.hook_add(UC_HOOK_CODE, code_hook)
        uc.emu_start(start | 1, stop + 0x100)
    except UcError as e:
        trap = "TRAP-%08x: %s" % (
            uc.reg_read(arm_const.UC_ARM_REG_PC), e)
    if trap:
        out_f.write(trap + "\n")
    out_f.close()
    print("unicorn %s: %d instructions%s -> %s" % (
        cpu, n, (" " + trap) if trap else "", os.path.basename(trc)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "m4"))

# vim: tabstop=4 shiftwidth=4 expandtab ft=python