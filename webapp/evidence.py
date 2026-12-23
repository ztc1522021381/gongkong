"""Compatibility shim: canonical implementation lives in ``gk.governance.evidence``."""

import importlib
import sys

sys.modules[__name__] = importlib.import_module("gk.governance.evidence")
