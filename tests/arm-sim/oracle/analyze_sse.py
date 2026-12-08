#!/usr/bin/env python3
# Parse the SSE block of trace-x86.trc and verify each insn's output
# against documented semantics (dwords little-endian, lane 0 = low).
import re
lines = [l.rstrip("\n") for l in open("trace-x86.trc") if l.startswith("pc=")]
recs = []
for l in lines:
    m = re.match(r"pc=([0-9a-f]+)\s+(\S+).*", l)
    pc = int(m.group(1), 16)
    insn = m.group(2)
    regs = dict(re.findall(r"(r\w+|rip|xmm\d+)=(-?[0-9a-f]+)", l))
    recs.append((pc, insn, regs))

# print the block from the first sse insn to the end of block
start = next(i for i,(pc,i_,r) in enumerate(recs) if "pinsrq" in i_ or "movq" in i_ and pc > 0x401400)
for i,(pc,insn,regs) in enumerate(recs):
    if pc >= 0x401470 and pc <= 0x4014e0:
        print("%08x %-18s xmm0=%s xmm1=%s xmm2=%s rax=%s rbx=%s rdx=%s" % (
            pc, insn, regs.get("xmm0"), regs.get("xmm1"), regs.get("xmm2"),
            regs.get("rax"), regs.get("rbx"), regs.get("rdx")))
