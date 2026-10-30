"""Check that a migrated state file can be read by the old application image."""

import argparse
import hashlib
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["write", "read"], required=True)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    os.environ["STATE_FILE_PATH"] = str(args.state)
    os.environ["CONPOT_DISABLE_PHYSICS_THREAD"] = "1"
    os.environ["OPENAI_API_KEY"] = ""
    os.environ["AI_BASE_URL"] = ""
    import conpot
    from conpot.protocols.modbus import ai_honeypot as plant

    expected = {
        "analog_inputs": {"30001": 65.125, "30002": 2.605, "30003": 52.375},
        "coils": {"1": 1, "2": 0},
        "last_physics_update": 1770000000.125,
        "sensor_history": [
            {
                "time": 1770000000.125,
                "temp": 65.125,
                "pressure": 2.605,
                "water": 52.375,
                "cooling": 1,
                "feed": 0,
            }
        ],
        "recent_history": [
            {"time": 1770000000.125, "event": "isolated migration state compatibility"}
        ],
    }
    if args.mode == "write":
        if args.state.exists():
            raise RuntimeError("Refusing to overwrite existing state")
        plant.save_permanent_state(plant._normalize_state(expected.copy()))
    content_before = args.state.read_bytes()
    actual = plant.load_permanent_state()
    for key, value in expected.items():
        assert actual[key] == value, (key, actual[key], value)
    assert args.state.read_bytes() == content_before, "Loading changed persisted state"
    print(
        json.dumps(
            {
                "passed": True,
                "mode": args.mode,
                "application_version": conpot.__version__,
                "state_sha256": hashlib.sha256(content_before).hexdigest(),
                "verified_fields": list(expected),
            }
        )
    )


if __name__ == "__main__":
    main()
