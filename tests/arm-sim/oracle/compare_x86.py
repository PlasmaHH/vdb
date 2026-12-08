#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# compare_x86.py — cross-check vdb's x86 instruction simulation against
# the host-gdb oracle trace (trace-x86.trc, from x86_trace.sh).
#
# Same model as compare_vdb.py: the oracle records each instruction's
# ENTERING state; vdb's simulation predicts the OUT state. vdb's
# prediction of insn[i] is compared to the oracle ENTERING state of
# insn[i+1], with attribution (only regs/flags the oracle itself
# changed for THAT instruction are checked).
#
# x86 differences vs the ARM comparator:
#   - registers are rax..r15 + rip, flags are the 6 EFLAGS bits
#     CF/SF/ZF/AF/PF/OF (bits 0,2,4,5,6,11) — the sim's flag_set uses
#     exactly those names
#   - pc (rip) is NOT validated: the sim's pc model (ins.next /
#     len(ins.bytes)) is approximate; rbp/rsp are not validated either
#     (frame model: prologues/leave are out of scope for the sim)
#   - disasm comes from host objdump -d, formatted the way
#     vdb.parse_from_gdb expects
#
import sys
import os
import re
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.abspath(os.path.join(HERE, "..", ".."))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, TESTS)
sys.path.insert(0, ROOT)

import gdb  # mock
import vdb.config
import vdb.util
import vdb.color
import vdb.asm
import vdb.arch

# VDB_CAPSTONE=0/1 forces the capstone flag (default: leave the param default)
if os.environ.get("VDB_CAPSTONE") is not None:
    vdb.asm.use_capstone.value = os.environ["VDB_CAPSTONE"] != "0"

# x86 EFLAGS bit positions (standard): CF=0 PF=2 AF=4 ZF=6 SF=7 OF=11
FLAGBITS = [ ("CF", 0), ("PF", 2), ("AF", 4), ("ZF", 6), ("SF", 7), ("OF", 11) ]
REGS = [ "rax","rbx","rcx","rdx","rsi","rdi","rbp","rsp",
         "r8","r9","r10","r11","r12","r13","r14","r15" ]


def parse_trace( path ):
    lines = []
    for raw in open( path ):
        raw = raw.rstrip("\n")
        if raw.startswith("#") or raw.startswith("STEP-ERR"):
            continue
        m = re.match( r"pc=([0-9a-f]{8,16})\s+(\S+)\s+(.*)$", raw )
        if not m:
            continue
        pc = int(m.group(1), 16)
        rest = m.group(3)
        fl = {}
        for f, _ in FLAGBITS:
            fm = re.search( f"{f}=(\\d)(?:\\s|$)", rest )
            if fm:
                fl[f] = int(fm.group(1))
        regs = {}
        for i, v in re.findall( r"((?:r|st)\w+|rip|xmm\d+)=(-?[0-9a-f]+)", rest ):
            v = int(v, 16)
            # xmm is 128-bit, gpr 64-bit; the trace emits exactly that many
            # hex digits so no mask is needed for xmm
            if not i.startswith("xmm"):
                v &= 0xFFFFFFFFFFFFFFFF
            regs[i] = v
        lines.append( { "pc": pc, "regs": regs, "flags": fl } )
    return lines


def get_disasm( elf ):
    # objdump the whole corpus binary, one line per instruction, in the
    # EXACT "0xADDR <+off>:  bytes  mnem  args" layout vdb.parse_from_gdb
    # expects (the byte column matters — see tests/mock0.txt). Raw bytes
    # are read back from the ELF's .text, same as a gdb 'x/i' dump.
    out = subprocess.check_output(
        [ "objdump", "-d", "--no-show-raw-insn", "--disassembler-options=att",
          elf ] ).decode( errors="replace" )
    # raw .text bytes for the byte column.
    # NOTE: objcopy with NO output file overwrites the input in place —
    # must write to a tempfile or the ELF gets destroyed.
    import tempfile
    textb = b""
    with tempfile.NamedTemporaryFile() as tf:
        subprocess.check_call(
            [ "objcopy", "-O", "binary", "-j", ".text", elf, tf.name ])
        textb = open(tf.name, "rb").read()
    # Only .text instructions are valid: the byte column indexes into
    # textb, so the anchor must be .text's first instruction (objdump
    # also emits .init/.fini — anchoring there shifts every byte
    # column by the .init size and corrupts lengths).
    raw_lines = []
    in_text = False
    for ln in out.splitlines():
        if ln.startswith("Disassembly of section"):
            in_text = ln.endswith(".text:")
            continue
        m = re.match( r"\s+([0-9a-f]+):\t(.*)", ln )
        if not m or not in_text:
            continue
        addr = int(m.group(1), 16)
        toks = m.group(2).expandtabs().split()
        if not toks:
            continue
        # --no-show-raw-insn means toks[0] is always the mnemonic. Do NOT
        # heuristically skip "hex" tokens: mnemonics like add/and are
        # pure hex characters and would be swallowed.
        mnem = toks[0]
        args = " ".join( toks[1:] )
        if mnem in ( ".byte", ".word", ".quad", ".zero" ):
            continue
        # strip trailing symbol annotations: "je 40120d <corpus+0xbd>"
        args = re.sub( r"\s*<[^>]*>\s*$", "", args ).strip()
        if ";" in args:
            args = args.split(";", 1)[0].strip()
        # objdump emits branch targets as plain hex ("je 40121d"), but
        # vdb/asm/x86.py only recognises "0x..." jump targets.
        if re.fullmatch( r"[0-9a-f]+", args ):
            args = "0x" + args
        raw_lines.append( (addr, mnem, args) )
    tstart = raw_lines[0][0]
    tend = tstart + len(textb)
    body = []
    for i, (addr, mnem, args) in enumerate(raw_lines):
        nxt = raw_lines[i+1][0] if i + 1 < len(raw_lines) else tend
        off = addr - tstart
        if off < 0 or nxt - tstart > len(textb):
            continue
        raw = " ".join( "%02x" % b for b in textb[off:nxt - tstart] )
        body.append(
            "   0x{:08x} <+0>:    {:<24} {}   {}".format(
                addr, raw, mnem, args ).rstrip() )
    return "Dump of assembler code for function corpus:\n" + \
           "\n".join(body) + "\nEnd of assembler dump.\n"


