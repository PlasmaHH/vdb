#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# static_sweep.py — one-shot static coverage/mismatch probe over a real ARM
# ELF. NO execution, NO oracle, NO real register state. It disassembles the
# binary (objdump -Mforce-thumb, same flags the oracle comparator uses), feeds
# the text through vdb's real parse path with capstone ON (do_flow=False), and
# reports:
#
#   * per-base-mnemonic instruction counts (what real code actually uses)
#   * UNHANDLED mnemonics (vdb has no vt_flow_ for them), with counts
#   * capstone <-> text-parse cross-check events (the "capstone:" log lines
#     emitted by _apply_capstone): byte-size, mnemonic, and operand-count
#     mismatches, i.e. exactly where the new capstone integration falls back
#     to the legacy text parser.
#
# Usage:
#   static_sweep.py <elf> [archname=armv7] [top=25]
#
# Output is a single human-readable report on stdout. Disposable tooling:
# meant to be pointed at build artifacts under ~/git to triage what to add to
# the executed corpus. It does not modify the ELF or write anything besides
# the (suppressed) vdb.log.

import sys
import os
import re
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.abspath(os.path.join(HERE, "..", ".."))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, HERE)      # for compare_vdb helpers
sys.path.insert(0, TESTS)     # mock gdb
sys.path.insert(0, ROOT)      # repo root

import gdb  # mock
import vdb.config
import vdb.util
import vdb.color
import vdb.asm
import vdb.arch
import vdb  # to patch vdb.log for cross-check capture

import compare_vdb


def resolve_dispatch( mnem, flow_vtable ):
    """Replicate register_flow's vt_flow_ resolution for one mnemonic.
    Returns (handled: bool, synthesized_from: str|None)."""
    if mnem in flow_vtable:
        return (True, None)
    if mnem in getattr(vdb.asm, "unhandled_mnemonics", set()):
        return (False, None)
    best = None
    for key in flow_vtable:
        if mnem.startswith(key):
            if best is None or len(key) > len(best):
                best = key
    return (best is not None, best)


def main( ):
    if len(sys.argv) < 2:
        print("usage: static_sweep.py <elf> [archname] [top]")
        return 2
    elf = sys.argv[1]
    archname = sys.argv[2] if len(sys.argv) > 2 else "armv7"
    top = int(sys.argv[3]) if len(sys.argv) > 3 else 25

    if not os.path.exists(elf):
        print("no such file: " + elf)
        return 2

    # 1. disassemble (objdump -Mforce-thumb, same as the oracle) -> vdb text
    text = compare_vdb.get_disasm(elf)

    # 2. set up arch + flow table (do_flow=False so the sim never runs)
    vdb.arch.pointer_size = 32
    vdb.arch._active_arch_name = archname
    vdb.asm.configure_arch(archname)
    vdb.asm.gen_vtable()
    flow_vtable = vdb.asm.flow_vtable

    # 3. capture the "capstone:" cross-check lines emitted during parse.
    #    arm.py calls vdb.log at call time, so patching vdb.log is picked up.
    cross = Counter()          # category -> count
    cross_examples = defaultdict(list)
    def caplog( msg, *a, **k ):
        m = str(msg)
        if "capstone:" in m:
            # categorize by the first differing word
            for tag, key in (
                ("size", "text bytes"),
                ("mnemonic", "text mnemonic"),
                ("operands", "operands"),
                ("register", "text register"),
                ("immediate", "text immediate"),
                ("overwrite", "operand overwrite"),
            ):
                if key in m:
                    cross[tag] += 1
                    if len(cross_examples[tag]) < 3:
                        cross_examples[tag].append(m)
                    break
    vdb.log = caplog
    try:
        frame = compare_vdb.sim_frame(0)
        lng = vdb.asm.parse_from_gdb(
            "fake", fakedata=text, arch=archname,
            fakeframe=frame, cached=False, do_flow=False )
    finally:
        pass

    insns = lng.instructions
    mn_count = Counter()
    unhandled = Counter()
    synth = Counter()
    cs_matched = 0
    for ins in insns:
        base = ins.base_mnemonic if ins.base_mnemonic else ins.mnemonic
        mn_count[base] += 1
        if getattr(ins, "cs", None) is not None:
            cs_matched += 1
        handled, syn = resolve_dispatch(ins.mnemonic, flow_vtable)
        if not handled:
            unhandled[base] += 1
        elif syn is not None:
            synth[f"{ins.mnemonic} -> {syn}"] += 1

    n = len(insns)
    print(f"### {os.path.basename(elf)}  [{archname}]")
    print(f"instructions: {n}   capstone-decoded: {cs_matched} "
          f"({(100*cs_matched//n) if n else 0}%)")
    print(f"\n-- top {top} base-mnemonics --")
    for m, c in mn_count.most_common(top):
        un = "  [UNHANDLED]" if m in unhandled else ""
        print(f"  {c:8d}  {m}{un}")

    if unhandled:
        tot = sum(unhandled.values())
        print(f"\n-- UNHANDLED mnemonics ({len(unhandled)} kinds, {tot} insns) --")
        for m, c in unhandled.most_common(40):
            print(f"  {c:8d}  {m}")

    if synth:
        print(f"\n-- synthesized (suffix->base) dispatch, top 15 --")
        for m, c in synth.most_common(15):
            print(f"  {c:8d}  {m}")

    if cross:
        print(f"\n-- capstone <-> text cross-check events --")
        for tag, c in cross.most_common():
            print(f"  {c:8d}  {tag}")
            for ex in cross_examples[tag]:
                print(f"           {ex}")
    else:
        print(f"\n-- capstone <-> text cross-check: none (full agreement) --")
    print()
    return 0


if __name__ == "__main__":
    sys.exit( main() )

# vim: tabstop=4 shiftwidth=4 expandtab ft=python
