"""Compatibility shim: canonical implementation lives in ``gk.kernel.executor``."""

import importlib
import sys

sys.modules[__name__] = importlib.import_module("gk.kernel.executor")
