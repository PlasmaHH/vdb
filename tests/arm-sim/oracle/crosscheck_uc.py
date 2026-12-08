#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# crosscheck_uc.py — compare the two oracles, and run vdb against the
# unicorn trace.
#
#   crosscheck_uc.py <cpu>          # cpu = m0 | m3 | m4 | m7
#
# Part 1  oracle-vs-oracle: align trace-<cpu>.trc (qemu) and
#         trace-<cpu>.uc.trc (unicorn) by pc; compare every recorded
#         entering state (r0..r14 + N/Z/C/V; r13/sp skipped — the mps2
#         board's initial sp differs from unicorn's vector-table seed).
#         A TRAP line in the unicorn trace is an expected ISA-boundary
#         halt (v6-M meeting a Thumb-2 insn) and ends the alignment.
#
# Part 2  vdb-vs-unicorn: replay trace-<cpu>.uc.trc through the same
#         compare logic as compare_vdb.py, so a vdb fix can be verified
#         against BOTH oracles.
#
import os
import re
import sys
from collections import namedtuple

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.abspath(os.path.join(HERE, "..", ".."))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, TESTS)
sys.path.insert(0, ROOT)

import gdb  # mock  # noqa: E402
import vdb.config  # noqa: E402,F401
import vdb.util  # noqa: E402,F401
import vdb.color  # noqa: E402,F401
import vdb.asm  # noqa: E402
import vdb.arch  # noqa: E402

Line = namedtuple("Line", "pc regs flags")


def parse_trace( path, want_trap=False ):
    lines, trap = [], None
    for raw in open(path):
        raw = raw.rstrip("\n")
        if raw.startswith("#"):
            continue
        if raw.startswith("TRAP-"):
            if want_trap:
                trap = int(raw[5:13], 16)
            continue
        m = re.match(r"pc=([0-9a-f]{8})\s+(\S+)\s+(.*)$", raw)
        if not m:
            continue
        rest = m.group(3)
        fm = re.search(r"N=(\d) Z=(\d) C=(\d) V=(\d)\s*$", rest)
        fl = { "N": int(fm.group(1)), "Z": int(fm.group(2)),
               "C": int(fm.group(3)), "V": int(fm.group(4)) }
        regs = { r.lower() + i: (v & 0xFFFFFFFF if v < 0 else v)
                 for i, v, r in (
                     (i, int(x, 16), m)
                     for m, i, x in re.findall(
                         r"([rs])(\d+)=(-?[0-9a-f]{8})", rest)) }
        lines.append(Line(int(m.group(1), 16), regs, fl))
    return lines, trap


