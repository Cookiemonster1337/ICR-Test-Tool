"""
Standalone ICR/TPR Analysis app.

A standalone version of the /icr-plot page from the main web app:
same layout and functionality, but no login required.

Start with:
    .venv\\Scripts\\python.exe ICR-App\\app.py

The app opens in your default browser (http://127.0.0.1:8051, or the next
free port if 8051 is taken). The packaged Windows build (ICR-TPR-Analysis.exe)
does the same on double-click.

Environment variables (all optional):
    ICR_PORT        use exactly this port instead of searching from 8051
    ICR_NO_BROWSER  set to 1 to skip opening the browser
"""

import logging
import os
import socket
import sys
import threading
import time
import webbrowser

# Base folder: normal script location, or the PyInstaller extraction dir when frozen.
if getattr(sys, "frozen", False):
    BASE_DIR = sys._MEIPASS  # type: ignore[attr-defined]
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Make the ICR-App folder importable regardless of the working directory.
sys.path.insert(0, BASE_DIR)

import dash

APP_TITLE = "ICR / TPR Analysis"
HOST = "127.0.0.1"
DEFAULT_PORT = 8051

app = dash.Dash(
    __name__,
    title=APP_TITLE,
    suppress_callback_exceptions=True,
    assets_folder=os.path.join(BASE_DIR, "assets"),
)

import icr_page

app.layout = icr_page.layout()


def port_is_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if os.name != "nt":
            # Match the web server, which can reuse a port that was just
            # released. (On Windows this option would allow sharing a port
            # that is in use, so it is left off there.)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((HOST, port))
        except OSError:
            return False
    return True


def choose_port():
    """ICR_PORT if set, else the first free port from 8051 on."""
    requested = os.environ.get("ICR_PORT", "").strip()
    if requested:
        return int(requested)
    for port in range(DEFAULT_PORT, DEFAULT_PORT + 50):
        if port_is_free(port):
            return port
    # Let the OS pick any free port as a last resort.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def open_browser_when_ready(url, port, timeout=60):
    """Open the browser once the server accepts connections."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((HOST, port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.2)
    webbrowser.open(url)


def main():
    port = choose_port()
    url = f"http://{HOST}:{port}"

    # Hide the development-server warning and per-request log lines;
    # errors still reach the console.
    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    print(f"{APP_TITLE} is running at {url}")
    print(f"Projects are saved in: {icr_page.projects_dir()}")
    print("Keep this window open while you use the app. Close it to stop the app.")
    sys.stdout.flush()

    if os.environ.get("ICR_NO_BROWSER", "").strip() not in ("1", "true", "yes"):
        threading.Thread(
            target=open_browser_when_ready, args=(url, port), daemon=True
        ).start()

    app.run(host=HOST, port=port, debug=False)


if __name__ == "__main__":
    main()
