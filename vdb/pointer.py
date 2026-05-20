#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import vdb
import vdb.config
import vdb.color
import vdb.vmmap
import vdb.util
import vdb.asm
import vdb.arch

import gdb

import string
import re
import math
import struct
import sys
from enum import Enum,auto

mod=sys.modules[__name__]
vdb.enabled_modules["pointer"] = mod

arrow_right = vdb.config.parameter("vdb-pointer-arrow-right", " → " )
arrow_left = vdb.config.parameter("vdb-pointer-arrow-left", " ←  " )
arrow_infinity = vdb.config.parameter("vdb-pointer-arrow-infinity", " ↔ " )

ellipsis = vdb.config.parameter("vdb-pointer-ellipsis", "…" )

min_ascii = vdb.config.parameter("vdb-pointer-min-ascii", 3 )
max_exponents = vdb.config.parameter("vdb-pointer-max-exponents", "-6,15", gdb_type = vdb.config.PARAM_ARRAY )



def as_c_str( ptr, maxlen = 64 ):
    c_str = bytearray()
#    rptr = ptr

    data = vdb.memory.read(int(ptr),maxlen)
    if( data is None ):
        return None

#    print("data = '%s'" % (data,) )
#    for i in range(0,maxlen):
    for b in data:
#        print("b = '%s'" % (b,) )
#        print("type(b) = '%s'" % (type(b),) )
#        b = read(rptr)
        if( b is None ):
            break
#        b = b[0]
#        print("type(b) = '%s'" % type(b) )
#        rptr += 1
        if( b == b'\x00' ):
            break
        ib = int.from_bytes(b,byteorder="little")
        if( ib == (0x7f & ib) ):
            if( b.decode("ascii") not in string.printable ):
                break
        c_str += b
    if( len(c_str) > 0 ):
        c_str = vdb.util.maybe_utf8(c_str)
        return c_str
    else:
        return None

def annotate( ptr ):
    ret = vdb.memory.get_gdb_sym_string(ptr)
#    print(f"annotate({ptr=}) => {ret}")
#    vdb.util.bark() # print("BARK")
    return ret
    try:
        mv=gdb.parse_and_eval("(void*)(%s)" % int(ptr) )
        mv = str(mv)
        pbs = mv.find("<")
        if( pbs != -1 ):
            mv = mv[pbs:]
            return mv
    except:
        pass
    return None

def dereference( ptr ):
    gptr = gdb.Value(ptr)
#        print("gptr = '%s'" % gptr )
#        print("gptr.type = '%s'" % gptr.type )
#        xptr = gptr.cast(gdb_void_ptr)
    # XXX Why do we do it in exactly this way?
    xptr = gptr.cast(gdb.lookup_type("void").pointer())
#        print("xptr = '%s'" % xptr )
#        print("xptr.type = '%s'" % xptr.type )
#    print(f"{vdb.arch.void_ptr_t=}")
    xptr = gptr.cast(vdb.arch.void_ptr_t)
#        print("xptr = '%s'" % xptr )
#        print("xptr.type = '%s'" % xptr.type )
    nptr = gptr.cast(vdb.arch.void_ptr_ptr_t)
#        print("nptr = '%s'" % nptr )
    gvalue = nptr.dereference()
    return (nptr,gvalue)


def escape_spaces( s ):
    s = s.replace("\\","\\\\")
    s = s.replace("\t","\\t")
    s = s.replace("\n","\\n")
    s = s.replace("\r","\\r")
    s = s.replace("\v","\\v")
    s = s.replace("\f","\\f")
    return s

# XXX move to util? pre-compile regex?
def printable_str( s ):
    l = len(s)
    ret = re.sub(f'[^{re.escape(string.printable)}]', '.', s)
#    ret = re.sub(f'[\t\n\r\v\f]', '.', ret)
    ret = escape_spaces(ret)
    return (ret,l)

def as_tailspec( ptr, minasc, spec ):
#    vdb.util.bark() # print("BARK")
#    print("ptr = '%x'" % (ptr,) )

    for sp in spec:
        if( sp == "a" ): # points to an ascii string
            s = as_c_str(ptr)
            if( s is not None ):
                if( len(s) >= minasc ):
                    s,l = printable_str(s)
                    return f"[{l}]'{s}'"
        elif( sp == "x" ): # points to executable memory
            at = vdb.memory.mmap.get_atype( ptr )
            if( at  == vdb.memory.access_type.ACCESS_EX ):
                asm = vdb.asm.get_single(ptr)
                if( asm.find("(bad)") == -1 ):
                    return asm
        elif( sp == "n" ): # points to a named object
            a = annotate(ptr)
            if( a is not None ):
                # The caller will already have properly formatted the pointer with colors and name, so we point to
                # really nothing, but since "None" means to chain more, lets try empty string here
                return ""
        elif( sp == "d"): # points to a double
#            print("ptr = '%s'" % (ptr,) )
            try: # might not point to anything valid
                gptr = gdb.Value(ptr)
#                print("gptr = '%s'" % (gptr,) )
                dptr = gptr.cast(gdb.lookup_type("double").pointer())
#                print("dptr = '%s'" % (dptr,) )
                dvalue = dptr.dereference()
                if( math.isnan(dvalue) ):
                    continue
                if( dvalue == 0 ): # all 0 bytes result in this, most likely a false positive
                    continue
#                print("dvalue = '%s'" % (dvalue,) )
                m,e = math.frexp( dvalue )
