#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# In-process ARM flow-simulation capture/comparison tool.
#
# Feeds gdb-style disassembly dumps (see cases.py) through vdb.asm's ARM parser +
# register_flow() simulation using the mock gdb, and prints one line per
# instruction with the deduced post-instruction state:
#
#   <addr> <mnemonic> <args> | iclass=<class> unhandled=<bool> ret=<bool> call=<bool>
#       cond_jump=<bool> tgt=[..] | out r0=0x5 ... | flags N=0 Z=0 ... | extra=[...]
#
# Usage:
#   run_flow.py            # run all cases, print to stdout
#   run_flow.py --update   # write goldens to golden/
#   run_flow.py --check    # compare against golden/, exit non-zero on mismatch
#
# The goldens capture the CURRENT (partially buggy) simulation behavior as of
# 2026-11-23. They exist so that later fixes show up as explicit diffs and so
# that unrelated changes don't silently alter the simulation.
#
import sys
import os
import argparse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))      # mock gdb
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")) # repo root

import gdb  # the mock, for Inferior.set_memory

import vdb.config
import vdb.util
import vdb.color
import vdb.asm
import vdb.arch
import cases


class fake_reg:
    def __init__( self, name ):
        self.name = name

class sim_frame:
    # minimal fake gdb frame: no live registers (unless configured), no debug info
    def __init__( self, flags = None, live_regs = None ):
        self.flags = flags or 0
        self.reg_values = {}
        self.live_regs = live_regs or []

    def read_register( self, reg ):
        # current_registers() passes register objects (reg.name is the name);
        # current_flags() passes bare names. Real gdb raises on a register the
        # target does not have (e.g. "fpscr" on a Cortex-M), which the flow's
        # fallback chain relies on — so do the same here.
        name = reg.name if hasattr( reg, "name" ) else reg
        if name in self.reg_values:
            return self.reg_values[name]
        # APSR bits: only the APSR family exists on a Cortex-M target; the
        # others (fpscr/...) must raise like real gdb so arm.current_flags()
        # falls back to "apsr" instead of reading garbage with the FPSR layout
        if name in ( "fpscr", "ipsr", "epsr", "cpsr", "primask" ):
            raise gdb.error(f"no such register: {name}")
        if name in ( "xpsr", "xPSR", "apsr" ):
            return self.flags
        return None

    def block( self ):
        return None

    def function( self ):
        return vdb.asm.fake_frame().function()

    def architecture( self ):
        if self.live_regs:
            class arch:
                def registers( self, _r = self.live_regs ):
                    return [ fake_reg( n ) for n in _r ]
            return arch()
        return vdb.asm.fake_frame().architecture()


def run_case( case ):
    vdb.arch.pointer_size = case.get("pointer_size", 32)
    vdb.arch._active_arch_name = case.get("arch", "armv7")

    gdb.Inferior.clear_memory()
    for addr,data in case.get("memory",{}).items():
        gdb.Inferior.set_memory( addr, data )

    text = case["text"]
    frame = sim_frame( case.get("flags"), case.get("live_regs") )

    lng = vdb.asm.parse_from_gdb(
            "fake",
            fakedata = text,
            arch = case.get("arch", "armv7"),
            fakeframe = frame,
            cached = False,
            do_flow = False )

    for r,v in case.get("regs",{}).items():
        lng.initial_registers.set( r, v, origin="test" )

    vdb.asm.register_flow( lng, frame )

    # Optional second pass: the marker moved (case["reseed"] = pc) and the
    # flow re-seeds from the case's "live" real registers there
    # (case["live_regs"] names them, case["reseed_regs"] their values).
    # Values the flow re-deduces before the marker from the old seed are
    # marked stale (vdb-asm-stale-mark) and rendered as "r0*=...".
    if case.get("reseed") is not None:
        frame.reg_values = dict(case.get("reseed_regs", {}))
        vdb.asm.register_flow( lng, frame, reseed_from = case["reseed"] )

    lines = []
    for ins in lng.instructions:
        out  = ins.possible_out_register_sets[-1] if ins.possible_out_register_sets else None
        oflg = ins.possible_out_flag_sets[-1] if ins.possible_out_flag_sets else None

        regs = {}
        if out is not None:
            for k,rvo in sorted(out.values.items()):
                v,o = rvo[0],rvo[1]
                if k == "pc":
                    continue
                regs[k] = ( v, len(rvo) > 2 and rvo[2] )
        flags = {}
        if oflg is not None:
            for k,v in sorted(oflg.flags.items()):
                flags[k] = v

        tgt = ",".join( "{:#0x}".format(t) for t in sorted(ins.targets) )
        extras = [ s[0][0] for s in ins.static_extra ]
        exstr = " | extra={}".format(extras) if extras else ""
        iclass = ins.iclass if ins.iclass is not None else "default"
        line = "{:010x} {:12} {:28} | iclass={:8} unhandled={} ret={} call={} cond_jump={} tgt=[{}]".format(
                ins.address, ins.mnemonic, ins.args_string,
                iclass, int(ins.unhandled), int(ins.return_), int(ins.call),
                int(ins.conditional_jump), tgt )
        line += " | out " + " ".join( "{}{}={:#0x}".format(k,"*" if st else "",v) for k,(v,st) in regs.items() )
        line += " | flags " + " ".join( "{}={}".format(k,v) for k,v in flags.items() )
        line += exstr
        lines.append( line )
    return lines


def main( ):
    ap = argparse.ArgumentParser()
    ap.add_argument("--update", action="store_true", help="write goldens")
    ap.add_argument("--check", action="store_true", help="compare against goldens")
    ap.add_argument("--case", type=str, default=None, help="only run cases matching this substring")
    args = ap.parse_args()

    gdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "golden")
    failed = []
    for case in cases.cases:
        if args.case is not None and args.case not in case["name"]:
            continue
        name = case["name"].replace(" ", "_")
        lines = run_case( case )
        text = "\n".join( lines ) + "\n"
        if args.update:
            os.makedirs(gdir, exist_ok=True)
            with open(os.path.join(gdir,f"{name}.flow"),"w") as f:
                f.write(text)
        elif args.check:
            gf = os.path.join(gdir,f"{name}.flow")
            if not os.path.exists(gf):
                failed.append(name)
                print("missing golden for " + name)
                continue
            ref = open(gf).read()
            if ref != text:
                failed.append(name)
                print("=== {} MISMATCH ===".format(name))
                import difflib
                for d in difflib.unified_diff( ref.splitlines(), text.splitlines(), "golden", "actual", lineterm="" ):
                    print(d)
        else:
            print("# case: " + case["name"])
            print(text, end="")

    if args.check:
        if failed:
            print("FAILED: {} case(s): {}".format(len(failed), ", ".join(failed)))
            return 1
        print("all cases match goldens")
        return 0
    return 0

if __name__ == "__main__":
    sys.exit( main() )

# vim: tabstop=4 shiftwidth=4 expandtab ft=python
