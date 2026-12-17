#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# vdb/cui/app.py — the app (worker thread).
#
# M0.2: textual 2x2 layout (source / asm / regs / bt) + bottom status
# strip, ~100 ms message pump over gdbio.ui_q, C-q (vdb-cui-exit-key)
# exit, per-pane error display.
#
# Threading model (see gdbio.py): this thread never touches the gdb
# API. It owns the terminal while it runs; the main gdb thread stays
# alive but idle at its prompt. Two things keep that safe:
#   1. stdin is put in nonblocking mode before the app runs, so
#      gdb's own prompt read loop can never block on (or consume)
#      input — verified empirically: with O_NONBLOCK stdin gdb's
#      prompt idles and a later line typed at the terminal is picked
#      up and executed.
#   2. `import textual` and the signal guard live here only, applied
#      lazily inside run(). Textual's linux driver calls
#      signal.signal() (main-thread only) for SIGWINCH et al from this
#      worker thread; the guard degrades those setups instead of
#      raising. Verified via pty: app renders, key input works,
#      alt-screen enter/leave and cursor restore are clean.
#
# Known M0 degradation: terminal RESIZE while the app is up is not
# detected (the SIGWINCH handler cannot be installed off the main
# thread) — the app uses the size from takeover time. The next
# takeover picks up the new size. (M1: poll TIOCGWINSZ instead.)

import asyncio
import os
import re
import signal
import termios
import time

import vdb.util

import vdb.cui.gdbio as gdbio

# The driver calls signal.signal(SIGWINCH/SIGTTOU/SIGTTIN, ...) which
# raises ValueError off the main thread. Wrap it so those specific
# setups are skipped (resize stops working; startup continues).
_orig_signal = signal.signal

def _guarded_signal( signum, handler ):
    try:
        return _orig_signal( signum, handler )
    except ValueError:
        return signal.getsignal( signum )

signal.signal = _guarded_signal


def _install_asyncio():
    # Textual's App.run() needs a current event loop in *this* thread
    # (gdb's main thread has one, we don't). gdb's python allows asyncio
    # (verified under gdb 19 / python 3.13).
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop( loop )


# While the app owns the terminal, gdb's prompt (main thread) must NOT be
# reading the tty: two readers on fd 0 race for every keystroke — the
# observed symptom was typed text executing in the background prompt and
# its output mashing into the alt-screen.

# The fix: fd-swap (see _fd_swap_out below), verified under a pty in the
# POCs. Consequence: while the app is up, a line typed at the screen goes
# to the app, so 'cui exit' at the prompt cannot reach gdb — exit is
# app-initiated (C-q) or happens after the app is gone.

# Sequence in run(): _termios_save() on the real tty BEFORE the swap,
# _fd_swap_out() before _build_app() (the driver captures
# sys.__stdin__.fileno() == 0 in its __init__), then the TtyDriver
# subclass overrides the captured fd with the saved tty fd so the
# input thread reads the tty while gdb keeps the pipe end.

_fdswap_real = None
_fdswap_pipe_r = None
_fdswap_pipe_w = None
_fdswap_ttyfd = None

def _fd_swap_out():
    # fd 0 (gdb's stdin) becomes the read end of a fresh EMPTY pipe; the
    # real tty is saved as _fdswap_ttyfd for textual's driver.
    #
    # Verified under a pty (POC1/POC2, /tmp/poc*_driver.py, gdb 19):
    #   - gdb's C input loop idles on the pipe at 0% CPU
    #   - everything typed at the tty goes to textual (nothing to gdb);
    #     a line typed while swapped sits in the pty buffer and only
    #     executes after restore
    #   - inferior stops still fire gdb events while fd 0 is the pipe
    #     (on_stop fires; before_prompt does not — the prompt is never
    #     redisplayed, which is fine: drain_main_q is also called from
    #     the stop/cont/exited hooks)
    # The writer end must stay referenced: if it were GC'd and closed,
    # gdb's pipe read would see EOF.
    global _fdswap_real, _fdswap_pipe_r, _fdswap_pipe_w, _fdswap_ttyfd
    if( _fdswap_real is not None ):
        return
    _fdswap_ttyfd = os.dup( 0 )
    _fdswap_real = os.dup( 0 )
    _fdswap_pipe_r, _fdswap_pipe_w = os.pipe()
    os.dup2( _fdswap_pipe_r, 0 )
    os.close( _fdswap_pipe_r )
    vdb.util.log(f"cui: fd0 swapped to pipe (tty kept as {_fdswap_ttyfd})", level=4 )

