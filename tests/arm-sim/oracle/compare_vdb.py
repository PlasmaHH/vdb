#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# compare_vdb.py — cross-check vdb's ARM instruction simulation against the
# qemu oracle trace.
#
# The oracle records each instruction's ENTERING state (regs + N/Z/C/V).
# vdb's simulation predicts the OUT state. So the vdb prediction of insn[i]
# is compared to the oracle ENTERING state of insn[i+1]. vdb is seeded with
# the oracle's FIRST entering state.
#
import sys
import os
import subprocess
import re

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.abspath(os.path.join(HERE, "..", ".."))       # tests/
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))  # repo root
sys.path.insert(0, TESTS)      # mock gdb
sys.path.insert(0, ROOT)        # repo root

import gdb  # mock
import vdb.config
import vdb.util
import vdb.color
import vdb.asm
import vdb.arch

# VDB_CAPSTONE=0/1 forces the capstone flag (default: leave the param default)
if os.environ.get("VDB_CAPSTONE") is not None:
    vdb.asm.use_capstone.value = os.environ["VDB_CAPSTONE"] != "0"


def parse_trace( path ):
    lines = []
    for raw in open( path ):
        raw = raw.rstrip("\n")
        if raw.startswith("#") or raw.startswith("STEP-ERR"):
            continue
        m = re.match( r"pc=([0-9a-f]{8})\s+(\S+)\s+(.*)$", raw )
        if not m:
            continue
        pc = int(m.group(1), 16)
        rest = m.group(3)
        fm = re.search( r"N=(\d) Z=(\d) C=(\d) V=(\d)\s*$", rest )
        fl = { "N": int(fm.group(1)), "Z": int(fm.group(2)),
               "C": int(fm.group(3)), "V": int(fm.group(4)) }
        # both r<N> and s<N> (VFP) registers, e.g. "s3=41200000"
        rm = re.findall( r"([rs])(\d+)=(-?[0-9a-f]{8})", rest )
        regs = {}
        for r, i, v in rm:
            v = int(v, 16)
            regs[r.lower() + i] = v & 0xFFFFFFFF if v < 0 else v
        lines.append( { "pc": pc, "regs": regs, "flags": fl } )
    return lines


def get_disasm( elf ):
    # objdump the whole image, one line per instruction, in the exact
    # "0xADDR <+off>:  bytes  mnem  args" layout vdb.parse_from_gdb expects.
    out = subprocess.check_output(
        [ "arm-none-eabi-objdump", "-d", "-Mforce-thumb", elf ]
    ).decode( errors="replace" )
    body = []
    for ln in out.splitlines():
        m = re.match( r"\s+([0-9a-f]+):\t(.*)", ln )
        if not m:
            continue
        addr = int(m.group(1), 16)
        # split on the raw tabs BEFORE any expandtabs (vector table:
        #   "0:\t20000000 \t.word\t0x20000000")
        raw = m.group(2).split("\t")
        if len(raw) > 1 and raw[1].strip() == ".word":
            continue
        toks = m.group(2).expandtabs().split("\t")
        if not toks or not toks[0].strip():
            continue
        bytestok = toks[0].split()
        mnem = toks[1].strip() if len(toks) > 1 else ""
        args = toks[2].strip() if len(toks) > 2 else ""
        body.append(
            "   0x{:08x} <+0>:    {:<24} {}   {}".format(
                addr, " ".join(bytestok), mnem, args ).rstrip() )
    return "Dump of assembler code for function oracle:\n" + "\n".join(body) + \
           "\nEnd of assembler dump.\n"


class sim_frame:
    def __init__( self, flags = None ):
        self.flags = flags or 0
    def read_register( self, reg ):
        if reg in ( "fpscr", "xpsr", "xPSR", "apsr" ):
            return self.flags
        return None
    def block( self ):
        return None
    def function( self ):
        return vdb.asm.fake_frame().function()
    def architecture( self ):
        return vdb.asm.fake_frame().architecture()


def run_vdb( text, regs0, fl0 ):
    vdb.arch.pointer_size = 32
    vdb.arch._active_arch_name = "armv7"
    gdb.Inferior.clear_memory()
    frame = sim_frame( fl0 )
    lng = vdb.asm.parse_from_gdb(
            "fake", fakedata = text, arch = "armv7",
            fakeframe = frame, cached = False, do_flow = False )
    for k, v in regs0.items():
        if k == "pc":
            continue
        lng.initial_registers.set( k, v, origin = "test" )
    vdb.asm.register_flow( lng, frame )
    return lng


