"""Run Amp Console in its own window: WebView2 on Windows, WebKit on macOS."""

import errno
import socket
import subprocess
import sys
import traceback
from http.server import HTTPServer
from socketserver import TCPServer
from threading import Thread

from app_paths import app_data
from server import SOURCE, Discovery, Handler, fir_tools, music_player


APP_DATA = app_data()
MAC = sys.platform == "darwin"
LOG = APP_DATA / ("mac-app.log" if MAC else "windows-app.log")


class DesktopServer(HTTPServer):
    # On macOS this allows a quick reopen on the same port, which the saved interface
    # settings belong to. It still refuses a port that another program is using.
    allow_reuse_address = MAC

    def server_bind(self):
        if MAC:
            # HTTPServer looks up this computer's name here, which can take seconds on a Mac.
            TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]
            return
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def prepare_system(cleanup):
    """Return anything that has to stay alive while the app runs."""
    if MAC:
        # App Nap would delay test audio, which leaves every millisecond, once the window is covered.
        import AppKit
        import Foundation
        activity = Foundation.NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
            Foundation.NSActivityUserInitiatedAllowingIdleSystemSleep | Foundation.NSActivityLatencyCritical,
            "Amplifier audio and monitoring")
        # Quitting from the menu ends the process without returning from webview.start().
        watcher = Foundation.NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
            AppKit.NSApplicationWillTerminateNotification, None, None, lambda _: cleanup())
        return activity, watcher
    import ctypes
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("StartWebcast.AmpConsole")
    return None


def show_error(text):
    if MAC:
        subprocess.run(["/usr/bin/osascript", "-e", "on run argv",
                        "-e", 'display alert "Amp Console could not start" message (item 1 of argv) as critical',
                        "-e", "end run", text], check=False)
        return
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, text, "Amp Console could not start", 0x10)


def main():
    import webview

    try:
        server = DesktopServer(("127.0.0.1", 8730), Handler)
    except OSError as error:
        if error.errno != errno.EADDRINUSE and getattr(error, "winerror", None) not in (10013, 10048):
            raise
        server = DesktopServer(("127.0.0.1", 0), Handler)

    with server:
        server.discovery = Discovery()
        server.discovery.start()
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        closed = False

        def cleanup():
            nonlocal closed
            if closed:
                return
            closed = True
            server.shutdown()
            worker.join()
            music_player.stop()
            SOURCE.stop()
            fir_tools.finish_all()
            print("Amp Console closed.", file=sys.stderr)

        keep = prepare_system(cleanup)
        try:
            webview.settings["ALLOW_DOWNLOADS"] = True
            webview.create_window("Amp Console", f"http://127.0.0.1:{server.server_port}/",
                                  width=1400, height=900, min_size=(760, 520))
            webview.start(gui="cocoa" if MAC else "edgechromium", private_mode=False,
                          storage_path=str(APP_DATA / "WebView2"))
        finally:
            cleanup()
            del keep


if __name__ == "__main__":
    try:
        APP_DATA.mkdir(parents=True, exist_ok=True)
        with LOG.open("w", encoding="utf-8", buffering=1) as log:
            # A Mac app opened from Finder has output streams, but they lead nowhere.
            bundled = MAC and getattr(sys, "frozen", False)
            if sys.stdout is None or bundled:
                sys.stdout = log
            if sys.stderr is None or bundled:
                sys.stderr = log
            try:
                main()
            except Exception:
                traceback.print_exc(file=log)
                raise
    except Exception as error:
        show_error(f"{error}\n\nLog: {LOG}")
