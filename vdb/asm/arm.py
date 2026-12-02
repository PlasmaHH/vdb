#!/usr/bin/env python3

import re
import struct
import gdb
import vdb.asm
import rich
import typing
import sys

name = "arm"

return_mnemonics = set ([])
call_mnemonics = set(["bl", "blx"])
prefixes = set([ ])
base_pointer = "r11" # can be different
stack_pointer = "sp" # msp/psp should be handled by gdb itself

# ( use_or, list_of_flags )
flag_conditions = {
        "eq"  : ( False, [ ( "Z", 1, True ) ], "equal" ),
        "z"   : ( False, [ ( "Z", 1, True ) ], "zero" ),
        "ne"  : ( False, [ ( "Z", 0, True ) ], "not equal" ),
        "nz"  : ( False, [ ( "Z", 0, True ) ], "not zero" ),
        "cs"  : ( False, [ ( "C", 1, True ) ], "carry" ),
        "hs"  : ( False, [ ( "C", 1, True ) ], "unsigned higher or same" ),
        "cc"  : ( False, [ ( "C", 0, True ) ], "carry clear" ),
        "lo"  : ( False, [ ( "C", 0, True ) ], "unsinged lower" ),
        "mi"  : ( False, [ ( "N", 1, True ) ], "minus" ),
        "pl"  : ( False, [ ( "N", 0, True ) ], "plus" ),
        "vs"  : ( False, [ ( "V", 1, True ) ], "overflow" ),
        "vc"  : ( False, [ ( "V", 0, True ) ], "no overflow" ),
        "hi"  : ( False, [ ( "C", 1, True ), ( "Z", 0, True ) ], "unsigned higher" ),
        "ls"  : ( True,  [ ( "C", 0, True ), ( "Z", 1, True ) ], "unsigned lower or same" ),
        "ge"  : ( False, [ ( "N", "V", True ) ], "signed greater or equal" ),
        "lt"  : ( False, [ ( "N", "V", False ) ], "signed less" ),
        "gt"  : ( False, [ ( "Z", 0, True ), ( "N", "V", True ) ], "signed greater" ),
        "le"  : ( True,  [ ( "Z", 1, True ), ( "N", "V", False ) ], "signed less or equal" ),
        } # All others not supported yet due to no support for these flags yet


conditional_suffixes = { "eq","ne","cs","hs","cc","lo","mi","pl","vs","vc","hi","ls","ge","lt","gt","le","z","nz" }
encoding_suffixes = [ "n","w" ]
unconditional_jump_mnemonics = set([ "b", "bx", "cb" ] )
conditional_jump_mnemonics = set()
for uj in unconditional_jump_mnemonics:
    for csuf in conditional_suffixes:
        fmn = uj+csuf
        conditional_jump_mnemonics.add(fmn)
        for enc in encoding_suffixes:
            conditional_jump_mnemonics.add(fmn + "." + enc )

narm = set()
for unc in unconditional_jump_mnemonics:
    narm.add(unc)
    for enc in encoding_suffixes:
        narm.add(f"{unc}.{enc}")

unconditional_jump_mnemonics = narm



known_instructions = set()


def collect_instructions( name ):
    module = sys.modules[name]
    for funname in dir(module):
        if( funname.startswith("vt_flow_") ):
            funname = funname.removeprefix("vt_flow_")
            known_instructions.add( funname )
            # The following may not all exist but this is just for helping us parse suffixes better
            known_instructions.add( funname + "s" ) # a possible "set flags" version
            # byte, double and halfword versions?
            known_instructions.add( funname + "b" )
            known_instructions.add( funname + "d" )
            known_instructions.add( funname + "h" )
            # uhm, mov only?
            known_instructions.add( funname + "t" )
            known_instructions.add( funname + "w" )
            # These are just hacked together what we really want is a proper list ai guess. Any way to get one
            # automatically from gdb?

def extract_conditional( mnemonic ):
    if( len(known_instructions) == 0 ):
        collect_instructions(__name__)

    mnemonic = mnemonic.removesuffix(".n")
    mnemonic = mnemonic.removesuffix(".w")

    # For example for movs we have the problem do we interpret it as mo with suffix vs or no suffix at all? Generally we
    # would like to only have suffixes for known instructions as such when the remainder is not a known instruction we
    # do not accept it. Also first the longer ones as we have nz and z

    l2 = mnemonic[-2:]
    if( l2 in conditional_suffixes ):
        rm = mnemonic[:-2]
        if( rm in known_instructions ):
            return l2,rm

    l1 = mnemonic[-1:]
    if( l1 in conditional_suffixes ):
        rm = mnemonic[:-1]
        if( rm in known_instructions ):
            return l1,rm


    return (None, mnemonic)

# XXX This is just copied from x86, we need to go through things and add them here
# The order is sometimes important
_arm_class_res = [
        ( "bic.*", "bit" ),
        ( "j.*|b.*|cb.*", "jump" ),
        ( "[vp]*mov.*|xchg.*|stos", "mem" ),
        ( "[vp]*cmp.*|test.*|cmov.*|[cp]*comisd", "cond" ),
        ( "call.*", "call" ),
        ( "ret.*", "ret" ),
        ( "nop.*|endbr.*" ,"nop" ),
        ( ".*mxcsr|vld.*|vst.*|vcom.*|ucom.*|pxor.*|punpckl.*", "vector" ),
        ( "[vp]*sub.*|[vp]*add.*|imul.*|[vp]*mul.*|[vp]*div.*|[vp]*dec.*|[vp]*inc.*|[vp]*neg.*", "math" ),
        ( "[vp]*fmadd.*|[vp]*fmsub.*", "math" ),
        ( "[vp]*fnmadd.*|[vp]*fnmsub.*", "math" ),
        ( "sbb", "math" ),
        ( "[vp]*xor.*|[vp]*shr.*|[vp]*and.*|[vp]*or.*|[vp]*shl.*|[vp]*sar.*|[vp]*ror.*|[vp]*not.*", "bit" ),
        ( "psrldq|pslldq", "bit" ),
        ( "push.*|pop.*|lea.*", "stack" ),
        ( "hlt.*|syscall.*|int.*", "sys" ),
        ( "ldm.*|stm.*", "stack" ),
        ( "ld.*|str.*", "mem" ),
        ( "eor.*|lsl.*|uxt.*|sxt.*|lsr.*", "bit" ),
        ( "it.*|tst.*", "cond" ),
        ]


argument_registers = [ "r0","r1","r2","r3","r4","r5","r6","r7","r8" ]
base_pointer = "sp"

class asm_arg(vdb.asm.asm_arg_base):

    shift_map = {
            "lsl #1" : 1,
            "lsl #2" : 2,
            "lsl #3" : 3
            }

    def __init__( self, target, arg ):
        self.writeback = False
        self.jmp_target_str = None
        super().__init__( target, arg )

    @vdb.overrides
    def parse( self, arg ):
#        vdb.util.bark() # print("BARK")
#        print(f"parse( {arg=} )")
        arg = arg.strip()
        if( arg.startswith("{") ):
            self.list_start = True
            arg = arg[1:]

        if( arg.endswith("}") ):
            self.list_end = True
            arg = arg[:-1]
#        vdb.util.bark() # print("BARK")
        oarg = arg
        if( arg.startswith("0x") ):
            args = arg.split("<")
            if( len(args) > 1 ):
                arg = args[0].strip()
                # we throw away the symbolname here, do we want to keep it in case no other way shows it?
            self.jmp_target = vdb.util.rxint( arg )
            # keep the exact printed form (e.g. "0x0000") for __str__ round-trip;
            # rxint collapses leading zeros so re-printing the int would fail
            # the reassembly check in parse()
            self.jmp_target_str = arg
        elif( arg.startswith("#") ):
            if( arg.startswith("#0x") ):
                self.immediate = vdb.util.xint(arg[1:])
                self.immediate_hex = True
                # remember the exact printed form for __str__ round-trip
                self.immediate_str = arg
            else:
                # float literals ("#0.0" from vmov.s — real ARM binaries):
                # keep the value so the _check() reassembly round-trips; the
                # flow simulation just cannot do float ops on it
                try:
                    self.immediate = int(arg[1:])
                except ValueError:
                    self.immediate = float(arg[1:])
        elif( arg.startswith("[") and arg.endswith("]")):
            arg = arg[1:-1]
#            print(f"{arg=}")
            arg = list(map(str.strip,arg.split(",")))
#            print(f"{arg=}")
            self.dereference = True
            self.register = arg[0]
            offset_pos = None
            shift_pos = None
            if( len(arg) == 2 ):
                offset_pos = 1
            elif( len(arg) == 3 ):
                offset_pos = 1
                shift_pos = 2
#                print("arg[1] = '%s'" % (arg[1],) )
            if( offset_pos is not None ):
                self.offset = arg[offset_pos]
                if( self.offset.startswith("#") ):
                    # gdb prints decimal; 0x-prefixed also possible.
                    # NOTE: do NOT use vdb.util.xint here — it tries base 16
                    # first and would turn "#120" into 0x120.
                    o = self.offset[1:]
                    if( o.lower().startswith("0x") or o.startswith("-0x") ):
                        self.offset = int(o,16)
                    else:
                        self.offset = int(o)
            if( shift_pos is not None ):
                self.offset_shift = arg[shift_pos]
                self.offset_shift = self.shift_map.get(self.offset_shift)

#            if( len(arg) >= 3 ):
#                print(f"{len(arg)=}")
#                print(f"{arg=}")
#                print(f"{oarg=}")
#                print(f"{str(self)=}")
#                print(f"{self.register=}")
#                print(f"{self.add_register=}")
#                print(f"{self.offset=}")
#                print(f"{self.offset_shift=}")
#                print("########################################################################..........")
        else:
            if( arg.find("[") != -1 ):
                raise RuntimeError("No idea how to parse")
            if( arg.endswith("!") ):
                arg = arg.removesuffix("!")
                self.writeback = True
            self.register = arg

        self._check(oarg,False)

    def __str__( self ):
        ret = ""
        if( self.asterisk ):
            ret +=  "*"
        if( self.prefix is not None ):
            ret += f"%{self.prefix}:"
        if( self.dereference ):
            ret += "["
            ret += self.register
            if( self.add_register is not None ):
                ret += ", " + self.add_register
            if( self.offset is not None ):
                if( isinstance(self.offset,int) ):
                    # gdb prints numeric memory offsets as (signed) decimal
                    ret += ", #" + str(self.offset)
                else:
                    ret += ", " + self.offset
            if( self.offset_shift is not None ):
                ret += ", lsl #" + str(self.offset_shift)
            ret += "]"
        elif( self.register is not None ):
            ret += self.register
        if( self.immediate is not None ):
            if( self.immediate_hex ):
                # gdb (and the mock data) show hex immediates as "#0x…" —
                # keep the round-trip check happy, unlike x86 AT&T "$".
                # Prefer the exact printed form (keeps leading zeros like
                # "#0x0020"); fall back to a formatted value when the arg
                # was filled in by capstone rather than parsed from text.
                if( self.immediate_str is not None ):
                    ret += self.immediate_str
                else:
                    ret += f"#{self.immediate:#0x}"
            else:
                ret += f"#{self.immediate}"
        if( self.jmp_target is not None ):
            # prefer the exact printed form (keeps leading zeros like "0x0000")
            if( self.jmp_target_str is not None ):
                ret += self.jmp_target_str
            else:
                ret += f"{self.jmp_target:#0x}"

        if( self.writeback ):
            ret += "!"

        return ret