#                print("m = '%s'" % (m,) )
#                print("e = '%s'" % (e,) )
                if( e >= max_exponents.elements[0] and e <= max_exponents.elements[1] ):
                    return f"(double){dvalue}"
            except:
                pass
        elif( sp == "D"): # Is itself possible a double value
            try:
                ba = struct.pack("q",int(ptr))
                dv = struct.unpack("d",ba)
                m,e = math.frexp( dv )
                if( e >= max_exponents.elements[0] and e <= max_exponents.elements[1] ):
                    return f"(double){dv}"
            except:
                pass
        else:
            # for convenienve just ignore them for now
            pass
#    print(f"No idea what {int(ptr):#0x} points to really...")
    return None


def as_tail( ptr, minasc ):
    return as_tailspec( ptr, minasc, "ax" )

def color( ptr, archsize = None ):
    """Colorize the pointer according to the currently known memory situation"""

    if( archsize is None ):
        archsize = vdb.arch.pointer_size

    ptr=vdb.util.xint(ptr)
    plen = archsize // 4
#    t,additional = get_type(ptr,archsize)

    s,mm,col,additional = vdb.memory.mmap.color(ptr,colorspec=vdb.memory.default_colorspec.value)
#    scolor = colormap.get(t,color_unknown)

    if( mm.mtype == vdb.memory.memory_type.NULL ):
        ps = f"{ptr:0{plen}x}"
        ps0 = ""
        ps1 = ""
        rest=False
        for p in ps:
            if( rest or p != "0" ):
                ps1 += p
                rest = True
            else:
                ps0 += p
        ret,rl = vdb.color.colorl("0x" + ps0,col)
        ret += ps1
        rl += len(ps1)
    else:
#        print("ptr = '%s'" % ptr )
#        print("plen = '%s'" % plen )
#        print("type(ptr) = '%s'" % type(ptr) )
        ret,rl = vdb.color.colorl(f"0x{ptr:0{plen}x}",col)
#    return ( ret, additional )
    return ( ret, additional, col, mm, rl )

def colors( ptr, archsize = None ):
    cc,_,_,_,cl = color(ptr,archsize)
    return (cc,cl)

# @return pure means it is just the pointer, no additional text (but maybe additional colouring)
# Make this return the display length too somehow
@vdb.util.memoize( [ gdb.events.stop, vdb.event.theme_changed ] )
def chain( ptr, archsize = None, maxlen = 8, test_for_ascii = True, minascii = None, last = True, tailspec = None, do_annotate = True ):
    if( archsize is None ):
        archsize = vdb.arch.pointer_size

    if( maxlen == 0 ):
        return (ellipsis.value,True)

#    print("chain(0x%x,…)" % ptr )
#    print("type(ptr) = '%s'" % type(ptr) )
    ret,add,_,_,_ = color(ptr,archsize)
    pure = True

    if( do_annotate ):
        an = annotate( ptr )
    else:
        an = None
    plen = archsize // 4
    plen += 4
    if( an is not None ):
        ret += f" {an:<{plen}}"
        pure = False
    if( minascii is None ):
        minascii = min_ascii.value
    if( tailspec is not None ):
        s = as_tailspec( ptr, minascii, tailspec )
    else:
        s = as_tail(ptr, minascii)
    if( s is not None ):
        if( len(s) > 0 ):
            ret += f"{arrow_right.value}{s}"
            pure = False
            return (ret,pure)
    if( add is not None and test_for_ascii ):
        ascstring = add[1]
        ascstring = escape_spaces(ascstring)
        pure = False
        ret += f"   {ascstring}"
    try:
        nptr,gvalue = dereference( ptr )

#        print(f"{nptr.type=}")
#        print(f"{nptr.bytes=}")
#        print(f"{gvalue.type=}")
#        print(f"{gvalue.bytes=}")

        if( int(nptr) == int(gvalue) ):
            ret += arrow_infinity.value + color(gvalue,archsize)[0]
            pure = False
        else:
#        print("gvalue = '%s'" % gvalue )
            if( not last and maxlen == 1):
                pass
            else:
                ret += arrow_right.value + chain(gvalue,archsize,maxlen-1,tailspec=tailspec)[0]
                pure = False
    except gdb.MemoryError as e:
#        print("e = '%s'" % e )
        pass
    except:
        raise
    return (ret,pure)

class PointerPrinter:

    def __init__( self, val, prefix="" ):
        self.val = val
        self.prefix=prefix

    def to_string( self ):
#        print("POINTER PRINTER")
#        print("CALL RAW")
        ret = self.prefix + self.val.format_string(raw=True)
#        print("CALL COLOR")
        cptr,_,_,_,_ = color(int(self.val))
#        print("CALL REPLACE")
        ret = ret.replace(f"{int(self.val):#0x}",cptr)
#        print("GET SYMBOLS")
        syms = vdb.memory.get_symbols(int(self.val),1)
#        print(f"{syms=}")
#        print(f"{len(syms)=}")
        if( len(syms) ):
            syms = syms[int(self.val)]
            syms = syms.pop()
            syms = syms[2]
            if( ret.find(syms) == -1 ):
                ret += f" <{syms}>"
#            print(f"{ret.find(syms)=}")
#            print(f"{syms=}")
#        ret,pure = chain(self.val)
        return ret

def _pointer_printer( val ):
    t = val.type.strip_typedefs()
    match(t.code):
        case gdb.TYPE_CODE_PTR:
            return PointerPrinter(val)
        case gdb.TYPE_CODE_REF:
            return PointerPrinter(val.address,"@")
        case _:
            return None



gdb.pretty_printers.append(_pointer_printer)

# vim: tabstop=4 shiftwidth=4 expandtab ft=python
