#!/usr/bin/env python3

import re
import struct
import sys

import gdb
import os

import vdb.asm

name = "x86"

call_preserved_registers = [ "rbx", "rsp", "rbp", "r12", "r13", "r14", "r15" ]

# Maps every condition name (with "j" prefix) to the canonical mnemonic of
# its jconditions key. Every value is j<key> where <key> is in jconditions,
# so one lookup resolves any synonym. Semantics (Intel/AT&T alias table):
#   e/eq/z: ZF            ne/nz: !ZF
#   b/c/cz/cc: CF         nb/nc/hi: !CF         jnae: !CF (not above-or-equal)
#   lo/los/be/na: CF|ZF   a/nbe: !CF&!ZF
#   l/lt/nge/nl: SF!=OF   ge/gei/geu: SF==OF
#   le/lei/leu/ng/less: ZF|SF!=OF   g/gt/nle/nlt/sgt: !ZF&SF==OF
#   p/pe: PF              np/po: !PF
#   s: SF                 ns: !SF
#   o: OF                 no: !OF
# jcxz/jecxz map to a non-jconditions sentinel: they depend on a counter, so
# condition_key() returns None (flag-only check impossible).
jaliases = {
        "je"   : "je",
        "jeq"  : "je",
        "jz"   : "je",
        "jne"  : "jne",
        "jnz"  : "jne",
        "jb"   : "jb",
        "jc"   : "jb",
        "jcc"  : "jb",
        "jcs"  : "jb",
        "jcz"  : "jb",
        "jnae" : "jnb",
        "jnb"  : "jnb",
        "jnc"  : "jnb",
        "jhi"  : "jnb",
        "jae"  : "jnb",
        "ja"   : "jnb",
        "jna"  : "jna",
        "jlo"  : "jna",
        "jlos" : "jna",
        "jbe"  : "jna",
        "jnbe" : "jna",
        "jl"   : "jl",
        "jlt"  : "jl",
        "jnge" : "jl",
        "jnl"  : "jl",
        "jge"  : "jge",
        "jgei" : "jge",
        "jgeu" : "jge",
        "jsge" : "jge",
        "jle"  : "jle",
        "jlei" : "jle",
        "jleu" : "jle",
        "jng"  : "jle",
        "jless": "jle",
        "jg"   : "jg",
        "jgt"  : "jg",
        "jnle" : "jg",
        "jnlt" : "jg",
        "jsgt" : "jg",
        "jp"   : "jp",
        "jpe"  : "jp",
        "jnp"  : "jnp",
        "jpo"  : "jnp",
        "js"   : "js",
        "jns"  : "jns",
        "jo"   : "jo",
        "jno"  : "jno",
        "jcxz" : "jcxz",
        "jecxz": "jcxz",
        }

# FLAG, FLAG, bool => (FLAG == FLAG) == bool

jconditions = {
        "e"  : ( False, [ ( "ZF", 1, True ) ], "" ),
        "ne" : ( False, [ ( "ZF", 0, True ) ], "" ),
        "b"  : ( False, [ ( "CF", 1, True ) ], "" ),
        "nb" : ( False, [ ( "CF", 0, True ) ], "" ),
        "a"  : ( False, [ ( "ZF", 0, True ), ( "CF", 0, True ) ], "" ),
        "na" : ( True,  [ ( "CF", 1, True ), ( "ZF", 1, True ) ], "" ),
        "l"  : ( False, [ ( "SF","OF", False ) ], "" ),
        "ge" : ( False, [ ( "SF","OF", True ) ], "" ),
        "le" : ( True,  [ ( "ZF", 1, True ), ( "SF","OF", False ) ], "" ),
        "g"  : ( False, [ ( "ZF", 0, True ), ( "SF","OF", True ) ], "" ),
        "p"  : ( False, [ ( "PF", 1, True ) ], "" ),
        "np" : ( False, [ ( "PF", 0, True ) ], "" ),
        "s"  : ( False, [ ( "SF", 1, True ) ], "" ),
        "ns" : ( False, [ ( "SF", 0, True ) ], "" ),
        "o"  : ( False, [ ( "OF", 1, True ) ], "" ),
        "no" : ( False, [ ( "OF", 0, True ) ], "" ),

        } # All others not supported yet due to no support for these flags yet

# Maps a condition suffix (without the leading "j", e.g. "nc") to its
# jconditions key, resolving the jump-style aliases (e.g. "nc" -> "nb").
# Returns None for suffixes with no flag check (e.g. "cxz" — needs a count
# value) or unknown ones.
def condition_key( suffix ):
    key = jaliases.get( "j" + suffix, "j" + suffix )
    key = key[1:] # jaliases values (and the fallback) carry the "j" prefix,
                  # jconditions keys do not
    if( key in jconditions ):
        return key
    return None

prefixes = set([ "rep","repe","repz","repne","repnz", "lock", "bnd", "cs", "ss", "ds", "es", "fs", "gs", "notrack", "data16", "rex" ])
return_mnemonics = set (["ret","retq","iret"])
conditional_jump_mnemonics = set([ "jo", "jno", "js", "jns", "je", "jz", "jne", "jnz", "jb", "jnae", "jc", "jnb","jae","jnc","jbe","jna","ja","jnbe","jl","jng","jge","jnl","jle","jng","jg","jnle","jp","jnle","jp","jpe","jnp","jpo","jcxz","jecxz" ])
unconditional_jump_mnemonics = set([ "jmp", "jmpq" ] )
call_mnemonics = set(["call","callq","int"])

_x86_class_res = [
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
        ]

# Should arch setup change these? A module getting a "setup" call for the flavor?
base_pointer = "rbp" # XXX what for 32bit?
stack_pointer = "rsp"
argument_registers = [ "rdi", "rsi", "rdx", "rcx", "r8", "r9" ]

class asm_arg(vdb.asm.asm_arg_base):

    @vdb.overrides
    def parse( self, arg ):
#        vdb.util.bark() # print("BARK")
#        print("arg = '%s'" % (arg,) )
        oarg = arg
        if( arg.find(":") != -1 ):
            pf = arg.split(":")
            arg = pf[1]
            self.prefix = pf[0][1:]
#        print("self.prefix = '%s'" % (self.prefix,) )
#        print("arg = '%s'" % (arg,) )

        if( arg[0] == "*" ):
            self.asterisk = True
            arg = arg[1:]

        if( arg[-1] == ")" ):
            self.dereference = True
            if( arg[0] == "(" ):
                arg = arg[1:-1]
            else:
                argv = arg.split("(")
#                print("argv = '%s'" % (argv,) )
                po = argv[0]
#                print("po = '%s'" % (po,) )
                if( po == "%st" and len(argv) == 2 and argv[1].rstrip(")").strip().isdigit() ):
                    # x87 stack top register: %st / %st(0) .. %st(7).
                    # Not a memory operand — tracked as a flat register name
                    # (st0..st7, the stack top) holding the 80-bit value's
                    # low 64 bits.
                    self.streg = "st" + argv[1].rstrip(")").strip()
                    self.dereference = False
                    self.register = self.streg
                    self._starg = oarg
                    self._check(oarg)
                    return
                if( po[0] == "%" ):
                    if( po[-1] == ":" ):
                        self.prefix = po[1:-1]
                else:
                    self.offset_raw = po
                    self.offset = vdb.util.rxint(po)
#                    print("self.offset = '%s'" % (self.offset,) )
                arg = argv[1][:-1]
#                print("arg = '%s'" % (arg,) )
                marg = arg.split(",")
#                print("marg = '%s'" % (marg,) )
                if( len(marg) == 2 ):
                    self._check(oarg)
                elif( len(marg) == 3):
                    if( len(marg[0]) > 0 ):
                        self.add_register = marg[0][1:]
#                        print("self.add_register = '%s'" % (self.add_register,) )
                    self.register = marg[1][1:]
                    self.multiplier = vdb.util.rxint(marg[2])
                    self._check(oarg)
                    return

        if( arg == "%st" ):
            # x87 stack top register, bare form
            self.streg = "st0"
            self.register = "st0"
            self._starg = oarg
            self._check(oarg)
            return

        if( arg[0] == "%" ):
            self.register = arg[1:]
#            print("self.register = '%s'" % (self.register,) )

        if( arg[0] == "$" ):
            if( arg.startswith("$0x") ):
                self.immediate_hex = True
            self.immediate = vdb.util.rxint( arg[1:] )

        if( arg.startswith("0x") ):
            self.jmp_target = vdb.util.rxint( arg )
#        print("self.jmp_target = '%s'" % (self.jmp_target,) )
        self._check(oarg)

    def __str__( self ):
        ret = ""
        if( self.asterisk ):
            ret +=  "*"
        if( self.prefix is not None ):
            ret += f"%{self.prefix}:"
        if( self.offset is not None ):
            ret += getattr( self, "offset_raw", None ) or f"{self.offset:#0x}"
        if( self.dereference ):
            ret += "("
            if( self.multiplier is not None ):
                if( self.add_register is not None ):
                    ret += "%" + self.add_register
                ret += ","
            ret += "%" + self.register
            if( self.multiplier is not None ):
                ret += f",{self.multiplier}"
            ret += ")"
        elif( getattr( self, "streg", None ) is not None ):
            ret += getattr( self, "_starg", None ) or ( f"%st({self.streg[2:]})" if self.streg != "st0" else "%st" )
        elif( self.register is not None ):
            ret += "%" + self.register
        if( self.immediate is not None ):
            if( self.immediate_hex ):
                ret += f"${self.immediate:#0x}"
            else:
                ret += f"${self.immediate}"
        if( self.jmp_target is not None ):
            ret += f"{self.jmp_target:#0x}"
        return ret

class instruction( vdb.asm.instruction_base ):

    class_res = vdb.asm.instruction_base.compile_class_res( _x86_class_res )
    class_cache = {}


    # line: the assembler text line
    # m: the match of the linere regular expression
    def __init__( self, line, m, oldins, function_range, cs = None ):
        super().__init__()
        self.cs = cs
        self.parse(line,m,oldins)

    jmpre = re.compile(r"^\*(0x[0-9a-fA-F]*)\(.*")
    last_cmp_immediate = 1

    @vdb.overrides
    # XXX We need to implement cmov here
    def executes( self, flags ):
        # setcc: ALWAYS executes — the condition only decides the value
        # (1 or 0), never whether the instruction runs. Must return
        # (True,True): (True,False) would make maybe_execute discard the
        # flow's register write (the "conditional not taken" path). The
        # X marker (green=1/red=0) is set from the condition in
        # vt_flow_set instead (last_executed).
        if( self.mnemonic.startswith("set") ):
            return (True,True)
        # jcc: mark the condition as known so the execution X shows the
        # taken-ness; the flow (vt_flow_j) annotates and routes
        if( self.conditional_jump ):
            suffix = condition_key( self.mnemonic[1:] )
            if( suffix is not None ):
                taken,extrastring = vdb.asm.flag_check( suffix, flags, jconditions )
                return (True,taken)
            return (True,None)
        if( self.conditional ):
            return (False,True)
        else:
            return (False,True)

    @vdb.overrides
    def parse( self, line, m, oldins ) -> "instruction":
#        print(f"parse( {line=}, {m=}, {oldins=} )")
        tokens = self.parse_common( line, m, oldins )

#        print("tokens = '%s'" % tokens )
        # the dissamble version without <line+>

        xtokens = []
#            print("tokens = '%s'" % tokens )
        # This pastes the next token to the previous one when it ends with a , as this always means they belong together
        while len(tokens) > 0:
            tok = tokens[0]
            if( len(xtokens) > 0 and xtokens[-1].endswith(",") ):
                xtokens[-1] += tok
            else:
                xtokens.append(tok)
            tokens = tokens[1:]
#        print("xtokens = '%s'" % xtokens )
        tokens = xtokens

        tpos = 0
        ibytes = []
#            print("tpos = '%s'" % (tpos,) )
#            print("tokens = '%s'" % (tokens,) )
        # Different asm dialects have different ways to show the bytes, x86 shows them in as single bytes with spaces
        # XXX When doing arm check if we can have a function and just pass the regex
        while( tpos < len(tokens) ):
            tok = tokens[tpos]
            if( self.bytere.match(tok) ):
#                print(f"bytes: {tok}")
                ibytes.append( tok )
                tpos += 1
            else:
                break
#        print("ibytes= '%s'" % (ibytes,) )
#        print(f"{tpos=}")
        self.bytes = ibytes

        tokens = tokens[tpos:]
#        print(f"{tokens=}")
        # Now there should be the instruction

        tpos = 0
        # instruction is menmonic or prefix + mnemonic, easiest way is to know about all prefixes and check if its one
        while( tokens[tpos] in prefixes ):
            self.prefixes.append( tokens[tpos] )
            tpos += 1
        # Next the mnemonic
        self.mnemonic = tokens[tpos]
        tpos += 1
        # After the mnemonic there is possibly some arguments (there are mnemonics without arguments)
        if( len(tokens) > tpos ):
            self.args = vdb.asm.split_args(tokens[tpos])
            self.args_string = tokens[tpos]
            tpos += 1
