#!/usr/bin/env python3
"""Install additive Elasticsearch lifecycle, data-stream, and transform resources."""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(HERE, "templates")
DEFAULT_ELASTICSEARCH_URL = os.environ.get("ELASTICSEARCH_URL", "http://localhost:9200")

LIFECYCLES = {
    "aiconpot-security-90d": "90d",
    "original-conpot-security-90d": "90d",
    "aiconpot-telemetry-60d": "60d",
    "conpot-benchmark-3650d": "3650d",
    "conpot-benchmark-samples-30d": "30d",
}

DATA_STREAMS = (
    (
        "aiconpot-security-v1",
        ["logs-aiconpot.security-*"],
        "conpot_events_template.json",
        "aiconpot-security-90d",
        "Normalized attacker, session, protocol, and action evidence from AiConpot only.",
    ),
    (
        "original-conpot-security-v1",
        ["logs-conpot.original-*"],
        "conpot_events_template.json",
        "original-conpot-security-90d",
        "Normalized attacker, session, and protocol evidence from the pinned upstream Conpot baseline only.",
    ),
    (
        "aiconpot-telemetry-v1",
        ["metrics-aiconpot.telemetry-*"],
        "conpot_events_template.json",
        "aiconpot-telemetry-60d",
        "Low-rate plant observations plus AiConpot AI and cache operational metrics.",
    ),
    (
        "conpot-benchmark-v1",
        ["metrics-conpot.benchmark-*"],
        "conpot_benchmarks_template.json",
        "conpot-benchmark-3650d",
        "Controlled paired benchmark summaries retained for thesis reproducibility.",
    ),
    (
        "conpot-benchmark-samples-v1",
        ["metrics-conpot.benchmark_samples-*"],
        "conpot_benchmark_samples_template.json",
        "conpot-benchmark-samples-30d",
        "Optional per-request benchmark latency and outcome samples.",
    ),
)


def _load_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def build_ilm_policy(retention: str) -> dict:
    return {
        "policy": {
            "phases": {
                "hot": {
                    "actions": {
                        "rollover": {
                            "max_age": "1d",
                            "max_primary_shard_size": "10gb",
                        }
                    }
                },
                "delete": {"min_age": retention, "actions": {"delete": {}}},
            }
        }
    }


def build_data_stream_template(
    patterns: list[str], template_filename: str, lifecycle: str, description: str
) -> dict:
    source = _load_json(os.path.join(TEMPLATE_DIR, template_filename))
    template = copy.deepcopy(source["template"])
    template.setdefault("settings", {})["index.lifecycle.name"] = lifecycle
    return {
        "index_patterns": patterns,
        "data_stream": {},
        "priority": 500,
        "template": template,
        "_meta": {
            "managed_by": "aiconpot",
            "schema_version": 1,
            "description": description,
        },
    }


def build_index_templates() -> dict[str, dict]:
    return {
        name: build_data_stream_template(patterns, filename, lifecycle, description)
        for name, patterns, filename, lifecycle, description in DATA_STREAMS
    }


SESSION_INDEX = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
    "mappings": {
        "properties": {
            "session": {"properties": {"id": {"type": "keyword"}}},
            "deployment": {"properties": {"variant": {"type": "keyword"}}},
            "source": {
                "properties": {
                    "ip": {"type": "ip"},
                    "as": {
                        "properties": {
                            "number": {"type": "long"},
                            "organization": {
                                "properties": {"name": {"type": "keyword"}}
                            },
                        }
                    },
                }
            },
            "first_seen": {"type": "date"},
            "last_seen": {"type": "date"},
            "duration_ms": {"type": "double"},
            "event_count": {"type": "long"},
            "protocol_count": {"type": "long"},
            "request_count": {"properties": {"doc_count": {"type": "long"}}},
            "write_count": {"properties": {"doc_count": {"type": "long"}}},
            "error_count": {"properties": {"doc_count": {"type": "long"}}},
            "alarm_event_count": {"properties": {"doc_count": {"type": "long"}}},
        }
    },
    "aliases": {"conpot-sessions-current": {}},
}

SOURCE_INDEX = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
    "mappings": {
        "properties": {
            "source": {"properties": {"ip": {"type": "ip"}}},
            "deployment": {"properties": {"variant": {"type": "keyword"}}},
            "first_seen": {"type": "date"},
            "last_seen": {"type": "date"},
            "event_count": {"type": "long"},
            "session_count": {"type": "long"},
            "protocol_count": {"type": "long"},
            "write_count": {"properties": {"doc_count": {"type": "long"}}},
            "error_count": {"properties": {"doc_count": {"type": "long"}}},
        }
    },
    "aliases": {"conpot-sources-current": {}},
}

