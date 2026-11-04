"""Import only the actual Modbus/S7 modules in the standalone host harness.

Conpot's package initializer eagerly imports every protocol, including unrelated
native dependencies. This isolated harness supplies the parent package path,
then imports the unmodified protocol modules normally. No protocol handler,
state store, transport, provider or response is stubbed. The all-protocol CLI
and its dependency installation are outside this focused host validation.
"""

import importlib.machinery
from pathlib import Path
import sys
import types


def activate():
    if "conpot.protocols" not in sys.modules:
        module = types.ModuleType("conpot.protocols")
        module.__path__ = [
            str(Path(__file__).resolve().parents[1] / "conpot" / "protocols")
        ]
        module.__package__ = "conpot.protocols"
        module.__spec__ = importlib.machinery.ModuleSpec(
            "conpot.protocols", loader=None, is_package=True
        )
        sys.modules["conpot.protocols"] = module


if __name__ == "__main__":
    activate()
    import pytest

    raise SystemExit(pytest.main(sys.argv[1:]))
