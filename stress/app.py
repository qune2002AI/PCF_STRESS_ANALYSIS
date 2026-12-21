"""Entry point of the packaged program (PyInstaller build).

    PCF-Stress-Viewer.exe            # bundled demo line, opens the browser
    PCF-Stress-Viewer.exe --pcf X.pcf --port 8765

The interpreter build runs the same way::

    python -m stress.app --pcf stress/samples/L-bend.pcf
"""

import argparse
import os
import socket
import sys
import threading
import webbrowser

from stress import server


def bundle_dir():
    """Folder holding bundled data: the one-file temp dir, or the package."""
    return getattr(sys, "_MEIPASS",
                   os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def default_pcf():
    demo = os.path.join(bundle_dir(), "samples", "demo-line.pcf")
    return demo if os.path.isfile(demo) else server.DEFAULT_PCF


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="PCF-Stress-Viewer",
                                 description="PCF ISO viewer / ASME B31.3 check")
    ap.add_argument("--pcf", default=None)
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    port = args.port or free_port()
    if not args.no_browser:
        timer = threading.Timer(0.6, webbrowser.open,
                                args=(f"http://127.0.0.1:{port}/",))
        timer.daemon = True
        timer.start()
    return server.main(["--pcf", args.pcf or default_pcf(),
                        "--port", str(port)])


if __name__ == "__main__":
    sys.exit(main())
