#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# ARM instruction corpus for run_flow.py.
#
# Each case is a dict:
#   name          : case name (becomes the golden file name)
#   arch          : gdb arch name passed to configure_arch (default armv7)
#   pointer_size  : bits (default 32)
#   regs          : initial register values (seeded into the flow as "test")
#   flags         : APSR value returned by fake frame read_register for flag regs
#   memory        : { addr : bytes } seeded into the mock inferior memory
#   text          : gdb disassemble/r style dump (thumb2, byte pairs per token)
#
# The dumps are written in the same format gdb 16 produces for `disassemble/r`
# on a thumb2 target (see tests/mock10.txt).
#
# NOTE on the byte column: vdb's ARM simulation is driven by the MNEMONIC + ARG
# text, not the bytes. The byte tokens only need to be well-formed 2- or
# 4-hex-digit tokens so the parser's bytere/bytere2 regexes collect them as
# "instruction bytes"; the arm PC read-ahead uses address alignment, and jump
# targets come from the args, so the byte VALUES do not affect the flow math.
# The bytes below are therefore plausible hex placeholders, NOT guaranteed-valid
# ARM encodings. Real, byte-exact encodings are validated separately in the
# unicorn oracle (oracle/), which uses real arm-none-eabi-gcc binaries.
#
def L( addr, off, byts, mnem, args = "" ):
    b = " ".join(byts)
    if args:
        return "   0x{:08x} <+{}>:    {:<24} {}   {}\n".format(addr, off, b, mnem, args)
    return "   0x{:08x} <+{}>:    {:<24} {}\n".format(addr, off, b, mnem)


def dump( header, lines ):
    return "Dump of assembler code for function {}:\n".format(header) + lines + "End of assembler dump.\n"


cases = [
    {
        # basic arithmetic: adds/subs with 2 and 3 args, cmp, movs reg/imm
        "name" : "arithmetic",
        "regs" : { "r0" : 0x100, "r1" : 0x40 },
        "text" : dump( "test_arith",
            L(0x10000, 0,  ["0822"], "adds", "r0, r1, #8" ) +
            L(0x10002, 2,  ["1c22"], "adds", "r0, #0x1c" ) +
            L(0x10004, 4,  ["0040"], "subs", "r0, r0, r1" ) +
            L(0x10006, 6,  ["0042"], "subs", "r1, r0, r1" ) +
            L(0x10008, 8,  ["2801"], "cmp", "r0, #1" ) +
            L(0x1000a, 10, ["3b28"], "cmp", "r3, r0" ) +
            L(0x1000c, 12, ["0109"], "movs", "r1, r0" ) +
            L(0x1000e, 14, ["0222"], "movs", "r2, #2" )
        )
    },
    {
        # borrow/carry behavior: subs where a borrow occurs, cmp, carry branches.
        # NOTE: the current simulation gets the carry backwards (x86 carry-out
        # copied over). This golden therefore documents the BUG, not the spec.
        "name" : "carry_borrow",
        "regs" : { "r0" : 0x20, "r1" : 0x80 },
        "text" : dump( "test_carry",
            L(0x10000, 0,  ["0142"], "subs", "r0, r0, r1" ) +
            L(0x10002, 2,  ["04d1"], "bcs.n", "0x10014" ) +
            L(0x10004, 4,  ["f0d1"], "bcc.n", "0x10014" ) +
            L(0x10006, 6,  ["0242"], "subs", "r2, r0, r1" ) +
            L(0x10008, 8,  ["2801"], "cmp", "r0, #1" ) +
            L(0x1000a, 10, ["03d2"], "bhi.n", "0x10012" ) +
            L(0x1000c, 12, ["04d2"], "bls.n", "0x10016" ) +
            L(0x1000e, 14, ["0000"], "nop" ) +
            L(0x10010, 16, ["0000"], "nop" ) +
            L(0x10012, 18, ["0000"], "nop" ) +
            L(0x10014, 20, ["0000"], "nop" ) +
            L(0x10016, 22, ["0000"], "nop" )
        )
    },
    {
        # logical ops: orr(s), and(s), bic(s), tst, plus eor/rev which are
        # currently UNHANDLED by the simulation (captured as such).
        "name" : "logical",
        "regs" : { "r0" : 0xff00ff00, "r1" : 0x0f0f0f0f },
        "text" : dump( "test_logic",
            L(0x10000, 0,  ["0103"], "orr", "r0, r1" ) +
            L(0x10002, 2,  ["0240"], "orr", "r2, r0, r1" ) +
            L(0x10004, 4,  ["0143"], "ands", "r1, r1, #0x0f" ) +
            L(0x10006, 6,  ["0008"], "bic", "r0, r1" ) +
            L(0x10008, 8,  ["0340"], "bics", "r3, r0, r1" ) +
            L(0x1000a, 10, ["0042"], "tst", "r0, r1" ) +
            L(0x1000c, 12, ["0102"], "eor", "r1, r0" ) +
            L(0x1000e, 14, ["0242"], "eor", "r2, r0, r1" ) +
            L(0x10010, 16, ["0044"], "rev", "r0, r1" ) +
            L(0x10012, 18, ["0144"], "rev16", "r1, r0" )
        )
    },
    {
        # shifts: lsl(s), lsr(s), asr(s), ror, and mov with shift operand.
        # NOTE: vt_flow_lsr currently has a variable-shadowing bug; captured.
        "name" : "shifts",
        "regs" : { "r0" : 0x80000001, "r1" : 4 },
        "text" : dump( "test_shifts",
            L(0x10000, 0,  ["0005"], "lsls", "r0, #5" ) +
            L(0x10002, 2,  ["0107"], "lsl", "r0, r1" ) +
            L(0x10004, 4,  ["0029"], "lsrs", "r0, #4" ) +
            L(0x10006, 6,  ["0109"], "lsr", "r0, r1" ) +
            L(0x10008, 8,  ["0068"], "asrs", "r0, #2" ) +
            L(0x1000a, 10, ["00e8"], "asrs", "r0, r1" ) +
            L(0x1000c, 12, ["0189"], "ror", "r1, r0" ) +
            L(0x1000e, 14, ["2140"], "movs", "r1, r0, lsl #4" )
        )
    },
]

