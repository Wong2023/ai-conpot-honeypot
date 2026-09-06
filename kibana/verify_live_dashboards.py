"""Bounded localhost smoke: wire requests -> real ingestion -> display fields.

No synthetic Elasticsearch documents are inserted. One cooling-pump toggle is
restored in finally; this generates real, authorized test traffic, not attacks.
"""

import json
import socket
import struct
import sys
import time
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from benchmark_conpot import Target, _one_s7_request, _read_s7_db1_values
from soc_views import RUNTIME_FIELDS, activity_spec


def api(path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        "http://localhost:9200/" + path,
        data=data,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as response:
        return json.load(response)


def request(port, unit, pdu):
    with socket.create_connection(("127.0.0.1", port), timeout=4) as connection:
        connection.sendall(struct.pack(">HHHB", 32100, 0, len(pdu) + 1, unit) + pdu)

        def receive(count):
            result = b""
            while len(result) < count:
                chunk = connection.recv(count - len(result))
                if not chunk:
                    raise RuntimeError("Unexpected end of Modbus response")
                result += chunk
            return result

        header = receive(7)
        return receive(struct.unpack(">H", header[4:6])[0] - 1)


def main():
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    reply = request(5020, 1, bytes.fromhex("0100000002"))
    assert reply[0:2] == bytes([1, 1]), reply.hex()
    previous = bool(reply[2] & 1)
    try:
        value = 0 if previous else 0xFF00
        write = struct.pack(">BHH", 5, 0, value)
        assert request(5020, 1, write) == write
        assert request(5020, 1, bytes.fromhex("0475310003"))[0:2] == bytes([4, 6])
        assert request(5020, 254, bytes.fromhex("0475310003"))[0] & 0x80
        # Unsupported register write is also recorded by the structured logger.
        assert request(5020, 1, bytes.fromhex("0675310001")) == bytes.fromhex("8602")
        assert request(5021, 2, bytes.fromhex("0475310003"))[0:2] == bytes([4, 6])

        # AiConpot exposes the shared DB1 process image. The unmodified baseline
        # is checked only for the identical S7 connection/PDU negotiation used
        # by the benchmark, because its native template does not expose DB1.
        _read_s7_db1_values(Target("ai", "127.0.0.1", 102, "aiconpot"), 4)
        original_s7 = _one_s7_request(
            Target("original", "127.0.0.1", 1102, "conpot-original"), 4, 0x6A20
        )
        assert original_s7.status == "success", original_s7
    finally:
        restore = struct.pack(">BHH", 5, 0, 0xFF00 if previous else 0)
        assert request(5020, 1, restore) == restore
    print(
        "Both variants answered; invalid request rejected; cooling-pump state restored."
    )
    fields = {
        name: {"type": "keyword", "script": {"source": script}}
        for name, script in RUNTIME_FIELDS.items()
    }
    body = {
        "size": 30,
        "sort": [{"@timestamp": "desc"}],
        "query": {"range": {"@timestamp": {"gte": started}}},
        "runtime_mappings": fields,
        "fields": list(fields),
        "_source": [
            "deployment.variant",
            "event_type",
            "event.outcome",
            "event.ingested",
            "network.protocol",
        ],
    }
    path = "logs-conpot.security-*/_search?ignore_unavailable=true"
    for _ in range(15):
        response = api(path, body)
        hits = response["hits"]["hits"]
        variants = {h["_source"].get("deployment", {}).get("variant") for h in hits}
        if variants == {"ai", "original"} and any(
            h["_source"].get("event", {}).get("outcome") == "failure" for h in hits
        ):
            break
        time.sleep(2)
    else:
        raise AssertionError("Fresh events from both variants were not ingested")
    assert response["_shards"]["failed"] == 0, response
    actions = [h for h in hits if h["_source"].get("event_type") == "hacker_action"]
    assert actions and all(h.get("fields", {}).get("soc.change") for h in actions)
    assert any(
        h["_source"].get("deployment", {}).get("variant") == "ai"
        and h["_source"].get("network", {}).get("protocol") == "s7comm"
        for h in hits
    ), "Fresh AiConpot S7 telemetry was not ingested"
    assert all(
        not h["_source"].get("event", {}).get("outcome")
        for h in hits
        if h["_source"].get("deployment", {}).get("variant") == "original"
    )
    for variant in ("ai", "original"):
        spec = activity_spec(variant)
        url = spec["data"][0]["url"]
        response = api(url["index"] + "/_search?ignore_unavailable=true", url["body"])
        counts = [
            b["doc_count"] for b in response["aggregations"]["signals"]["buckets"]
        ]
        assert counts[0] > 0
        if variant == "ai":
            assert counts[1] > 0 and counts[2] > 0
        print(variant, "recent activity counts:", counts)
    print(
        "Verified real ingestion, native Original outcomes, runtime display fields and warning queries."
    )


if __name__ == "__main__":
    main()