#        print(f"{self.args_string=}")
#        print(f"{self.args=}")

        # Parse the arguments into argument objects
        if( self.args is not None and len(self.arguments) == 0 ):
            # mov $0x18,%edi means load 0x18 into %edi, thus the second is the target. For more the last one is always
            # marked.
            for a in self.args:
                self.arguments.append( asm_arg(False,a) )
            if( len(self.arguments) > 0 ):
                self.arguments[-1].target = True

        self._apply_capstone( )

        if( self.mnemonic in return_mnemonics ):
            self.return_ = True

        # For comparison mnemonics
        if( self.mnemonic.startswith("cmp") ):
            m = re.search(self.cmpre,self.args_string)
#                print("m = '%s'" % m )
            if( m is not None ):
                cmparg = m.group(1)
                instruction.last_cmp_immediate = vdb.util.xint(cmparg)

        # Any jump or call?
        if( self.mnemonic in conditional_jump_mnemonics ):
            self.conditional_jump = True
            self.conditional = True
            self.jump = True
        elif( self.mnemonic in call_mnemonics ):
            self.call = True
            self.jump = True
        elif( self.mnemonic in unconditional_jump_mnemonics ):
            self.unconditional_jump = True
            self.jump = True



        # After the argument there is still something. It grew over the years how we handle that, but from now on lets
        # try to unify things.
        # for x86 gdb seems to output:
        # - "# 0xdeadbeef" or "# 0xdeadbeef <symbol>" (or <symbol+offset> for functions) for arguments that use # %rip/%eip
        # - <symbol> or <symbol+offset> for jump/call instructions
        if( len(tokens) > tpos ):
#                print("tokens = '%s'" % (tokens,) )
#                print("tokens[tpos] = '%s'" % tokens[tpos] )
            if( tokens[tpos] == "#" ):
                self.reference.append( " ".join(tokens[tpos+1:]) )
                self.raw_reference = " ".join(tokens[tpos+1:])
#                    print("self.reference = '%s'" % self.reference )
            elif( tokens[tpos].startswith("<") ):
                if( not self.jump ):
                    print(f"{line=} has jump target annotation but was not detected any jumping/calling instruction previously")
#                    self.conditional_jump = True
#                    print("TARGET ADD '%s'" % tokens[tpos-1])
                self.target_name = " ".join(tokens[tpos:])
                self.raw_target = " ".join(tokens[tpos:]) # And never change it anymore
            else:
                print(f"{line=} has unknown annotation")
#            elif( self.mnemonic in conditional_jump_mnemonics ):

        # What kind of target do we jump to?
        if( self.jump ):
            # Check if this is maybe just an address
            try:
                self.targets.add(vdb.util.xint(self.args[0]))
            except ValueError:
                pass
#            print(f"{self.jmpre}.search({self.args[0]})")
            # Check if it some kind of dereference (starts with *)
            m = self.jmpre.search(self.args[0])
#            print(f"{m=}")

            if( m is not None ):
                a = self.arguments[0]
#                print(f"{a=}")
                # Pretend these are the only registers known is the various versions of ip/pc
                next_ip = self.address + len(self.bytes) # on x86 the current rip value is already pointing to the next instruction

                pc_registers = vdb.asm.register_set()
                pc_registers.set( "rip" , next_ip)
                pc_registers.set( "eip" , next_ip)
                pc_registers.set( "ip" , next_ip)
                pc_registers.set( "pc" , next_ip)
                # If this is of the usual type of "jmp *0xdeadbeef(%rip)" then this gets the address to jump to
                ival,iaddr,_ = a.value(pc_registers)

                # Since its dereferenced, its the value we are after
                if( ival is not None ):
                    self.targets.add( vdb.util.xint(ival) )
#                print(f"ival = {int(ival):#0x}" if ival is not None else "ival = None")
#                print(f"iaddr = {int(iaddr):#0x}" if iaddr is not None else "iaddr = None")
                table = m.group(1)
                cnt = 0
#                print(f"{table=}")
                # If its not pc based, it likely is based on another register. It usually some index into a table.
                # XXX Find a testcase for this
                # If its just of the form "jmp *rax" we can't do much about it here
                # XXX In the vt_flow part, when the register value is known, add the target
                while True:
                    try:
                        jmpval = gdb.parse_and_eval(f"*((void**){table}+{cnt})")
#                        print("jmpval = '%s'" % jmpval )
                        if( jmpval == 0 ):
                            break
                    except gdb.MemoryError:
                        break
                    # This is a little hack, usually the last cmp governs the default case of a switch/case computed
                    # jump
                    if( cnt > instruction.last_cmp_immediate ):
                        break
#                        print("last_cmp_immediate = '%s'" % last_cmp_immediate )
                    self.targets.add(int(jmpval))
                    cnt += 1
                self.reference.append( f"{len(self.targets)} computed jump targets " ) # + str(self.targets)
#                    print("jmpval = '%s'" % jmpval )
#                    print("m = '%s'" % m )
#                    print("m.group(1) = '%s'" % m.group(1) )
#                    print("self = '%s'" % self )
            else:
                try:
                    self.targets.add(vdb.util.xint(tokens[tpos-1]))
                except:
                    pass

        if( self.jump and len(self.targets) == 0 ):
            print(f"WARNING {line=} has no targets")

        self.iclass = self.mnemonic_class( self.mnemonic )

#            print("tokens = '%s'" % tokens[tpos:] )

        # XXX Should we add jumps here too?
        if( self.mnemonic.startswith( ("cmov","set","loop") ) ):
            self.conditional = True
        # Previous insstruction "falls through" to this one, except:
        # - its a ret(urn)
        # - its an unconditional jump
        if( oldins is not None and not oldins.return_ and not oldins.unconditional_jump ):
            oldins.next = self
            self.previous = oldins
        oldins = self
        return self

    def _apply_capstone( self ):
        # When a capstone decode of this line is available, use its
        # structured operands where the text parser is fragile (regs, imms).
        # Display and dispatch always come from the gdb text (self.line,
        # self.mnemonic) — never from capstone. Any mismatch logs, never raises.
        cs = self.cs
        if( cs is None or cs.operands is None ):
            return
        import capstone
        lvl = 2 if vdb.asm.capstone_debug.value else 4
        if( len(self.bytes) != cs.size ):
            vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: text bytes {len(self.bytes)} != capstone size {cs.size}",level=lvl)
        # gdb drops the size suffix (mov vs movq), capstone keeps it
        if( self.mnemonic != cs.mnemonic and self.mnemonic.rstrip("qbwl") != cs.mnemonic.rstrip("qbwl") ):
            vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: text mnemonic '{self.mnemonic}' != capstone '{cs.mnemonic}'",level=lvl)
        if( len(cs.operands) != len(self.arguments) ):
            vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: {len(cs.operands)} operands != {len(self.arguments)} text args, keeping text parsing",level=lvl)
            return
        for arg, op in zip( self.arguments, cs.operands ):
            try:
                # Type-mismatch guard: the text parser committed this operand to
                # a definite kind but capstone decoded a different kind — the
                # bytes do not back up the text (hand-crafted mock data). Never
                # clobber a committed field.
                if( ( op.type == capstone.CS_OP_REG and arg.immediate is not None and arg.register is None )
                    or ( op.type == capstone.CS_OP_IMM and arg.register is not None )
                    or ( op.type == capstone.CS_OP_MEM and not arg.dereference ) ):
                    vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: operand type mismatch (text vs capstone), keeping text parsing",level=lvl)
                    continue
                if( op.type == capstone.CS_OP_REG ):
                    arg.register = cs.reg_name( op.reg )
                elif( op.type == capstone.CS_OP_IMM ):
                    arg.immediate = int( op.imm )
                    arg.immediate_hex = False
                # MEM: the text parser already fills base/index/scale/disp
                # in the same convention capstone uses; the sim only
                # consumes register+offset — keep the text-parsed fields.
            except Exception:
                vdb.log(f"capstone: {self.mnemonic} @ {self.address:#x}: operand overwrite failed, keeping text parsing for it",level=lvl)
                continue
            arg._bitsize = vdb.register.register_size( arg.register )


bit_counts = bytes(bin(x).count("1") for x in range(256))
# for the "according to the result" flags
def set_flags_result( flag_set, result, arg = None, val = None ):
#        vdb.util.bark() # print("BARK")
    if( result < 0 ):
        if( arg is not None and ( bs := arg.bitsize ) is not None ):
            result += (1 << bs)

#        print("result = '%s'" % (result,) )
    # x86 sub-register ops truncate to the operand width: mask the result
    # so ZF reflects the whole operand (addl $1,%eax on 0xffffffff wraps to 0)
    if( arg is not None and ( bs := arg.bitsize ) is not None ):
        result &= ( (1 << bs) - 1 )
    lsb = result & 0xFF
    bcnt = bit_counts[lsb]
    flag_set.set("PF", int( bcnt & 1 == 0 ) )
    flag_set.set("ZF", int(result == 0) )
    if( arg is not None and ( bs := arg.bitsize ) is not None ):
        # SF = sign bit of result
        sbit = ( 1 << (bs-1) )
        flag_set.set("SF", int( (result & sbit) != 0  ))
        # OF sign bit of arg/val != sign bit of result
        if( val is not None ):
            flag_set.set("OF", int( (result & sbit) != (val & sbit) ) )

def vt_flow_j( ins, frame, possible_registers, possible_flags , executes ):
    if( not vdb.asm.annotate_jumps.value ):
        return (possible_registers,possible_flags)

    mnemonic = jaliases.get( ins.mnemonic, ins.mnemonic )
    mnemonic = mnemonic[1:] # cut of the "j"
    suffix = condition_key( mnemonic )
    if( suffix is None ):
        ins.add_extra(f"Unhandled conditional jump: condition {mnemonic} unknown")
        return ( possible_registers, possible_flags )

    taken,extrastring = vdb.asm.flag_check( suffix, possible_flags, jconditions )
    if( taken is not None ):
        if( taken ):
            ins.add_extra(f"Jump taken" + extrastring)
        else:
            ins.add_extra(f"Jump NOT taken" + extrastring)
    else:
        ins.add_extra(f"Unhandled conditional jump: {extrastring}")
#        print("extrastring = '%s'" % (extrastring,) )
#        print("possible_flags = '%s'" % (possible_flags,) )

    return ( possible_registers, possible_flags )

def vt_flow_set( ins, frame, possible_registers, possible_flags , executes ):
    # setcc dest: ALWAYS executes (it is NOT a conditionally-executed
    # instruction) — it stores the value of the condition, 1 or 0, in dest.
    # "Conditional" only describes the value, not the execution. Unknown
    # flag(s) => the written byte is 1 or 0 (unknown); the upper bytes of
    # dest stay what they were.
    # Dispatched for the whole family (sete/setne/setb/...) via the
    # longest-prefix synthesis; the suffix is the same condition set as jcc.
    mnemonic = ins.mnemonic[3:] # cut off the "set"
    # condition_key maps the suffix through the jump aliases to a jconditions
    # key (e.g. "na" -> "na", "nc" -> "nb"); None for unknown/counter-based
    # suffixes, in which case flag_check reports "unknown" and we treat the
    # written byte as unknown
    suffix = condition_key( mnemonic )

    taken,extrastring = vdb.asm.flag_check( suffix, possible_flags, jconditions )

    # X marker: green=condition true, red=false, yellow=? (flag unknown).
    # executes() reports setcc as "definitely executed" (see there), so we
    # overwrite the marker here with the actual condition value.
    ins.last_executed = taken

    dest = ins.arguments[0]
    dreg = dest.register
    if( dest.dereference ):
        ins.unhandled = True
        ins.add_explanation("Set with memory destination not handled")
        return ( possible_registers, possible_flags )

    # dest is a sub-register (e.g. setb %al): the CPU writes only that byte,
    # the upper bytes keep their value — merge into the tracked parent
    parent = None
    for r in vdb.asm.reg_alts( dreg ):
        if( r == dreg or vdb.register.register_size( r ) != 64 ):
            continue
        parent = r
        break
    if( parent is None ):
        # r8-r11 byte/half forms (r8b, sil, ...) have no alias tuple: the
        # parent is the name without the size suffix
        for cand in ( dreg[:-1], dreg[:1] + dreg[2:] ):
            if( vdb.register.register_size( cand ) == 64 ):
                parent = cand
                break

    if( taken is None ):
        # value unknown: if the parent is tracked we only lost the written
        # byte, so the whole 64-bit value is unknown; otherwise drop it
        if( parent is not None ):
            possible_registers.set( parent, None, origin = "flow_set" )
        else:
            possible_registers.set( dreg, None, origin = "flow_set" )
        ins.add_explanation(f"Set {dreg} to 1 or 0 depending on condition ({extrastring.strip()}) — flag unknown, value unknown")
        return ( possible_registers, possible_flags )

    val = 1 if taken else 0
    bs = vdb.register.register_size( dreg )
    if( parent is not None ):
        pv,_,_ =  possible_registers.get( parent )
        if( pv is None ):
            pv,_,_ =  possible_registers.get( dreg )
        if( pv is None ):
            possible_registers.set( parent, None, origin = "flow_set" )
            ins.add_explanation(f"Condition ({extrastring.strip()}) is {'true' if taken else 'false'}: sets {dreg} to {val} (upper bytes unknown)")
            return ( possible_registers, possible_flags )
        pv &= 0xFFFFFFFFFFFFFFFF
        byte_mask = ( 1 << bs ) - 1
        # A byte/half write to ANY gpr sub-register (legacy %al..%spl or
        # r8b..r15b) touches only that sub-register; the rest of the 64-bit
        # value is preserved. (The SDM "write to a 32-bit sub-register zeroes
        # the upper 32" rule does NOT apply to 8/16-bit writes — verified on
        # the CPU: %bl and %r14b both keep their upper bytes.)
        clear_bits = bs
        res = ( pv & ~ ( ( 1 << clear_bits ) - 1 ) ) | val
        possible_registers.set( parent, res, origin = "flow_set" )
    else:
        possible_registers.set( dreg, val, origin = "flow_set" )

    if( taken ):
        ins.add_explanation(f"Condition ({extrastring.strip()}) is true: sets {dreg} to 1")
    else:
        ins.add_explanation(f"Condition ({extrastring.strip()}) is false: sets {dreg} to 0")

    return ( possible_registers, possible_flags )

