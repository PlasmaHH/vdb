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

import os
import queue
import time
import traceback

import gdb

import vdb.config
import vdb.event
import vdb.util

cui_debug    = vdb.config.parameter("vdb-cui-debug", False, "log every cui queue message")
cui_src_lines = vdb.config.parameter("vdb-cui-src-lines", 8, "source context lines per side")

main_q = queue.Queue() # UI thread -> main thread
ui_q = queue.Queue()   # main thread -> UI thread

# The app thread's exit signal; the app owns setting it, we wait on it in
# the main-thread exit path so gdb's prompt is never left behind a live
# app thread that would eat the next line of input.
import threading
app_exit_event = threading.Event()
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
    # gdb.execute(to_string=True) can capture stdout written by OTHER threads
    # (vdb console logging, prompt output) — a captured line must never be
    # mistaken for a frame, so require the real frame shape: "#N" followed
    # by a hex address or an "in <func>" clause. Anything else is dropped.
    txt = gdb.execute( "bt", to_string=True )
    frame_re = vdb.util.re.compile(r"^\s*#(\d+)\s+(?:(0x[0-9a-fA-F]+)\s+in\s+)?(.+)$")
    bt = []
    for line in txt.splitlines():
        m = frame_re.match( line )
        if( m is None ):
            continue
        rest = m.group(3)
        # split "func (args) at loc" / "func (args) in file:line"
        am = vdb.util.re.match(r"^(.*?)\s*\((.*)\)\s*(?:at|in)\s*(.+)$", rest )
        if( am is not None ):
            func, args, loc = am.group(1), am.group(2), am.group(3).strip()
        else:
            am2 = vdb.util.re.match(r"^(.*?)\s*(?:at|in)\s+(.+)$", rest )
            if( am2 is not None ):
                func, args, loc = am2.group(1), "", am2.group(2).strip()
            else:
                func, args, loc = rest, "", ""
        bt.append( {"num": int(m.group(1)), "func": func, "args": args, "loc": loc} )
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

def collect_bundle( frame = None ):
    # selected_frame() raises when no frame exists (inferior exited, before
    # first stop) — that is a state, not a per-pane error: report it on the
    # status line and leave the panes empty. The frame may be passed in
    # (on_stop settles it with _frame_settled before collecting).
    if( frame is None ):
        try:
            frame = gdb.selected_frame( )
        except gdb.error as e:
            return { "type": "panes", "running": running, "exited": exited,
                     "noframe": str(e),
                     "regs": {"ok": None, "error": None},
                     "bt": {"ok": None, "error": None},
                     "asm": {"ok": None, "error": None},
                     "src": {"ok": None, "error": None} }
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

def handler_app_gone( msg ):
    # the app thread exited on its own (C-q); the main thread did not
    # initiate this, so nothing is waiting on it — just drop the state so
    # a later 'cui takeover' works and the hooks stop firing
    if( is_active() ):
        set_active( False, None )
        vdb.util.log("cui: app thread gone, state cleared", level=3 )

