#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# vdb/cui/gdbio.py — the CUI's gdb seam (plan section 11.3).
#
# Textual runs in a worker thread that must never touch the gdb python API
# (it is single-threaded). This module owns the data-only message queues
# between the two and the single handler table that runs on the main gdb
# thread. Messages are plain dicts {"type": "<name>", ...} — never
# callables or gdb objects. This file is plain-python testable (mock gdb),
# and it is the seam where a future MII backend could be swapped in.
#
# Threading rules:
#   - drain_main_q() / the collectors: main thread ONLY
#   - post(): any thread (queue.Queue is thread-safe)
#   - while the inferior runs, gdb's main loop is blocked in the native
#     wait, so queued drains do not execute — the UI stays responsive but
#     data is frozen until execution stops. That is by design.

import queue
import traceback

import gdb

import vdb.config
import vdb.event
import vdb.util

cui_debug    = vdb.config.parameter("vdb-cui-debug", False, "log every cui queue message")
cui_src_lines = vdb.config.parameter("vdb-cui-src-lines", 8, "source context lines per side")

main_q = queue.Queue() # UI thread -> main thread
ui_q = queue.Queue()   # main thread -> UI thread

# The app thread's run flag; the app owns the object, we only clear it on exit
app_run = None
cui_active = False
running = False
exited = False


def debug( msg ):
    vdb.util.log(f"cui: {msg}", level=3 )


def post( q, msg ):
    if( cui_debug.value ):
        vdb.util.log(f"cui queue: {msg}", level=4 )
    q.put( msg )

# ---------------------------------------------------------------------------
# Data collection — main thread only. Each collector degrades individually:
# a failure becomes an error entry in the bundle for that pane only.
# ---------------------------------------------------------------------------

def collect_regs( frame ):
    # gdb.Frame has no registers(); the register set comes from the
    # architecture, values via read_register (works in real gdb and mock)
    regs = []
    for r in frame.architecture().registers():
        regs.append( {"name": r.name, "value": str( frame.read_register( r.name ) )} )
    return regs

def collect_bt( frame ):
    # real gdb: "#0  0x000000000040113e in main (argc=1) at t.c:5"
    txt = gdb.execute( "bt", to_string=True )
    bt = []
    for line in txt.splitlines():
        m = vdb.util.re.match(r"^\s*#(\d+)\s+(?:0x[0-9a-f]+ in )?(.*?)(?: \((.*)\))?(?: at (.*)| in (.+))?$", line)
        if( m is None ):
            continue
        loc = m.group(4) or m.group(5) or ""
        bt.append( {"num": int(m.group(1)), "func": m.group(2) or "", "args": m.group(3) or "", "loc": loc} )
    return bt

def collect_asm( frame ):
    import vdb.asm
    lng = vdb.asm.parse_from_gdb( "" )
    # M0 renders plain rows; the full vdb colorization lands in M2
    return {"text": lng.to_str( suppress_header=True )}

def collect_src( frame ):
    loc = frame.find_sal()
    if( loc is None or loc.symtab is None ):
        return {"file": None, "lines": [], "cur": None}
    # gdb >= 13 exposes symtab.filename as a plain str property (older
    # versions had it as a method); accept both.
    fname = loc.symtab.filename
    if( callable( fname ) ):
        fname = fname( )
    lineno = loc.line
    n = cui_src_lines.value
    try:
        with open( fname, "r", errors="replace" ) as f:
            all = f.readlines()
    except Exception:
        return {"file": fname, "lines": [], "cur": lineno}
    start = max( 0, lineno - 1 - n )
    end = min( len(all), lineno + n )
    return {"file": fname, "lines": [ ( start + i + 1, l.rstrip("\n") ) for i, l in enumerate(all[start:end]) ], "cur": lineno}

def collect_bundle():
    frame = gdb.selected_frame()
    bundle = { "type": "panes", "running": running, "exited": exited,
               "regs": {"ok": None, "error": None},
               "bt": {"ok": None, "error": None},
               "asm": {"ok": None, "error": None},
               "src": {"ok": None, "error": None} }
    for name, fn in ( ("regs", collect_regs), ("bt", collect_bt),
                      ("asm", collect_asm), ("src", collect_src) ):
        try:
            bundle[name]["ok"] = fn( frame )
        except Exception as e:
            bundle[name]["error"] = str(e)
            vdb.util.log(f"cui collect_{name} failed: {e}", level=3)
            if( cui_debug.value ):
                traceback.print_exc()
    return bundle

# ---------------------------------------------------------------------------
# Handler table — the ONLY dispatch mechanism (main thread only). Adding a
# capability means adding one entry, not a new transport mechanism.
# ---------------------------------------------------------------------------

def handler_get_panes( msg ):
    post( ui_q, collect_bundle() )

def handler_exit_cui( msg ):
    if( app_run is not None ):
        app_run[0] = False
    post( ui_q, {"type": "exit_ok"} )

HANDLERS = {
    "get_panes": handler_get_panes,
    "exit_cui":  handler_exit_cui,
    # M2+: "run_command", "set_breakpoint", "show_in", ...
}

def drain_main_q():
    # A broken handler degrades to an error in the UI, never propagates
    # into gdb's event loop
    while True:
        try:
            msg = main_q.get_nowait()
        except queue.Empty:
            return
        if( cui_debug.value ):
            vdb.util.log(f"cui main_q: {msg}", level=4 )
        fn = HANDLERS.get( msg.get("type") )
        if( fn is None ):
            post( ui_q, {"type": "error", "msg": f"no handler for {msg.get('type')!r}"} )
            continue
        try:
            fn( msg )
        except Exception as e:
            vdb.util.log(f"cui handler {fn.__name__} failed: {e}", level=3)
            if( cui_debug.value ):
                traceback.print_exc()
            post( ui_q, {"type": "error", "msg": str(e)} )

# ---------------------------------------------------------------------------
# Drain points (installed once at import; gated on cui_active). Event burst
# coalescing is free: stop() fires once per stop, so each data pass is one
# bundle, not one per register/memory event.
# ---------------------------------------------------------------------------

@vdb.event.stop()
def on_stop( _ev = None ):
    global running, exited
    if( not cui_active ):
        return
    running = False
    post( ui_q, collect_bundle() )
    drain_main_q()

@vdb.event.cont()
def on_cont( _ev = None ):
    global running
    if( not cui_active ):
        return
    running = True
    post( ui_q, {"type": "state", "running": True} )
    drain_main_q()

@vdb.event.exited()
def on_exited( _ev = None ):
    global exited
    if( not cui_active ):
        return
    exited = True
    post( ui_q, {"type": "state", "running": False, "exited": True} )
    drain_main_q()

@vdb.event.new_objfile()
def on_new_objfile( _ev = None ):
    global exited
    if( not cui_active ):
        return
    exited = False
    post( ui_q, {"type": "state", "running": False, "exited": False} )
    drain_main_q()

@vdb.event.before_prompt()
def on_before_prompt( _ev = None ):
    # so a message pressed between stops (e.g. C-q) is processed, not lost
    if( cui_active ):
        drain_main_q()

def start():
    # second stage, called from vdb/cui/__init__.py
    debug("gdbio start: drain hooks installed")

def is_active():
    return cui_active

def set_active( v, app_run_flag=None ):
    global cui_active, app_run
    cui_active = v
    app_run = app_run_flag

# vim: tabstop=4 shiftwidth=4 expandtab ft=python