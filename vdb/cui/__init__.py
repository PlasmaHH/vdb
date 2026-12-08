#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# vdb/cui — the textual UI mode (plan: cui_plan.md).
#
# Package layout (mirrors vdb/asm/):
#   __init__.py  cmd_cui (takeover|exit) + params + app lifecycle. The
#                module the loader imports (vdb start: "cui").
#   gdbio.py     the gdb seam: queues, handler table, collectors, drain
#                hooks. Plain-python testable (tests/cui_mock.py).
#   app.py       the app (worker thread). M0.1: no-op stub; M0.2: textual.
#                `import textual` lives in app.py only, and app.py is
#                imported lazily inside takeover() so it is never a
#                load-time dependency of this package.

import vdb.command
import vdb.color
import vdb.config
import vdb.util
import vdb.event

import gdb

import os
import sys
import threading
import time
import traceback

import vdb.cui.gdbio as gdbio

cui_exit_key = vdb.config.parameter("vdb-cui-exit-key", "ctrl+q", "keybinding to exit the cui")

app_thread = None
_app_run = None

def _require_tty():
    # never corrupt a piped session / test harness.
    # Check the actual fd, NOT sys.stdout.isatty(): gdb replaces
    # sys.stdout with its own writer whose isatty() reports False even
    # when the terminal is a real tty (verified: stdout.isatty()==False,
    # os.isatty(1)==True under a pty).
    if( not os.isatty( 1 ) ):
        raise gdb.error("cui needs a tty")

def takeover():
    global app_thread, _app_run
    _require_tty()
    if( gdbio.is_active() ):
        vdb.util.log("cui: already active, re-attaching", level=3 )
        return
    # lazy: textual is only needed now
    import vdb.cui.app as appmod
    _app_run = [True]
    gdbio.set_active( True, _app_run )
    app_thread = threading.Thread( target=appmod.run, args=( _app_run, ), daemon=True, name="vdb-cui" )
    app_thread.start()
    vdb.util.log("cui: takeover, app thread started", level=3 )
    # initial data pass (we are at a stop, or running — either way state
    # is set correctly by the collectors / hooks)
    gdbio.main_q.put( {"type": "get_panes"} )
    gdbio.drain_main_q()

def exit_cui():
    global app_thread, _app_run
    if( not gdbio.is_active() ):
        vdb.util.log("cui: not active, nothing to exit", level=3 )
        return
    gdbio.main_q.put( {"type": "exit_cui"} )
    gdbio.drain_main_q()
    if( app_thread is not None and app_thread.is_alive() ):
        app_thread.join( timeout=2 )
        if( app_thread.is_alive() ):
            vdb.util.log("cui: app thread did not exit within 2s", level=2 )
    gdbio.set_active( False, None )
    app_thread = None
    _app_run = None
    vdb.util.log("cui: exited, prompt restored", level=3 )

def start():
    gdbio.start()

class cmd_cui(vdb.command.command):
    """
cui takeover
cui exit
    """

    def __init__ (self):
        super (cmd_cui, self).__init__ ("cui", gdb.COMMAND_DATA)
        self.needs_parameters = True

    def do_invoke (self, argv ):
        argv,flags = self.flags(argv)
        self.dont_repeat()
        if( len(argv) == 0 ):
            raise RuntimeError(f"Missing subcommand, use 'help cui'")
        subcmd = argv[0]
        argv = argv[1:]
        match subcmd:
            case "takeover":
                takeover()
            case "exit":
                exit_cui()
            case _:
                raise RuntimeError(f"Unknown subcommand")

cmd_cui()
# vim: tabstop=4 shiftwidth=4 expandtab ft=python