HANDLERS = {
    "get_panes": handler_get_panes,
    "exit_cui":  handler_exit_cui,
    "app_gone":  handler_app_gone,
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
# The python stop event can fire BEFORE gdb has finished settling the stop:
# the breakpoint's `commands` list has not run yet, the selected thread
# still reports "running" and no frame is selected (observed on gdb 19 in
# the cui smoke — T2a: marker showed
#   pc:error('Selected thread is running.')
#   frame:error('No frame is currently selected.') thstate=True
# while a raw-gdb repro of the identical fd-swap scenario settles cleanly).
# State queries done at the event then raise or see the old running state.
# _frame_settled() queries the frame once, non-blocking: it must never hold
# the main loop (a retry loop with sleeps here dropped the next stop), so on
# failure it returns None and a later stop/before_prompt refresh picks it up.

def _frame_settled( ):
    # Query the frame ONCE, non-blocking. Do NOT retry with a sleep: this runs
    # inside the gdb.events.stop handler, which is on gdb's main loop. A
    # 0.5s retry loop there blocks the main loop for half a second while the
    # inferior keeps running (the stop event can fire *after* the breakpoint
    # `commands` block already issued `continue`), and gdb then drops the next
    # stop — the thread is "running" in Python but stopped in the inferior.
    # (Verified: raw gdb with a fast stop handler services every stop cleanly;
    # adding a blocking settle loop drops stops after the first.) If the frame
    # isn't settled yet, return None and let a later stop/before_prompt refresh.
    mark = os.environ.get( "VDB_CUI_SMOKE_STOP_MARK" )
    try:
        return gdb.selected_frame( )
    except gdb.error as e:
        thstate = "?"
        try:
            th = gdb.selected_thread( )
            thstate = th.is_running( ) if th is not None else None
        except Exception as e2:
            thstate = f"ERR:{e2!r}"
        vdb.util.log(f"cui on_stop: no frame ({e!r}) thstate={thstate}", level=2 )
        if( mark ):
            try:
                with open( mark, "a" ) as f:
                    f.write( f"settle-try 1 frame={e!r} th={thstate} t={time.monotonic():.3f}\n" )
            except Exception:
                pass
        return None

@vdb.event.stop()
def on_stop( _ev = None ):
    global running, exited
    vdb.util.log(f"cui on_stop: event {type(_ev).__name__} cui_active={cui_active}", level=3 )
    if( not cui_active ):
        return
    running = False
    # The event can beat gdb's own settling (see _frame_settled): query the
    # frame once, giving it a bounded chance to become available.
    try:
        frame = _frame_settled( )
    except gdb.error:
        frame = None
    try:
        post( ui_q, collect_bundle( frame ) )
        drain_main_q()
    except Exception as e:
        vdb.util.log(f"cui on_stop: bundle post failed: {e!r}", level=3 )
        if( cui_debug.value ):
            traceback.print_exc()
        post( ui_q, {"type": "error", "msg": str(e)} )
    # Smoke-test hook (VDB_CUI_SMOKE_STOP_MARK): while the app owns the
    # terminal, gdb console output (breakpoint notifications, echo) is NOT a
    # reliable probe — it interleaves with the alt-screen redraws. The
    # definitive "stop events fire while the app is up" signal must come from
    # here: append one line per stop that actually reached an active cui.
    mark = os.environ.get( "VDB_CUI_SMOKE_STOP_MARK" )
    if( mark ):
        pc = "?"
        evname = type(_ev).__name__
        sel = "Y" if frame is not None else "N"
        why = ""
        try:
            pc = gdb.execute( "print/x $pc", to_string=True ).split()[-1]
        except Exception as e:
            why += f"pc:{e!r} "
        try:
            th = gdb.selected_thread()
            why += f"th={th.num if th else None}"
            try:
                why += f"thstate={th.is_running()}"
            except Exception:
                pass
        except Exception as e:
            why += f"th:{e!r} "
        try:
            why += f"t={time.monotonic():.3f}"
        except Exception:
            pass
        try:
            with open( mark, "a" ) as f:
                f.write( f"stop {pc} ev={evname} sel={sel} why={why}\n" )
            vdb.util.log(f"cui on_stop: stop marker appended ({mark}) pc={pc} ev={evname} sel={sel} why={why}", level=2 )
        except Exception as e:
            vdb.util.log(f"cui on_stop: marker write failed: {e!r}", level=2 )

# ---------------------------------------------------------------------------
# Smoke-test hook (tests/cui_smoke.py). While the app owns the terminal the
# driver cannot type commands, so breakpoint `commands` blocks drive the
# session and record their progress via smoke_mark() — same marker file as
# the stop/cont events.
# ---------------------------------------------------------------------------
SMOKE_ON = False

def smoke_mark( what ):
    mark = os.environ.get( "VDB_CUI_SMOKE_STOP_MARK" )
    if( not ( SMOKE_ON and mark ) ):
        return
    try:
        with open( mark, "a" ) as f:
            f.write( f"{what} t={time.monotonic():.3f}\n" )
    except Exception:
        pass

@vdb.event.cont()
def on_cont( _ev = None ):
    global running
    if( not cui_active ):
        return
    running = True
    post( ui_q, {"type": "state", "running": True} )
    drain_main_q()
    mark = os.environ.get( "VDB_CUI_SMOKE_STOP_MARK" )
    if( mark ):
        try:
            with open( mark, "a" ) as f:
                f.write( f"cont t={time.monotonic():.3f}\n" )
            vdb.util.log(f"cui on_cont: cont marker appended ({mark})", level=3 )
        except Exception as e:
            vdb.util.log(f"cui on_cont: marker write failed: {e!r}", level=2 )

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

@vdb.event.theme_changed()
def on_theme_changed( _ev = None ):
    # recolor a LIVE cui: the app thread re-registers/re-applies its textual
    # theme on its next pump. Param values (vdb-cui-colors-*) were just
    # refreshed by the theme load on the main thread, so building it in the
    # app thread sees the new values.
    if( cui_active ):
        ui_q.put( { "type": "theme" } )

def start():
    # second stage, called from vdb/cui/__init__.py
    debug("gdbio start: drain hooks installed")

def reset_state( ):
    # takeover() must start from a clean slate: running/exited are globals
    # that the previous session's hooks set (observed: takeover after an
    # inferior exit showed "inferior exited" until the next event), and the
    # queues may hold leftovers (a pending bundle, or an exit_ok nobody
    # consumed) that would render into or kill the fresh app.
    global running, exited
    running = False
    exited = False
    for q in ( main_q, ui_q ):
        while True:
            try:
                q.get_nowait( )
            except queue.Empty:
                break

def is_active():
    return cui_active

def set_active( v, app_run_flag=None ):
    global cui_active, app_run
    cui_active = v
    app_run = app_run_flag
    if( v ):
        # fresh session: the previous one (if any) already signalled
        app_exit_event.clear()

# vim: tabstop=4 shiftwidth=4 expandtab ft=python