class instruction( vdb.asm.instruction_base ):

    class_res = vdb.asm.instruction_base.compile_class_res( _arm_class_res )
    class_cache = {}
    last_cmp_immediate = 1

    def __init__( self, line, m, oldins, function_range, cs = None ):
        super().__init__()
        self.cs = cs
        self.parse(line,m,oldins, function_range)

    def executes( self, flags ):
#        self.add_extra(f"SUFFIX {self.conditional_suffix}")
        if( self.conditional_suffix is not None ):
            taken,extrastring = vdb.asm.flag_check( self.conditional_suffix, flags, flag_conditions )
            _,_,ex = flag_conditions.get(self.conditional_suffix,"??")
#            self.add_extra(f"EX?? {ex}")
            return (True,taken)
        return (False,None)

    @vdb.overrides
    def parse( self, line, m, oldins, function_range ):
#        vdb.util.bark() # print("BARK")

        tokens = self.parse_common( line, m, oldins )

        ibytes = []
        while( self.bytere2.match(tokens[0]) ):
            ibytes.append(tokens[0])
            del tokens[0]
        self.bytes = ibytes

        while( tokens[0] in prefixes ):
            self.prefixes.append( tokens[0] )
            del tokens[0]

        self.mnemonic = tokens[0]
        if( self.mnemonic == ";" ):
            self.mnemonic = ""
        else:
            del tokens[0]

        # up until to the mnemonic x86 and arm are the same, so put everything into a function
        tokens = " ".join(tokens)
        tokens = tokens.split(";")
        if( len(tokens) == 1 ): ## aarch64 uses // instead of ;
            tokens = tokens[0].split("//")
        if( len(tokens) == 1 ): ## sometimes there is an @
            tokens = tokens[0].split("@")
        if( len(tokens) > 1 ):
            self.reference = "".join(tokens[1:])
            self.reference = [ ( self.reference, len(self.reference) ) ]
        args = tokens[0].strip()
#        print(f"{args=}")
        if( len(args) > 0 and args[-1] == ">" and ( ( lbi := args.find("<") ) > 0 ) ):
#            print(f"{lbi=}")
            args = args[:lbi]
#        print(f"{args=}")
        self.args_string = args

        oargs = args
#        print("start oargs = '%s'" % (args,) )

        if( len(args) > 0 ):
            self.args = []
#            print("args = '%s'" % (args,) )
            args = args.split(",")
#            print("args = '%s'" % (args,) )
            target = True
            while len(args) > 0:
                arg = args[0].strip()
                if( len(arg) == 0 ):
                    del args[0]
                    continue
                if( arg == "!" ):
                    self.arguments[-1].writeback = True
                    del args[0]
                    continue
                if( arg[0] == "[" ):
                    restarg = ",".join(args).strip()
                    # Re-parse that thing and then split again
#                    print(f"{restarg=}")
                    end = vdb.util.find_closing( restarg, 0, "[", "]" ) + 1
                    arg = restarg[0:end]
                    restarg = restarg[end:]
#                    print(f"{restarg=}")
                    if( len(restarg) > 0 ):
                        args = restarg.split(",")
                    else:
                        args = []
#                    print(f"{arg=}")
#                    print(f"{args=}")
                else:
                    del args[0]
                aarg = asm_arg(target,arg)
#                vdb.util.inspect(aarg)
#                print(f"{aarg=}")
                target = False
                self.args.append(arg)
                self.arguments.append(aarg)

        # reassemble to check the string for consistency
        reargs = ""
        for a in self.arguments:
            if( a.list_start ):
                reargs += "{"
            reargs += str(a)
            if( a.list_end ):
                reargs += "}"
            reargs += ", "

        reargs = reargs.removesuffix(", ")

        if( reargs != oargs.strip() ):
            print("ARM CHECK OF WHOLE EXPRESION FAILED")
            print(f"{oargs=}")
            print(f"{reargs=}")
            print(f"{self.arguments=}")
            self.add_extra(reargs,static=True)

        if( self.mnemonic in call_mnemonics ):
            self.call = True
            try:
                # Might be a register
                self.targets.add( vdb.util.xint(self.args[-1]) )
            except ValueError:
                pass
        elif( self.mnemonic in conditional_jump_mnemonics ):
#            print("self = '%s'" % (self,) )
#            print("self.next = '%s'" % (self.next,) )
#            print("oargs = '%s'" % (oargs,) )
#            print("self.args = '%s'" % (self.args,) )
            try:
                self.targets.add( vdb.util.xint(self.args[-1]) )
            except ValueError:
                pass
            self.conditional_jump = True
        elif( self.mnemonic in unconditional_jump_mnemonics ):
#            print("self = '%s'" % (self,) )
            try:
                self.targets.add( vdb.util.xint(oargs) )
            # Might not be a value, in that case we just ignore it
            except ValueError:
                pass
            self.unconditional_jump = True
        elif( self.mnemonic in ["tbb","tbh"] ): # arm jump table stuff
#            print("ARM TBB/TBH DETECTED")
            # The jump-table read below can hit MemoryError (table not in
            # memory, e.g. static disassembly / mocked targets) as well as
            # ValueError from the immediate — swallow both, the targets are
            # just best-effort
            try:
                # TODO Check how to support other registers (would probably require rewriting targets)
                if( self.arguments[0].register == "pc" ):
                    if( self.mnemonic == "tbh" ):
                        ctyp = "unsigned short"
                        csz  = 2
                    else:
                        ctyp = "unsigned char"
                        csz  = 1
                    # last_cmp_immediate is None when no comparable cmp with
                    # an immediate precedes this (or in a static parse);
                    # int(None) is a TypeError the except clause below does
                    # not catch
                    if( instruction.last_cmp_immediate is not None ):
                        tbllen = int(instruction.last_cmp_immediate)
#                    print("tbllen = '%s'" % (tbllen,) )
#                    print("self.address = '%s'" % (self.address,) )
                        for i in range(0,tbllen):
                            gexp = f"{self.address} +4+ *({ctyp}*)({self.address}+4+{csz}*{i})*2"
#                        print("gexp = '%s'" % (gexp,) )
#                        gdb.execute(f"p *({ctyp}*)({self.address}+4+{csz}*{i})*2")
                            gexp = gdb.parse_and_eval( gexp )
#                        print("gexp = '%x'" % (gexp,) )
                            self.targets.add( int(gexp) )
#                        print("self = '%s'" % (self,) )

        # Try to find possible return equivalents

            except (ValueError, gdb.error):
                pass
        elif( self.mnemonic.startswith("cmp") ):
            instruction.last_cmp_immediate = self.arguments[1].immediate
#            print("instruction.last_cmp_immediate = '%s'" % (instruction.last_cmp_immediate,) )
        elif( self.mnemonic.startswith("ldr") ):
            # Try to recover a jumptable
            # XXX Probably others than ldr do it too?
            if( self.args[0] == "pc" ):
                # This could also be a way to encode a return, assume so if it reads from the stackpointer without
                # offset
                if( self.arguments[1].register == "sp" ):
                    if( self.arguments[1].offset is None ):
                        self.return_ = True
#                print(f"{self.address=:#0x}")
#                print(f"{line=}")
#                print(f"{m=}")
#                print(f"{oldins=}")
#                print(f"{function_range[0]=:#0x}")
#                print(f"{function_range[1]=:#0x}")
#                startat = self.address
#                startat |= 0b111
#                startat += 1
#                for i in range( startat, function_range[1], 4):
#                    mem = int.from_bytes(vdb.memory.read( i, 4 ),"little")
#                    if( mem > function_range[0] and mem <= function_range[1] ):
#                        print(f"{mem=:#0x} @ {i:#0x}")

        if( self.mnemonic == "pop" ):
            if( "pc" in self.args ):
                self.return_ = True

        if( self.mnemonic == "b" or self.mnemonic == "bx" ):
            if( self.args[0] == "lr" ):
                self.return_ = True

        # "generic" pop like instructions
        if( self.mnemonic.startswith("ldm") or self.mnemonic.startswith("pop") ):
            for a in self.arguments:
                if( a.register == "pc" ):
                    self.return_ = True
                    break

        if( self.return_ ):
            self.add_extra("return",static=True)

        if( vdb.asm.debug_all(self) ):
            print("###########################################################")
            print("self.targets = '%s'" % (self.targets,) )

#            print("oldins = '%s'" % (oldins,) )
#            print("self = '%s'" % (self,) )
#            print("oldins.mnemonic = '%s'" % (oldins.mnemonic,) )
#            print("oldins.next = '%s'" % (oldins.next,) )
        if( oldins is not None and not oldins.return_ and not oldins.unconditional_jump ):
            oldins.next = self
            self.previous = oldins
#            print("oldins.next = '%s'" % (oldins.next,) )
#            print("2oldins = '%s'" % (oldins,) )
        self.iclass = self.mnemonic_class( self.mnemonic )

        self.conditional_suffix, self.base_mnemonic = extract_conditional( self.mnemonic )
        if( self.conditional_suffix is not None ):
            self.conditional = True
