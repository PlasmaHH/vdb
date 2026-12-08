#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# vdb/cui/app.py — the app (worker thread).
#
# M0.1: no-op lifecycle stub. It proves the whole thread/queue round trip
# without textual: run() pumps ui_q until the run flag clears, prints
# what it receives, and posts nothing but exits cleanly. The textual app
# (M0.2) replaces the pump body with the real UI; `import textual` will
# live in this file only, and is imported INSIDE run(), never at module
# top, so this package stays import-safe for the test harness.

import time

import vdb.util

import vdb.cui.gdbio as gdbio

def _print_msg( msg ):
    if( msg.get("type") == "panes" ):
        vdb.util.log(f"cui: bundle received running={msg['running']} exited={msg['exited']} "
                     f"regs={len(msg['regs']['ok'] or [])} bt={len(msg['bt']['ok'] or [])}", level=3 )
        for name in ( "regs", "bt", "asm", "src" ):
            if( msg[name].get("error") ):
                vdb.util.log(f"cui: {name} pane error: {msg[name]['error']}", level=3 )
    elif( msg.get("type") == "state" ):
        vdb.util.log(f"cui: state {msg}", level=3 )
    elif( msg.get("type") == "exit_ok" ):
        vdb.util.log("cui: exit_ok, app thread exiting", level=3 )
        return False
    elif( msg.get("type") == "error" ):
        vdb.util.log(f"cui: error {msg.get('msg')}", level=3 )
    return True

def run( run_flag ):
    # ~100 ms pump interval (same cadence the M0.2 message pump uses)
    while( run_flag[0] ):
        got = False
        while True:
            try:
                msg = gdbio.ui_q.get_nowait()
            except Exception:
                break
            got = True
            if( not _print_msg( msg ) ):
                return
        if( not got ):
            time.sleep( 0.1 )
    vdb.util.log("cui: run() returning", level=3 )
    return

# vim: tabstop=4 shiftwidth=4 expandtab ft=python