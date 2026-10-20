"""Keep user-requested transfers running with the display off on macOS."""

from contextlib import contextmanager
import logging
import os
import subprocess
import sys


@contextmanager
def active_transfer():
    # The child assertion expires even if this worker crashes. Do not keep the
    # display on, change global energy settings, or prevent explicit/lid sleep.
    assertion = None
    if sys.platform == "darwin":
        try:
            assertion = subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as error:
            logging.warning("Cannot prevent idle sleep during transfer: %s", error)
    try:
        yield
    finally:
        if assertion is not None:
            assertion.terminate()
            try:
                assertion.wait(timeout=3)
            except subprocess.TimeoutExpired:
                assertion.kill()
                assertion.wait(timeout=3)
