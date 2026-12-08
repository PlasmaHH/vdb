#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import shlex
from enum import Enum


TYPE_CODE_PTR = None
TYPE_CODE_ARRAY = None
TYPE_CODE_PTR = None
TYPE_CODE_ARRAY = None
TYPE_CODE_STRUCT = None
TYPE_CODE_UNION = None
TYPE_CODE_ENUM = None
TYPE_CODE_FLAGS = None
TYPE_CODE_FUNC = None
TYPE_CODE_INT = None
TYPE_CODE_FLT = None
TYPE_CODE_VOID = None
TYPE_CODE_SET = None
TYPE_CODE_RANGE = None
TYPE_CODE_STRING = None
TYPE_CODE_BITSTRING = None
TYPE_CODE_ERROR = None
TYPE_CODE_METHOD = None
TYPE_CODE_METHODPTR = None
TYPE_CODE_MEMBERPTR = None
TYPE_CODE_REF = None
TYPE_CODE_RVALUE_REF = None
TYPE_CODE_CHAR = None
TYPE_CODE_BOOL = None
TYPE_CODE_COMPLEX = None
TYPE_CODE_TYPEDEF = None
TYPE_CODE_NAMESPACE = None
TYPE_CODE_DECFLOAT = None
TYPE_CODE_INTERNAL_FUNCTION = None


class Type:
    pass

class Parameter:
    def __init__( self, *args, **kwargs ):
        self._value = ""

    @property
    def value( self ):
        return self._value

    @value.setter
    def value( self, val ):
        self._value = val
        if( self._value is None ):
            self._value = ""


class Command:
    def __init__( self, *args, **kwargs ):
        pass

    def dont_repeat( self ):
        pass

class error(Exception):
    pass

class MemoryError(error):
    pass

# list that gdb.user code may append printers to
pretty_printers = []

COMMAND_DATA = 0
COMPLETE_EXPRESSION = 0
PARAM_BOOLEAN = 0
COMMAND_SUPPORT = 0
PARAM_STRING = 0
PARAM_INTEGER = 0
BP_BREAKPOINT = 0
BP_HARDWARE_WATCHPOINT = 0
BP_READ_WATCHPOINT = 0
BP_ACCESS_WATCHPOINT = 0
BP_WATCHPOINT = 0

class mock_event:
    def connect( a ):
        pass

class _mock_events:
    # gdb has a long list of event types; return a mock event for any attribute so
    # modules can connect to whatever they want without this list being maintained
    def __getattr__( self, name ):
        return mock_event

events = _mock_events()

class mock_type:

    def __init__(self):
        self.sizeof = 0

    def pointer(self):
        return mock_type()

def lookup_type( a ):
    return mock_type()

mockdata = {
        ("help","vdb") : None
        }
def execute( *args, **kwargs ):
    args = args[0].split()
#    print("args = '%s'" % (args,) )
#    print("kwargs = '%s'" % kwargs )

    
#    print("args[0] = '%s'" % args[0] )
#    print("args[1] = '%s'" % args[1] )
    if( args[0].startswith("disassemble") ):
        with open(args[1], 'r') as myfile:
            data=myfile.read()
            return data
    data = mockdata.get(tuple(args),"")
    if( data is None ):
        raise error("NO ANSWER FOUND")
    return data

def selected_thread( ):
    return None

class Architecture:

    def name( self ):
        return "x86"

class fake_reg:
    def __init__( self, name ):
        self.name = name

class Frame:
    # Live register values for read_register(). Class-level so test commands
    # can set them from gdb's "python" pseudo-command
    # (the mock shares process memory with the test harness).
    reg_values = {}
    # The register names the mock frame reports; tests narrow this to a
    # fixed set so current_registers() output is deterministic.
    arch_regs = []

    def __init__( self ):
        pass

    def read_register( self, reg ):
        if isinstance(reg,str):
            reg = reg.name if hasattr(reg,"name") else reg
        return self.reg_values.get( reg )

    def find_sal( self ):
        # no debug symbols in the mock; callers must handle the error
        raise error("no debugging symbols found")

    def architecture( self ):
        reglist = self.__class__.arch_regs
        class arch:
            def name( self ):
                return "x86"
            def registers( self ):
                return [ fake_reg( n ) for n in reglist ]
        return arch()

def selected_frame( ):
    return Frame()

class Architecture:
    def name( self ):
        return "x86"

class Inferior:
    # simple seedable byte store shared across all instances, used by memory.read()
    mem = {}

    def __init__( self ):
        pass

    @classmethod
    def set_memory( cls, addr, data ):
        b = bytes(data)
        for i,c in enumerate(b):
            cls.mem[int(addr)+i] = c

    @classmethod
    def clear_memory( cls ):
        cls.mem = {}

    def write_memory( self, addr, data ):
        for i,c in enumerate( data ):
            Inferior.mem[int(addr)+i] = c

    def architecture( self ):
        return Architecture()

    def read_memory( self, addr, count ):
        out = bytearray(count)
        for i in range(count):
            if int(addr)+i not in Inferior.mem:
                raise error(f"memory read failed at {int(addr)+i:#0x}")
            out[i] = Inferior.mem[int(addr)+i]
        return memoryview(bytes(out))

def selected_inferior( ):
    return Inferior()

# instruction recording is off in the mock
def current_recording( ):
    return None

class Value:
    def __init__( self, x ):
        self.x = x

evaldict = {
        "*((void**)0xa37d60+0)" : 4
        }
def parse_and_eval( s ):
    print("s = '%s'" % s )
    return evaldict.get(s,0)

def format_address( addr ):
    return "0x{:x}".format(int(addr))

def lookup_symbol( name ):
    return [None]

def string_to_argv( arg ):
    argv=shlex.split(arg)
    return argv

class FinishBreakpoint:
    pass

class Breakpoint:
    pass

# vim: tabstop=4 shiftwidth=4 expandtab ft=python