#            self.add_extra(f"COND: {self.conditional_suffix}",static=True)

        # Must run after every parse-stage read of the text args (jump
        # targets, last_cmp_immediate, list handling) — capstone only
        # refines register/immediate values for the simulation.
        self._apply_capstone( )
        return self

    def text_size( self ):
        # ARM shows 2-byte words in the byte column (thumb-1 = one word,
        # thumb-2 = two), so the raw byte count is 2x the token count.
        return 2 * len( self.bytes )

    def _apply_capstone( self ):
        # When a capstone decode of this line is available, use its
        # structured operands where the text parser left a field empty.
        # Display and dispatch always come from the gdb text (self.line,
        # self.mnemonic) — never from capstone. Where the text parser and
        # capstone disagree on a value, the text (what the user sees) wins
        # and the mismatch is logged, never raised. This also protects the
        # hand-crafted mock disassembly data from decoder divergence.
        cs = self.cs
        if( cs is None or cs.operands is None ):
            return
        import capstone
        lvl = 2 if vdb.asm.capstone_debug.value else 4
        if( self.text_size() != cs.size ):
            vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: text bytes {len(self.bytes)} != capstone size {cs.size}",level=lvl)
        # gdb drops suffixes (movs.w vs movw), capstone keeps its own
        if( self.mnemonic != cs.mnemonic and self.base_mnemonic != cs.mnemonic ):
            vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: text mnemonic '{self.mnemonic}' != capstone '{cs.mnemonic}'",level=lvl)
        if( len(cs.operands) != len(self.arguments) ):
            vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: {len(cs.operands)} operands != {len(self.arguments)} text args, keeping text parsing",level=lvl)
            return
        for arg, op in zip( self.arguments, cs.operands ):
            try:
                # Type-mismatch guard: the text parser committed this operand to
                # a definite kind (immediate / register / memory) but capstone
                # decoded a different kind — the bytes do not back up the text
                # (hand-crafted mock data). Never clobber a committed field.
                if( ( op.type == capstone.CS_OP_REG and arg.immediate is not None and arg.register is None )
                    or ( op.type == capstone.CS_OP_IMM and arg.register is not None )
                    or ( op.type == capstone.CS_OP_MEM and not arg.dereference ) ):
                    vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: operand type mismatch (text vs capstone), keeping text parsing",level=lvl)
                    continue
                if( op.type == capstone.CS_OP_REG ):
                    rname = cs.reg_name( op.reg )
                    if( arg.register is not None and arg.register != rname ):
                        vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: text register '{arg.register}' != capstone '{rname}', keeping text",level=lvl)
                    else:
                        arg.register = rname
                elif( op.type == capstone.CS_OP_IMM ):
                    imm = int( op.imm )
                    # Text parser may have a non-int immediate (e.g. float
                    # "#0.0" on vcmpe.f32) — keep it, do not turn it into
                    # capstone's int representation
                    if( isinstance(arg.immediate,int) and arg.immediate != imm ):
                        vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: text immediate {arg.immediate:#x} != capstone {imm:#x}, keeping text",level=lvl)
                    elif( arg.immediate is None ):
                        arg.immediate = imm
                        arg.immediate_hex = False
                # MEM: the text parser fills base/offset in the same fields
                # the sim consumes — keep the text-parsed fields.
            except Exception:
                vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: operand overwrite failed, keeping text parsing for it",level=lvl)
                continue
            arg._bitsize = vdb.register.register_size( arg.register )

# for the "according to the result" flags
def set_flags_result( flag_set, result, arg = None, val = None, flagset = "ZNVC" ):
    #  So far this is a copy of x86 and obviously wrong. Before we can do anything we need to figure out a good way to
    #  make vdb.register more architecture independent as things like the register size are not handled that way yet.
#    print(f"set_flags_result( {flag_set}, {result}, {arg} )")
#        vdb.util.bark() # print("BARK")
#    print(f"{arg.bitsize=}")
    if( result < 0 ):
        if( arg is not None and ( bs := arg.bitsize ) is not None ):
            result += (1 << bs)

    if( "Z" in flagset ):
        flag_set.set("Z", int(result == 0) )
    if( arg is not None and ( bs := arg.bitsize ) is not None ):
            if( "C" in flagset ):
                flag_set.set("C", int( (result >> arg.bitsize) & 1 ))
            sbit = ( 1 << (bs-1) )
            if( "N" in flagset ):
                flag_set.set("N", int( (result & sbit) != 0  ))
            if( "V" in flagset ):
                flag_set.set("V", int( (result & sbit) != (val & sbit) ) )
    return flag_set.subset( flagset )

# Gets the proper args from 2 and 3 arg versions of the opcode
def _extract_args_23( ins, possible_registers ):
    if( len(ins.arguments) == 2 ):
        # "ands r0, r1" / "orrs r0, #5": first operand is both destination and left
        dest    = ins.arguments[0]
        left,_,_ =  dest.value( possible_registers )
        right,_,_ =  ins.arguments[1].value( possible_registers )
    else: # assumed 3 (or more; the trailing shift operand is ignored here)
        dest    = ins.arguments[0]
        left,_,_ =  ins.arguments[1].value( possible_registers )
        right,_,_ =  ins.arguments[2].value( possible_registers )
    return (dest,left,right)

def _format_unknown( msg, *args ):
    uargs = []
    for a in args:
        u = vdb.asm.format_unknown( a[0], a[1] )
        uargs.append(u)
    ret = msg.format(*uargs)
#    print(f"{msg=}")
#    print(f"{ret=}")
#    print(f"{uargs=}")
    return ret


# ARM register banked names (cpsr names), mapped to their rN spelling. The
# disassembler may emit either form (e.g. "sl" vs "r10"); the oracle and most
# of the tooling use the rN form, so the flow handlers normalize through this.
_arm_reg_names = {
        "r0":"r0","r1":"r1","r2":"r2","r3":"r3","r4":"r4","r5":"r5",
        "r6":"r6","r7":"r7","r8":"r8","r9":"r9","r10":"r10","r11":"r11",
        "r12":"r12","r13":"r13","r14":"r14","r15":"r15",
        "pc":"r15","lr":"r14","sp":"r13",
        "fp":"r11","ip":"r12","sl":"r10","bl":"r11",
        }
# VFP single-precision registers: identity mapping so arm_reg_name()
# accepts them and register_size() (arm -> pointer_size) gives them 32 bits.
for _i in range(16):
    _n = f"s{_i}"
    _arm_reg_names[_n] = _n

def arm_reg_name( name ):
    if( name is None ):
        return None
    return _arm_reg_names.get(name, name)


# ARM 32-bit data-processing flag helpers. The old set_flags_result() was an
# x86 copy that got C wrong for subtraction (ARM C is NOT-borrow) and relied
# on operand bitsize for N. These use unsigned (python-int) values with the
# carry bit handled explicitly. All results are kept 32-bit.
def _arm_nz( result ):
    # N and Z are defined on the whole 32-bit result
    return ( ( 1 if ( result & 0x80000000 ) else 0 ), ( 1 if result == 0 else 0 ) )

def _arm_v( op1, op2, result ):
    # signed overflow: the sign bit changes between operands but not the result
    return 1 if( ( op1 ^ result ) & ( op2 ^ result ) & 0x80000000 ) else 0

def arm_set_nz( flags, result ):
    # movs/orrs-and-imm: N and Z set from the result, C and V unchanged
    n, z = _arm_nz( result )
    flags.set( "N", n )
    flags.set( "Z", z )
    return flags.subset( { "N", "Z" } )

def arm_set_logical( flags, result, left, right ):
    # and/orr/eor (and tst/bic): N and Z from the result, C from the
    # high-order bit of the second operand (the "shifted" value)
    n, z = _arm_nz( result )
    flags.set( "N", n )
    flags.set( "Z", z )
    flags.set( "C", 1 if ( right & 0x80000000 ) else 0 )
    return flags.subset( { "N", "Z", "C" } )

def arm_set_add( flags, result, left, right ):
    # adds: N and Z from result, C from the unsigned overflow bit, V from
    # signed overflow
    n, z = _arm_nz( result )
    flags.set( "N", n )
    flags.set( "Z", z )
    flags.set( "C", 1 if ( ( ( left & right ) | ( ( left | right ) & ~result ) ) & 0x80000000 ) else 0 )
    flags.set( "V", _arm_v( left, right, result ) )
    return flags.subset( { "N", "Z", "C", "V" } )

def arm_set_sub( flags, result, left, right ):
    # subs/cmp: N and Z from result, C is NOT-borrow (1 if left >= right),
    # V from signed overflow
    n, z = _arm_nz( result )
    flags.set( "N", n )
    flags.set( "Z", z )
    flags.set( "C", 1 if( left >= right ) else 0 )
    flags.set( "V", 1 if( ( ( left ^ right ) & ( left ^ result ) & 0x80000000 ) ) else 0 )
    return flags.subset( { "N", "Z", "C", "V" } )

def vt_flow_orr( ins, frame, possible_registers, possible_flags , executes ):
    dest,left,right = _extract_args_23( ins, possible_registers )
    dreg = arm_reg_name( dest.register )
    base = ins.base_mnemonic

    extext = _format_unknown( "Bitwise or of {0} and {1}, stored in register {2}", (left,"{:#0x}"),(right,"{:#0x}"),(ins.arguments[0].register,""))
    ftext = ""
    if( base == "orrs" ):
        possible_flags.unset( [ "N", "Z", "C" ] )
        ftext += ", setting flags"

    if( left is not None and right is not None ):
        res = ( left | right ) & 0xffffffff
        possible_registers.set( dreg, res, origin = "flow_orr")
        extext += f" => {res:#0x}{ftext}"
        if( base == "orrs" ):
            filtered = arm_set_logical( possible_flags, res, left, right )
            extext += f" to {filtered}"
    else:
        possible_registers.set( dreg, None, origin = "flow_orr")
        extext += ftext

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_and( ins, frame, possible_registers, possible_flags , executes ):
    dest,left,right = _extract_args_23( ins, possible_registers )
    dreg = arm_reg_name( dest.register )
    base = ins.base_mnemonic

    extext = _format_unknown( "Bitwise and of {0} and {1}, stored in register {2}", (left,"{:#0x}"),(right,"{:#0x}"),(ins.arguments[0].register,""))
    ftext = ""
    if( base == "ands" ):
        possible_flags.unset( [ "N", "Z", "C" ] )
        ftext += ", setting flags"

    if( left is not None and right is not None ):
        res = ( left & right ) & 0xffffffff
        possible_registers.set( dreg, res, origin = "flow_and")
        extext += f" => {res:#0x}{ftext}"
        if( base == "ands" ):
            filtered = arm_set_logical( possible_flags, res, left, right )
            extext += f" to {filtered}"
    else:
        possible_registers.set( dreg, None, origin = "flow_and")
        extext += ftext

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_eor( ins, frame, possible_registers, possible_flags , executes ):
    dest,left,right = _extract_args_23( ins, possible_registers )
    dreg = arm_reg_name( dest.register )
    base = ins.base_mnemonic

    extext = _format_unknown( "Bitwise exclusive-or of {0} and {1}, stored in register {2}", (left,"{:#0x}"),(right,"{:#0x}"),(ins.arguments[0].register,""))
    ftext = ""
    if( base == "eors" ):
        possible_flags.unset( [ "N", "Z", "C" ] )
        ftext += ", setting flags"

    if( left is not None and right is not None ):
        res = ( ( left ^ right ) & 0xffffffff )
        possible_registers.set( dreg, res, origin = "flow_eor")
        extext += f" => {res:#0x}{ftext}"
        if( base == "eors" ):
            filtered = arm_set_logical( possible_flags, res, left, right )
            extext += f" to {filtered}"
    else:
        possible_registers.set( dreg, None, origin = "flow_eor")
        extext += ftext

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_tst( ins, frame, possible_registers, possible_flags , executes ):
    dest,left,right = _extract_args_23( ins, possible_registers )

    extext = _format_unknown( "test: Bitwise and of {0} and {1}, storing only flags", (left,"{:#0x}"),(right,"{:#0x}"))

    possible_flags.unset( [ "N", "Z", "C" ] )

    if( left is not None and right is not None ):
        res = ( left & right ) & 0xffffffff
        extext += f" => {res:#0x}"
        filtered = arm_set_logical( possible_flags, res, left, right )
        extext += f" to {filtered}"
    else:
        pass

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_it( ins, frame, possible_registers, possible_flags , executes ):
    mle = len(ins.mnemonic) - 1
    cond = ins.args[0]
    cfname = flag_conditions.get(cond)
    if( cfname is not None ):
        cond = f"{cond} ({cfname[2]})"
    extext = f"Conditional execution of the next {mle} instructions."
    for i,c in enumerate(ins.mnemonic[1:]):
        if( c == "t" ):
            extext += f"{i}) if {cond} "
        else:
            extext += f"{i}) if not {cond} "

    ins.add_explanation(extext)
    # We assume that the disassembler correctly synthesized these instructions suffixes
#    ins.unhandled = True
    return (possible_registers,possible_flags)

def vt_flow_uxth( ins, frame, possible_registers, possible_flags , executes ):

    dreg = arm_reg_name( ins.arguments[0].register )
    right,_,_ =  ins.arguments[1].value( possible_registers )

    extext = f"Unsigned Extend Halfword, sets the higher 16 bits to 0"
    # XXX Rotation is not yet implemented
    if( right is not None ):
        res = right & 0xffff
        possible_registers.set( dreg, res, origin = "flow_uxth")
        extext += f", {right:#0x} & 0xffff => {res:#0x}"
    else:
        possible_registers.set( dreg, None, origin = "flow_uxth")

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_rev( ins, frame, possible_registers, possible_flags , executes ):
    # byte reverse
    dreg = arm_reg_name( ins.arguments[0].register )
    right,_,_ =  ins.arguments[1].value( possible_registers )
    base = ins.base_mnemonic

    if( base == "rev16" ):
        what = "byte swap in each halfword"
    elif( base == "revsh" ):
        what = "byte reverse and sign-extend halfword"
    else:
        what = "byte reverse"

    extext = f"{what} of {vdb.asm.format_unknown(right)}"
    if( right is not None ):
        rv = right & 0xffffffff
        if( base == "rev16" ):
            res = ( ( rv & 0xff00 ) >> 8 ) | ( ( rv & 0xff0000 ) << 8 ) | ( ( rv & 0xff000000 ) >> 8 ) | ( ( rv & 0xff ) << 8 )
            res &= 0xffffffff
        elif( base == "revsh" ):
            # swap low two bytes, then sign-extend the result as a halfword
            b = ( ( rv & 0xff ) << 8 ) | ( ( rv & 0xff00 ) >> 8 )
            if( b & 0x8000 ):
                b -= 0x10000
            res = b & 0xffffffff
        else:
            res = ( ( rv & 0xff ) << 24 ) | ( ( rv & 0xff00 ) << 8 ) | ( ( rv & 0xff0000 ) >> 8 ) | ( ( rv >> 24 ) & 0xff )
            res &= 0xffffffff
        possible_registers.set( dreg, res, origin = f"flow_{base}" )
        extext += f" => {res:#0x}"
    else:
        possible_registers.set( dreg, None, origin = f"flow_{base}" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)


def _arm_extend( right, base ):
    rv = right & 0xffffffff
    if( base == "uxtb" ):
        return rv & 0xff
    if( base == "sxtb" ):
        b = rv & 0xff
        if( b & 0x80 ):
            b -= 0x100
        return b - 0x100000000 if b < 0 else b
    if( base == "uxth" ):
        return rv & 0xffff
    if( base == "sxth" ):
        h = rv & 0xffff
        if( h & 0x8000 ):
            h -= 0x10000
        return h - 0x100000000 if h < 0 else h
    return None

def vt_flow_uxt( ins, frame, possible_registers, possible_flags , executes ):
    # uxtb / sxtb / uxth / sxth — byte/halfword sign/zero extends
    dreg = arm_reg_name( ins.arguments[0].register )
    base = ins.base_mnemonic
    right,_,_ =  ins.arguments[1].value( possible_registers )

    extext = f"{base}: {vdb.asm.format_unknown(right)} extended to 32 bits"
    if( right is not None ):
        res = _arm_extend( right, base )
        if( res is not None ):
            possible_registers.set( dreg, res & 0xffffffff, origin = f"flow_{base}" )
            extext += f" => {res:#0x}"
        else:
            possible_registers.set( dreg, None, origin = f"flow_{base}" )
    else:
        possible_registers.set( dreg, None, origin = f"flow_{base}" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)


def vt_flow_sxt( ins, frame, possible_registers, possible_flags , executes ):
    # sxtb / sxth — dispatch target for the signed-extend family (synthesized
    # the same way uxt handles the unsigned family)
    return vt_flow_uxt( ins, frame, possible_registers, possible_flags, executes )


def vt_flow_mul( ins, frame, possible_registers, possible_flags , executes ):
    # mul r0, r1, r2: r0 = r1 * r2 (low 32 bits, does not affect flags)
    to = ins.arguments[0]
    dreg = arm_reg_name( to.register )
    left,_,_ =  ins.arguments[1].value( possible_registers )
    right,_,_ =  ins.arguments[2].value( possible_registers )

    extext = f"Multiply {vdb.asm.format_unknown(left)} by {vdb.asm.format_unknown(right,'{}')}, storing the low 32 bits in {to}"
    if( left is not None and right is not None ):
        res = ( ( left & 0xffffffff ) * ( right & 0xffffffff ) ) & 0xffffffff
        possible_registers.set( dreg, res, origin = "flow_mul" )
        extext += f" => {res:#0x}"
    else:
        possible_registers.set( dreg, None, origin = "flow_mul" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def _smul_signed( w ):
    w &= 0xffffffff
    return w - 0x100000000 if ( w & 0x80000000 ) else w

def vt_flow_smull( ins, frame, possible_registers, possible_flags , executes ):
    # smull r8, r9, r8, r5: 64-bit signed multiply, low word in arg0, high in arg1
    # binutils also prints the T2 multiply-ACCUMULATE (MLA) as "smull Rd, Rd, Rn, Rm"
    # (rdhi == rdlo, no separate "mla" mnemonic from GDB), so handle that form here.
    # READ ALL operands before any write — the dest pair can alias the sources.
    lo = arm_reg_name( ins.arguments[0].register )
    hi = arm_reg_name( ins.arguments[1].register )
    lo_old,_,_ = ins.arguments[0].value( possible_registers )
    hi_old,_,_ = ins.arguments[1].value( possible_registers )
    left,_,_ =  ins.arguments[2].value( possible_registers )
    right,_,_ =  ins.arguments[3].value( possible_registers )

    is_mla = ( lo == hi )
    if( is_mla ):
        extext = f"64-bit signed multiply-accumulate: {vdb.asm.format_unknown(left)} * {vdb.asm.format_unknown(right,'{}')} added to {vdb.asm.format_unknown(lo_old)}"
        if( lo_old is not None and left is not None and right is not None ):
            prod = ( _smul_signed(left) * _smul_signed(right) + lo_old ) & 0xffffffffffffffff
            possible_registers.set( lo, prod & 0xffffffff, origin = "flow_smull" )
            extext += f" => {prod:#08x}"
        else:
            possible_registers.set( lo, None, origin = "flow_smull" )
    else:
        extext = f"64-bit multiply of {vdb.asm.format_unknown(left)} by {vdb.asm.format_unknown(right,'{}')}"
        if( left is not None and right is not None ):
            prod = ( _smul_signed(left) * _smul_signed(right) ) & 0xffffffffffffffff
            possible_registers.set( lo, prod & 0xffffffff, origin = "flow_smull" )
            possible_registers.set( hi, ( prod >> 32 ) & 0xffffffff, origin = "flow_smull" )
            extext += f" => {prod:#018x}"
        else:
            possible_registers.set( lo, None, origin = "flow_smull" )
            possible_registers.set( hi, None, origin = "flow_smull" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_umull( ins, frame, possible_registers, possible_flags , executes ):
    # umull r8, r9, r8, r5: 64-bit unsigned multiply, low word in arg0, high in arg1
    # binutils also prints the T2 multiply-ACCUMULATE (MLA) as "umull Rd, Rd, Rn, Rm"
    # (rdhi == rdlo, no separate "mla" mnemonic from GDB), so handle that form here.
    # READ ALL operands before any write — the dest pair can alias the sources.
    lo = arm_reg_name( ins.arguments[0].register )
    hi = arm_reg_name( ins.arguments[1].register )
    lo_old,_,_ = ins.arguments[0].value( possible_registers )
    hi_old,_,_ = ins.arguments[1].value( possible_registers )
    left,_,_ =  ins.arguments[2].value( possible_registers )
    right,_,_ =  ins.arguments[3].value( possible_registers )

    is_mla = ( lo == hi )
    if( is_mla ):
        extext = f"64-bit unsigned multiply-accumulate: {vdb.asm.format_unknown(left)} * {vdb.asm.format_unknown(right,'{}')} added to {vdb.asm.format_unknown(lo_old)}"
        if( lo_old is not None and left is not None and right is not None ):
            prod = ( ( ( left & 0xffffffff ) * ( right & 0xffffffff ) ) + ( lo_old & 0xffffffff ) ) & 0xffffffffffffffff
            possible_registers.set( lo, prod & 0xffffffff, origin = "flow_umull" )
            extext += f" => {prod:#08x}"
        else:
            possible_registers.set( lo, None, origin = "flow_umull" )
    else:
        extext = f"64-bit unsigned multiply of {vdb.asm.format_unknown(left)} by {vdb.asm.format_unknown(right,'{}')}"
        if( left is not None and right is not None ):
            prod = ( ( left & 0xffffffff ) * ( right & 0xffffffff ) ) & 0xffffffffffffffff
            possible_registers.set( lo, prod & 0xffffffff, origin = "flow_umull" )
            possible_registers.set( hi, ( prod >> 32 ) & 0xffffffff, origin = "flow_umull" )
            extext += f" => {prod:#018x}"
        else:
            possible_registers.set( lo, None, origin = "flow_umull" )
            possible_registers.set( hi, None, origin = "flow_umull" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_smlal( ins, frame, possible_registers, possible_flags , executes ):
    # smlal r8, r9, r5, r6: (r9,r8) += r5 * r6 (signed 64-bit accumulate)
    # READ ALL operands before any write — the accumulators can alias the sources.
    hi = arm_reg_name( ins.arguments[0].register )
    lo = arm_reg_name( ins.arguments[1].register )
    hi_old,_,_ = ins.arguments[0].value( possible_registers )
    lo_old,_,_ = ins.arguments[1].value( possible_registers )
    left,_,_ =  ins.arguments[2].value( possible_registers )
    right,_,_ =  ins.arguments[3].value( possible_registers )

    extext = f"64-bit signed multiply-accumulate: {vdb.asm.format_unknown(left)} * {vdb.asm.format_unknown(right,'{}')} added to ({vdb.asm.format_unknown(hi_old)},{vdb.asm.format_unknown(lo_old)})"
    if( hi_old is not None and lo_old is not None and left is not None and right is not None ):
        old = ( ( hi_old & 0xffffffff ) << 32 ) | ( lo_old & 0xffffffff )
        prod = ( _smul_signed(left) * _smul_signed(right) ) & 0xffffffffffffffff
        res = ( old + prod ) & 0xffffffffffffffff
        possible_registers.set( lo, res & 0xffffffff, origin = "flow_smlal" )
        possible_registers.set( hi, ( res >> 32 ) & 0xffffffff, origin = "flow_smlal" )
        extext += f" => {res:#018x}"
    else:
        possible_registers.set( lo, None, origin = "flow_smlal" )
        possible_registers.set( hi, None, origin = "flow_smlal" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_umlal( ins, frame, possible_registers, possible_flags , executes ):
    # umlal r11, r10, r6, r5: (r11,r10) += r6 * r5 (unsigned 64-bit accumulate)
    hi = arm_reg_name( ins.arguments[0].register )
    lo = arm_reg_name( ins.arguments[1].register )
    # Read ALL operands before any write — the accumulators can alias sources
    hi_old,_,_ = ins.arguments[0].value( possible_registers )
    lo_old,_,_ = ins.arguments[1].value( possible_registers )
    left,_,_ =  ins.arguments[2].value( possible_registers )
    right,_,_ =  ins.arguments[3].value( possible_registers )

    extext = f"64-bit unsigned multiply-accumulate: {vdb.asm.format_unknown(left)} * {vdb.asm.format_unknown(right,'{}')} added to ({vdb.asm.format_unknown(hi_old)},{vdb.asm.format_unknown(lo_old)})"
    if( hi_old is not None and lo_old is not None and left is not None and right is not None ):
        old = ( ( hi_old & 0xffffffff ) << 32 ) | ( lo_old & 0xffffffff )
        prod = ( ( left & 0xffffffff ) * ( right & 0xffffffff ) ) & 0xffffffffffffffff
        res = ( old + prod ) & 0xffffffffffffffff
        possible_registers.set( lo, res & 0xffffffff, origin = "flow_umlal" )
        possible_registers.set( hi, ( res >> 32 ) & 0xffffffff, origin = "flow_umlal" )
        extext += f" => {res:#018x}"
    else:
        possible_registers.set( lo, None, origin = "flow_umlal" )
        possible_registers.set( hi, None, origin = "flow_umlal" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_udiv( ins, frame, possible_registers, possible_flags , executes ):
    # udiv r9, r5, r6: r9 = r5 / r6 (unsigned); 0 if divisor is 0
    to = ins.arguments[0]
    dreg = arm_reg_name( to.register )
    left,_,_ =  ins.arguments[1].value( possible_registers )
    right,_,_ =  ins.arguments[2].value( possible_registers )

    extext = f"Unsigned divide {vdb.asm.format_unknown(left)} by {vdb.asm.format_unknown(right,'{}')}, storing it in {to}"
    if( left is not None and right is not None ):
        left &= 0xffffffff
        right &= 0xffffffff
        if( right == 0 ):
            res = 0
            extext += " (divisor is zero, result is 0)"
        else:
            res = left // right
        possible_registers.set( dreg, res & 0xffffffff, origin = "flow_udiv" )
        extext += f" => {res:#0x}"
    else:
        possible_registers.set( dreg, None, origin = "flow_udiv" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_sdiv( ins, frame, possible_registers, possible_flags , executes ):
    # sdiv r9, r5, r6: r9 = r5 / r6 (signed, truncates toward zero); 0 if divisor 0
    to = ins.arguments[0]
    dreg = arm_reg_name( to.register )
    left,_,_ =  ins.arguments[1].value( possible_registers )
    right,_,_ =  ins.arguments[2].value( possible_registers )

    extext = f"Signed divide {vdb.asm.format_unknown(left)} by {vdb.asm.format_unknown(right,'{}')}, storing it in {to}"
    if( left is not None and right is not None ):
        l = left & 0xffffffff
        r = right & 0xffffffff
        l = l - 0x100000000 if ( l & 0x80000000 ) else l
        r = r - 0x100000000 if ( r & 0x80000000 ) else r
        if( r == 0 ):
            res = 0
            extext += " (divisor is zero, result is 0)"
        else:
            # truncation toward zero (ARM semantics)
            q = abs(l) // abs(r)
            res = q if ( ( l < 0 ) == ( r < 0 ) ) else -q
            res &= 0xffffffff
        possible_registers.set( dreg, res, origin = "flow_sdiv" )
        extext += f" => {res:#0x}"
    else:
        possible_registers.set( dreg, None, origin = "flow_sdiv" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_nop( ins, frame, possible_registers, possible_flags , executes ):
    # nop: no effect (thumb-1 encodes it as "mov r8, r8")
    ins.add_explanation("No operation")
    return (possible_registers,possible_flags)

def vt_flow_clz( ins, frame, possible_registers, possible_flags , executes ):
    # clz r0, r1: count leading zeros, does not affect flags
    to = ins.arguments[0]
    dreg = arm_reg_name( to.register )
    val,_,_ = ins.arguments[1].value( possible_registers )

    extext = f"Count leading zeros of {vdb.asm.format_unknown(val)}, storing it in {to}"
    if( val is not None ):
        v = val & 0xffffffff
        res = 32 - v.bit_length()
        possible_registers.set( dreg, res, origin = "flow_clz" )
        extext += f" => {res}"
    else:
        possible_registers.set( dreg, None, origin = "flow_clz" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_mvn( ins, frame, possible_registers, possible_flags , executes ):
    # mvns r0, r1: r0 = ~r1, sets N and Z, preserves C and V
    to = ins.arguments[0]
    dreg = arm_reg_name( to.register )
    base = ins.base_mnemonic
    val,_,_ = ins.arguments[1].value( possible_registers )

    extext = f"Bitwise not of {vdb.asm.format_unknown(val)}, storing it in {to}"
    ftext = ""
    if( base == "mvns" ):
        possible_flags.unset( [ "N", "Z" ] )
        ftext += ", setting flags N and Z"

    if( val is not None ):
        res = ( ~val ) & 0xffffffff
        possible_registers.set( dreg, res, origin = "flow_mvn" )
        extext += f" => {res:#0x}{ftext}"
        if( base == "mvns" ):
            n, z = _arm_nz( res )
            possible_flags.set( "N", n )
            possible_flags.set( "Z", z )
            extext += f" to {possible_flags.subset( { 'N','Z' } )}"
    else:
        possible_registers.set( dreg, None, origin = "flow_mvn" )
        extext += ftext

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_bic( ins, frame, possible_registers, possible_flags , executes ):

    dreg = arm_reg_name( ins.arguments[0].register )
    base = ins.base_mnemonic

    # bic r1,r2 is the same as bic r1,r1,r2
    if( len(ins.arguments) <= 2 ):
        valleft,_,_ =  ins.arguments[0].value( possible_registers )
        valright,_,_ =  ins.arguments[1].value( possible_registers )
    else:
        valleft,_,_ =  ins.arguments[1].value( possible_registers )
        valright,_,_ =  ins.arguments[2].value( possible_registers )

    if( len(ins.arguments) > 3 ):
        ins.add_extra("UNHANDLED SHIFT")

    extext = _format_unknown( f"Bitwise bit clear {0} & ~{1}", ( valleft, "" ), ( valright, "") )
    ftext = ""
    if( base == "bics" ):
        possible_flags.unset( ["C", "N", "Z"] )
        ftext += ", setting flags CZN"

    if( valleft is not None and valright is not None ):
        valleft &= 0xffffffff
        valright &= 0xffffffff
        res = ( valleft & ~valright ) & 0xffffffff
        possible_registers.set( dreg, res, origin = "flow_bic" )
        extext += f" => {res:#0x}{ftext}"
        if( base == "bics" ):
            filtered = arm_set_logical( possible_flags, res, valleft, valright )
            extext += f" to {filtered}"
    else:
        possible_registers.set( dreg, None, origin = "flow_bic" )
        extext += ftext

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_ldr( ins, frame, possible_registers, possible_flags , executes ):
    val,addr,_ = ins.arguments[1].value( possible_registers )
    possible_registers.set( ins.arguments[0].register, val ,origin="flow_ldr" )

    post_text = ""
    if( len(ins.arguments) == 3 ):
        val,addr,_ = ins.arguments[1].value( possible_registers )
        addval,_,_ =  ins.arguments[2].value( possible_registers )
        # Since its dereferencing, the addr is the one we are looking for as the value of the register
        if( addr is None ):
            possible_registers.set( ins.arguments[1].register, addr )
        elif( addval is not None ):
            possible_registers.set( ins.arguments[1].register, addr + addval )
        else:
            possible_registers.set( ins.arguments[1].register, None )
        post_text = f", advancing register {ins.arguments[1].register} by {ins.arguments[2].immediate}"

    # writeback: ldr r8, [r7, #16]! stores addr + offset back into the base
    # register (Thumb-1 has no "post-increment" mode; the disassembler
    # renders both as base, #imm! and the address arithmetic is identical)
    if( ins.arguments[1].writeback and addr is not None ):
        wb = addr + ins.arguments[1].offset if isinstance( ins.arguments[1].offset, int ) else None
        possible_registers.set( ins.arguments[1].register, wb, origin = "flow_ldr" )

    if( addr is not None ):
        ins.loads_from.add( int(addr) )

    if( ins.arguments[0].register == "pc" ):
        print("HEY HERE LOOK WE LDR into PC THIS MUST BE A COMPUTED JUMP WE SHOULD DO SOMTHING ABOUT IT")

    ins.add_explanation(f"Load value {vdb.asm.format_unknown(val)} from memory address {vdb.asm.format_unknown(addr,'{:#0x}')} into register {ins.arguments[0].register}{post_text}")
    return (possible_registers,possible_flags)

def _arm_store( addr, value, ins ):
    # Track the store in simulated memory (if available) so a later load
    # from the same address in the flow can see it. No-op when the
    # inferior's memory is not writable (mock oracle) or unknown.
    if( addr is None or value is None ):
        return
    try:
        vdb.memory.write( int(addr), ( int(value) & 0xffffffff ).to_bytes( 4, "little" ) )
    except:
        pass

def vt_flow_str( ins, frame, possible_registers, possible_flags , executes ):
    rval,_,_ =  ins.arguments[0].value( possible_registers )
    val,addr,_ = ins.arguments[1].value( possible_registers )

    if( len(ins.arguments) == 3 ):
        val,addr,_ = ins.arguments[1].value( possible_registers )
        addval,_,_ =  ins.arguments[2].value( possible_registers )
        if( addr is None  or addval is None):
            possible_registers.set( ins.arguments[1].register, addr )
        else:
            possible_registers.set( ins.arguments[1].register, addr + addval )

    _arm_store( addr, rval, ins )

    # writeback: str r8, [sp, #8]! stores addr + offset back into the base
    if( ins.arguments[1].writeback and addr is not None ):
        wb = addr + ins.arguments[1].offset if isinstance( ins.arguments[1].offset, int ) else None
        possible_registers.set( ins.arguments[1].register, wb, origin = "flow_str" )

    ins.add_explanation(f"Store value {vdb.asm.format_unknown(rval)} into memory at {vdb.asm.format_unknown(addr,'{:#0x}')}")
    return (possible_registers,possible_flags)

def vt_flow_stmdb( ins, frame, possible_registers, possible_flags , executes ):
    target,_,_ =  ins.arguments[0].value( possible_registers )
    # ! version writes back the value
    extext = _format_unknown( "Store Multiple Decrement Before stores the registers {0} in memory starting at {1} and decremented each step. Same as push.", ( str(ins.arguments[1:]),"" ), ( target, "{:#0x}") )

    if( target is not None ):
        target -= 4 * (len(ins.arguments)-1)

    if( ins.arguments[0].writeback ):
        extext += " Writes back decremented register"
        possible_registers.set( ins.arguments[0].register, target )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

# ---- VFP (single precision) ------------------------------------------------
# Float registers are tracked as 32-bit bit patterns; the sim converts to
# python float for the math and back. No FPSCR flags are modeled (the
# sim only tracks APSR N/Z/C/V), so all VFP handlers leave the flags alone.

def _arm_float( ins, arg, possible_registers ):
    # Resolve an s-register or immediate operand to a python float.
    # Returns None when it cannot be resolved.
    reg = arg.register
    if( reg is not None ):
        v,_,_ = arg.value( possible_registers )
        if( v is None ):
            return None
        return struct.unpack( "f", ( int(v) & 0xffffffff ).to_bytes( 4, "little" ) )[0]
    imm = arg.immediate
    if( isinstance( imm, float ) ):
        return imm
    if( isinstance( imm, int ) ):
        # Immediate on a float insn: the disassembler prints the raw bits
        # with a comment (e.g. "vmov.f32 s0, #112 @ 0x3f800000  1.0").
        # The real value is in the reference — prefer it, fall back to
        # interpreting the immediate as bit patterns.
        for ref,_ in ( getattr( ins, "reference", None ) or [] ):
            m = re.search( r"0x[0-9a-f]{8}", ref )
            if( m ):
                return struct.unpack( "f", int(m.group(0),16).to_bytes( 4, "little" ) )[0]
        return struct.unpack( "f", ( imm & 0xffffffff ).to_bytes( 4, "little" ) )[0]
    return None

def _float_bits( f ):
    return struct.unpack( "I", struct.pack( "f", f ) )[0]

def vt_flow_vmov( ins, frame, possible_registers, possible_flags , executes ):
    # vmov forms:
    #   vmov.s/vmov.f32  s0, #imm        immediate (bits in the reference)
    #   vmov             s0, s1          float <-> float copy
    #   vmov             r0, s1          float bit pattern -> integer register
    #   vmov             s0, r1          integer register -> float bit pattern
    a0, a1 = ins.arguments[0], ins.arguments[1]
    dreg = a0.register
    sreg = a1.register

    if( dreg is not None and sreg is None and a1.immediate is not None ):
        f = _arm_float( ins, a1, possible_registers )
        res = _float_bits( f ) if f is not None else None
        possible_registers.set( dreg, res, origin = "flow_vmov" )
        ins.add_explanation(f"Move immediate {vdb.asm.format_unknown(a1.immediate)} into float register {dreg}" + ( f" (bit pattern {res:#010x} = {f})" if res is not None else "" ))
        return (possible_registers,possible_flags)

    fv, _, _ = a1.value( possible_registers )
    possible_registers.set( dreg, fv, origin = "flow_vmov" )
    kind = "float" if sreg is not None else "integer"
    ins.add_explanation(f"Move contents of {kind} register {a1.register} to {kind} register {dreg} (32-bit bit pattern)")
    return (possible_registers,possible_flags)

def _arm_vfp_binop( base, op, fmt ):
    def flow( ins, frame, possible_registers, possible_flags , executes ):
        a0,a1,a2 = ins.arguments
        f1 = _arm_float( ins, a1, possible_registers )
        f2 = _arm_float( ins, a2, possible_registers )
        if( f1 is not None and f2 is not None ):
            res = op( f1, f2 )
            bits = _float_bits( res )
            possible_registers.set( a0.register, bits, origin = f"flow_{base}" )
            ins.add_explanation(fmt.format( vdb.asm.format_unknown(f1), vdb.asm.format_unknown(f2), a0, res, f"{bits:#010x}" ))
        else:
            possible_registers.set( a0.register, None, origin = f"flow_{base}" )
        return (possible_registers,possible_flags)
    return flow

def _arm_vdiv( f1, f2 ):
    return f1 / f2 if f2 != 0 else 0.0

vt_flow_vadd = _arm_vfp_binop( "vadd", lambda a,b: a+b, "Float add {0} + {1} => {2} = {3} (bit pattern {4})" )
vt_flow_vsub = _arm_vfp_binop( "vsub", lambda a,b: a-b, "Float subtract {0} - {1} => {2} = {3} (bit pattern {4})" )
vt_flow_vmul = _arm_vfp_binop( "vmul", lambda a,b: a*b, "Float multiply {0} * {1} => {2} = {3} (bit pattern {4})" )
vt_flow_vdiv = _arm_vfp_binop( "vdiv", _arm_vdiv, "Float divide {0} / {1} => {2} = {3} (bit pattern {4})" )

def vt_flow_vldr( ins, frame, possible_registers, possible_flags , executes ):
    # vldr s0, [r12, #0] — float load; the memory holds the IEEE-754 bits
    # value() on a dereference operand returns (memory_value, address, stale);
    # the address already includes the offset. Same pattern as vt_flow_ldr.
    val, addr, _ = ins.arguments[1].value( possible_registers, target = ins.arguments[0] )
    possible_registers.set( ins.arguments[0].register, val, origin = "flow_vldr" )
    if( addr is not None ):
        ins.loads_from.add( int(addr) )
    fl = struct.unpack( "f", ( ( val & 0xffffffff ) if val is not None else 0 ).to_bytes( 4, "little" ) )[0] if val is not None else None
    ins.add_explanation(f"Load float {vdb.asm.format_unknown(fl)} from memory address {vdb.asm.format_unknown(addr,'{:#0x}')} into register {ins.arguments[0].register}")
    return (possible_registers,possible_flags)

def vt_flow_vstr( ins, frame, possible_registers, possible_flags , executes ):
    # vstr s6, [r12, #0x20] — float store. Same pattern as vt_flow_str:
    # value() on the memory operand returns (read_val, address, stale); we
    # only need the address for the store.
    rval,_,_ = ins.arguments[0].value( possible_registers )
    _, addr, _ = ins.arguments[1].value( possible_registers )
    _arm_store( addr, rval, ins )
    fl = struct.unpack( "f", ( ( rval & 0xffffffff ) if rval is not None else 0 ).to_bytes( 4, "little" ) )[0] if rval is not None else None
    ins.add_explanation(f"Store float {vdb.asm.format_unknown(fl)} into memory at {vdb.asm.format_unknown(addr,'{:#0x}')}")
    return (possible_registers,possible_flags)

def _arm_shift_c( op, count, opname ):
    # C after a shift: the last bit shifted out of the 32-bit field
    # (lsl: bit 32-count, lsr/asr: bit count-1); 0 if count >= 32
    if( count < 1 or count >= 32 ):
        return 0
    bit = 32 - count if opname == "lsl" else count - 1
    return 1 if ( ( op >> bit ) & 1 ) else 0

def _arm_shift( op, count, opname ):
    # opname: lsl | lsr | asr | ror — the actual calculation, per the ARM ARM
    op &= 0xffffffff
    count &= 0x1f
    if( opname == "lsl" ):
        return ( op << count ) & 0xffffffff
    if( opname == "lsr" ):
        return op >> count
    if( opname == "asr" ):
        signed = op - 0x100000000 if ( op & 0x80000000 ) else op
        return ( signed >> count ) & 0xffffffff
    # ror
    if( count == 0 ):
        return op
    return ( op >> count ) | ( op << ( 32 - count ) )

def _arm_shift_flow( ins, frame, possible_registers, possible_flags , executes ):
    # Shared implementation for lsl/lsr/asr/ror (and their s variants)
    # lsl r0,r1 is the same as lsl r0,r0,r1
    names = { "lsl": "Logical shift left", "lsr": "Logical shift right",
              "asr": "Arithmetic shift right", "ror": "Rotate right" }
    opname = ins.base_mnemonic.removesuffix("s")
    dest, op, count = _extract_args_23( ins, possible_registers )
    dreg = arm_reg_name( dest.register )
    base = ins.base_mnemonic

    extext = _format_unknown( f"{names[opname]} {0} by {1} bits", ( op, "" ), ( count, "" ))

    ftext = ""
    if( base.endswith("s") ):
        possible_flags.unset( [ "N", "Z", "C" ] )
        ftext += ", setting flags"

    if( op is not None and count is not None ):
        count &= 0x1f
        res = _arm_shift( op, count, opname )
        possible_registers.set( dreg, res, origin = f"flow_{opname}" )
        if( base.endswith("s") ):
            n, z = _arm_nz( res )
            possible_flags.set( "N", n )
            possible_flags.set( "Z", z )
            if( opname == "ror" ):
                # C after a rotate: the bit shifted OUT of bit 0 (0 if count is 0)
                c = 0 if count == 0 else ( ( op >> ( count - 1 ) ) & 1 )
            else:
                c = _arm_shift_c( op, count, opname )
            possible_flags.set( "C", c )
            extext += f"{ftext} to {possible_flags.subset( { 'N','Z','C' } )}"
        extext += f" => {res:#0x}"
    else:
        possible_registers.set( dreg, None )
        extext += ftext

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_lsl( ins, frame, possible_registers, possible_flags , executes ):
    return _arm_shift_flow( ins, frame, possible_registers, possible_flags, executes )

def vt_flow_lsr( ins, frame, possible_registers, possible_flags , executes ):
    return _arm_shift_flow( ins, frame, possible_registers, possible_flags, executes )

def vt_flow_asr( ins, frame, possible_registers, possible_flags , executes ):
    return _arm_shift_flow( ins, frame, possible_registers, possible_flags, executes )

def vt_flow_ror( ins, frame, possible_registers, possible_flags , executes ):
    return _arm_shift_flow( ins, frame, possible_registers, possible_flags, executes )


# Basically sub without store, always sets flags only
def vt_flow_cmp( ins, frame, possible_registers, possible_flags , executes ):
    dr,cmpl, cmpr = _extract_args_23( ins, possible_registers )

    extext = f"compare: subtracting {vdb.asm.format_unknown(cmpl)} and {vdb.asm.format_unknown(cmpr,'{}')}, storing only the flags"

    possible_flags.unset( [ "N", "Z", "C", "V" ] )

    if( cmpl is not None and cmpr is not None ):
        sumv = ( cmpl - cmpr ) & 0xffffffff
        extext += f" => {sumv:#0x}"
        filtered = arm_set_sub( possible_flags, sumv, cmpl, cmpr )
        extext += f" to {filtered}"
    else:
        pass

    ins.add_explanation(extext)

    return (possible_registers,possible_flags)


def vt_flow_add( ins, frame, possible_registers, possible_flags , executes ):
    sumlarg, suml, sumr = _extract_args_23( ins, possible_registers )
    dreg = arm_reg_name( sumlarg.register )
    base = ins.base_mnemonic

    extext = f"Adding {vdb.asm.format_unknown(suml)} and {vdb.asm.format_unknown(sumr,'{}')}, storing it in {ins.arguments[0]}"

    ftext = ""
    if( base == "adds" ):
        possible_flags.unset( [ "N", "Z", "C", "V" ] )
        ftext += ", setting flags"

    if( suml is not None and sumr is not None ):
        suml &= 0xffffffff
        sumr &= 0xffffffff
        sumv = ( suml + sumr ) & 0xffffffff
        possible_registers.set( dreg, sumv,origin="flow_add" )
        extext += f" => {sumv:#0x}"
        if( base == "adds" ):
            filtered = arm_set_add( possible_flags, sumv, suml, sumr )
            extext += f"{ftext} to {filtered}"
    else:
        extext += ftext
        possible_registers.set( dreg, None )
        ins.arguments[0].argspec = ""

    ins.add_explanation(extext)

    return (possible_registers,possible_flags)

def vt_flow_sub( ins, frame, possible_registers, possible_flags , executes ):
    sublarg, subl, subr = _extract_args_23( ins, possible_registers )
    dreg = arm_reg_name( sublarg.register )
    base = ins.base_mnemonic

    extext = f"Subtracting {vdb.asm.format_unknown(subl)} and {vdb.asm.format_unknown(subr,'{}')}, storing it in {ins.arguments[0]}"

    ftext = ""
    if( base == "subs" ):
        possible_flags.unset( [ "N", "Z", "C", "V" ] )
        ftext = ", setting flags"

    if( subl is not None and subr is not None ):
        subl &= 0xffffffff
        subr &= 0xffffffff
        sumv = ( subl - subr ) & 0xffffffff
        possible_registers.set( dreg, sumv,origin="flow_sub" )
        extext += f" => {sumv:#0x}"
        if( base == "subs" ):
            filtered = arm_set_sub( possible_flags, sumv, subl, subr )
            extext += f"{ftext} to {filtered}"
    else:
        if( base == "subs" ):
            extext += ftext
        possible_registers.set( dreg, None )
        ins.arguments[0].argspec = ""

    ins.add_explanation(extext)

    return (possible_registers,possible_flags)

def vt_flow_adc( ins, frame, possible_registers, possible_flags , executes ):
    # adcs r0, r1, r2: r0 = r1 + r2 + C (old carry), sets N/Z/C/V
    sumlarg, suml, sumr = _extract_args_23( ins, possible_registers )
    dreg = arm_reg_name( sumlarg.register )
    base = ins.base_mnemonic

    # adc consumes the carry: grab it before the unset below
    oldc = possible_flags.get("C")

    extext = f"Add {vdb.asm.format_unknown(suml)} and {vdb.asm.format_unknown(sumr,'{}')} plus the carry flag, storing it in {ins.arguments[0]}"

    ftext = ""
    if( base == "adcs" ):
        possible_flags.unset( [ "N", "Z", "C", "V" ] )
        ftext += ", setting flags"

    if( suml is not None and sumr is not None and oldc in ( 0, 1 ) ):
        suml &= 0xffffffff
        sumr &= 0xffffffff
        sumv = ( suml + sumr + oldc ) & 0xffffffff
        possible_registers.set( dreg, sumv,origin="flow_adc" )
        extext += f" (C={oldc}) => {sumv:#0x}"
        if( base == "adcs" ):
            # C/V from the full 33-bit addition (oldc included)
            filtered = arm_set_add( possible_flags, sumv, suml + sumr + oldc, 0 )
            extext += f"{ftext} to {filtered}"
    else:
        extext += ftext
        possible_registers.set( dreg, None )
        ins.arguments[0].argspec = ""

    ins.add_explanation(extext)

    return (possible_registers,possible_flags)

def vt_flow_sbc( ins, frame, possible_registers, possible_flags , executes ):
    # sbcs r0, r1, r2: r0 = r1 - r2 - (1 - C) (old carry), sets N/Z/C/V
    sublarg, subl, subr = _extract_args_23( ins, possible_registers )
    dreg = arm_reg_name( sublarg.register )
    base = ins.base_mnemonic

    # sbc consumes the carry: grab it before the unset below
    oldc = possible_flags.get("C")

    extext = f"Subtract {vdb.asm.format_unknown(subr,'{}')} and not-the-carry from {vdb.asm.format_unknown(subl)}, storing it in {ins.arguments[0]}"

    ftext = ""
    if( base == "sbcs" ):
        possible_flags.unset( [ "N", "Z", "C", "V" ] )
        ftext = ", setting flags"

    if( subl is not None and subr is not None and oldc in ( 0, 1 ) ):
        subl &= 0xffffffff
        subr &= 0xffffffff
        sumv = ( subl - subr - ( 1 - oldc ) ) & 0xffffffff
        possible_registers.set( dreg, sumv,origin="flow_sbc" )
        extext += f" (C={oldc}) => {sumv:#0x}"
        if( base == "sbcs" ):
            # borrow semantics: subtract r2 + (1-C) from r1
            filtered = arm_set_sub( possible_flags, sumv, subl, subr + ( 1 - oldc ) )
            extext += f"{ftext} to {filtered}"
    else:
        if( base == "sbcs" ):
            extext += ftext
        possible_registers.set( dreg, None )
        ins.arguments[0].argspec = ""

    ins.add_explanation(extext)

    return (possible_registers,possible_flags)

def vt_flow_neg( ins, frame, possible_registers, possible_flags , executes ):
    # negs r0, r1 is SUB with the left operand forced to 0: 0 - r1
    to = ins.arguments[0]
    dreg = arm_reg_name( to.register )
    base = ins.base_mnemonic

    val,_,_ =  ins.arguments[1].value( possible_registers )

    extext = f"Negate {vdb.asm.format_unknown(val)}, storing it in {to}"
    ftext = ""
    if( base == "negs" ):
        possible_flags.unset( [ "N", "Z", "C", "V" ] )
        ftext += ", setting flags"

    if( val is not None ):
        val &= 0xffffffff
        res = ( 0 - val ) & 0xffffffff
        possible_registers.set( dreg, res, origin = "flow_neg" )
        extext += f" => {res:#0x}"
        if( base == "negs" ):
            filtered = arm_set_sub( possible_flags, res, 0, val )
            extext += f"{ftext} to {filtered}"
    else:
        possible_registers.set( dreg, None )
        extext += ftext

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_rsbs( ins, frame, possible_registers, possible_flags , executes ):
    # rsbs r0, r1, r2: r0 = r2 - r1 (reversed subtract), always sets flags
    to = ins.arguments[0]
    dreg = arm_reg_name( to.register )
    base = ins.base_mnemonic

    left,_,_ =  ins.arguments[1].value( possible_registers )
    right,_,_ =  ins.arguments[2].value( possible_registers )

    extext = f"Reverse subtract: subtracting {vdb.asm.format_unknown(left)} from {vdb.asm.format_unknown(right,'{}')}, storing it in {to}"

    ftext = ""
    if( base == "rsbs" ):
        possible_flags.unset( [ "N", "Z", "C", "V" ] )
        ftext += ", setting flags"

    if( left is not None and right is not None ):
        left &= 0xffffffff
        right &= 0xffffffff
        res = ( right - left ) & 0xffffffff
        possible_registers.set( dreg, res, origin = "flow_rsbs" )
        extext += f" => {res:#0x}{ftext}"
        if( base == "rsbs" ):
            filtered = arm_set_sub( possible_flags, res, right, left )
            extext += f" to {filtered}"
    else:
        possible_registers.set( dreg, None )
        extext += ftext

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_te( ins, frame, possible_registers, possible_flags , executes ):
    # teq/teeq r1, r2: compare with equality — eor without store, flags only
    # (synthesizes to "te" since neither "t" nor "eq" alone is a base mnemonic)
    _,left,right = _extract_args_23( ins, possible_registers )

    extext = _format_unknown( "compare for equality: xor of {0} and {1}, storing only the flags", (left,"{:#0x}"), (right,"{:#0x}") )

    possible_flags.unset( [ "N", "Z" ] )

    if( left is not None and right is not None ):
        res = ( left ^ right ) & 0xffffffff
        extext += f" => {res:#0x}"
        n, z = _arm_nz( res )
        possible_flags.set( "N", n )
        possible_flags.set( "Z", z )
        extext += f" to {possible_flags.subset( { 'N','Z' } )}"
    else:
        pass

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_cmn( ins, frame, possible_registers, possible_flags , executes ):
    # cmn r1, r2: compare with negative — add without store, flags only
    _,cmnl, cmnr = _extract_args_23( ins, possible_registers )

    extext = f"compare with negative: adding {vdb.asm.format_unknown(cmnl)} and {vdb.asm.format_unknown(cmnr,'{}')}, storing only the flags"

    possible_flags.unset( [ "N", "Z", "C", "V" ] )

    if( cmnl is not None and cmnr is not None ):
        cmnl &= 0xffffffff
        cmnr &= 0xffffffff
        sumv = ( cmnl + cmnr ) & 0xffffffff
        extext += f" => {sumv:#0x}"
        filtered = arm_set_add( possible_flags, sumv, cmnl, cmnr )
        extext += f" to {filtered}"
    else:
        pass

    ins.add_explanation(extext)

    return (possible_registers,possible_flags)

def vt_flow_ubfx( ins, frame, possible_registers, possible_flags , executes ):
    # ubfx r0, r1, #lsb, #width: zero-extended field extract
    to = ins.arguments[0]
    dreg = arm_reg_name( to.register )
    val,_,_ = ins.arguments[1].value( possible_registers )
    lsb = ins.arguments[2].immediate
    width = ins.arguments[3].immediate

    extext = _format_unknown( "Extract {0} bits from {1} at bit {2}, zero extended, in {3}", ( width, "" ), ( val, "{:#0x}" ), ( lsb, "" ), ( to, "" ))
    if( val is not None and lsb is not None and width is not None ):
        mask = ( 1 << width ) - 1
        res = ( ( val >> lsb ) & mask ) & 0xffffffff
        possible_registers.set( dreg, res, origin = "flow_ubfx" )
        extext += f" => {res:#0x}"
    else:
        possible_registers.set( dreg, None, origin = "flow_ubfx" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_sbfx( ins, frame, possible_registers, possible_flags , executes ):
    # sbfx r0, r1, #lsb, #width: sign-extended field extract
    to = ins.arguments[0]
    dreg = arm_reg_name( to.register )
    val,_,_ = ins.arguments[1].value( possible_registers )
    lsb = ins.arguments[2].immediate
    width = ins.arguments[3].immediate

    extext = _format_unknown( "Extract {0} bits from {1} at bit {2}, sign extended, in {3}", ( width, "" ), ( val, "{:#0x}" ), ( lsb, "" ), ( to, "" ))
    if( val is not None and lsb is not None and width is not None ):
        mask = ( 1 << width ) - 1
        field = ( ( val >> lsb ) & mask )
        if( field & ( 1 << ( width - 1 ) ) ):
            field -= mask + 1
        res = field & 0xffffffff
        possible_registers.set( dreg, res, origin = "flow_sbfx" )
        extext += f" => {res:#0x}"
    else:
        possible_registers.set( dreg, None, origin = "flow_sbfx" )

    ins.add_explanation(extext)
    return (possible_registers,possible_flags)

def vt_flow_mov( ins, frame, possible_registers, possible_flags , executes ):
    frm = ins.arguments[1]
    to  = ins.arguments[0]
    dreg = arm_reg_name( to.register )
    base = ins.base_mnemonic

    frmval,_,_ =  frm.value( possible_registers )

    if( frm.immediate is not None and base == "movt" ):
        # movt: set the high 16 bits to the immediate, leave the low 16 bits
        # (of the current value) untouched — an OR with the upper half.
        existing,_,_ =  possible_registers.get( dreg )
        basev = existing if( existing is not None ) else 0
        frmval = ( ( basev & 0xffff ) | ( ( frmval & 0xffff ) << 16 ) ) & 0xffffffff

    possible_registers.set( dreg, frmval, origin = "flow_mov" )

    # movs is an alias for "ORR (immediate)"; like all immediate ORRs it
    # updates N and Z and preserves C and V. Plain mov does not touch flags.
    if( frmval is not None and base == "movs" ):
        arm_set_nz( possible_flags, frmval )

    if( vdb.asm.asm_explain.value ):
        if( frm.immediate is not None ):
            frmstr=f"{frm}"
            if( frmval is not None ):
                frmstr=f"{frmval:#0x}"
            ins.add_explanation(f"Move immediate value {frmstr} to register {to}")
        else:
            ins.add_explanation(f"Move contents from register {frm} to register {to}")

    return (possible_registers,possible_flags)

def vt_flow_bl( ins, frame, possible_registers, possible_flags , executes ):
    if( ins.next is not None ):
        # LR gets the return address: the instruction after this bl (thumb
        # bit included — Cortex-M lr is always odd)
        possible_registers.set( "r14", ins.next.address | 1, origin = "flow_bl" )
        ins.add_explanation(f"Branch to {vdb.asm.format_unknown(ins.targets,'{:#0x}')} and put return address {ins.next.address:#0x} in lr register (branch and link)")
    else:
        possible_registers.set( "r14", None, origin = "flow_bl" )

    possible_registers.set("r0",None, origin = "flow_bl")
    possible_registers.set("r1",None, origin = "flow_bl")
    possible_registers.set("r2",None, origin = "flow_bl")
    possible_registers.set("r3",None, origin = "flow_bl")
    possible_registers.set("r12",None, origin = "flow_bl")
    return (possible_registers,possible_flags)

def vt_flow_cb( ins, frame, possible_registers, possible_flags , executes ):
    if( vdb.asm.asm_explain.value ):
        if( ins.conditional_jump ):
            _,_,ex = flag_conditions.get(ins.conditional_suffix,(0,0,ins.conditional_suffix))
            ins.add_explanation(f"Compare and branch on {ex}")
        else:
            ins.add_explanation("Compare and branch unconditionally? that exists?")

    # For ARM Cortex-M, cb is a compare and branch instruction
    # Flags are set based on the compare
    # This is a placeholder for actual flag setting logic
    possible_flags.unset( [ "N", "Z", "C", "V" ] )
    return (possible_registers,possible_flags)

def vt_flow_b( ins, frame, possible_registers, possible_flags , executes ):
    if( vdb.asm.asm_explain.value ):
        if( ins.conditional_jump ):
            _,_,ex = flag_conditions.get(ins.conditional_suffix,"??")
            ins.add_explanation(f"Branch conditionally if {ex}")
        else:
            if( ins.address in ins.targets ):
                ins.add_explanation("Branch unconditionally (infinte loop)")
            else:
                ins.add_explanation("Branch unconditionally")

    if( vdb.asm.annotate_jumps.value ):
        if( ins.conditional_jump ):
            csuf = ins.conditional_suffix
            if( csuf is None ):
                ins.add_extra("Could not extract conditional suffix")

            taken,extrastring = vdb.asm.flag_check( csuf , possible_flags, flag_conditions )
            if( taken is not None ):
                if( taken ):
                    ins.add_extra(f"branch taken" + extrastring)
                else:
                    ins.add_extra(f"branch NOT taken" + extrastring)
            else:
                ins.add_extra(f"Unhandled conditional branch: {extrastring}")

    return (possible_registers,possible_flags)

def vt_flow_push( ins, frame, possible_registers, possible_flags , executes ):
    vl,rname,_ = possible_registers.get("sp")
    if( vl is not None ):
        nargs = len(ins.args)
        vl = int(vl) - nargs*( vdb.arch.pointer_size // 8 )
        possible_registers.set(rname,vl,origin="flow_push")
    else:
        possible_registers.set(rname,None,origin = "flow_push")

    for a in ins.arguments:
        a.target = False
        a.reset_argspec()
    ins.add_explanation(f"Push registers {', '.join(ins.args)} to the stack")

    # no flags affected
    return ( possible_registers, possible_flags )

def vt_flow_pop( ins, frame, possible_registers, possible_flags , executes ):
    vl,rname,_ = possible_registers.get("sp")
    if( vl is not None ):
        nargs = len(ins.args)
        vl = int(vl) + nargs*( vdb.arch.pointer_size // 8 )
        possible_registers.set(rname,vl,origin="flow_pop")
    else:
        possible_registers.set(rname,None,origin = "flow_pop")

    for a in ins.arguments:
        a.target = False
        a.reset_argspec()
        possible_registers.set( a.register, None )
    ins.add_explanation(f"Pops registers {', '.join(ins.args)} from the stack")

    # no flags affected
    return ( possible_registers, possible_flags )

def vt_flow_cpsid( ins, frame, possible_registers, possible_flags , executes ):
    arg = str(ins.arguments[0])
    match arg:
        case "i":
            ins.add_explanation("Disables interrupts by setting PRIMASK")
        case "f":
            ins.add_explanation("Sets FAULTMASK")
        case _:
            ins.add_explanation(f"Unknown mask flag {arg}")
    # XXX Change the mask registers? Guess the exact bits depend on the arch?
    return ( possible_registers, possible_flags )

def vt_flow_cpsie( ins, frame, possible_registers, possible_flags , executes ):
    arg = str(ins.arguments[0])
    match arg:
        case "i":
            ins.add_explanation("Enables interrupts by clearing PRIMASK")
        case "f":
            ins.add_explanation("Clears FAULTMASK")
        case _:
            ins.add_explanation(f"Unknown mask flag {arg}")
    # XXX Change the mask registers? Guess the exact bits depend on the arch?
    return ( possible_registers, possible_flags )

def _arm_ldm_stm( ins, frame, possible_registers, possible_flags , executes ):
    # Shared implementation for ldmia/ldmib/ldmia/ldmda/stmia/stmib/stmda/stmdb
    # (and their .w Thumb-2 forms). The base register is arguments[0] and is
    # written back when it carries a "!" (arguments[0].writeback).
    #
    # Addressing per the ARM ARM (r = base value before the instruction):
    #   IA (ldmia/stmia, pre-increment):  transfers at r + 4*i, final address r + 4*n
    #   IB (ldmib/stmib, post-increment): transfers at r + 4*i, final address r + 4*(n-1)
    #   DA (ldmda/stmda, pre-decrement):  transfers at r - 4*i, final address r - 4*n
    #   DB (ldmdb/stmdb, post-decrement): transfers at r - 4*i, final address r - 4*(n-1)
    # (i = 0..n-1, in ascending hardware register order; the assembler sorts
    #  the register list, which is the order the transfers happen in)
    mnem = ins.mnemonic.removesuffix(".w")
    is_load = mnem.startswith("ldm")
    if( is_load ):
        base = mnem[3:]
        origin = "flow_ldm"
        what = "Load Multiple"
    else:
        base = mnem[3:]
        origin = "flow_stm"
        what = "Store Multiple"
    mode_name = { "ia": "Increment After (pre-increment)",
                  "ib": "Increment Before (post-increment)",
                  "da": "Decrement After (pre-decrement)",
                  "db": "Decrement Before (post-decrement)" }.get( base, base )
    base_reg = arm_reg_name( ins.arguments[0].register )
    writeback = ins.arguments[0].writeback

    regs = []
    for r in ins.arguments[1:]:
        name = arm_reg_name( r.register )
        if( name is not None ):
            regs.append(name)

    r,_,_ = possible_registers.get( base_reg )
    n = len(regs)

    extext = _format_unknown( f"{what} ({mode_name}) {': ' if is_load else ''}{', '.join(regs) if regs else ''} {'' if is_load else 'from '}base {0}", ( r, "{:#0x}" ))

    if( r is None ):
        for name in regs:
            possible_registers.set( name, None, origin = origin )
        if( writeback ):
            possible_registers.set( base_reg, None, origin = origin )
        ins.add_explanation( extext + f", base {base_reg} unknown so all values unknown" )
        return ( possible_registers, possible_flags )

    step = 4
    if( n ):
        # pre-decrement (DA) and post-decrement (DB) address downward
        if( base in ( "da", "db" ) ):
            addr_i = lambda i: r - step * i
            final = r - step * ( n if base == "da" else n - 1 )
        else:
            addr_i = lambda i: r + step * i
            final = r + step * ( n if base == "ia" else n - 1 )
    else:
        addr_i = lambda i: r
        final = r

    if( is_load ):
        for i, name in enumerate(regs):
            if( name == "pc" ):
                possible_registers.set( name, None, origin = origin )
                continue
            val = None
            try:
                mv = vdb.memory.read( addr_i(i), 4 )
                if( mv is not None ):
                    val = int.from_bytes( bytes(mv), "little" ) & 0xffffffff
            except:
                val = None
            possible_registers.set( name, val, origin = origin )
            if( val is not None ):
                ins.loads_from.add( addr_i(i) )
        if( n ):
            extext += f", from addresses {addr_i(0):#0x} .. {addr_i(n-1):#0x}"
        if( "pc" in regs ):
            extext += ", pc is in the register list, this acts like a branch"
    else:
        for i, name in enumerate(regs):
            rval,_,_ = possible_registers.get( name )
            if( rval is not None ):
                try:
                    vdb.memory.write( addr_i(i), ( rval & 0xffffffff ).to_bytes( 4, "little" ) )
                except:
                    pass
                extext += f", {name}={rval:#0x} to {addr_i(i):#0x}"

    if( writeback ):
        possible_registers.set( base_reg, final, origin = origin )
        extext += f", writes back {base_reg}={final:#0x}"

    ins.add_explanation(extext)
    return ( possible_registers, possible_flags )

def vt_flow_ldm( ins, frame, possible_registers, possible_flags , executes ):
    return _arm_ldm_stm( ins, frame, possible_registers, possible_flags, executes )

def vt_flow_stm( ins, frame, possible_registers, possible_flags , executes ):
    return _arm_ldm_stm( ins, frame, possible_registers, possible_flags, executes )

def current_flags( frame ):
    for cand in [ "fpscr", "xpsr", "xPSR", "apsr" ]:
        try:
            return vdb.asm.current_flags(frame,cand)
        except:
            return vdb.asm.current_flags(frame,"apsr")

# Computes a string for comparison with assembler load arguments to determine a possible load of a local variable
# without knowing the register value
def var_expression( offset, register ):
    ret = f"[{register}, #{offset}]"
#    print(f"var expression {ret=}")
    return ret
# vim: tabstop=4 shiftwidth=4 expandtab ft=python
