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

# Chrome (border/panel/status/app-frame) colors. PARAM_COLOUR params named
# vdb-cui-colors-* so the theme machinery (vdb/theme.py load_cfg) fills them
# from a [cui.colors] section of the active theme TOML, exactly like every
# other module. They map 1:1 onto the textual Theme fields (see
# _textual_theme below); the value is a hex color string.
# Consistency: the pane CONTENT is colored by the per-module vdb-*-colors-*
# params (asm, bt, regs, ...), which the SAME theme file fills, so content
# and chrome follow one theme by construction.
cui_colors_primary  = vdb.config.parameter("vdb-cui-colors-primary",  "#0178D4", "cui app primary color (borders, titles)", gdb_type = vdb.config.PARAM_COLOUR )
cui_colors_accent   = vdb.config.parameter("vdb-cui-colors-accent",   "#ffa62b", "cui accent color (focused border)", gdb_type = vdb.config.PARAM_COLOUR )
cui_colors_error    = vdb.config.parameter("vdb-cui-colors-error",    "#ba3c5b", "cui error color (pane errors, status errors)", gdb_type = vdb.config.PARAM_COLOUR )
cui_colors_success  = vdb.config.parameter("vdb-cui-colors-success",  "#88ff47", "cui success color (register names)", gdb_type = vdb.config.PARAM_COLOUR )
cui_colors_warning  = vdb.config.parameter("vdb-cui-colors-warning",  "#ffa62b", "cui warning color", gdb_type = vdb.config.PARAM_COLOUR )
cui_colors_foreground = vdb.config.parameter("vdb-cui-colors-foreground", "#ffffff", "cui default text color", gdb_type = vdb.config.PARAM_COLOUR )
cui_colors_background = vdb.config.parameter("vdb-cui-colors-background", None, "cui background (empty = let textual/terminal decide)", gdb_type = vdb.config.PARAM_COLOUR )
cui_colors_surface  = vdb.config.parameter("vdb-cui-colors-surface",  None, "cui surface color (status strip)", gdb_type = vdb.config.PARAM_COLOUR )
cui_colors_panel    = vdb.config.parameter("vdb-cui-colors-panel",    None, "cui panel color", gdb_type = vdb.config.PARAM_COLOUR )
cui_dark            = vdb.config.parameter("vdb-cui-dark", True, "cui: true = dark base theme (not derived from a color)")

# (param, theme field); None params fall back to the textual base theme
_THEME_FIELD_MAP = (
    ( cui_colors_primary,   "primary" ),
    ( cui_colors_accent,    "accent" ),
    ( cui_colors_error,     "error" ),
    ( cui_colors_success,   "success" ),
    ( cui_colors_warning,   "warning" ),
    ( cui_colors_foreground, "foreground" ),
    ( cui_colors_background, "background" ),
    ( cui_colors_surface,   "surface" ),
    ( cui_colors_panel,     "panel" ),
)

def _textual_theme( ):
    # Build the textual.Theme for the currently active vdb theme (or the
    # "vdb-default" set of params if no vdb theme is loaded). Returns None if
    # textual is not available — run() falls back to textual's own default.
    import vdb.theme
    try:
        from textual.theme import Theme
    except ImportError:
        return None
    base = vdb.theme.current_theme_name or "default"
    vals = {}
    for param, field in _THEME_FIELD_MAP:
        v = param.value
        if( v not in ( None, "" ) ):
            vals[field] = str( v )
    vals.setdefault( "primary", "#0178D4" )
    tname = f"vdb-{base}"
    return Theme( name = tname, dark = bool( cui_dark.value ), **vals )

def apply_theme( app ):
    # Register + (re)apply on a running textual App. Called at takeover and
    # on theme_changed so `set vdb-theme ...` recolors a live CUI.
    t = _textual_theme( )
    if( t is None ):
        return
    try:
        app.register_theme( t )
        app.theme = t.name
        vdb.util.log(f"cui: applied textual theme '{t.name}'", level=3 )
    except Exception:
        vdb.print_exc()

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
    mark = os.environ.get( "VDB_CUI_SMOKE_STOP_MARK" )
    def markfile( line ):
        if( mark ):
            try:
                with open( mark, "a" ) as f:
                    f.write( line + f" t={time.monotonic():.3f}\n" )
            except Exception:
                pass
    markfile( "takeover_start" )
    _require_tty()
    if( gdbio.is_active() ):
        vdb.util.log("cui: already active, re-attaching", level=3 )
        markfile( "takeover_reattach" )
        return
    gdbio.reset_state( )
    # lazy: textual is only needed now
    import vdb.cui.app as appmod
    _app_run = [True]
    gdbio.set_active( True, _app_run )
    app_thread = threading.Thread( target=appmod.run, args=( _app_run, ), daemon=True, name="vdb-cui" )
    app_thread.start()
    vdb.util.log("cui: takeover, app thread started", level=3 )
    markfile( "app_thread_started" )
    # initial data pass (we are at a stop, or running — either way state
    # is set correctly by the collectors / hooks)
    try:
        gdbio.main_q.put( {"type": "get_panes"} )
        gdbio.drain_main_q()
        vdb.util.log("cui: takeover, initial data pass done", level=3 )
        markfile( "takeover_done" )
    except BaseException as e:
        # a failing data pass must not abort the rest of a breakpoint
        # `commands` block (the 'continue' after `cui takeover` would be
        # silently skipped) — log and carry on
        vdb.util.log(f"cui: takeover, initial data pass failed: {e!r}", level=1 )
        markfile( f"takeover_failed {e!r}" )
        if( vdb.cui.gdbio.cui_debug.value ):
            vdb.print_exc()

def exit_cui():
    global app_thread, _app_run
    if( not gdbio.is_active() ):
        vdb.util.log("cui: not active, nothing to exit", level=3 )
        return
    # ask the app thread to stop and wait for it to actually leave BEFORE
    # we return to gdb's prompt. If we returned while the app was still
    # running, gdb's prompt would be live behind a live textual app and
    # every command we typed would be swallowed by the app — the observed
    # "gdb ignores input after cui exit" bug. The app signals
    # app_exit_event from its finally-block, so this can never hang on a
    # crashed app (the timer guard in action_quit_cui exits anyway).
    gdbio.main_q.put( {"type": "exit_cui"} )
    gdbio.drain_main_q()
    if( not gdbio.app_exit_event.wait( timeout=10 ) ):
        vdb.util.log("cui: app thread did not exit within 10s, giving up wait", level=2 )
    if( app_thread is not None and app_thread.is_alive() ):
        app_thread.join( timeout=2 )
        if( app_thread.is_alive() ):
            vdb.util.log("cui: app thread still alive after join", level=2 )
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