cases += [
    {
        # signed/zero extension
        "name" : "extend",
        "regs" : { "r0" : 0x0000abcd },
        "text" : dump( "test_extend",
            L(0x10000, 0,  ["014a"], "uxtb", "r1, r0" ) +
            L(0x10002, 2,  ["020a"], "sxtb", "r2, r0" ) +
            L(0x10004, 4,  ["014b"], "uxth", "r1, r0" ) +
            L(0x10006, 6,  ["020b"], "sxth", "r2, r0" )
        )
    },
    {
        # loads/stores: base, offset, register offset, writeback, sized, pairs,
        # push/pop, multi-register. sp known, data memory seeded.
        "name" : "memory",
        "regs" : { "r0" : 0x2000, "r1" : 5, "sp" : 0x200000 },
        "memory" : { 0x2000 : (0x78563412).to_bytes(4,"little"),
                     0x2004 : (0x9abc0123).to_bytes(4,"little"),
                     0x2008 : (0x11223344).to_bytes(4,"little") },
        "text" : dump( "test_mem",
            L(0x10000, 0,  ["0868"], "ldr", "r0, [r0, #8]" ) +
            L(0x10002, 2,  ["1b68"], "ldr", "r3, [r3, #0]" ) +
            L(0x10004, 4,  ["f841 0108"], "ldr", "r1, [r0, r1, lsl #1]" ) +
            L(0x10008, 8,  ["f8d0 0108"], "ldr", "r1, [r0, #8]!" ) +
            L(0x1000c, 12, ["0088"], "str", "r0, [r0, #0]" ) +
            L(0x1000e, 14, ["8088"], "str", "r0, [r0, #-128]!" ) +
            L(0x10010, 16, ["7848"], "ldrb", "r0, [r0, #120]" ) +
            L(0x10012, 18, ["7048"], "strb", "r0, [r0, #112]" ) +
            L(0x10014, 20, ["7b48"], "ldrh", "r0, [r0, #123]" ) +
            L(0x10016, 22, ["7348"], "strh", "r0, [r0, #115]" ) +
            L(0x10018, 24, ["c0f8 4108"], "ldrd", "r1, r2, [r0, #8]" ) +
            L(0x1001c, 28, ["c090 4108"], "strd", "r1, r2, [r0, #8]" ) +
            L(0x10020, 32, ["07b5"], "push", "{r4, r5}" ) +
            L(0x10022, 34, ["04bd"], "pop", "{r4}" ) +
            L(0x10024, 36, ["09b5"], "push", "{r3, r4, r5}" ) +
            L(0x10026, 38, ["0df8 8808"], "str", "r8, [sp], #8" ) +
            L(0x1002a, 42, ["09f8 0104"], "ldr", "r1, [sp], #4" ) +
            L(0x1002e, 46, ["8cb0"], "stmdb", "sp!, {r0, r1, r2}" ) +
            L(0x10030, 48, ["88b0"], "ldmia", "sp!, {r0, r1, r2}" )
        )
    },
    {
        # branches: unconditional, conditional, calls, compute-branch.
        # NOTE: ble.n currently dispatches to the bl handler (prefix match)
        # and wrongly clobbers r0-r3/r12/lr; captured as-is.
        "name" : "branches",
        "regs" : { "r0" : 1, "r3" : 7, "r12" : 9, "lr" : 0x30000 },
        "text" : dump( "test_branch",
            L(0x10000, 0,  ["00e0"], "b.n", "0x1000c" ) +
            L(0x10002, 2,  ["00d0"], "beq.n", "0x10016" ) +
            L(0x10004, 4,  ["f4f7 0000"], "ble.n", "0x10020" ) +
            L(0x10008, 8,  ["10f0 00ff"], "bl", "0x20000" ) +
            L(0x1000c, 12, ["02b5"], "push", "{lr}" ) +
            L(0x1000e, 14, ["01f0 00ff"], "blx", "0x20004" ) +
            L(0x10012, 18, ["02bd"], "pop", "{pc}" ) +
            L(0x10014, 20, ["0ff6"], "bx", "lr" ) +
            L(0x10016, 22, ["00f0 0000"], "cbz", "r0, 0x10024" ) +
            L(0x1001a, 26, ["01f0 0001"], "cbnz", "r1, 0x10028" ) +
            L(0x1001e, 30, ["001e"], "it", "eq" ) +
            L(0x10020, 32, ["0140"], "movs", "r1, r0" ) +
            L(0x10022, 34, ["0000"], "nop" ) +
            L(0x10024, 36, ["0000"], "nop" ) +
            L(0x10028, 40, ["0000"], "nop" )
        )
    },
    {
        # special/system: cps, mrs/msr, movw/movt, inc/dec, div/mul, nop/wfi, svc
        "name" : "special",
        "regs" : { "r0" : 10, "r1" : 3, "r2" : 7 },
        "text" : dump( "test_special",
            L(0x10000, 0,  ["08b5"], "push", "{r7, lr}" ) +
            L(0x10002, 2,  ["01f3"], "cpsid", "i" ) +
            L(0x10004, 4,  ["0ff3"], "cpsie", "i" ) +
            L(0x10006, 6,  ["01f3"], "mrs", "r1, primask" ) +
            L(0x10008, 8,  ["0ff1 4001"], "msr", "primask, r1" ) +
            L(0x1000c, 12, ["0020"], "movw", "r0, #0x0020" ) +
            L(0x1000e, 14, ["0000"], "movw", "r0, #0x1234" ) +
            L(0x10010, 16, ["0140"], "movt", "r0, #0x5678" ) +
            L(0x10012, 18, ["0143"], "negs", "r1, r0" ) +
            L(0x10014, 20, ["383a"], "adds", "r0, #1" ) +
            L(0x10016, 22, ["3b3a"], "adds", "r3, r0, #1" ) +
            L(0x10018, 24, ["393a"], "subs", "r0, #1" ) +
            L(0x1001a, 26, ["3a3a"], "subs", "r3, r0, #1" ) +
            L(0x1001c, 28, ["0172"], "muls", "r1, r2, r1" ) +
            L(0x1001e, 30, ["4090 12f8"], "umull", "r2, r3, r0, r1" ) +
            L(0x10022, 34, ["01b2"], "udiv", "r2, r0, r1" ) +
            L(0x10024, 36, ["00b2"], "sdiv", "r0, r0, r1" ) +
            L(0x10026, 38, ["00bf"], "nop" ) +
            L(0x10028, 40, ["01bf"], "wfi" ) +
            L(0x1002a, 42, ["1047"], "svc", "#0x10" ) +
            L(0x1002c, 44, ["10bd"], "pop", "{r7, pc}" )
        )
    },
    {
        # a marked instruction with known real flags: the flow seeds possible_flags
        # from the frame's flag register at the marker, then beq/bne must resolve
        "name" : "marked_flags",
        "flags" : 0x00400000,  # Z set
        "regs" : { "r0" : 0 },
        "text" : dump( "test_marked",
            "=> 0x10000 <+0>:    2800                   cmp     r0, #0\n" +
            L(0x10002, 2,  ["04d0"], "beq.n", "0x10016" ) +
            L(0x10004, 4,  ["02d0"], "bne.n", "0x10010" ) +
            L(0x10006, 6,  ["0021"], "movs", "r1, #0" ) +
            L(0x10008, 8,  ["0000"], "nop" ) +
            L(0x1000a, 10, ["0000"], "nop" ) +
            L(0x1000c, 12, ["0000"], "nop" ) +
            L(0x1000e, 14, ["0000"], "nop" ) +
            L(0x10010, 16, ["0000"], "nop" ) +
            L(0x10012, 18, ["0000"], "nop" ) +
            L(0x10014, 20, ["0000"], "nop" ) +
            L(0x10016, 22, ["0000"], "nop" )
        )
    },
    {
        # reseed + stale mark: first flow starts at the marker (0x10004) with the
        # seeded regs; execution later "stops" at 0x10010 with different real
        # values (reseed_regs for the live regs). The re-run re-deduces
        # 0x10004..0x1000e from the persisted deduced state — those values
        # (r0/r1/r2) are re-marked stale (*) until each instruction writes them
        # again; from 0x10010 on the fresh real values (r3/r4 changed) win.
        "name" : "reseed_stale",
        "regs" : { "r0" : 0x10, "r1" : 0x20, "r3" : 0x5, "r4" : 0x9 },
        "live_regs" : [ "r0", "r1", "r2", "r3", "r4" ],
        "text" : dump( "test_reseed",
            L(0x10000, 0,  ["0822"], "adds", "r0, r0, #8" ) +
            L(0x10002, 2,  ["0122"], "adds", "r0, #1" ) +
            "=> 0x10004 <+8>:    0042                   subs    r2, r0, r1\n" +
            L(0x10006, 10, ["1c24"], "adds", "r2, #0x1c" ) +
            L(0x10008, 12, ["0044"], "subs", "r1, r2, r1" ) +
            L(0x1000a, 14, ["0100"], "movs", "r0, r1" ) +
            L(0x1000c, 16, ["0040"], "subs", "r0, r0, r1" ) +
            L(0x1000e, 18, ["0141"], "negs", "r1, r0" ) +
            L(0x10010, 20, ["0143"], "negs", "r3, r1" ) +
            L(0x10012, 22, ["0144"], "negs", "r4, r1" ) +
            L(0x10014, 24, ["0043"], "subs", "r3, r4, r1" )
        ),
        "reseed" : 0x10010,
        "reseed_regs" : { "r0" : 0x1234, "r1" : 0x56, "r2" : 0x78,
                          "r3" : 0x1111, "r4" : 0x2222 }
    },
    {
        # hand-written "looks like a real compiled function": prologue,
        # pointer-chasing loop with post-increment loads, element compare and
        # conditional continue, epilogue. Values trace the loop body twice.
        "name" : "realworld_loop",
        "regs" : { "r0" : 0x20000000, "r1" : 2, "sp" : 0x20001000 },
        "memory" : { 0x20000000 : (0x11).to_bytes(4,"little"),
                     0x20000004 : (0x22).to_bytes(4,"little"),
                     0x20000008 : (0x33).to_bytes(4,"little") },
        "text" : dump( "find_element",
            L(0x10000, 0,  ["08b5"], "push", "{r7, lr}" ) +
            L(0x10002, 2,  ["0048"], "movs", "r0, r0" ) +
            L(0x10004, 4,  ["0124"], "cmp", "r1, #1" ) +
            L(0x10006, 6,  ["00db"], "bge.n", "0x10010" ) +
            L(0x10008, 8,  ["0021"], "movs", "r1, #0" ) +
            L(0x1000a, 10, ["02bd"], "pop", "{r7, pc}" ) +
            # loop: while (r1--) { v = *r0++; if (v < 0x20) continue; return; }
            L(0x10010, 16, ["012c"], "subs", "r1, #1" ) +
            L(0x10012, 18, ["05d0"], "beq.n", "0x10024" ) +
            L(0x10014, 20, ["0088"], "ldr", "r2, [r0, #0]" ) +
            L(0x10016, 22, ["1c20"], "adds", "r0, #4" ) +
            L(0x10018, 24, ["2222"], "cmp", "r2, #0x22" ) +
            L(0x1001a, 26, ["00da"], "bge.n", "0x10022" ) +
            L(0x1001c, 28, ["00e7"], "b.n", "0x10010" ) +
            L(0x1001e, 30, ["0121"], "adds", "r1, r2, #0" ) +
            L(0x10020, 32, ["0220"], "adds", "r0, r1" ) +
            L(0x10022, 34, ["00e0"], "b.n", "0x10010" ) +
            L(0x10024, 36, ["02bd"], "pop", "{r7, pc}" )
        )
    }
]

# vim: tabstop=4 shiftwidth=4 expandtab ft=python