_console_print_saved = None

def _console_mute():
    # While the app owns the terminal, NO console logging may print:
    # vdb.util logs straight to sys.stdout, which gdb's output stream is —
    # a log line from this (app) thread can be captured by a concurrent
    # gdb.execute(..., to_string=True) on the main thread (seen: a level-3
    # "cui: fd0 swapped" line was absorbed into a `bt` capture and rendered
    # as a fake backtrace frame, then crashed the pane on its brackets).
    # The file log is untouched (separate handler). maybe_logprint already
    # guards console_logprint != logprint, so the saved print simply
    # stops reaching the console.
    global _console_print_saved
    if( _console_print_saved is not None ):
        return
    _console_print_saved = vdb.util.console_logprint
    vdb.util.console_logprint = None

def _console_unmute():
    global _console_print_saved
    if( _console_print_saved is None ):
        return
    vdb.util.console_logprint = _console_print_saved
    _console_print_saved = None

def _fd_swap_in():
    # restore fd 0 to the tty; drop the extra dups and the pipe. The
    # pipe writer stays referenced while the app is up (gdb blocks on
    # the read end; nothing is ever written).
    global _fdswap_real, _fdswap_pipe_r, _fdswap_pipe_w, _fdswap_ttyfd
    if( _fdswap_real is not None ):
        os.dup2( _fdswap_real, 0 )
        os.close( _fdswap_real )
    if( _fdswap_ttyfd is not None ):
        os.close( _fdswap_ttyfd )
    if( _fdswap_pipe_w is not None ):
        os.close( _fdswap_pipe_w )
        # _fdswap_pipe_r was closed after dup2; fd 0 now points at the tty
    vdb.util.log("cui: fd0 restored to tty", level=3 )
    _fdswap_real = None
    _fdswap_pipe_r = None
    _fdswap_pipe_w = None
    _fdswap_ttyfd = None

def _tty_driver_class():
    # textual's LinuxDriver captures sys.__stdin__.fileno() (fd 0) in its
    # __init__ — and by the time it is built, fd 0 is the pipe (gdb's).
    # A subclass that overrides the attribute to the saved tty fd makes
    # the input thread (selector + raw os.read) read the tty while gdb
    # reads the pipe; termios/ioctl calls still hit a real tty.
    try:
        from textual.drivers.linux_driver import LinuxDriver
    except ImportError:
        return None
    class TtyDriver( LinuxDriver ):
        def __init__( self, app, *, debug = False, mouse = True, size = None ):
            super().__init__( app, debug = debug, mouse = mouse, size = size )
            self.fileno = _fdswap_ttyfd
            self.input_tty = True
    return TtyDriver


_orig_os_read = os.read

def _install_read_guard():
    # stdin is O_NONBLOCK for the lifetime of the app (gdb's prompt must
    # not block on it). But textual's input thread does raw os.read() on
    # the pty fd, and an EAGAIN there (spurious readiness / another reader
    # won the race) used to crash the whole input thread with a visible
    # panic traceback, leaving the prompt unusable until teardown. EAGAIN
    # on a real tty is "no data yet", not EOF — so retry until data or a
    # real error. Install in run(), restore in its finally-block.
    orig = _orig_os_read
    mark = os.environ.get( "VDB_CUI_SMOKE_STOP_MARK" )
    def guarded( fd, n ):
        if( mark and fd == 0 ):
            # diagnostic: any read of fd 0 (gdb's stdin) from a python
            # thread is the double-reader hazard — log it
            try:
                import threading
                with open( mark, "a" ) as f:
                    f.write( "fd0-read fd=%d n=%d thread=%s t=%.3f\n" % ( fd, n, threading.current_thread().name, time.monotonic() ) )
            except Exception:
                pass
        while True:
            try:
                return orig( fd, n )
            except BlockingIOError:
                if( fd != 0 ):
                    raise
                time.sleep( 0.005 )
    os.read = guarded

