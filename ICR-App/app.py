"""
Standalone ICR/TPR Analysis app.

A standalone version of the /icr-plot page from the main web app:
same layout and functionality, but no login required.

Start with:
    .venv\\Scripts\\python.exe ICR-App\\app.py

Then open http://127.0.0.1:8051 in your browser.
"""

import os
import sys

# Make the ICR-App folder importable regardless of the working directory.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dash

app = dash.Dash(__name__, title="ICR / TPR Analysis", suppress_callback_exceptions=True)

import icr_page

app.layout = icr_page.layout()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8051, debug=False)
