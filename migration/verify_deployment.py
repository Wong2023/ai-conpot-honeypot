"""Bounded deployment checks with a dedicated source/time label and restored pumps."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import struct
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from migration.validate_runtime import Runtime, require


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ai-host", required=True)
    parser.add_argument("--original-host", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--state-file", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Use a new evidence path")
    args.modbus_port = 5020
    args.s7_port = 10201
    args.hmi_port = 9999
    args.timeout = 10
    runtime = Runtime(args, None)
    result = {
        "run_id": str(uuid.uuid4()),
        "traffic_class": "deployment_verification",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "targets": vars(args).copy(),
        "source_addresses": {},
        "checks": {},
        "passed": False,
    }
    result["targets"]["output"] = str(args.output)
    result["targets"]["state_file"] = str(args.state_file)
    for name, host in [("ai", args.ai_host), ("original", args.original_host)]:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((host, args.modbus_port))
            result["source_addresses"][name] = sock.getsockname()[0]
    before_pumps = None
    try:
        routes = {}
        for route in ["state", "events", "ai_metrics", "thesis_eval"]:
            with runtime.opener.open(
                f"http://{args.ai_host}:9999/api/{route}", timeout=10
            ) as response:
                require(response.status == 200, "HMI route unavailable")
                routes[route] = json.load(response)
        result["checks"]["hmi_routes"] = {name: True for name in routes}
        result["hmi_initial_state"] = routes["state"]
        before_pumps = runtime.coils()
        before = runtime.plant()
        result["checks"]["initial_plant"] = before
        result["checks"]["ai_modbus"] = runtime.registers("ai")
        result["checks"]["original_modbus"] = runtime.registers("original")
        result["checks"]["original_s7"] = runtime.s7("original")
        toggled = before_pumps ^ 1
        request = struct.pack(">BHH", 5, 0, 0xFF00 if toggled & 1 else 0)
        require(
            runtime.modbus("ai", request) == request, "FC5 acknowledgement mismatch"
        )
        require(
            runtime.plant()["pump_bits"] == toggled,
            "Modbus write not visible through S7",
        )
        response = runtime.s7(
            "ai", 5, offset=96, payload=bytes([before_pumps & 1]), bit=True
        )
        require(response == b"\xff", "S7 restore rejected")
        require(
            (runtime.coils() & 1) == (before_pumps & 1),
            "S7 write not visible through Modbus",
        )
        result["checks"]["cross_protocol_pumps_restored"] = True
        before_clock = json.loads(args.state_file.read_text())["last_physics_update"]
        time.sleep(4.5)
        after_clock = json.loads(args.state_file.read_text())["last_physics_update"]
        require(
            isinstance(before_clock, (int, float))
            and isinstance(after_clock, (int, float))
            and after_clock > before_clock,
            "Physics timestamp did not advance",
        )
        result["checks"]["physics_advances"] = {
            "before": before_clock,
            "after": after_clock,
        }
        result["passed"] = True
    except Exception as exc:
        result["failure"] = {"type": type(exc).__name__, "message": str(exc)}
    finally:
        if before_pumps is not None:
            try:
                if (runtime.coils() & 1) != (before_pumps & 1):
                    require(
                        runtime.s7(
                            "ai",
                            5,
                            offset=96,
                            payload=bytes([before_pumps & 1]),
                            bit=True,
                        )
                        == b"\xff",
                        "Final pump restore rejected",
                    )
                result["pumps_restored"] = (runtime.coils() & 1) == (before_pumps & 1)
                result["passed"] = result["passed"] and result["pumps_restored"]
            except Exception as exc:
                result["passed"] = False
                result["restore_error"] = str(exc)
        result["finished_at"] = datetime.now(timezone.utc).isoformat()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2, allow_nan=False))
    print(
        json.dumps(
            {
                k: result[k]
                for k in [
                    "run_id",
                    "passed",
                    "source_addresses",
                    "started_at",
                    "finished_at",
                ]
            }
        )
    )
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
