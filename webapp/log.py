"""Compatibility shim: canonical implementation lives in ``gk.kernel.log``."""

import importlib
import sys

sys.modules[__name__] = importlib.import_module("gk.kernel.log")