def main( cpu ):
    qf = os.path.join(HERE, "trace-%s.trc" % cpu)
    uf = os.path.join(HERE, "trace-%s.uc.trc" % cpu)
    if not os.path.exists(uf):
        print("no " + uf + " (run: python3 unicorn_trace.py " + cpu + ")")
        return 2

    # ---------- part 1: oracle vs oracle -----------------------------
    qt, _ = parse_trace(qf)
    ut, utrap = parse_trace(uf, want_trap=True)
    qmap = { l.pc: l for l in qt }
    mism = aligned = 0
    for ln in ut:
        ql = qmap.get(ln.pc)
        if ql is None:
            print("  ORACLE-MISMATCH unicorn-only pc=%08x" % ln.pc)
            mism += 1
            continue
        aligned += 1
        for k, v in ln.regs.items():
            # s-registers (VFP): qemu's mps2 boards decode the VFP insns but
            # the FPU datapath is INERT (vmov is a nop, s-regs stay 0) in
            # this qemu (11.1) — comparing s-regs against qemu is
            # meaningless. Unicorn is the VFP oracle; the qemu replay in
            # compare_vdb.py still works because it only needs the mnemonic.
            if k in ("pc", "r15", "r13") or k.startswith("s") or k not in ql.regs:
                continue
            if v != ql.regs[k]:
                print("  ORACLE-MISMATCH pc=%08x %s: qemu=%#x uc=%#x" % (
                    ln.pc, k, ql.regs[k], v))
                mism += 1
        for k, v in ln.flags.items():
            if v != ql.flags.get(k):
                print("  ORACLE-MISMATCH pc=%08x %s: qemu=%s uc=%s" % (
                    ln.pc, k, ql.flags.get(k), v))
                mism += 1
    qend = qt[-1].pc if qt else 0
    uend = ut[-1].pc if ut else 0
    common = [ln for ln in ut if ln.pc in qmap]
    if utrap is not None:
        # unicorn's model diverges here. M0: v6-M ISA boundary (expected);
        # M3/M4/M7: ARMv7 DSP `mul` not modeled. Accept only if the
        # unicorn prefix matched qemu exactly AND the trapped insn was
        # executed fine by qemu (documented from the qemu trace).
        ok = bool(common) and common[-1].pc == uend and utrap in qmap
        qins = "?"
        for raw in open(qf):
            if "pc=%08x" % utrap in raw:
                qins = raw.split()[1]
                break
        verdict = "uc-model-gap @%#x (%s) %s" % (
            utrap, qins,
            "prefix matched, insn runs on qemu" if ok else "CHECK")
    else:
        ok = (uend == qend)
        verdict = "end uc=%#x qemu=%#x %s" % (
            uend, qend, "ok" if ok else "CHECK")
    print("# oracle-vs-oracle %s: %d aligned, %d mismatch%s, %s" % (
        cpu, aligned, mism, "es" if mism != 1 else "", verdict))
    if not ok:
        mism += 1

    # ---------- part 2: vdb vs unicorn -------------------------------
    # same replay/compare logic as compare_vdb.py, pointed at the uc trace
    from compare_vdb import run_vdb, get_disasm  # noqa: E402
    elff = os.path.join(HERE, "corpus-%s.elf" % cpu)
    text = get_disasm(elff)
    # same data-area seed as compare_vdb.py (uc .mem is all-zero RAM)
    memf = uf + ".mem"
    gdb.Inferior.set_memory(
        0x20000040,
        open(memf, "rb").read() if os.path.exists(memf) else bytes(64))
    regs0 = dict(ut[0].regs)
    fl0 = 0
    for bit, k in ((31, "N"), (30, "Z"), (29, "C"), (28, "V")):
        if ut[0].flags.get(k):
            fl0 |= (1 << bit)
    try:
        lng = run_vdb(text, regs0, fl0)
    except Exception as e:
        import traceback; traceback.print_exc()
        print("vdb flow failed on uc trace: " + repr(e))
        return 2
    byaddr = {}
    for ins in lng.instructions:
        byaddr.setdefault(ins.address, ins)

    npass = nfail = nun = nno = 0
    for i, ln in enumerate(ut):
        if i + 1 >= len(ut):
            break
        cur, exp = ut[i], ut[i + 1]
        changed_regs = { r for r in exp.regs
                         if r in cur.regs and exp.regs[r] != cur.regs[r] }
        changed_fl = { k for k in exp.flags
                       if exp.flags[k] != cur.flags.get(k) }
        ins = byaddr.get(ln.pc)
        if ins is None:
            print("  uc %08x NO-VDB-INSN" % ln.pc)
            nno += 1
            continue
        out = ins.possible_out_register_sets[-1] \
            if ins.possible_out_register_sets else None
        oflg = ins.possible_out_flag_sets[-1] \
            if ins.possible_out_flag_sets else None
        problems = []
        skip_regs = { "pc", "r13", "r15", "sp" }
        if out is not None:
            for reg, rvo in out.values.items():
                val, origin = rvo[0], rvo[1]
                if reg in skip_regs:
                    continue
                if reg in changed_regs and val is not None \
                        and val != exp.regs[reg]:
                    problems.append("%s: vdb=%#x real=%#x" % (
                        reg, val, exp.regs[reg]))
        if oflg is not None:
            for k, v in oflg.flags.items():
                if v in (0, 1) and k in changed_fl and v != exp.flags[k]:
                    problems.append("%s: vdb=%s real=%s" % (k, v,
                                                            exp.flags[k]))
        if ins.unhandled:
            problems.append("UNHANDLED")
        if problems:
            hard = [p for p in problems if p != "UNHANDLED"]
            tag = "FAIL" if hard else "UNHANDLED"
            print("  uc %08x %s%s %s" % (
                ln.pc, ins.mnemonic,
                (" " + ins.args_string) if ins.args_string else "", tag))
            for p in problems:
                print("       - " + p)
            if hard:
                nfail += 1
            else:
                nun += 1
        else:
            npass += 1
    print("# vdb-vs-unicorn %s: %d PASS, %d FAIL, %d UNHANDLED, %d no-insn" % (
        cpu, npass, nfail, nun, nno))

    return 1 if (mism or nfail) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "m4"))

# vim: tabstop=4 shiftwidth=4 expandtab ft=python