def _remove_read_guard():
    os.read = _orig_os_read


# Terminal attribute snapshot taken at takeover. textual's driver changes a
# lot more than we do (mode, echo, window-size queries...), and a crash
# inside the driver mid-teardown can leave the terminal half-configured —
# in the observed case that made gdb's prompt swallow its own input, so
# every command after the crash appeared to be ignored. Restoring the full
# saved state is the only reliable reset.
_termios_saved = None

def _termios_save():
    global _termios_saved
    try:
        _termios_saved = termios.tcgetattr( _fdswap_ttyfd if _fdswap_ttyfd is not None else 0 )
    except termios.error:
        _termios_saved = None
        vdb.util.log("cui: could not save termios state", level=2 )

def _termios_restore():
    if( _termios_saved is not None ):
        try:
            termios.tcsetattr( _fdswap_ttyfd if _fdswap_ttyfd is not None else 0, termios.TCSADRAIN, _termios_saved )
        except termios.error:
            vdb.util.log("cui: could not restore termios state", level=2 )


def _strip_ansi( s ):
    # vdb's color system (vdb.color) emits raw ANSI escapes; textual's
    # markup renderer cannot parse those. Collectors return vdb-colored
    # text (e.g. the asm pane via vdb.asm), so strip before markup-escaping.
    # M2 will re-color the asm pane with textual styles and can drop this.
    return re.sub( "\x1b\\[[0-9;?]*[a-zA-Z]", "", s or "" )


def _escape_markup( s ):
    # markup chars that would change styling if left in data
    return re.sub( r"[#*\[\]]", lambda m: "\\" + m.group(0), s or "" )