def main( ):
    cpu = sys.argv[1] if len(sys.argv) > 1 else "m4"
    trcf = os.path.join(HERE, "trace-{}.trc".format(cpu))
    elff = os.path.join(HERE, "corpus-{}.elf".format(cpu))
    if not os.path.exists(trcf):
        print("no trace: " + trcf); return 2
    trace = parse_trace( trcf )
    print("# oracle trace: {} instructions".format(len(trace)))
    text = get_disasm( elff )
    # seed mock memory from the oracle's dumped data area (0x20000040..0x80)
    memf = trcf + ".mem"
    if os.path.exists(memf):
        gdb.Inferior.set_memory( 0x20000040, open(memf, "rb").read() )
    else:
        gdb.Inferior.set_memory( 0x20000040, bytes(range(64)) )

    regs0 = dict( trace[0]["regs"] )
    fl0 = 0
    for bit, k in ((31, "N"), (30, "Z"), (29, "C"), (28, "V")):
        if trace[0]["flags"].get(k):
            fl0 |= (1 << bit)
    try:
        lng = run_vdb( text, regs0, fl0 )
    except Exception as e:
        import traceback; traceback.print_exc()
        print("vdb flow failed: " + repr(e)); return 2

    byaddr = {}
    for ins in lng.instructions:
        byaddr.setdefault( ins.address, ins )

    npass = nfail = nno = nun = 0
    # attribution: an instruction is only blamed for registers/flags that the
    # oracle itself changed for THAT instruction (entering state i+1 vs i).
    # That keeps one early bug (e.g. bad movt) from being attributed to every
    # later instruction that merely carries the bad value.
    for i, ln in enumerate( trace ):
        if i + 1 >= len(trace):
            break
        cur, exp = trace[i], trace[i + 1]
        changed_regs = set()
        for reg in exp["regs"]:
            if reg in cur["regs"] and exp["regs"][reg] != cur["regs"][reg]:
                changed_regs.add(reg)
        changed_fl = { k for k in exp["flags"] if exp["flags"][k] != cur["flags"].get(k) }
        ins = byaddr.get( ln["pc"] )
        if ins is None:
            print("  {:08x} NO-VDB-INSN".format(ln["pc"]))
            nno += 1
            continue
        out = ins.possible_out_register_sets[-1] if ins.possible_out_register_sets else None
        oflg = ins.possible_out_flag_sets[-1] if ins.possible_out_flag_sets else None
        problems = []
        # pc (r15) and sp (r13) are not validated here: vdb's flow tracks pc
        # with its own alignment model and does not simulate sp for str/ldr
        # writebacks in this version — comparing them would flag engine-level
        # gaps for every instruction, drowning the real data-path results.
        skip_regs = { "pc", "r13", "r15", "sp" }
        if out is not None:
            for reg, rvo in out.values.items():
                val, origin = rvo[0], rvo[1]
                if reg in skip_regs:
                    continue
                if reg in changed_regs and val is not None and val != exp["regs"][reg]:
                    problems.append("{}: vdb={:#x} real={:#x}".format(
                        reg, val, exp["regs"][reg]))
        if oflg is not None:
            for k, v in oflg.flags.items():
                # vdb uses 2 for "unknown/possibly changed" — not a definite
                # prediction, so not a failure
                if v in (0, 1) and k in changed_fl and v != exp["flags"][k]:
                    problems.append("{}: vdb={} real={}".format(k, v, exp["flags"][k]))
        if ins.unhandled:
            problems.append("UNHANDLED")
        hard = [ p for p in problems if p != "UNHANDLED" ]
        if problems:
            tag = "FAIL" if hard else "UNHANDLED"
            print("  {:08x} {}{} {}".format(
                ln["pc"], ins.mnemonic,
                (" " + ins.args_string) if ins.args_string else "", tag))
            for p in problems:
                print("       - " + p)
            if hard:
                nfail += 1
            else:
                nun += 1
        else:
            npass += 1
    print("# {} PASS, {} FAIL, {} UNHANDLED, {} no-vdb-instruction".format(
        npass, nfail, nun, nno))
    return 1 if nfail else 0


if __name__ == "__main__":
    sys.exit( main() )

# vim: tabstop=4 shiftwidth=4 expandtab ft=python
