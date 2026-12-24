"""Compatibility shim: canonical implementation lives in ``gk.kernel.io``."""

import importlib
import sys

sys.modules[__name__] = importlib.import_module("gk.kernel.io")