def _build_app( driver_class = None ):
    # imported here so `import vdb.cui.app` (module load) never pulls in
    # textual; run() calls this once, per takeover.
    from textual.app import App, ComposeResult
    from textual.containers import Container
    from textual.widgets import Static
    from textual.binding import Binding

    # exit key is a user param (vdb-cui-exit-key, "ctrl+q" default) — it is
    # read at app-build time (one build per takeover), which is when
    # re-binding matters; a mid-session `set` takes effect at the next
    # takeover.
    import vdb.cui
    exit_key = vdb.cui.cui_exit_key.value or "ctrl+q"

    class VdbCuiApp( App ):

        BINDINGS = [
            Binding( exit_key, "quit_cui", "Quit vdb cui" ),
        ]

        CSS = """
        #panes     { layout: grid; grid-size: 2 2;
                     height: 1fr; }
        #pane_src, #pane_asm, #pane_regs, #pane_bt { border: round; }
        #pane_src:focus, #pane_asm:focus,
        #pane_regs:focus, #pane_bt:focus { border: round $accent; }
        #status    { height: 1; dock: bottom; }
        """

        def compose( self ):
            # grid 2x2: the CSS #panes block (grid-size: 2 2) places the
            # four Static panes in order. Split widgets, the border-title
            # CSS property and the title= constructor arg are all gone in
            # textual 3.x — pane titles are set as the border_title attr.
            with Container( id="panes" ):
                for pid, ph, ttl in (
                    ( "pane_src",  "(no source)", "source" ),
                    ( "pane_regs", "(no regs)",   "regs" ),
                    ( "pane_asm",  "(no asm)",    "asm" ),
                    ( "pane_bt",   "(no bt)",     "bt" ) ):
                    w = Static( ph, id=pid )
                    w.border_title = ttl
                    # focusable: arrow/tab/click move a visible focus ring
                    # (the :focus border above) between panes. Content
                    # interaction (scroll, hover, menus) builds on this in
                    # M1 — without it the M1 focus logic would have no
                    # target.
                    w.can_focus = True
                    yield w
            yield Static( "", id="status" )

        def on_mount( self ):
            self.set_interval( 0.1, self._pump )

        # ---- message pump (one pass per ~100 ms tick) --------------------
        def _pump( self ):
            # A tick can still fire after self.exit() but before the screen
            # is unmounted — any widget access then raises. The app is gone
            # anyway; swallow it.
            try:
                self._pump_impl()
            except Exception:
                if( not self.is_running or self._exiting ):
                    return
                raise

        _exiting = False

        def _pump_impl( self ):
            bundle = None
            while True:
                try:
                    m = gdbio.ui_q.get_nowait()
                except Exception:
                    break
                if( m.get("type") == "panes" ):
                    bundle = m          # newest bundle wins
                elif( m.get("type") == "state" ):
                    self._apply_state( m )
                elif( m.get("type") == "error" ):
                    self._show_error( m.get("msg", str(m)) )
                elif( m.get("type") == "theme" ):
                    # live re-theme after `set vdb-theme ...` (main thread
                    # already refreshed the vdb-cui-colors-* params)
                    import vdb.cui
                    vdb.cui.apply_theme( self )
                elif( m.get("type") == "exit_ok" ):
                    self._exiting = True
                    self.exit()
                    return
            # do not touch widgets after self.exit() was called this pass
            if( bundle is not None and not self._exiting ):
                self._apply_bundle( bundle )

        def _pane( self, pane_id ):
            return self.query( "#" + pane_id ).first()

        def _set( self, pane_id, text ):
            # MarkupError must NEVER kill the app: it means some data slipped
            # through unescaped (observed: a log line captured by
            # gdb.execute(to_string=True) whose brackets parsed as markup).
            # Fallback: escape the whole text; log the offender once.
            w = self._pane( pane_id )
            if( w.renderable != text ):
                try:
                    w.update( text )
                except Exception as e:
                    # warn-once flag is per-app (instance), not a closure var —
                    # nonlocal can't reach class scope and would be a SyntaxError
                    if( not getattr( self, "_markup_warned", False ) ):
                        self._markup_warned = True
                        vdb.util.log(f"cui: markup rejected in {pane_id}: {e}", level=2 )
                        vdb.util.log(f"cui: offending text (truncated): {str(text)[:400]!r}", level=2 )
                    w.update( _escape_markup( str(text) ) )

        def _apply_state( self, m ):
            state = ""
            if( m.get("noframe") ):
                state = f"no frame ({_escape_markup( str(m['noframe']) )})"
            elif( m.get("exited") ):
                state = "inferior exited"
            elif( m.get("running") ):
                state = "running (data frozen)"
            self._set( "status", state )

        def _apply_bundle( self, b ):
            self._set( "pane_src",  self._render_src( b ) )
            self._set( "pane_asm",  self._render_asm( b ) )
            self._set( "pane_regs", self._render_regs( b ) )
            self._set( "pane_bt",   self._render_bt( b ) )
            self._apply_state( b )

        def _show_error( self, msg ):
            # red one-liner on the status strip; the app never crashes
            # on a gdb error
            self._set( "status", f"[color($error)]error: {_escape_markup( str(msg) )}[/]" )

        def action_quit_cui( self ):
            # C-q: the app thread initiates. Tell the main thread to drop
            # its state (app_gone) — we exit below either way, and the
            # finally-block in run() signals app_exit_event so a main
            # thread waiting on us can never block forever.
            gdbio.main_q.put( { "type": "app_gone" } )
            self.set_timer( 0.2, self.exit )

        # ---- pane renderers (bundle data -> textual markup) --------------
        # M0 renders plain markup (plan 11.8); vdb's full colorization of
        # the asm pane lands in M2.

        def _err( self, part, placeholder ):
            if( part.get("error") ):
                return f"[color($error)]{_escape_markup( str(part['error']) )}[/]"
            return placeholder

        def _render_src( self, b ):
            part = b.get("src") or {}
            if( part.get("error") ):
                return self._err( part, "(no source)" )
            src = part.get("ok") or {}
            lines = src.get("lines") or []
            if( not lines ):
                return f"(no source)" + ( f" ({_escape_markup( str(src.get('file')) )})" if src.get("file") else "" )
            cur = src.get("cur")
            out = []
            if( src.get("file") ):
                out.append( f"[color($foreground 50%)]{_escape_markup( src['file'] )}[/]" )
            for num, text in lines:
                if( num == cur ):
                    out.append( f"[color($primary)] {num:5d}  {_escape_markup( text )}[/]" )
                else:
                    out.append( f"[color($foreground 50%)]{num:5d}[/]  {_escape_markup( text )}" )
            return "\n".join( out )

        def _render_asm( self, b ):
            part = b.get("asm") or {}
            if( part.get("error") ):
                return self._err( part, "(no asm)" )
            asm = part.get("ok") or {}
            return _escape_markup( _strip_ansi( asm.get("text") or "" ).strip() ) or "(no asm)"

        def _render_regs( self, b ):
            regs = (b.get("regs") or {}).get("ok")
            if( (b.get("regs") or {}).get("error") ):
                return self._err( b.get("regs") or {}, "(no regs)" )
            if( not regs ):
                return "(no regs)"
            return "\n".join(
                f"[color($success)]{_escape_markup( _strip_ansi( str(r.get('name')) ) )}[/]  {_escape_markup( _strip_ansi( str(r.get('value')) ) )}"
                for r in regs )

        def _render_bt( self, b ):
            bt = (b.get("bt") or {}).get("ok")
            if( (b.get("bt") or {}).get("error") ):
                return self._err( b.get("bt") or {}, "(no bt)" )
            if( not bt ):
                return "(no bt)"
            return "\n".join(
                f"[color($foreground 50%)]#{r.get('num')}[/]  [bold]{_escape_markup( _strip_ansi( str(r.get('func')) ) )}[/bold]"
                + ( f" [{_escape_markup( _strip_ansi( str(r.get('args')) ) )}]" if r.get("args") else "" )
                + ( f"  [color($foreground 50%)]{_escape_markup( _strip_ansi( str(r.get('loc')) ) )}[/]" if r.get("loc") else "" )
                for r in bt )

    return VdbCuiApp( driver_class = driver_class ) if driver_class else VdbCuiApp()


