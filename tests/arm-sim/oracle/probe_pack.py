import sys, os
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "..")))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "..", "..")))
sys.path.insert(0, HERE)
import gdb
import vdb.config, vdb.util, vdb.color, vdb.asm, vdb.arch
import vdb.asm.x86 as X
from compare_x86 import parse_trace, get_disasm, sim_frame

trace = parse_trace(os.path.join(HERE, "trace-x86.trc"))
text = get_disasm(os.path.join(HERE, "corpus-x86.elf"))
vdb.arch.pointer_size = 64
vdb.arch._active_arch_name = "x86-64"
frame = sim_frame()
lng = vdb.asm.parse_from_gdb("fake", fakedata=text, arch="x86-64",
                             fakeframe=frame, cached=False, do_flow=False)
# seed registers at the packssdw instruction (pc=0x401492): use the trace line for it
for i, ln in enumerate(trace):
    if ln["pc"] == 0x401492:
        seed = ln
        break
regs0 = {k: v for k, v in seed["regs"].items()}
for k, v in regs0.items():
    if k == "pc":
        continue
    lng.initial_registers.set(k, v, origin="test")
vdb.asm.register_flow(lng, frame)
byaddr = {}
for ins in lng.instructions:
    byaddr.setdefault(ins.address, ins)
ins = byaddr[0x401492]
print("mnemonic:", ins.mnemonic, "args:", ins.args_string, "n_args:", len(ins.arguments))
for j, a in enumerate(ins.arguments):
    print("  arg[%d] reg=%s imm=%s deref=%s" % (j, a.register, a.immediate, a.dereference))
out = ins.possible_out_register_sets[-1]
for k in ("xmm0", "xmm1"):
    e = out.values.get(k)
    if e is not None:
        v, o, stale = (e + (False,)) if len(e) == 2 else e
        print("OUT %s = 0x%x (%d bits) origin=%s" % (k, v, v.bit_length(), o))
# also the in-state
inp = ins.possible_in_register_sets[-1]
for k in ("xmm0", "xmm1"):
    e = inp.values.get(k)
    if e is not None:
        v, o, stale = (e + (False,)) if len(e) == 2 else e
        print("IN  %s = 0x%x origin=%s" % (k, v, o))