SOURCE_PATTERNS = ["logs-aiconpot.security-*", "logs-conpot.original-*"]

SESSION_TRANSFORM = {
    "source": {
        "index": SOURCE_PATTERNS,
        "query": {"exists": {"field": "session.id"}},
    },
    "dest": {"index": "conpot-sessions-v1"},
    "frequency": "1m",
    "sync": {"time": {"field": "@timestamp", "delay": "60s"}},
    "retention_policy": {"time": {"field": "last_seen", "max_age": "90d"}},
    "pivot": {
        "group_by": {
            "session.id": {"terms": {"field": "session.id"}},
            "deployment.variant": {
                "terms": {"field": "deployment.variant", "missing_bucket": True}
            },
            "source.ip": {"terms": {"field": "source.ip", "missing_bucket": True}},
        },
        "aggregations": {
            "first_seen": {"min": {"field": "@timestamp"}},
            "last_seen": {"max": {"field": "@timestamp"}},
            "duration_ms": {
                "bucket_script": {
                    "buckets_path": {"first": "first_seen", "last": "last_seen"},
                    "script": "params.last - params.first",
                }
            },
            "event_count": {"value_count": {"field": "@timestamp"}},
            "protocol_count": {"cardinality": {"field": "network.protocol"}},
            "request_count": {
                "filter": {
                    "terms": {"event_type": ["ics_request", "protocol_interaction"]}
                }
            },
            "write_count": {
                "filter": {
                    "bool": {
                        "should": [
                            {"term": {"ics.write_accepted": True}},
                            {"term": {"event_type": "hacker_action"}},
                        ],
                        "minimum_should_match": 1,
                    }
                }
            },
            "error_count": {"filter": {"term": {"event.outcome": "failure"}}},
            "alarm_event_count": {
                "filter": {"term": {"plant_state.alarm_active": True}}
            },
        },
    },
    "description": "Continuous entity-centric Conpot session summaries.",
}

SOURCE_TRANSFORM = {
    "source": {
        "index": SOURCE_PATTERNS,
        "query": {"exists": {"field": "source.ip"}},
    },
    "dest": {"index": "conpot-sources-v1"},
    "frequency": "1m",
    "sync": {"time": {"field": "@timestamp", "delay": "60s"}},
    "retention_policy": {"time": {"field": "last_seen", "max_age": "90d"}},
    "pivot": {
        "group_by": {
            "source.ip": {"terms": {"field": "source.ip"}},
            "deployment.variant": {
                "terms": {"field": "deployment.variant", "missing_bucket": True}
            },
        },
        "aggregations": {
            "first_seen": {"min": {"field": "@timestamp"}},
            "last_seen": {"max": {"field": "@timestamp"}},
            "event_count": {"value_count": {"field": "@timestamp"}},
            "session_count": {"cardinality": {"field": "session.id"}},
            "protocol_count": {"cardinality": {"field": "network.protocol"}},
            "write_count": {
                "filter": {
                    "bool": {
                        "should": [
                            {"term": {"ics.write_accepted": True}},
                            {"term": {"event_type": "hacker_action"}},
                        ],
                        "minimum_should_match": 1,
                    }
                }
            },
            "error_count": {"filter": {"term": {"event.outcome": "failure"}}},
        },
    },
    "description": "Continuous entity-centric Conpot attacker source summaries.",
}

TRANSFORMS = {
    "conpot-sessions-v1": SESSION_TRANSFORM,
    "conpot-sources-v1": SOURCE_TRANSFORM,
}


def request_json(base_url: str, method: str, path: str, payload=None, timeout=30):
    url = urllib.parse.urljoin(base_url.rstrip("/") + "/", path.lstrip("/"))
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
        return json.loads(body.decode("utf-8")) if body else {}


def exists(base_url: str, path: str) -> bool:
    try:
        # Transform APIs reject HEAD with 405; GET works for transforms and
        # concrete summary indices, while preserving the same 404 semantics.
        request_json(base_url, "GET", path)
        return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise


def wait_for_elasticsearch(base_url: str, retries=30, delay=2) -> None:
    for attempt in range(1, retries + 1):
        try:
            version = request_json(base_url, "GET", "/")["version"]["number"]
            if not version.startswith("8."):
                raise RuntimeError(f"Expected Elasticsearch 8.x, found {version}")
            print(f"[+] Elasticsearch {version} is available.")
            return
        except (OSError, KeyError, urllib.error.URLError) as error:
            print(f"[-] Waiting for Elasticsearch ({attempt}/{retries}): {error}")
            time.sleep(delay)
    raise RuntimeError("Elasticsearch did not become available in time")


