"""Test-wide settings, applied before any app module is imported.

Delays that make the product humane (the 10-second undo window, spacing
between live sends, simulated sandbox latency) would only make the suite slow,
so they are zeroed here. Tests that exercise them pass explicit values to the
worker instead.
"""

import os

for key, value in {
    "UNDO_WINDOW_SECONDS": "0",
    "SANDBOX_DELAY_SECONDS": "0",
    "SEND_DELAY_MIN_SECONDS": "0",
    "SEND_DELAY_MAX_SECONDS": "0",
    "AI_MOCK_MODE": "true",
    "GEMINI_API_KEY": "",
    "TRUSTED_PROXY_HOPS": "1",
}.items():
    os.environ.setdefault(key, value)