class sim_frame:
    def __init__( self, flags = None ):
        self.flags = flags or 0
    def read_register( self, reg ):
        if reg in ( "eflags", "rflags" ):
            return self.flags
        return None
    def block( self ):
        return None
    def function( self ):
        return vdb.asm.fake_frame().function()
    def architecture( self ):
        return vdb.asm.fake_frame().architecture()


def run_vdb( text, regs0, fl0 ):
    vdb.arch.pointer_size = 64
    vdb.arch._active_arch_name = "i386:x86-64"
    gdb.Inferior.clear_memory()
    # seed mock memory from the corpus's .rodata (rip-relative movsd /
    # cvtss2sd read the sftab/sfdst tables) — vaddr 0x402000, 48 bytes
    ro = os.path.join(HERE, "trace-x86.trc.rodata")
    if os.path.exists(ro):
        gdb.Inferior.set_memory( 0x402000, open(ro, "rb").read() )
    else:
        gdb.Inferior.set_memory( 0x402000, bytes(48) )
    frame = sim_frame( fl0 )
    lng = vdb.asm.parse_from_gdb(
            "fake", fakedata = text, arch = "i386:x86-64",
            fakeframe = frame, cached = False, do_flow = False )
    for k, v in regs0.items():
        if k in ( "rip", "pc" ):
            continue
        lng.initial_registers.set( k, v, origin = "test" )
    vdb.asm.register_flow( lng, frame )
    return lng


def trim_to_listing( text, start_pc, end_pc ):
    # The flow engine simulates EVERY instruction in the listing before it
    # reaches the trace's entry point. With the whole .text that pre-runs the
    # caller function and everything compiled before/after the traced code,
    # corrupting rsp (the caller's "call" push) and other registers before
    # the first traced instruction. Restrict the listing to the traced range
    # [start_pc, end_pc] so the flow seeds directly at the entry state.
    keep = []
    for ln in text.splitlines():
        m = re.match( r"\s+0x([0-9a-f]+) ", ln )
        if m and ( int(m.group(1), 16) < start_pc
                   or int(m.group(1), 16) > end_pc ):
            continue
        keep.append(ln)
    return "\n".join(keep ) + "\n"


def main( ):
    trcf = os.path.join(HERE, "trace-x86.trc")
    elff = os.path.join(HERE, "corpus-x86.elf")
    if not os.path.exists(trcf):
        print("no trace: " + trcf + " (run ./x86_trace.sh)"); return 2
    trace = parse_trace( trcf )
    text = trim_to_listing( get_disasm( elff ), trace[0]['pc'], trace[-1]['pc'] )
    print("# oracle trace: {} instructions".format(len(trace)))
    regs0 = dict( trace[0]["regs"] )
    fl0 = 0
    for bit, k in FLAGBITS:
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
    for i, ln in enumerate( trace ):
        if i + 1 >= len(trace):
            break
        cur, exp = trace[i], trace[i + 1]
        changed_regs = set()
        for reg in exp["regs"]:
            if reg in cur["regs"] and exp["regs"][reg] != cur["regs"][reg]:
                changed_regs.add(reg)
        changed_fl = { k for k in exp["flags"]
                       if exp["flags"][k] != cur["flags"].get(k) }
        ins = byaddr.get( ln["pc"] )
        if ins is None:
            print("  {:08x} NO-VDB-INSN".format(ln["pc"]))
            nno += 1
            continue
        out = ins.possible_out_register_sets[-1] if ins.possible_out_register_sets else None
        oflg = ins.possible_out_flag_sets[-1] if ins.possible_out_flag_sets else None
        problems = []
        # rip: sim pc model is approximate; rbp/rsp: frame model out of
        # scope (prologue/leave not simulated). pop's destination is
        # loaded from stack memory, also not modeled by the sim.
        skip_regs = { "pc", "rip", "rbp", "rsp" }
        if ins.mnemonic == "pop" and ins.arguments:
            skip_regs.add( ins.arguments[0].register )
        if out is not None:
            for reg, rvo in out.values.items():
                val, origin = rvo[0], rvo[1]
                if reg in skip_regs:
                    continue
                # compare as unsigned at the register width: the sim may
                # emit signed values (e.g. neg -> -0x40), the trace is
                # unsigned; xmm is 128-bit, gprs 64-bit
                width = 128 if reg.startswith("xmm") else 64
                m = (1 << width) - 1
                if reg in changed_regs and val is not None \
                        and (val & m) != exp["regs"][reg]:
                    problems.append("{}: vdb={:#x} real={:#x}".format(
                        reg, val & m, exp["regs"][reg]))
        if oflg is not None:
            for k, v in oflg.flags.items():
                if v in (0, 1) and k in changed_fl and v != exp["flags"][k]:
                    problems.append("{}: vdb={} real={}".format(
                        k, v, exp["flags"][k]))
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