def install_migration_mappings(base_url: str) -> None:
    """Add provenance mappings to existing backing indices without rewriting data.

    Installing a template alone affects future indices. Current write indices
    also need these newly introduced fields before the migrated producers start.
    Existing field definitions remain untouched, including historical schemas.
    """
    for _name, patterns, filename, _lifecycle, _description in DATA_STREAMS:
        template = _load_json(os.path.join(TEMPLATE_DIR, filename))
        properties = template["template"]["mappings"]["properties"]
        if filename == "conpot_events_template.json":
            additions = {
                "framework": properties["framework"],
                "conpot": {
                    "properties": {
                        key: properties["conpot"]["properties"][key]
                        for key in ("data_raw", "error_raw")
                    }
                },
            }
        else:
            additions = {
                "provenance": {
                    "properties": {
                        key: properties["provenance"]["properties"][key]
                        for key in (
                            "framework_version",
                            "framework_revision",
                            "source_revision",
                            "framework_evidence",
                        )
                    }
                }
            }
        for pattern in patterns:
            existing = request_json(
                base_url,
                "GET",
                f"/{pattern}/_mapping?allow_no_indices=true&ignore_unavailable=true",
            )
            for index_name, mapping in existing.items():

                def missing_fields(current, desired):
                    result = {}
                    for key, definition in desired.items():
                        if key not in current:
                            result[key] = definition
                        elif (
                            "properties" in definition and "properties" in current[key]
                        ):
                            nested = missing_fields(
                                current[key]["properties"], definition["properties"]
                            )
                            if nested:
                                result[key] = {"properties": nested}
                    return result

                missing = missing_fields(
                    mapping.get("mappings", {}).get("properties", {}), additions
                )
                if missing:
                    request_json(
                        base_url,
                        "PUT",
                        f"/{index_name}/_mapping",
                        {"properties": missing},
                    )
                    print(f"[+] Added migration provenance mappings to {index_name}.")


def install_resources(base_url: str, install_transforms=False) -> None:
    for name, retention in LIFECYCLES.items():
        request_json(
            base_url, "PUT", f"/_ilm/policy/{name}", build_ilm_policy(retention)
        )
        print(f"[+] Installed ILM policy {name}.")

    for name, template in build_index_templates().items():
        request_json(base_url, "PUT", f"/_index_template/{name}", template)
        print(f"[+] Installed data-stream template {name}.")

    install_migration_mappings(base_url)

    if not install_transforms:
        print("[=] Optional session/source transforms were not requested.")
        return

    for index_name, definition in (
        ("conpot-sessions-v1", SESSION_INDEX),
        ("conpot-sources-v1", SOURCE_INDEX),
    ):
        if not exists(base_url, f"/{index_name}"):
            request_json(base_url, "PUT", f"/{index_name}", definition)
            print(f"[+] Created summary index and alias for {index_name}.")

    for transform_id, definition in TRANSFORMS.items():
        if not exists(base_url, f"/_transform/{transform_id}"):
            request_json(
                base_url,
                "PUT",
                f"/_transform/{transform_id}?defer_validation=true",
                definition,
            )
            print(f"[+] Created transform {transform_id}.")
        try:
            request_json(base_url, "POST", f"/_transform/{transform_id}/_start")
            print(f"[+] Started transform {transform_id}.")
        except urllib.error.HTTPError as error:
            if error.code != 409:
                raise
            print(f"[=] Transform {transform_id} is already running.")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_ELASTICSEARCH_URL)
    parser.add_argument(
        "--with-transforms",
        action="store_true",
        help="Create and start the optional session/source summary transforms.",
    )
    parser.add_argument("--retries", type=int, default=30)
    parser.add_argument("--delay", type=float, default=2.0)
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    try:
        wait_for_elasticsearch(args.url, args.retries, args.delay)
        install_resources(args.url, install_transforms=args.with_transforms)
        print("[SUCCESS] Elasticsearch resources installed.")
        return 0
    except urllib.error.HTTPError as error:
        details = error.read().decode("utf-8", errors="replace")
        print(
            f"[FATAL] Elasticsearch resource setup failed: HTTP {error.code} "
            f"for {error.url}: {details}",
            file=sys.stderr,
        )
        return 1
    except Exception as error:
        print(f"[FATAL] Elasticsearch resource setup failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