def vt_flow_push( ins, frame, possible_registers, possible_flags , executes ):
    vl,rname,_ = possible_registers.get("rsp")
    oldvl=vl
    if( vl is not None ):
        vl = int(vl) - ( vdb.arch.pointer_size // 8 )
        possible_registers.set(rname,vl,origin="flow_push")

    if( vdb.asm.vdb.asm.asm_explain.value ):
        pval,_,_ =  ins.arguments[0].value(possible_registers)
        if( pval is not None ):
            vls=f"({pval:#0x})"
        else:
            vls=""

        ex=f"Pushes value of {ins.args[0]}{vls} to the stack"
        if( oldvl is not None ):
            ex += f" @{oldvl:#0x}"
        ins.add_explanation(ex)
    # no flags affected
    return ( possible_registers, possible_flags )

def vt_flow_pop( ins, frame, possible_registers, possible_flags , executes ):
    vl,rname,_ = possible_registers.get("rsp")
    if( vl is not None ):
        vl = int(vl) + ( vdb.arch.pointer_size // 8 )
        possible_registers.set(rname,vl,origin="flow_pop")

    # no flags affected
    return ( possible_registers, possible_flags )

def vt_flow_mov( ins, frame, possible_registers, possible_flags , executes ):
    if( vdb.asm.debug_all(ins) ):
        print()
        vdb.util.bark() # print("BARK")


    if( vdb.asm.debug_all(ins) ):
        print("ins = '%s'" % (ins,) )
        print("ins.mnemonic = '%s'" % (ins.mnemonic,) )
        print("ins.args_string = '%s'" % (ins.args_string,) )
        print("ins.args = '%s'" % (ins.args,) )
        print("ins.arguments = '%s'" % (ins.arguments,) )

        print("possible_registers = '%s'" % (possible_registers,) )
        print("ins.possible_in_register_sets = '%s'" % (ins.possible_in_register_sets,) )
        print("ins.possible_out_register_sets = '%s'" % (ins.possible_out_register_sets,) )

    frm = ins.arguments[0]
    to  = ins.arguments[1]

    frmval,_,_ =  frm.value( possible_registers )
    toval,toloc,_ = to.value( possible_registers )
    # the new register value will...
    if( not to.dereference ):
        # We ignore any (initial frame setup) move of rsp to rbp to keep the value intact
        # XXX if we do it that way we can also from here on (backwards?) assume rsp=rbp. (likely just after it we
        # sub something from rsp, we should support basic calculations too)
        if( frm.register != "rsp" or to.register != "rbp" ):
            possible_registers.set( to.register, frmval,origin="flow_mov" )
        # TODO We need to do this anyways when we are at a position before that move
        # TODO this all seems fishy, we need a testcase for when this matters. maybe only in backpropagation?
        possible_registers.set( to.register, frmval,origin="flow_mov" )
#        if( frm.register == "rsp" and to.register == "rbp" ):
#            if( toval is not None ):
#                possible_registers.set( "rsp", toval )
    to.specfilter("=")
    to.specfilter("%")

    if( vdb.asm.debug_all(ins) ):
        print("possible_registers = '%s'" % (possible_registers,) )
        print("ins.possible_in_register_sets = '%s'" % (ins.possible_in_register_sets,) )
        print("ins.possible_out_register_sets = '%s'" % (ins.possible_out_register_sets,) )


    if( vdb.asm.asm_explain.value ):
        frmstr=""
        if( frmval is not None ):
            frmstr=f"({frmval:#0x})"
        ex = ""
        if( frm.immediate is not None ):
            ex += f"Store immediate value {frm} "
        elif( frm.dereference ):
            ex += f"Store memory value at {frm}{frmstr} "
        else:
            ex += f"Store register value of {frm}{frmstr} "

        if( to.dereference ):
            memtgt=""
            if( toloc is not None ):
                memtgt=f"({toloc:#0x})"
            ex += f"in memory location {to}{memtgt}"
        else:
            ex += f"in register {to}"

        ins.add_explanation(ex)

    # no flags affected
    return ( possible_registers, possible_flags )

def vt_flow_jmp( ins, frame, possible_registers, possible_flags , executes ):
    # XXX If target of the jmp is dynamic we might want to (re)calculate it here
    # no flags affected
    tgtv,_,_ =  ins.arguments[0].value( possible_registers )
    if( tgtv is not None ):
        ins.targets.add(tgtv)
    ins.add_explanation("Jumps to the specified target address")
    return ( possible_registers, possible_flags )

def _shift_width( ins, which = 1 ):
    # operand width in bits; 64 when unknown. which=1 for the dest
    # (2-operand shifts/add/sub), which=0 for 1-operand forms (neg).
    args = ins.arguments
    if( which >= len(args) ):
        return 64
    return ( args[which].bitsize or 64 )

def _operand_value( arg, possible_registers ):
    # value( possible_registers ) plus a fallback for sub-registers:
    # setting %eax removes %rax from the set (register_set.set pops
    # all alt sizes), so a later %al read would be unknown even though
    # the full-size value is right there.
    val,_,_ =  arg.value( possible_registers )
    if( val is None and arg.register is not None ):
        for parent in vdb.asm.reg_alts( arg.register ):
            if( parent != arg.register ):
                pv = possible_registers.values.get( parent )
                if( pv is not None and pv[0] is not None ):
                    val = pv[0]
                    break
    return val

def vt_flow_shl( ins, frame, possible_registers, possible_flags , executes ):
    shifts,_,_ =  ins.arguments[0].value( possible_registers )
    tgtv,_,_ =  ins.arguments[1].value( possible_registers )

    bs = _shift_width( ins )
    if( tgtv is not None and shifts is not None ):
        nv = ( tgtv << shifts ) & ( (1 << bs) - 1 )
        # CF = last bit shifted out, OF = XOR of top bit and CF (signed only)
        possible_flags.set( "CF", int( (tgtv >> (bs - shifts)) & 1 ) if 0 < shifts < bs else 0 )
        possible_registers.set( ins.arguments[1].register, nv, origin="flow_shl" )
        set_flags_result( possible_flags, nv, ins.arguments[1], tgtv )
    ins.add_explanation("Shifts the value in the register left by the specified number of bits")
    return ( possible_registers, possible_flags )

def vt_flow_shr( ins, frame, possible_registers, possible_flags , executes ):
    shifts,_,_ =  ins.arguments[0].value( possible_registers )
    tgtv,_,_ =  ins.arguments[1].value( possible_registers )

    bs = _shift_width( ins )
    if( tgtv is not None and shifts is not None ):
        nv = ( tgtv & ( (1 << bs) - 1 ) ) >> shifts
        # CF = last bit shifted out
        possible_flags.set( "CF", int( (tgtv >> (shifts - 1)) & 1 ) if 0 < shifts < bs else 0 )
        possible_registers.set( ins.arguments[1].register, nv, origin="flow_shr" )
        set_flags_result( possible_flags, nv, ins.arguments[1], tgtv )
    ins.add_explanation("Shifts the value in the register right by the specified number of bits")
    return ( possible_registers, possible_flags )

def vt_flow_sar( ins, frame, possible_registers, possible_flags , executes ):
    shifts,_,_ =  ins.arguments[0].value( possible_registers )
    tgtv,_,_ =  ins.arguments[1].value( possible_registers )

    bs = _shift_width( ins )
    if( tgtv is not None and shifts is not None ):
        tgtu = tgtv & ( (1 << bs) - 1 )
        sgn = tgtu & ( 1 << (bs - 1) )
        if( shifts >= bs ):
            nv = ( 1 << bs ) - 1 if sgn else 0
        elif( sgn ):
            nv = ( tgtu >> shifts ) | ( ( 1 << bs ) - ( 1 << ( bs - shifts ) ) )
        else:
            nv = tgtu >> shifts
        # CF = last bit shifted out
        possible_flags.set( "CF", int( (tgtu >> (shifts - 1)) & 1 ) if 0 < shifts < bs else 0 )
        possible_registers.set( ins.arguments[1].register, nv, origin="flow_sar" )
        set_flags_result( possible_flags, nv, ins.arguments[1], tgtv )
    ins.add_explanation("Arithmetic (sign-preserving) shift right by the specified number of bits")
    return ( possible_registers, possible_flags )

def vt_flow_ror( ins, frame, possible_registers, possible_flags , executes ):
    shifts,_,_ =  ins.arguments[0].value( possible_registers )
    tgtv,_,_ =  ins.arguments[1].value( possible_registers )

    bs = _shift_width( ins )
    if( tgtv is not None and shifts is not None and 0 < shifts < bs ):
        tgtu = tgtv & ( (1 << bs) - 1 )
        nv = ( tgtu >> shifts ) | ( tgtu << ( bs - shifts ) )
        # CF = last bit shifted out (old bit bs-shifts)
        possible_flags.set( "CF", int( (tgtu >> (bs - shifts)) & 1 ) )
        possible_registers.set( ins.arguments[1].register, nv, origin="flow_ror" )
        set_flags_result( possible_flags, nv, ins.arguments[1], tgtv )
    ins.add_explanation("Rotates the value in the register right by the specified number of bits")
    return ( possible_registers, possible_flags )

def vt_flow_rol( ins, frame, possible_registers, possible_flags , executes ):
    shifts,_,_ =  ins.arguments[0].value( possible_registers )
    tgtv,_,_ =  ins.arguments[1].value( possible_registers )

    bs = _shift_width( ins )
    if( tgtv is not None and shifts is not None and 0 < shifts < bs ):
        tgtu = tgtv & ( (1 << bs) - 1 )
        nv = ( tgtu << shifts ) | ( tgtu >> ( bs - shifts ) )
        # CF = last bit shifted out (old bit shifts)
        possible_flags.set( "CF", int( (tgtu >> shifts) & 1 ) )
        possible_registers.set( ins.arguments[1].register, nv, origin="flow_rol" )
        set_flags_result( possible_flags, nv, ins.arguments[1], tgtv )
    ins.add_explanation("Rotates the value in the register left by the specified number of bits")
    return ( possible_registers, possible_flags )


def _addsub_flags( flag_set, a, b, bs, is_sub = False ):
    # CF/OF for add/sub at operand width bs. sub is computed as
    # a + (-b mod 2^bs): the carry out is then the borrow, and x86's
    # CF for sub is the INVERTED borrow (CF=1 iff unsigned a >= b).
    # OF = (a^r)&(b^r)&sbit is correct for both add and sub (unlike
    # set_flags_result's formula, which is add-only and 64-bit only).
    mask = ( 1 << bs ) - 1
    a = a & mask
    b = ( -b ) & mask if is_sub else ( b & mask )
    r = ( a + b ) & mask
    borrow = int( (a + b) > mask )
    overflow = int( ( (a ^ r) & (b ^ r) & ( 1 << (bs-1) ) ) != 0 )
    flag_set.set( "CF", 1 - borrow if is_sub else borrow )
    flag_set.set( "OF", overflow )

def vt_flow_sub( ins, frame, possible_registers, possible_flags , executes ):
    sub,_,_ =  ins.arguments[0].value( possible_registers )
    tgtv,_,_ =  ins.arguments[1].value( possible_registers )
    possible_flags.unset( [ "CF","OF","SF","ZF","AF","PF"] )
    nv = None
    bs = _shift_width( ins )
    if( tgtv is not None and sub is not None):
        # mask to the operand width: 32-bit ops zero the upper 32 bits
        nv = ( tgtv - sub ) & ( (1 << bs) - 1 )
        possible_registers.set( ins.arguments[1].register, nv, origin="flow_sub" )
        set_flags_result( possible_flags, nv, ins.arguments[1], tgtv )
        _addsub_flags( possible_flags, tgtv, sub, bs, is_sub = True )
    else:
        ins.arguments[0].argspec = ""

    if( vdb.asm.asm_explain.value ):
        nvs=""
        tvs=""
        if( nv is not None ):
            nvs=f"({nv:#0x})"
        if( tgtv is not None ):
            tvs=f"({tgtv:#0x})"
        ins.add_explanation( f"Subtracts {ins.args[0]} from {ins.args[1]}{tvs} and stores it in {ins.args[1]}{nvs}" )

    return ( possible_registers, possible_flags )


def vt_flow_add( ins, frame, possible_registers, possible_flags , executes ):
    add,_,_ =  ins.arguments[0].value( possible_registers )
    tgtv,_,_ =  ins.arguments[1].value( possible_registers )
    possible_flags.unset( [ "CF","OF","SF","ZF","AF","PF"] )
    nv = None
    bs = _shift_width( ins )
    if( tgtv is not None and add is not None):
        # mask to the operand width: 32-bit ops zero the upper 32 bits
        nv = ( tgtv + add ) & ( (1 << bs) - 1 )
        possible_registers.set( ins.arguments[1].register, nv,origin="flow_add" )
        set_flags_result( possible_flags, nv, ins.arguments[1], tgtv )
        _addsub_flags( possible_flags, tgtv, add, bs )
    else:
        possible_registers.set( ins.arguments[1].register, None )
        ins.arguments[0].argspec = ""

    if( vdb.asm.asm_explain.value ):
        nvs=""
        if( nv is not None ):
            nvs=f"({nv:#0x})"
        ins.add_explanation( f"Adds {ins.args[0]} to {ins.args[1]}{vdb.asm.format_unknown(tgtv,'({:#0x})','')} and stores it in {ins.args[1]}{vdb.asm.format_unknown(nv,'({:#0x})','')}" )

    return ( possible_registers, possible_flags )

def vt_flow_test( ins, frame, possible_registers, possible_flags , executes ):
#    print("ins = '%s'" % (ins,) )
    a0,_,_ =  ins.arguments[0].value( possible_registers )
    a1,_,_ =  ins.arguments[1].value( possible_registers )
    if( ins.arguments[0].arg_string != ins.arguments[1].arg_string ):
        ins.arguments[1].argspec += "%"
#    print("a0 = '%s'" % (a0,) )
#    print("a1 = '%s'" % (a1,) )
    possible_flags.unset( [ "SF","ZF","AF","PF"] )
    if( a0 is not None and a1 is not None ):
        t = a0 & a1
        set_flags_result( possible_flags,t,ins.arguments[1],a1)
        # XXX add SF and PF support as soon as some other place needs it
#        ins.possible_flag_sets.append( possible_flags )
    possible_flags.set("OF",0)
    possible_flags.set("CF",0)
    ins.add_explanation("Tests the values of the registers by performing a bitwise AND")
    return ( possible_registers, possible_flags )

def explain_xor( ins, v0, v1, t, args ):
    if( len(args) == 2 and args[0].register == args[1].register ):
        ins.add_explanation( f"Performs xor on register {args[0]} with itself, setting it to 0")
    else:
        v0s=""
        v1s=""
        ts =""
        if( v0 is not None ):
            v0s=f"({v0:#0x})"
        if( v1 is not None ):
            v1s=f"({v0:#0x})"
        if( t is not None ):
            ts=f"({t:#0x})"
        if( args[0].dereference ):
            a0loc = "memory location"
        else:
            a0loc = "register"
        if( args[1].dereference ):
            a1loc = "memory location"
        else:
            a1loc = "register"
        ins.add_explanation(f"Performs xor on {a0loc} {args[0]}{v0s} with {a1loc} {args[1]}{v1s} and storing the result in {a1loc} {args[1]}{ts}")


def vt_flow_pxor( ins, frame, possible_registers, possible_flags , executes ):
    args = ins.arguments
    v0=None
    v1=None
    t = None
    if( not args[1].dereference ):
        v0,_,_ =  args[0].value( possible_registers )
        v1,_,_ =  args[1].value( possible_registers )
        if( v0 is not None and v1 is not None ):
            t = v0 ^ v1
            possible_registers.set( args[1].register, t,origin="flow_pxor" )
        else: # no idea about the outcome, don't set it
            possible_registers.set( args[1].register, None )
        if( len(args) == 2 ):
            # xor zeroeing out a register
            if( args[0].register == args[1].register ):
                possible_registers.set( args[1].register ,0, origin="flow_pxor")
                args[0].specfilter("%")

    if( vdb.asm.asm_explain.value ):
        explain_xor(ins,v0,v1,t,args)

    return ( possible_registers, possible_flags )


XMM128 = 0xffffffffffffffffffffffffffffffffffffffffffffffff

def _xmm64( v ):
    # low 64-bit lane of a 128-bit xmm value
    return v & 0xffffffffffffffff

def _s64( v ):
    v &= 0xffffffffffffffff
    return v - 0x10000000000000000 if( v & 0x8000000000000000 ) else v

def _s32( v ):
    v &= 0xffffffff
    return v - 0x100000000 if( v & 0x80000000 ) else v

def _s16( v ):
    v &= 0xffff
    return v - 0x10000 if( v & 0x8000 ) else v

def _d64bits( v ):
    # the 64-bit IEEE-754 double bit pattern stored in the low lane of an
    # xmm register value
    return v & 0xffffffffffffffff

def _f64( v ):
    # v is either the raw bit pattern (int) or an already-converted float
    if( isinstance( v, float ) ):
        return v
    return struct.unpack( "<d", struct.pack( "<Q", v & 0xffffffffffffffff ) )[0]

def _f32( v ):
    if( isinstance( v, float ) ):
        return v
    return struct.unpack( "<f", struct.pack( "<I", v & 0xffffffff ) )[0]

def _d64pat( f ):
    if( isinstance( f, int ) ):
        return f & 0xffffffffffffffff
    return struct.unpack( "<Q", struct.pack( "<d", f ) )[0]

def _f32pat( f ):
    if( isinstance( f, int ) ):
        return f & 0xffffffff
    return struct.unpack( "<I", struct.pack( "<f", f ) )[0]

def vt_flow_comi( ins, frame, possible_registers, possible_flags , executes ):
    # comisd/ucomisd src, dst: compare the doubles in the low 64 bits,
    # setting CF/ZF/PF (ucomisd also marks unordered operands with PF)
    v0,_,_ = ins.arguments[0].value( possible_registers )
    v1,_,_ = ins.arguments[1].value( possible_registers )
    possible_flags.unset( [ "CF","ZF","PF" ] )
    if( v0 is not None and v1 is not None ):
        a = _f64( v0 )
        b = _f64( v1 )
        cf = 1 if( b < a ) else 0
        zf = 1 if( a == b ) else 0
        possible_flags.set( "CF", cf )
        possible_flags.set( "ZF", zf )
        possible_flags.set( "PF", 0 )
    return ( possible_registers, possible_flags )

def vt_flow_movapd( ins, frame, possible_registers, possible_flags , executes ):
    # movapd: full 128-bit xmm <-> xmm / mem <-> xmm move
    a0, a1 = ins.arguments
    if( a1.register and a1.register.startswith("xmm") ):
        # src -> xmm dst
        v0,fa,_ = a0.value( possible_registers )
        if( v0 is not None ):
            possible_registers.set( a1.register, v0 & XMM128, origin = "flow_movapd" )
        else:
            possible_registers.set( a1.register, None, origin = "flow_movapd" )
    elif( a0.register and a0.register.startswith("xmm") ):
        # xmm -> mem: write all 128 bits
        if( fa is not None ):
            v0,_,_ = a0.value( possible_registers )
            if( v0 is not None ):
                try:
                    vdb.memory.write( fa, ( v0 & XMM128 ).to_bytes( 16, "little" ) )
                except:
                    pass
    ins.add_explanation(f"Move 128-bit value between {a0} and {a1}")
    return ( possible_registers, possible_flags )

def vt_flow_movlpd( ins, frame, possible_registers, possible_flags , executes ):
    # movlpd: low 64-bit double between xmm and memory
    a0, a1 = ins.arguments
    if( a1.register and a1.register.startswith("xmm") ):
        # mem -> low double of xmm (upper 64 bits zeroed)
        v0,_,_ = a0.value( possible_registers )
        if( v0 is not None ):
            possible_registers.set( a1.register, v0 & 0xffffffffffffffff, origin = "flow_movlpd" )
        else:
            possible_registers.set( a1.register, None, origin = "flow_movlpd" )
    elif( a0.register and a0.register.startswith("xmm") ):
        # xmm -> mem: store the low 64 bits
        v0,fa,_ = a0.value( possible_registers )
        if( v0 is not None and fa is not None ):
            try:
                vdb.memory.write( fa, ( v0 & 0xffffffffffffffff ).to_bytes( 8, "little" ) )
            except:
                pass
    ins.add_explanation(f"Move the low double between {a0} and {a1}")
    return ( possible_registers, possible_flags )

def vt_flow_ucomi( ins, frame, possible_registers, possible_flags , executes ):
    # ucomisd / ucomiss — same flag semantics as the comi variants (PF marks
    # unordered; the corpus never feeds NaNs so no behavioral difference)
    return vt_flow_comi( ins, frame, possible_registers, possible_flags, executes )

def vt_flow_movsd( ins, frame, possible_registers, possible_flags , executes ):
    # movsd src, dst: low 64-bit double, zeroed into the upper 64 bits when
    # the destination is an xmm register
    a0, a1 = ins.arguments
    if( a1.register and a1.register.startswith("xmm") ):
        v0,_,_ = a0.value( possible_registers )
        if( v0 is not None ):
            possible_registers.set( a1.register, v0 & 0xffffffffffffffff, origin = "flow_movsd" )
        else:
            possible_registers.set( a1.register, None, origin = "flow_movsd" )
    elif( a0.register and a0.register.startswith("xmm") ):
        # xmm -> mem: store the low 64 bits
        v0,fa,_ = a0.value( possible_registers )
        if( v0 is not None and fa is not None ):
            try:
                vdb.memory.write( fa, ( v0 & 0xffffffffffffffff ).to_bytes( 8, "little" ) )
            except:
                pass
    ins.add_explanation(f"Move the low double between {a0} and {a1}")
    return ( possible_registers, possible_flags )

def _sd_op( ins, frame, possible_registers, possible_flags, op, name ):
    # {mul,div,add,sub}sd src, dst: low 64-bit double of dst (AT&T: src first)
    v0,_,_ = ins.arguments[0].value( possible_registers )
    v1,_,_ = ins.arguments[1].value( possible_registers )
    dreg = ins.arguments[1].register
    if( v0 is not None and v1 is not None ):
        res = op( _f64( v1 ), _f64( v0 ) )
        possible_registers.set( dreg, _d64pat( res ) | ( v1 & ~0xffffffffffffffff ), origin = f"flow_{name}" )
    else:
        possible_registers.set( dreg, None, origin = f"flow_{name}" )
    ins.add_explanation(f"{name}: {ins.args[0]} {ins.args[1]} (low double)")
    return ( possible_registers, possible_flags )

def vt_flow_mulsd( ins, frame, possible_registers, possible_flags , executes ):
    return _sd_op( ins, frame, possible_registers, possible_flags, lambda a,b: a*b, "mulsd" )

def vt_flow_divsd( ins, frame, possible_registers, possible_flags , executes ):
    return _sd_op( ins, frame, possible_registers, possible_flags, lambda a,b: a/b, "divsd" )

def vt_flow_addsd( ins, frame, possible_registers, possible_flags , executes ):
    return _sd_op( ins, frame, possible_registers, possible_flags, lambda a,b: a+b, "addsd" )

def vt_flow_subsd( ins, frame, possible_registers, possible_flags , executes ):
    return _sd_op( ins, frame, possible_registers, possible_flags, lambda a,b: a-b, "subsd" )

def vt_flow_cvtsi2sd( ins, frame, possible_registers, possible_flags , executes ):
    # cvtsi2sd gpr, xmm: integer -> double, zero upper 64 bits
    v0,_,_ = ins.arguments[0].value( possible_registers )
    dreg = ins.arguments[1].register
    if( v0 is not None ):
        bits = _d64pat( float( _s64( v0 ) ) )
        possible_registers.set( dreg, bits, origin = "flow_cvtsi2sd" )
    else:
        possible_registers.set( dreg, None, origin = "flow_cvtsi2sd" )
    ins.add_explanation(f"Converts {ins.arguments[0]} to a double in {dreg}")
    return ( possible_registers, possible_flags )

def vt_flow_cvtsd2si( ins, frame, possible_registers, possible_flags , executes ):
    # cvtsd2si xmm, gpr: double -> integer, rounded toward zero
    v0,_,_ = ins.arguments[0].value( possible_registers )
    dreg = ins.arguments[1].register
    if( v0 is not None ):
        iv = int( _f64( v0 ) ) # truncates toward zero
        possible_registers.set( dreg, iv & 0xffffffffffffffff, origin = "flow_cvtsd2si" )
    else:
        possible_registers.set( dreg, None, origin = "flow_cvtsd2si" )
    ins.add_explanation(f"Converts the double in {ins.arguments[0]} to an integer in {dreg}")
    return ( possible_registers, possible_flags )

def vt_flow_cvtsd2ss( ins, frame, possible_registers, possible_flags , executes ):
    # cvtsd2ss src, dst: double -> single, zero upper 96 bits
    v0,_,_ = ins.arguments[0].value( possible_registers )
    dreg = ins.arguments[1].register
    if( v0 is not None ):
        possible_registers.set( dreg, _f32pat( _f32( _f64( v0 ) ) ), origin = "flow_cvtsd2ss" )
    else:
        possible_registers.set( dreg, None, origin = "flow_cvtsd2ss" )
    ins.add_explanation(f"Converts the double in {ins.arguments[0]} to a single in {dreg}")
    return ( possible_registers, possible_flags )

def vt_flow_cvtss2sd( ins, frame, possible_registers, possible_flags , executes ):
    # cvtss2sd src, dst: single -> double, zero upper 64 bits
    v0,_,_ = ins.arguments[0].value( possible_registers )
    dreg = ins.arguments[1].register
    if( v0 is not None ):
        possible_registers.set( dreg, _d64pat( float( _f32( v0 ) ) ), origin = "flow_cvtss2sd" )
    else:
        possible_registers.set( dreg, None, origin = "flow_cvtss2sd" )
    ins.add_explanation(f"Converts the single in {ins.arguments[0]} to a double in {dreg}")
    return ( possible_registers, possible_flags )

def vt_flow_movq( ins, frame, possible_registers, possible_flags , executes ):
    # gpr -> xmm (low qword, zero upper) and xmm -> gpr (low qword)
    args = ins.arguments
    v0,_,_ = args[0].value( possible_registers )
    dreg = args[1].register if( not args[1].dereference ) else None
    if( dreg and dreg.startswith("xmm") ):
        possible_registers.set( dreg, v0 & 0xffffffffffffffff if( v0 is not None ) else None, origin = "flow_movq" )
        ins.add_explanation(f"Move {args[0]} into the low 64 bits of {dreg}, zeroing the upper 64 bits")
    else:
        v1,_,_ = args[1].value( possible_registers )
        greg = args[0].register
        possible_registers.set( greg, _xmm64( v1 ) if( v1 is not None ) else None, origin = "flow_movq" )
        ins.add_explanation(f"Move the low 64 bits of {args[1]} into {greg}")

    return ( possible_registers, possible_flags )

def vt_flow_pinsr( ins, frame, possible_registers, possible_flags , executes ):
    # pinsrq imm8, gpr, xmm: insert the gpr value into the lane named by imm8
    # (low for 0, high for 1); the other lane is kept
    args = ins.arguments
    lane = args[0].immediate
    v0,_,_ = args[1].value( possible_registers ) # gpr source
    v1,_,_ = args[2].value( possible_registers ) # xmm dest
    dreg = args[2].register
    if( v0 is not None and v1 is not None and 0 <= lane <= 1 ):
        val = v1 & XMM128
        g = v0 & 0xffffffffffffffff
        if( lane ):
            val |= g << 64
        else:
            val |= g
        possible_registers.set( dreg, val & XMM128, origin = "flow_pinsr" )
        ins.add_explanation(f"Insert {args[1]} into {dreg} lane {lane}")
    else:
        possible_registers.set( dreg, None, origin = "flow_pinsr" )

    return ( possible_registers, possible_flags )

def _xmm_unpck( ins, frame, possible_registers, possible_flags, width, high ):
    # punpck[lh]{q,wd,dq,qd}: interleave the width-bit lanes of the low (or
    # high) 64-bit halves of dst (even result lanes) and src (odd lanes).
    # width = 64 (qdq/qdq) or 32 (dd/dq) or 16 (wd).
    args = ins.arguments
    v0,_,_ = args[0].value( possible_registers ) # src
    v1,_,_ = args[1].value( possible_registers ) # dst
    dreg = args[1].register
    n = 64 // width # lanes per half
    if( v0 is not None and v1 is not None ):
        v0 &= XMM128
        v1 &= XMM128
        off = 64 if( high ) else 0
        t = 0
        for i in range( 2 * n ):
            lane = ( v0 if( i % 2 == 1 ) else v1 ) >> ( off + width * ( i // 2 ) )
            t |= ( lane & ( ( 1 << width ) - 1 ) ) << ( width * i )
        possible_registers.set( dreg, t & XMM128, origin = "flow_punpck" )
        ins.add_explanation(f"Interleave the {'high' if high else 'low'} 64-bit halves of {args[0]} and {args[1]} into {dreg}")
    else:
        possible_registers.set( dreg, None, origin = "flow_punpck" )

    return ( possible_registers, possible_flags )

def vt_flow_punpcklq( ins, frame, possible_registers, possible_flags , executes ):
    # punpckl{q,w,d}: interleave the low 64-bit halves of src and dst
    # mnemonic is punpckl{q,qd,d,wd} — the width letter is not the last char
    w = "16" if( "w" in ins.mnemonic ) else ( "64" if( "q" in ins.mnemonic ) else "32" )
    return _xmm_unpck( ins, frame, possible_registers, possible_flags, int(w), False )

def vt_flow_punpckh( ins, frame, possible_registers, possible_flags , executes ):
    # punpckh{q,w,d}: interleave the high 64-bit halves of src and dst
    w = "16" if( "w" in ins.mnemonic ) else ( "64" if( "q" in ins.mnemonic ) else "32" )
    return _xmm_unpck( ins, frame, possible_registers, possible_flags, int(w), True )

def vt_flow_punpcklw( ins, frame, possible_registers, possible_flags , executes ):
    # punpcklwd: interleave the low 16-bit halves of src and dst
    return _xmm_unpck( ins, frame, possible_registers, possible_flags, 16, False )

def vt_flow_punpckhw( ins, frame, possible_registers, possible_flags , executes ):
    # punpckhwd: interleave the high 16-bit halves of src and dst
    return _xmm_unpck( ins, frame, possible_registers, possible_flags, 16, True )

def vt_flow_pack( ins, frame, possible_registers, possible_flags , executes ):
    # packssdw xmm0, xmm1: signed-saturate all dwords of xmm1, pack into
    # the low half of xmm0 (high half stays)
    args = ins.arguments
    v0,_,_ = args[0].value( possible_registers ) # src
    v1,_,_ = args[1].value( possible_registers ) # dst
    dreg = args[1].register
    if( v0 is not None and v1 is not None ):
        t = v1 & 0xffffffff0000000000000000 # high 64 bits of dst stay
        for i in range(4):
            s = _s32( ( v0 >> ( 32 * i ) ) & 0xffffffff )
            if( s > 0x7fff ):
                s = 0x7fff
            elif( s < -0x8000 ):
                s = 0x8000
            t |= ( s & 0xffff ) << ( 16 * i )
        possible_registers.set( dreg, t & XMM128, origin = "flow_pack" )
        ins.add_explanation(f"Signed-saturate-pack the dwords of {args[0]} into the low 64 bits of {dreg}")
    else:
        possible_registers.set( dreg, None, origin = "flow_pack" )

    return ( possible_registers, possible_flags )

def vt_flow_pshuf( ins, frame, possible_registers, possible_flags , executes ):
    # pshufd $imm, src, dst: dword shuffle, result[i] = src[nibble i]
    args = ins.arguments
    imm = None
    for a in args:
        if( a.immediate is not None ):
            imm = a.immediate
            break
    # 3-operand AT&T form: imm, src, dst
    src = args[1] if( len(args) == 3 and args[2].register is not None ) else args[-1]
    v1,_,_ = src.value( possible_registers )
    dreg = args[-1].register
    if( v1 is not None and imm is not None ):
        lanes = [ ( v1 >> ( 32 * i ) ) & 0xffffffff for i in range(4) ]
        t = 0
        for i in range(4):
            t |= lanes[ ( imm >> ( 2 * i ) ) & 3 ] << ( 32 * i )
        possible_registers.set( dreg, t & XMM128, origin = "flow_pshuf" )
        ins.add_explanation(f"Shuffle the dwords of {src} by {imm:#0x} into {dreg}")
    else:
        possible_registers.set( dreg, None, origin = "flow_pshuf" )

    return ( possible_registers, possible_flags )

def vt_flow_shuf( ins, frame, possible_registers, possible_flags , executes ):
    # shufpd/shufps $imm, src, dst: result lo qword from src, hi qword from dst
    args = ins.arguments
    src = args[1] if( len(args) == 3 and args[2].register is not None ) else args[0]
    v0,_,_ = src.value( possible_registers )
    v1,_,_ = args[-1].value( possible_registers )
    dreg = args[-1].register
    if( v0 is not None and v1 is not None ):
        t = ( v0 & 0xffffffffffffffff ) | ( ( v1 >> 64 ) & 0xffffffffffffffff ) << 64
        possible_registers.set( dreg, t & XMM128, origin = "flow_shuf" )
        ins.add_explanation(f"Combine the low 64 bits of {args[0]} with the high 64 bits of {args[1]} into {dreg}")
    else:
        possible_registers.set( dreg, None, origin = "flow_shuf" )

    return ( possible_registers, possible_flags )

def vt_flow_psl( ins, frame, possible_registers, possible_flags , executes ):
    # pslldq/psrldq: shift by whole bytes; pslld/psrrd: per-dword;
    # psraw/psrld: per-word (psraw arithmetic, psrld logical)
    args = ins.arguments
    v0,_,_ = args[-1].value( possible_registers )
    dreg = args[-1].register
    mnem = ins.mnemonic
    imm = None
    for a in args:
        if( a.immediate is not None ):
            imm = a.immediate
            break
    if( v0 is not None and imm is not None ):
        if( mnem.endswith("q") ):
            if( "ll" in mnem ):
                t = ( v0 << imm ) & XMM128
            else:
                t = ( v0 >> imm ) & XMM128
        else:
            width = 16 if( "w" in mnem ) else 32
            mask = ( 1 << width ) - 1
            n = 128 // width
            t = 0
            for i in range( n ):
                lane = ( v0 >> ( width * i ) ) & mask
                if( mnem in ( "psraw", "psrad" ) ):
                    r = _s64( lane ) >> imm
                elif( "ll" in mnem ):
                    r = ( lane << imm ) & mask
                else:
                    r = lane >> imm
                t |= ( r if( r < 0 ) else r ) << ( width * i )
            t &= XMM128
        possible_registers.set( dreg, t, origin = "flow_psh" )
        ins.add_explanation(f"Shift {args[-1]} by {imm}, storing it in {dreg}")
    else:
        possible_registers.set( dreg, None, origin = "flow_psh" )

    return ( possible_registers, possible_flags )

def vt_flow_psr( ins, frame, possible_registers, possible_flags , executes ):
    # psrldq/psrld/psraw dispatch — same math as the psl family
    return vt_flow_psl( ins, frame, possible_registers, possible_flags, executes )

def vt_flow_psa( ins, frame, possible_registers, possible_flags , executes ):
    # psrad dispatch
    return vt_flow_psl( ins, frame, possible_registers, possible_flags, executes )

def _xmm_binary( ins, frame, possible_registers, possible_flags, fn, origin, what ):
    # dst = fn( src, dst ) over 128-bit lane values
    args = ins.arguments
    v0,_,_ = args[0].value( possible_registers )
    v1,_,_ = args[1].value( possible_registers )
    dreg = args[1].register
    if( v0 is not None and v1 is not None ):
        t = fn( v0 & XMM128, v1 & XMM128 )
        possible_registers.set( dreg, t, origin = origin )
        ins.add_explanation(what)
    else:
        possible_registers.set( dreg, None, origin = origin )

    return ( possible_registers, possible_flags )

def vt_flow_padd( ins, frame, possible_registers, possible_flags , executes ):
    # paddq: per-qword 64-bit add
    return _xmm_binary( ins, frame, possible_registers, possible_flags,
        lambda a, b: ( a + b ) & XMM128, "flow_padd",
        f"Add the 64-bit lanes of {ins.arguments[0]} and {ins.arguments[1]}, storing it in {ins.arguments[1]}" )

def vt_flow_psub( ins, frame, possible_registers, possible_flags , executes ):
    # psubq: per-qword 64-bit subtract
    return _xmm_binary( ins, frame, possible_registers, possible_flags,
        lambda a, b: ( b - a ) & XMM128, "flow_psub",
        f"Subtract the 64-bit lanes of {ins.arguments[0]} from those of {ins.arguments[1]}, storing it in {ins.arguments[1]}" )

def vt_flow_pcmp( ins, frame, possible_registers, possible_flags , executes ):
    # pcmpeqd: per-dword equal; pcmpgtq: per-qword signed greater
    args = ins.arguments
    v0,_,_ = args[0].value( possible_registers )
    v1,_,_ = args[1].value( possible_registers )
    dreg = args[1].register
    if( v0 is not None and v1 is not None ):
        a = v0 & XMM128
        b = v1 & XMM128
        t = 0
        if( ins.mnemonic.endswith("eq") ):
            for i in range(4):
                if( ( a >> ( 32 * i ) ) & 0xffffffff == ( b >> ( 32 * i ) ) & 0xffffffff ):
                    t |= 0xffffffff << ( 32 * i )
        else: # pcmpgtq
            for i in range(2):
                if( _s64( b >> ( 64 * i ) ) > _s64( a >> ( 64 * i ) ) ):
                    t |= 0xffffffffffffffff << ( 64 * i )
        possible_registers.set( dreg, t & XMM128, origin = "flow_pcmp" )
        ins.add_explanation(f"Compare {args[0]} with {args[1]}, storing the mask into {dreg}")
    else:
        possible_registers.set( dreg, None, origin = "flow_pcmp" )

    return ( possible_registers, possible_flags )

def vt_flow_pmadd( ins, frame, possible_registers, possible_flags , executes ):
    # pmaddwd: result dword i = a[w 2i]*b[w 2i] + a[w 2i+1]*b[w 2i+1]
    args = ins.arguments
    v0,_,_ = args[0].value( possible_registers )
    v1,_,_ = args[1].value( possible_registers )
    dreg = args[1].register
    if( v0 is not None and v1 is not None ):
        a = v0 & XMM128
        b = v1 & XMM128
        t = 0
        for i in range(4):
            r = _s16( a >> ( 16 * ( 2 * i ) ) ) * _s16( b >> ( 16 * ( 2 * i ) ) ) + \
                _s16( a >> ( 16 * ( 2 * i + 1 ) ) ) * _s16( b >> ( 16 * ( 2 * i + 1 ) ) )
            t |= ( r if( r < 0 ) else r ) << ( 32 * i )
        possible_registers.set( dreg, t & XMM128, origin = "flow_pmadd" )
        ins.add_explanation(f"16-bit multiply-add of the word pairs of {args[0]} and {args[1]}, storing it in {dreg}")
    else:
        possible_registers.set( dreg, None, origin = "flow_pmadd" )

    return ( possible_registers, possible_flags )

def vt_flow_pmax( ins, frame, possible_registers, possible_flags , executes ):
    # pmaxsd/pminsd: per-dword signed max/min
    args = ins.arguments
    v0,_,_ = args[0].value( possible_registers )
    v1,_,_ = args[1].value( possible_registers )
    dreg = args[1].register
    if( v0 is not None and v1 is not None ):
        a = v0 & XMM128
        b = v1 & XMM128
        mx = ins.mnemonic.startswith("pmax")
        t = 0
        for i in range(4):
            sa = _s32( a >> ( 32 * i ) )
            sb = _s32( b >> ( 32 * i ) )
            r = max( sa, sb ) if( mx ) else min( sa, sb )
            t |= ( r if( r < 0 ) else r ) << ( 32 * i )
        possible_registers.set( dreg, t & XMM128, origin = "flow_pmax" )
        ins.add_explanation(f"Per-dword {'max' if mx else 'min'} of {args[0]} and {args[1]}, storing it in {dreg}")
    else:
        possible_registers.set( dreg, None, origin = "flow_pmax" )

    return ( possible_registers, possible_flags )

def vt_flow_pmin( ins, frame, possible_registers, possible_flags , executes ):
    # pminsd dispatch (pmax/pmin share the per-dword signed max/min math)
    return vt_flow_pmax( ins, frame, possible_registers, possible_flags, executes )

def vt_flow_plogic( ins, frame, possible_registers, possible_flags , executes ):
    # andpd/andnpd/orpd/xorpd: bitwise ops over the whole 128-bit value
    mnem = ins.mnemonic
    op = { "andpd": lambda a, b: a & b,
           "andnpd": lambda a, b: ( ~a ) & b,
           "orpd": lambda a, b: a | b,
           "xorpd": lambda a, b: a ^ b }[ mnem ]
    return _xmm_binary( ins, frame, possible_registers, possible_flags,
        lambda a, b: op( a, b ) & XMM128, "flow_plogic",
        f"Bitwise {mnem} of {ins.arguments[0]} and {ins.arguments[1]}, storing it in {ins.arguments[1]}" )


def vt_flow_xor( ins, frame, possible_registers, possible_flags , executes ):
    args = ins.arguments

    v0=None
    v1=None
    t = None
    # We only do it when not writing to memory
    possible_flags.unset( [ "SF","ZF","AF","PF"] )
    if( not args[1].dereference ):
        v0,_,_ =  args[0].value( possible_registers )
        v1,_,_ =  args[1].value( possible_registers )
        if( v0 is not None and v1 is not None ):
            t = v0 ^ v1
            possible_registers.set( args[1].register, t,origin="flow_xor" )
            set_flags_result( possible_flags,t,args[1],v1)
        else: # no idea about the outcome, don't set it
            possible_registers.set( args[1].register, None )
        if( len(args) == 2 ):
            # xor zeroeing out a register
            if( args[0].register == args[1].register ):
                possible_registers.set( args[1].register ,0,origin="flow_xor")
                set_flags_result( possible_flags,0,args[1],v1)
                args[0].specfilter(None)

    possible_flags.set("OF",0)
    possible_flags.set("CF",0)

    if( vdb.asm.asm_explain.value ):
        explain_xor(ins,v0,v1,t,args)

    return ( possible_registers, possible_flags )

def vt_flow_and( ins, frame, possible_registers, possible_flags , executes ):
    args = ins.arguments

    # We only do it when not writing to memory
    possible_flags.unset( [ "SF","ZF","AF","PF"] )
    if( not args[1].dereference ):
        v0,_,_ =  args[0].value( possible_registers )
        v1,_,_ =  args[1].value( possible_registers )
        if( v0 is not None and v1 is not None ):
            t = v0 & v1
            possible_registers.set( args[1].register, t ,origin="flow_and")
            set_flags_result( possible_flags,t,args[1],v1)
        else: # no idea about the outcome, don't set it
            possible_registers.set( args[1].register, None )

    possible_flags.set("OF",0)
    possible_flags.set("CF",0)
    ins.add_explanation("Performs a bitwise AND operation on the values")
    return ( possible_registers, possible_flags )

def vt_flow_or( ins, frame, possible_registers, possible_flags , executes ):
    args = ins.arguments

    # We only do it when not writing to memory
    possible_flags.unset( [ "SF","ZF","AF","PF"] )
    if( not args[1].dereference ):
        v0,_,_ =  args[0].value( possible_registers )
        v1,_,_ =  args[1].value( possible_registers )
        if( v0 is not None and v1 is not None ):
            t = v0 | v1
            possible_registers.set( args[1].register, t ,origin="flow_or")
            set_flags_result( possible_flags,t,args[1],v1)
        else: # no idea about the outcome, don't set it
            possible_registers.set( args[1].register, None )

    possible_flags.set("OF",0)
    possible_flags.set("CF",0)
    ins.add_explanation("Performs a bitwise OR operation on the values")
    return ( possible_registers, possible_flags )

def _vt_flow_cmovcc( flags, ins, frame, possible_registers, possible_flags ):
    tgt = ins.arguments[1]
    # AT&T: src is arguments[0], dest is arguments[1] (cmovcc src,dest)
    src = ins.arguments[0]
    src_val,_,_ =  possible_registers.get( src.register )
    extrastring = ""
    msgstring = ""
    for flag,val in flags.items():
        flag_value = possible_flags.get(flag)
        # XXX Refactor this to use the same thing as the  jumps as the suffixes are the same
        # No value known? Can't tell if we execute
        if( flag_value is None ):
            msgstring = f"{flag} is unknown"
            possible_registers.set( tgt.register, None )
            break
        # Not the expected one, don't copy
        if( flag_value != val ):
            msgstring = "not moved"
            extrastring += f",{flag}[{flag_value}] != {val}"
            break
        extrastring += f",{flag}[{flag_value}] == {val}"
    else: # went through all, they seem to match
        if( src_val is None ):
            # src not known so tgt is unknown now to
            possible_registers.set( tgt.register, None )
            msgstring = "would move, srcval unknown"
        else:
            possible_registers.set( tgt.register,  src_val, "flow_cmov" )
            msgstring = "moved"

    if( vdb.asm.annotate_cmove.value ):
        ins.add_extra( msgstring + extrastring )

    return ( possible_registers, possible_flags )

def vt_flow_cmov( ins, frame, possible_registers, possible_flags , executes ):

    cond = ins.mnemonic.removeprefix("cmov")
#    print(f"{cond=}")
    # no flags affected
    return _vt_flow_cmovcc( { "ZF" : 1 }, ins, frame, possible_registers, possible_flags )

def vt_flow_endbr64( ins, frame, possible_registers, possible_flags , executes ):
    # no flags affected
    ins.add_explanation("Ends the branch with a 64-bit address")
    return ( possible_registers, possible_flags )

def vt_flow_nop( ins, frame, possible_registers, possible_flags , executes ):
    # no flags affected
    ins.add_explanation("No operation, does nothing")
    return ( possible_registers, possible_flags )

def vt_flow_hlt( ins, frame, possible_registers, possible_flags , executes ):
    # no flags affected
    ins.add_explanation("Halts the processor")
    return ( possible_registers, possible_flags )

def vt_flow_movz( ins, frame, possible_registers, possible_flags , executes ):
    # movz* — zero extend src (arg[0]) into dest (arg[1])
    if( len(ins.arguments) < 2 or ins.arguments[1].dereference or ins.arguments[0].dereference ):
        ins.unhandled = True
        ins.add_explanation("Moves a value with zero extension (memory form not handled)")
        return ( possible_registers, possible_flags )
    srcv = _operand_value( ins.arguments[0], possible_registers )
    dstbs = ins.arguments[1].bitsize or 64
    if( srcv is not None ):
        possible_registers.set( ins.arguments[1].register, srcv & ( (1 << dstbs) - 1 ), origin="flow_movz" )
    else:
        possible_registers.set( ins.arguments[1].register, None )
    # no flags affected
    ins.add_explanation("Moves a value with zero extension")
    return ( possible_registers, possible_flags )

def vt_flow_movs( ins, frame, possible_registers, possible_flags , executes ):
    # movs* — sign extend src (arg[0]) into dest (arg[1])
    if( len(ins.arguments) < 2 or ins.arguments[1].dereference or ins.arguments[0].dereference ):
        ins.unhandled = True
        ins.add_explanation("Moves a value with sign extension (memory form not handled)")
        return ( possible_registers, possible_flags )
    srcv = _operand_value( ins.arguments[0], possible_registers )
    srcbs = ins.arguments[0].bitsize
    dstbs = ins.arguments[1].bitsize or 64
    if( srcv is not None ):
        if( srcbs is not None and srcbs < dstbs ):
            # sign extend: take the low srcbs bits as a two's complement
            # value at that width, then mask to the destination width
            nv = int.from_bytes( (srcv & ( (1 << srcbs) - 1 )).to_bytes( srcbs//8, "little" ), "little", signed=True )
            nv = nv & ( (1 << dstbs) - 1 )
        else:
            nv = srcv & ( (1 << dstbs) - 1 )
        possible_registers.set( ins.arguments[1].register, nv, origin="flow_movs" )
    else:
        possible_registers.set( ins.arguments[1].register, None )
    # no flags affected
    ins.add_explanation("Moves a value with sign extension")
    return ( possible_registers, possible_flags )

def vt_flow_neg( ins, frame, possible_registers, possible_flags , executes ):
    ins.arguments[0].target = True
    val,_,_ =  ins.arguments[0].value(  possible_registers )
    possible_flags.clear() # until we properly support them its better to not leave wrongs in
    bs = _shift_width( ins, 0 )
    if( val is not None ):
        mask = ( 1 << bs ) - 1
        val = ( 0 - val ) & mask
        possible_registers.set( ins.arguments[0].register, val ,origin="flow_neg")
        # CF = 1 iff the result is non-zero (input != 0)
        possible_flags.set("CF", int( val != 0 ) )
        set_flags_result( possible_flags, val, ins.arguments[0], 0 )
        # OF only when negating the most negative value (INT_MIN):
        # input was the sign bit, result wrapped to the same value
        possible_flags.set("OF", int( ( val == ( 1 << (bs-1) ) ) ) )
    else:
        possible_flags.unset("CF")
    ins.add_explanation("Negates the value in the register")
    return ( possible_registers, possible_flags )

def vt_flow_lea( ins, frame, possible_registers, possible_flags , executes ):
#    print("ins.line = '%s'" % (ins.line,) )
    a0 = ins.arguments[0]
    a1 = ins.arguments[1]

    # the value is unintresting, lea only computes the address
    a0.specfilter("=")

    fv,fa,_ = a0.value(possible_registers)
    possible_registers.set( a1.register, None )
    if( fa is not None ):
        if( not a1.dereference and a1.register is not None):
            # fa is already the effective address: operand.value() folds the
            # displacement in for a memory operand (base + offset, incl.
            # rip-relative). Do NOT add a0.offset again — that double-counts
            # it (verified against gdb's own "# 0x…" effective-address note).
            possible_registers.set( a1.register, fa ,origin="flow_lea")

    # no flags affected
    ins.add_explanation("Computes the address of the source and stores it in the destination register")
    return ( possible_registers, possible_flags )

# XXX sub does exactly the same with the flags, maybe combine into a common function
def vt_flow_cmp( ins, frame, possible_registers, possible_flags , executes ):
    a0 = ins.arguments[0]
    a1 = ins.arguments[1]

    a1.argspec += "=" # we compare values and want to see the involved ones

    v0 = a0.value(possible_registers)[0]
    v1 = a1.value(possible_registers)[0]
#    print("v0 = '%s'" % (v0,) )
#    print("v1 = '%s'" % (v1,) )
    possible_flags.unset( [ "CF","OF","SF","ZF","AF","PF"] )
    if( v0 is not None and v1 is not None ):
        # cmp = sub without store, at the operand width (sub-registers only
        # set flags per their width, and a 32-bit op zeros the upper bits)
        bs = _shift_width( ins, 1 )
        t = ( v1 - v0 ) & ( (1 << bs) - 1 )
#        possible_flags.set( "ZF", int( v0 == v1 ) )
        set_flags_result( possible_flags, t,a1,v1 )
        _addsub_flags( possible_flags, v1, v0, bs, is_sub = True )
    ins.add_explanation("Compares the values of the two operands")
    return ( possible_registers, possible_flags )

def vt_flow_syscall( ins, frame, possible_registers, possible_flags , executes ):
#            print("possible_registers = '%s'" % (possible_registers,) )
#            ins._gen_extra()
    rax,_,_ =  possible_registers.get("rax",None)
    if( rax is not None ):
        sc = vdb.asm.get_syscall( rax )
#                    print("rax = '%s'" % (rax,) )
#                    print("sc = '%s'" % (sc,) )
        if( sc is not None ):
            qm = "?"
            if( ins.marked or (ins.next and ins.next.marked) ):
                qm="!"
            ins.add_extra( sc.to_str(possible_registers,qm,frame) )
            possible_registers = sc.clobber(possible_registers)
        else:
            ins.add_extra(f"syscall[{rax}]()")
    possible_flags.clear() # syscall can return whatever
#                    ins.add_extra(f"{possible_registers}")
    ins.add_explanation("Executes a system call")
    return ( possible_registers, possible_flags )

def vt_flow_leave( ins, frame, possible_registers, possible_flags , executes ):
    rbp,_,_ =  possible_registers.get("rbp",None)
    if( rbp is not None ):
        possible_registers.set("rsp",rbp,origin="flow_leave")
    # XXX do the "pop rbp" too
    # no flags affected
    ins.add_explanation("Restores the stack frame by moving the base pointer to the stack pointer")
    return ( possible_registers, possible_flags )

def vt_flow_call( ins, frame, possible_registers, possible_flags , executes ):
    npr = vdb.asm.register_set()
    npr.copy( possible_registers, call_preserved_registers )
    possible_registers = npr

    # For calculated calls/jumps we usually don't have the register available when we are past that point, however when
    # the next one is the marked one, that means we are still within the call, meaning the register should still be the
    # valid one. This is often the case in stacktraces, thus it makes sense to handle it here
    # Nothing else could calculate the target yet, use this as a last resort
#    if( len(ins.targets) == 0 ):
#        ins.add_extra("LAST RESORT CALCULATION FOR TARGET DONE")
    # XXX Turns out this mostly doesn't work since gdb doesn't provide us with the register if its later overwritten,
    # dang
    # Here is the next idea: rsp should be available. Make a backwards flow mechanism too that will recover these
    # values. Be conservative there and break if we are target of something else than the previous instruction?
#        if( ins.next is not None and ins.next.marked ):
#            ins.add_extra("NEXT IS MARKED")
#            arg = ins.arguments[0]
#            ins.add_extra(str(arg))
#            ins.add_extra(str(arg.register))
#            rval = frame.read_register(arg.register)
#            rval = int(rval)
#            ins.add_extra(f"{arg.register} set to {rval}")
#            ins.override_register_set = vdb.asm.register_set()
#            ins.override_register_set.set( arg.register, rval )
##            val = arg.value(frame)
#            ins.add_extra(str(val))
    # no flags affected
    ins.add_explanation("Calls a subroutine at the specified address")
    return ( possible_registers, possible_flags )

def vt_flow_ret( ins, frame, possible_registers, possible_flags , executes ):
    npr = vdb.asm.register_set()
    possible_registers = npr
    # no flags affected
    ins.add_explanation("Returns from a subroutine")
    return ( possible_registers, possible_flags )

def vt_flow_rdpid( ins, frame, possible_registers, possible_flags , executes ):
    tgt = ins.arguments[0]
    possible_registers.set( tgt.register, 0, origin = "flow_rdpid" )
    ins.add_explanation("Reads current executing core (assumes 0 for simulation)")
    return ( possible_registers, possible_flags )


def vt_flow_xchg( ins, frame, possible_registers, possible_flags , executes ):
    a0, a1 = ins.arguments[0], ins.arguments[1]
    if( not a0.dereference and not a1.dereference and a0.register and a1.register ):
        v0,_,_ =  a0.value( possible_registers )
        v1,_,_ =  a1.value( possible_registers )
        possible_registers.set( a0.register, v1, origin="flow_xchg" )
        possible_registers.set( a1.register, v0, origin="flow_xchg" )
        # xchg sets SF/ZF/AF/PF/CF of the dest (a0) to the result value
        if( v1 is not None ):
            set_flags_result( possible_flags, v1, a0 )
            possible_flags.set("CF",0)
    else:
        ins.unhandled = True
    ins.add_explanation(f"Exchanges contents of {ins.arguments[0]} and {ins.arguments[1]}, using bus lock for memory access")
    return ( possible_registers, possible_flags )



def _parent_reg( dreg ):
    # the tracked 64-bit parent of a sub-register (rax for al), if any
    for r in vdb.asm.reg_alts( dreg ):
        if( r != dreg and vdb.register.register_size( r ) == 64 ):
            return r
    # r8-r11 byte/half forms have no alias tuple: strip the size suffix
    for cand in ( dreg[:-1], dreg[:1] + dreg[2:] ):
        if( vdb.register.register_size( cand ) == 64 ):
            return cand
    return None

def vt_flow_adc( ins, frame, possible_registers, possible_flags , executes ):
    # add with carry: reads the CF set by the previous add/sub
    a,_,_ =  ins.arguments[0].value( possible_registers )
    tgtv,_,_ =  ins.arguments[1].value( possible_registers )
    oldcf = possible_flags.get("CF")
    possible_flags.unset( [ "CF","OF","SF","ZF","AF","PF"] )
    bs = _shift_width( ins )
    if( oldcf is None or a is None or tgtv is None ):
        possible_registers.set( ins.arguments[1].register, None )
        ins.arguments[0].argspec = ""
    else:
        c = int(oldcf)
        nv = ( tgtv + a + c ) & ( (1 << bs) - 1 )
        possible_registers.set( ins.arguments[1].register, nv, origin="flow_adc" )
        _addsub_flags( possible_flags, tgtv, a + c, bs )
        set_flags_result( possible_flags, nv, ins.arguments[1], tgtv )
    return ( possible_registers, possible_flags )

def vt_flow_sbb( ins, frame, possible_registers, possible_flags , executes ):
    # subtract with borrow: CF is the inverted borrow, so it is subtracted
    s,_,_ =  ins.arguments[0].value( possible_registers )
    tgtv,_,_ =  ins.arguments[1].value( possible_registers )
    oldcf = possible_flags.get("CF")
    possible_flags.unset( [ "CF","OF","SF","ZF","AF","PF"] )
    bs = _shift_width( ins )
    if( oldcf is None or s is None or tgtv is None ):
        possible_registers.set( ins.arguments[1].register, None )
        ins.arguments[0].argspec = ""
    else:
        c = int(oldcf)
        nv = ( tgtv - s - c ) & ( (1 << bs) - 1 )
        possible_registers.set( ins.arguments[1].register, nv, origin="flow_sbb" )
        _addsub_flags( possible_flags, tgtv, s + c, bs, is_sub = True )
        set_flags_result( possible_flags, nv, ins.arguments[1], tgtv )
    return ( possible_registers, possible_flags )

def _incdec( ins, possible_registers, possible_flags, op ):
    # op = +1 for inc, -1 for dec; 1-operand form
    d = ins.arguments[0]
    if( d.dereference ):
        ins.unhandled = True
        ins.add_explanation(f"{'Inc' if op>0 else 'Dec'}rement with memory operand not handled")
        return ( possible_registers, possible_flags )
    tgtv,_,_ = d.value( possible_registers )
    dreg = d.register
    bs = vdb.register.register_size( dreg ) or 64
    # inc/dec never change CF; it stays whatever it was
    oldcf = possible_flags.get("CF")
    possible_flags.unset( [ "OF","SF","ZF","AF","PF"] )
    if( tgtv is None ):
        possible_registers.set( dreg, None, origin="flow_incdec" )
    else:
        old = tgtv & ( (1 << bs) - 1 )
        nv = ( old + op ) & ( (1 << bs) - 1 )
        possible_registers.set( dreg, nv, origin="flow_incdec" )
        sbit = 1 << (bs-1)
        # OF = 1 when the sign flips: 0x7fff->0x8000 (inc) or 0x8000->0x7fff (dec)
        possible_flags.set( "OF", int( ((old ^ nv) & sbit) != 0 and (nv & sbit) == (op > 0) ) )
        set_flags_result( possible_flags, nv, d, old )
    if( oldcf is not None ):
        possible_flags.set( "CF", int(oldcf) )
    return ( possible_registers, possible_flags )

def vt_flow_inc( ins, frame, possible_registers, possible_flags , executes ):
    return _incdec( ins, possible_registers, possible_flags, +1 )

def vt_flow_dec( ins, frame, possible_registers, possible_flags , executes ):
    return _incdec( ins, possible_registers, possible_flags, -1 )

def vt_flow_not( ins, frame, possible_registers, possible_flags , executes ):
    # bitwise not; does not affect any flags
    d = ins.arguments[0]
    if( d.dereference ):
        ins.unhandled = True
        ins.add_explanation("Not with memory operand not handled")
        return ( possible_registers, possible_flags )
    tgtv,_,_ = d.value( possible_registers )
    parent = _parent_reg( d.register )
    if( tgtv is None ):
        possible_registers.set( parent if parent is not None else d.register, None, origin="flow_not" )
    else:
        res = ( ~tgtv ) & ( (1 << (d.bitsize or 64)) - 1 )
        possible_registers.set( parent if parent is not None else d.register, res, origin="flow_not" )
    return ( possible_registers, possible_flags )

def vt_flow_bswap( ins, frame, possible_registers, possible_flags , executes ):
    # byte swap, 32/64-bit registers only; does not affect flags
    d = ins.arguments[0]
    if( d.dereference or d.bitsize not in (32, 64) ):
        ins.unhandled = True
        return ( possible_registers, possible_flags )
    tgtv,_,_ = d.value( possible_registers )
    parent = _parent_reg( d.register )
    if( tgtv is None ):
        possible_registers.set( parent if parent is not None else d.register, None, origin="flow_bswap" )
    else:
        bs = d.bitsize
        b = [ (tgtv >> (8*i)) & 0xff for i in range(bs // 8) ]
        res = 0
        for i in range(bs // 8):
            res |= b[bs // 8 - 1 - i] << (8*i)
        possible_registers.set( parent if parent is not None else d.register, res, origin="flow_bswap" )
    return ( possible_registers, possible_flags )

def _bitscan( ins, possible_registers, possible_flags, find_low ):
    # bsr = highest set bit, tzcnt/bsf = lowest set bit
    src = ins.arguments[0]
    d = ins.arguments[1]
    if( d.dereference or (d.bitsize or 64) < 32 ):
        ins.unhandled = True
        return ( possible_registers, possible_flags )
    v,_,_ = src.value( possible_registers )
    possible_flags.unset( [ "OF","SF","ZF","AF","PF"] )
    if( v is None ):
        possible_registers.set( d.register, None, origin="flow_bitscan" )
    else:
        bits = (d.bitsize or 64)
        v &= ( (1 << bits) - 1 )
        if( v == 0 ):
            # result undefined by the ISA; CF=ZF=1
            possible_registers.set( d.register, None, origin="flow_bitscan" )
            possible_flags.set( "CF", 1 )
            possible_flags.set( "ZF", 1 )
        else:
            if( find_low ):
                pos = (v & -v).bit_length() - 1
            else:
                pos = v.bit_length() - 1
            possible_registers.set( d.register, pos, origin="flow_bitscan" )
            possible_flags.set( "CF", 0 )
            possible_flags.set( "ZF", 0 )
    return ( possible_registers, possible_flags )

def vt_flow_bsr( ins, frame, possible_registers, possible_flags , executes ):
    return _bitscan( ins, possible_registers, possible_flags, False )

def vt_flow_tzcnt( ins, frame, possible_registers, possible_flags , executes ):
    return _bitscan( ins, possible_registers, possible_flags, True )

def vt_flow_bsf( ins, frame, possible_registers, possible_flags , executes ):
    # legacy alias of tzcnt
    return _bitscan( ins, possible_registers, possible_flags, True )

def vt_flow_lzcnt( ins, frame, possible_registers, possible_flags , executes ):
    # leading zeros = width - bsr
    src = ins.arguments[0]
    d = ins.arguments[1]
    if( d.dereference or (d.bitsize or 64) < 32 ):
        ins.unhandled = True
        return ( possible_registers, possible_flags )
    v,_,_ = src.value( possible_registers )
    possible_flags.unset( [ "OF","SF","ZF","AF","PF"] )
    if( v is None ):
        possible_registers.set( d.register, None, origin="flow_lzcnt" )
    else:
        bits = (d.bitsize or 64)
        v &= ( (1 << bits) - 1 )
        if( v == 0 ):
            possible_registers.set( d.register, bits, origin="flow_lzcnt" )
            possible_flags.set( "CF", 1 )
            possible_flags.set( "ZF", 1 )
        else:
            possible_registers.set( d.register, bits - v.bit_length(), origin="flow_lzcnt" )
            possible_flags.set( "CF", 0 )
            possible_flags.set( "ZF", 0 )
    return ( possible_registers, possible_flags )

def vt_flow_bt( ins, frame, possible_registers, possible_flags , executes ):
    # bit test: CF = the bit at the index, ZF/SF reflect it; nothing is modified
    # AT&T: bt <index>,<base> — index is the FIRST operand (imm or reg), the
    # register to test is the SECOND
    idxv,_,_ = ins.arguments[0].value( possible_registers )
    bv,_,_ = ins.arguments[1].value( possible_registers )
    possible_flags.unset( [ "OF","SF","ZF","AF","PF"] )
    if( bv is None or idxv is None ):
        return ( possible_registers, possible_flags )
    bit = ( bv >> ( idxv & 0x3f ) ) & 1
    possible_flags.set( "CF", int(bit) )
    possible_flags.set( "ZF", int(bit == 0) )
    possible_flags.set( "SF", int(bit == 1) )
    return ( possible_registers, possible_flags )

def _bitmod( ins, possible_registers, possible_flags, modify ):
    # bts (set), btr (reset), btc (toggle): CF = the OLD bit, ZF/SF follow
    # AT&T: bt? <index>,<base> — index is the FIRST operand, base the SECOND
    idxv,_,_ = ins.arguments[0].value( possible_registers )
    base = ins.arguments[1]
    bv,_,_ = base.value( possible_registers )
    possible_flags.unset( [ "OF","SF","ZF","AF","PF"] )
    if( bv is None or idxv is None ):
        return ( possible_registers, possible_flags )
    i = idxv & 0x3f
    old = ( bv >> i ) & 1
    possible_flags.set( "CF", int(old) )
    possible_flags.set( "ZF", int(old == 0) )
    possible_flags.set( "SF", int(old == 1) )
    if( modify == 0 ):
        nv = bv | ( 1 << i )
    elif( modify == 1 ):
        nv = bv & ~( 1 << i )
    else:
        nv = bv ^ ( 1 << i )
    possible_registers.set( base.register, nv, origin=f"flow_bit{modify}" )
    return ( possible_registers, possible_flags )

def vt_flow_bts( ins, frame, possible_registers, possible_flags , executes ):
    return _bitmod( ins, possible_registers, possible_flags, 0 )

def vt_flow_btr( ins, frame, possible_registers, possible_flags , executes ):
    return _bitmod( ins, possible_registers, possible_flags, 1 )

def vt_flow_btc( ins, frame, possible_registers, possible_flags , executes ):
    return _bitmod( ins, possible_registers, possible_flags, 2 )

def vt_flow_imul( ins, frame, possible_registers, possible_flags , executes ):
    # dest = src * other (low operand-width bits);
    # CF=OF=1 when the result does not fit the destination
    args = ins.arguments
    possible_flags.unset( [ "OF","SF","ZF","AF","PF","CF"] )
    if( len(args) == 1 ):
        # (rdx:rax) = rax * rax (rare 1-operand form)
        accv,_,_ = args[0].value( possible_registers )
        if( accv is None ):
            possible_registers.set( "rax", None, origin="flow_imul" )
            possible_registers.set( "rdx", None, origin="flow_imul" )
        else:
            prod = ( accv & 0xffffffffffffffff ) * ( accv & 0xffffffffffffffff )
            possible_registers.set( "rax", prod & 0xffffffffffffffff, origin="flow_imul" )
            possible_registers.set( "rdx", ( prod >> 64 ) & 0xffffffffffffffff, origin="flow_imul" )
            possible_flags.set( "CF", int( (prod >> 64) != 0 ) )
        return ( possible_registers, possible_flags )
    if( len(args) == 3 ):
        # AT&T: imul $imm, %src, %dest
        imm = args[0].immediate
        srcv,_,_ = args[1].value( possible_registers )
        d = args[2]
    else:
        # AT&T: imul %src, %dest
        imm = None
        srcv,_,_ = args[0].value( possible_registers )
        d = args[1]
    tgtv,_,_ = d.value( possible_registers )
    bs = d.bitsize or 64
    if( imm is None or srcv is None or tgtv is None ):
        possible_registers.set( d.register, None, origin="flow_imul" )
        ins.arguments[0].argspec = ""
    else:
        smask = (1 << bs) - 1
        s = srcv & smask
        t = tgtv & smask
        if( s & (1 << (bs-1)) ): s -= (1 << bs)
        if( t & (1 << (bs-1)) ): t -= (1 << bs)
        prod = s * t
        nv = prod & smask
        possible_registers.set( d.register, nv, origin="flow_imul" )
        set_flags_result( possible_flags, nv, d, tgtv )
        # overflow when the high bits are not the sign extension of nv
        possible_flags.set( "CF", int( (prod >> bs) != (-1 if nv & (1 << (bs-1)) else 0) ) )
    return ( possible_registers, possible_flags )

def vt_flow_mul( ins, frame, possible_registers, possible_flags , executes ):
    # unsigned multiply: (rdx:rax) = rax * src
    src,_,_ = ins.arguments[0].value( possible_registers )
    accv,_,_ = possible_registers.get( "rax" )
    possible_flags.unset( [ "OF","SF","ZF","AF","PF","CF"] )
    if( src is None or accv is None ):
        possible_registers.set( "rax", None, origin="flow_mul" )
        possible_registers.set( "rdx", None, origin="flow_mul" )
    else:
        prod = ( src & 0xffffffffffffffff ) * ( accv & 0xffffffffffffffff )
        possible_registers.set( "rax", prod & 0xffffffffffffffff, origin="flow_mul" )
        possible_registers.set( "rdx", ( prod >> 64 ) & 0xffffffffffffffff, origin="flow_mul" )
        # no SF/ZF/AF/PF for mul; CF=OF=1 when the high 64 bits are non-zero
        possible_flags.set( "CF", int( (prod >> 64) != 0 ) )
        possible_flags.set( "OF", int( (prod >> 64) != 0 ) )
    return ( possible_registers, possible_flags )

def _div_common( ins, possible_registers, possible_flags, signed ):
    # div/idiv: src divides (rdx:rax); rax = quotient, rdx = remainder
    origin = "flow_idiv" if signed else "flow_div"
    src,_,_ = ins.arguments[0].value( possible_registers )
    accv,_,_ = possible_registers.get( "rax" )
    hiov,_,_ = possible_registers.get( "rdx" )
    possible_flags.unset( [ "OF","SF","ZF","AF","PF","CF"] )
    if( src is None or accv is None or hiov is None ):
        possible_registers.set( "rax", None, origin=origin )
        possible_registers.set( "rdx", None, origin=origin )
        return ( possible_registers, possible_flags )
    lo = accv & 0xffffffffffffffff
    hi = hiov & 0xffffffffffffffff
    if( signed ):
        if( lo & 0x8000000000000000 ): lo -= (1 << 64)
        if( hi & 0x8000000000000000 ): hi -= (1 << 64)
        if( src & 0x8000000000000000 ): src -= (1 << 64)
    if( src == 0 ):
        possible_registers.set( "rax", None, origin=origin )
        possible_registers.set( "rdx", None, origin=origin )
        return ( possible_registers, possible_flags )
    if( signed ):
        overflow = ( lo == (-1 << 63) and src == -1 ) or ( hi != ( -1 if lo < 0 else 0 ) )
        q = abs(lo) // abs(src)
        q = q if ( (lo < 0) == (src < 0) ) else -q
        r = lo - q * src
    else:
        overflow = hi != 0
        q = lo // src
        r = lo % src
    possible_registers.set( "rax", q & 0xffffffffffffffff, origin=origin )
    possible_registers.set( "rdx", r & 0xffffffffffffffff, origin=origin )
    if( overflow ):
        possible_flags.set( "OF", 1 )
        # SF/ZF/AF/PF/CF are undefined after a division (and always so after
        # an overflow exception) — leave them unknown
    return ( possible_registers, possible_flags )

def vt_flow_div( ins, frame, possible_registers, possible_flags , executes ):
    return _div_common( ins, possible_registers, possible_flags, False )

def vt_flow_idiv( ins, frame, possible_registers, possible_flags , executes ):
    return _div_common( ins, possible_registers, possible_flags, True )

def vt_flow_cltd( ins, frame, possible_registers, possible_flags , executes ):
    # sign-extend EAX (low 32 of rax) into rdx (also the cdq alias); no flags
    accv,_,_ = possible_registers.get( "rax" )
    if( accv is None ):
        possible_registers.set( "rdx", None, origin="flow_cltd" )
    else:
        possible_registers.set( "rdx", 0xffffffff if ( accv & 0x80000000 ) else 0, origin="flow_cltd" )
    return ( possible_registers, possible_flags )

def vt_flow_cltq( ins, frame, possible_registers, possible_flags , executes ):
    # sign-extend EAX into RAX; no flags
    accv,_,_ = possible_registers.get( "eax" )
    if( accv is None ):
        possible_registers.set( "rax", None, origin="flow_cltq" )
    else:
        possible_registers.set( "rax", 0xffffffff00000000 | ( accv & 0xffffffff ) if ( accv & 0x80000000 ) else ( accv & 0xffffffff ), origin="flow_cltq" )
    return ( possible_registers, possible_flags )

# cdq is an alias of cltd, cqo an alias of cqto/cltq (gdb spells the 64-bit
# form either way depending on binutils version)
def vt_flow_cdq( ins, frame, possible_registers, possible_flags , executes ):
    return vt_flow_cltd( ins, frame, possible_registers, possible_flags, executes )

def vt_flow_cqo( ins, frame, possible_registers, possible_flags , executes ):
    return vt_flow_cltq( ins, frame, possible_registers, possible_flags, executes )

def vt_flow_cqto( ins, frame, possible_registers, possible_flags , executes ):
    # sign-extend RAX into RDX; no flags
    accv,_,_ = possible_registers.get( "rax" )
    if( accv is None ):
        possible_registers.set( "rdx", None, origin="flow_cqto" )
    else:
        possible_registers.set( "rdx", 0xffffffffffffffff if ( accv & 0x8000000000000000 ) else 0, origin="flow_cqto" )
    return ( possible_registers, possible_flags )

def vt_flow_xadd( ins, frame, possible_registers, possible_flags , executes ):
    # atomic add-and-swap: src gets the old dest, dest gets dest+src
    a0, a1 = ins.arguments[0], ins.arguments[1]
    if( not a0.dereference and not a1.dereference and a0.register and a1.register ):
        v0,_,_ = a0.value( possible_registers )
        v1,_,_ = a1.value( possible_registers )
        possible_flags.unset( [ "CF","OF","SF","ZF","AF","PF"] )
        if( v0 is not None and v1 is not None ):
            bs = _shift_width( ins )
            nv = ( v1 + v0 ) & ( (1 << bs) - 1 )
            # AT&T: xadd %src, %dest — src gets the OLD dest, dest gets the sum
            possible_registers.set( a0.register, v1, origin="flow_xadd" )
            possible_registers.set( a1.register, nv, origin="flow_xadd" )
            set_flags_result( possible_flags, nv, a1, v1 )
            _addsub_flags( possible_flags, v1, v0, bs )
    else:
        ins.unhandled = True
    return ( possible_registers, possible_flags )

def current_flags( frame ):
    return vdb.asm.current_flags(frame,"eflags")

# Computes a string for comparison with assembler load arguments to determine a possible load of a local variable
# without knowing the register value
def var_expression( offset, register ):
    return f"{offset:#0x}(%{register})"

# Enhancements:
# To the flow we could add some "speculative memory" that we read stuff from first, that way we can in later parts of
# the listing "see" things set in the speculative execution of further ones.
# vim: tabstop=4 shiftwidth=4 expandtab ft=python