def run( app_run ):
    # Worker thread entry (started by vdb/cui.__init__.takeover).
    # Terminal is ours for the lifetime of app_run[0]; on the way out we
    # restore the fd state we changed so gdb's prompt works again.
    # The event starts set = "app not running"; app.run() below clears it,
    # and the finally-block sets it again, so a main thread in
    # exit_cui() that waits on it can never block forever.
    _install_asyncio()
    _console_mute()         # no console logging while the app owns the tty
    _fd_swap_out()          # fd 0 -> empty pipe (gdb idles there)
    _termios_save()         # save the tty state BEFORE the driver touches it
    _install_read_guard()
    try:
        app = _build_app( _tty_driver_class() )
        def _stop_if_flag_cleared():
            # main thread said go away (cui exit) or our own C-q handler
            # posted exit_ok (handled in _pump_impl)
            if( not app_run[0] ):
                app.exit()
        app.call_later( _stop_if_flag_cleared )
        import vdb.cui
        vdb.cui.apply_theme( app )   # chrome follows the active vdb theme
        app.run()
    finally:
        # Order matters: _termios_restore() needs the saved tty fd, so it
        # runs before _fd_swap_in() closes it. Also restores the tty to
        # blocking mode (the driver left it nonblocking). The unmute goes
        # AFTER _fd_swap_in(): nothing may print into gdb's output stream
        # while the terminal state is still being torn down.
        _termios_restore()
        _fd_swap_in()
        _remove_read_guard()
        _console_unmute()
        signal.signal = _orig_signal
        vdb.util.log("cui: app thread leaving, terminal restored", level=3 )
        gdbio.app_exit_event.set()
