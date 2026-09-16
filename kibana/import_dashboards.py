#!/usr/bin/env python3
"""Wait for Kibana and import the bundled Conpot dashboard definitions."""

import os
import sys
import time
import json
import argparse
import urllib.request
import urllib.error
import urllib.parse

DEFAULT_KIBANA_URL = os.environ.get("KIBANA_URL", "http://localhost:5601")
DEFAULT_NDJSON_PATH = os.path.join(
    os.path.dirname(__file__), "dashboards", "conpot_dashboards.ndjson"
)
DEFAULT_DASHBOARDS_DIR = os.path.dirname(DEFAULT_NDJSON_PATH)
BUNDLED_DASHBOARD_FILENAMES = (
    "conpot_dashboards.ndjson",
    "unified_operations.ndjson",
    "comparative_benchmark.ndjson",
)
DEFAULT_DETECTION_RULES_PATH = os.path.join(
    os.path.dirname(__file__), "detection_rules", "aiconpot_rules.json"
)

# Known saved objects from the superseded four-dashboard bundle. These IDs are
# intentionally explicit: the importer must never delete unrelated Kibana
# content merely because it is not part of the current bundle.
LEGACY_SAVED_OBJECTS = (
    ("dashboard", "conpot-dashboard-ai-telemetry"),
    ("dashboard", "conpot-dashboard-ics-analytics"),
    ("dashboard", "conpot-dashboard-threat-intel"),
    ("dashboard", "conpot-dashboard-unified-operations"),
    ("search", "vis-ai-engineer-feed"),
    ("search", "vis-session-table"),
    ("visualization", "vis-ai-latency-histogram"),
    ("visualization", "vis-ai-status-rate"),
    ("visualization", "vis-attack-timeline"),
    ("visualization", "vis-boiler-physics-timeseries"),
    ("visualization", "vis-cache-hit-miss"),
    ("visualization", "vis-hacker-actions-timeline"),
    ("visualization", "vis-llm-token-metrics"),
    ("visualization", "vis-modbus-fc-dist"),
    ("visualization", "vis-protocol-dist"),
    ("visualization", "vis-register-access-heatmap"),
    ("visualization", "vis-s7-modbus-ratio"),
    ("visualization", "vis-soc-observed-sessions"),
    ("visualization", "vis-soc-s7-db-access"),
    ("visualization", "vis-soc-tampering-events"),
    ("visualization", "vis-soc-total-events"),
    ("visualization", "vis-soc-unique-attackers"),
    ("visualization", "vis-threat-geo-map"),
    ("visualization", "vis-top-attackers"),
)

# Retired library objects not used by the focused three-dashboard suite.
# Keep this list explicit so cleanup can never delete unrelated Kibana content.
RETIRED_SAVED_OBJECTS = (
    ("index-pattern", "conpot-benchmark-samples-view"),
    ("index-pattern", "conpot-sessions-view"),
    ("index-pattern", "conpot-sources-view"),
    ("search", "ai-session-summary"),
    ("search", "ai-source-summary"),
    ("search", "orig-session-summary"),
    ("search", "orig-source-summary"),
    ("search", "bench-samples-stream"),
    ("visualization", "ai-p95-latency"),
    ("visualization", "ai-total-tokens"),
    ("visualization", "ai-p95-ingest-delay"),
    ("visualization", "ai-protocol-distribution"),
    ("visualization", "ai-engine-status"),
    ("visualization", "ai-cache-availability"),
    ("visualization", "orig-total-events"),
    ("visualization", "orig-top-asns"),
    ("visualization", "orig-failed-events"),
    ("visualization", "orig-event-types"),
    ("visualization", "orig-request-outcomes"),
    ("visualization", "orig-navigation"),
    ("visualization", "ai-top-asns"),
    ("visualization", "ai-navigation"),
    ("visualization", "bench-p95"),
    ("visualization", "bench-throughput"),
    ("visualization", "bench-success-rate"),
    ("visualization", "bench-validation-failures"),
    ("visualization", "bench-p95-overhead"),
    ("visualization", "bench-mean-overhead"),
    ("visualization", "bench-standardized-effect"),
    ("visualization", "bench-throughput-change"),
    ("visualization", "bench-cpu-overhead"),
    ("visualization", "bench-memory-overhead"),
    ("visualization", "bench-request-samples"),
    ("visualization", "bench-sample-p95"),
    ("visualization", "bench-p99-compare"),
    ("visualization", "bench-error-breakdown"),
    ("visualization", "bench-latency-statistics"),
    ("visualization", "bench-latency-timeline"),
    ("visualization", "bench-sample-latency-distribution"),
    ("visualization", "bench-sample-latency-timeline"),
)

# The separate V2 preview was folded into the AiConpot SOC. Keep every former
# object ID explicit so an upgrade removes only that retired dashboard bundle.
# The dashboard comes first to avoid leaving a saved dashboard with deleted
# panel references while cleanup is in progress.
RETIRED_AICONPOT_V2_SAVED_OBJECTS = (
    ("dashboard", "conpot-dashboard-aiconpot-soc-v2"),
    ("visualization", "ai-v2-live-boiler-process"),
    ("visualization", "ai-v2-protocol-distribution"),
    ("visualization", "ai-v2-targeted-destination-ports"),
    ("visualization", "ai-v2-recent-activity"),
    ("visualization", "ai-v2-live-process-and-writes"),
    ("search", "ai-v2-recent-control-changes"),
    ("visualization", "ai-v2-protocol-requests-over-time"),
    ("visualization", "ai-v2-top-attackers"),
    ("search", "ai-v2-request-evidence"),
    ("visualization", "ai-v2-modbus-targets"),
    ("visualization", "ai-v2-s7-targets"),
    ("visualization", "ai-v2-serving-mode"),
    ("index-pattern", "aiconpot-v2-events-view"),
    ("index-pattern", "aiconpot-v2-telemetry-view"),
)

# Exact former SOC performance-card IDs; their replacement is the Benchmark page.
RETIRED_SOC_BENCHMARK_CARDS = tuple(
    ("visualization", f"{variant}-benchmark-{suffix}")
    for variant in ("original", "ai")
    for suffix in ("requests", "success-rate", "failures", "p50", "p95", "throughput")
) + (("visualization", "ai-benchmark-validation-physics"),)

OBSOLETE_SAVED_OBJECTS = (
    LEGACY_SAVED_OBJECTS
    + RETIRED_SAVED_OBJECTS
    + RETIRED_AICONPOT_V2_SAVED_OBJECTS
    + RETIRED_SOC_BENCHMARK_CARDS
)


def check_kibana_health(kibana_url="http://localhost:5601", timeout=5):
    """Check if Kibana is healthy and responding with HTTP 200."""
    status_url = f"{kibana_url.rstrip('/')}/api/status"
    req = urllib.request.Request(status_url, headers={"kbn-xsrf": "true"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            if response.status == 200:
                body = response.read().decode("utf-8")
                try:
                    data = json.loads(body)
                    overall_state = (
                        data.get("status", {})
                        .get("overall", {})
                        .get("level", "available")
                    )
                    return True, f"Kibana status: {overall_state}"
                except Exception:
                    return True, "Kibana HTTP 200 OK"
            return False, f"HTTP {response.status}"
    except urllib.error.HTTPError as e:
        if e.code == 200:
            return True, "HTTP 200 OK"
        return False, f"HTTPError {e.code}: {e.reason}"
    except Exception as e:
        return False, str(e)


def wait_for_kibana(kibana_url="http://localhost:5601", max_retries=30, retry_delay=5):
    """Poll Kibana until available or until timeout reached."""
    print(f"[*] Connecting to Kibana at {kibana_url}...")
    for attempt in range(1, max_retries + 1):
        healthy, msg = check_kibana_health(kibana_url)
        if healthy:
            print(f"[+] Kibana is available! ({msg})")
            return True
        print(f"[-] Waiting for Kibana (attempt {attempt}/{max_retries}): {msg}")
        time.sleep(retry_delay)
    return False


def import_saved_objects(
    kibana_url="http://localhost:5601", ndjson_path=None, overwrite=True
):
    """Import saved objects NDJSON into Kibana via POST /api/saved_objects/_import."""
    if not ndjson_path or not os.path.exists(ndjson_path):
        raise FileNotFoundError(f"Saved objects file not found: {ndjson_path}")

    import_url = f"{kibana_url.rstrip('/')}/api/saved_objects/_import?overwrite={'true' if overwrite else 'false'}"
    boundary = f"----WebKitFormBoundary{int(time.time()*1000)}"

    with open(ndjson_path, "rb") as f:
        file_bytes = f.read()

    # Construct multipart/form-data
    body = bytearray()
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(
        f'Content-Disposition: form-data; name="file"; filename="{os.path.basename(ndjson_path)}"\r\n'.encode(
            "utf-8"
        )
    )
    # Kibana's multipart parser accepts the uploaded saved-objects file as a
    # generic binary form part.  application/x-ndjson is rejected with HTTP
    # 415 by Kibana 8.17's import route.
    body.extend(b"Content-Type: application/octet-stream\r\n\r\n")
    body.extend(file_bytes)
    body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode("utf-8"))

    headers = {
        "kbn-xsrf": "true",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body)),
    }

    req = urllib.request.Request(
        import_url, data=bytes(body), headers=headers, method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            res_body = response.read().decode("utf-8")
            res_json = json.loads(res_body)
            success_count = res_json.get("successCount", 0)
            errors = res_json.get("errors", [])
            print(f"[+] Saved objects imported successfully! (Count: {success_count})")
            if errors:
                print(f"[!] Warnings/Errors reported during import: {errors}")
            return res_json
    except urllib.error.HTTPError as e:
        error_msg = e.read().decode("utf-8", errors="ignore")
        print(f"[!] Kibana import failed (HTTP {e.code}): {error_msg}")
        raise
    except Exception as e:
        print(f"[!] Exception during Kibana import: {e}")
        raise


def cleanup_legacy_saved_objects(kibana_url="http://localhost:5601"):
    """Delete only saved objects from the superseded Conpot dashboards.

    Missing objects are expected on clean installations and are ignored.
    Other dashboards, visualizations, searches, and data views are untouched.
    """
    deleted = 0
    for object_type, object_id in OBSOLETE_SAVED_OBJECTS:
        cleanup_url = (
            f"{kibana_url.rstrip('/')}/api/saved_objects/"
            f"{urllib.parse.quote(object_type, safe='')}/"
            f"{urllib.parse.quote(object_id, safe='')}"
        )
        req = urllib.request.Request(
            cleanup_url, headers={"kbn-xsrf": "true"}, method="DELETE"
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                response.read()
            deleted += 1
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
    print(f"[+] Removed {deleted} obsolete Conpot saved objects.")
    return deleted


def configure_dark_mode(kibana_url=DEFAULT_KIBANA_URL):
    """Apply the native space theme without overwriting other Kibana settings."""
    request = urllib.request.Request(
        f"{kibana_url.rstrip('/')}/api/kibana/settings",
        data=json.dumps({"changes": {"theme:darkMode": True}}).encode("utf-8"),
        headers={"kbn-xsrf": "true", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        result = json.loads(response.read().decode("utf-8"))
    print("[+] Native dark theme configured for this Kibana space.")
    return result


def install_detection_rules(
    kibana_url="http://localhost:5601",
    rules_path=DEFAULT_DETECTION_RULES_PATH,
    required=False,
):
    """Create or update bundled disabled-by-default Elastic Security rules."""
    if not os.path.exists(rules_path):
        if required:
            raise FileNotFoundError(f"Detection rule bundle not found: {rules_path}")
        print(f"[!] Detection rule bundle not found; skipping: {rules_path}")
        return {"installed": 0, "errors": 1}

    with open(rules_path, "r", encoding="utf-8") as handle:
        rules = json.load(handle)
    if not isinstance(rules, list):
        raise ValueError("Detection rule bundle must contain a JSON array")

    endpoint = f"{kibana_url.rstrip('/')}/api/detection_engine/rules"
    installed = 0
    errors = []
    for rule in rules:
        body = json.dumps(rule).encode("utf-8")
        headers = {"kbn-xsrf": "true", "Content-Type": "application/json"}
        request = urllib.request.Request(
            endpoint, data=body, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                response.read()
            installed += 1
            continue
        except urllib.error.HTTPError as error:
            if error.code == 409:
                update = urllib.request.Request(
                    endpoint, data=body, headers=headers, method="PUT"
                )
                try:
                    with urllib.request.urlopen(update, timeout=30) as response:
                        response.read()
                    installed += 1
                    continue
                except urllib.error.HTTPError as update_error:
                    error = update_error
            message = error.read().decode("utf-8", errors="ignore")
            errors.append(
                f"{rule.get('rule_id', 'unknown')}: HTTP {error.code} {message}"
            )

    if errors:
        message = f"Detection rules installed={installed}, failed={len(errors)}"
        if required:
            raise RuntimeError(f"{message}: {'; '.join(errors)}")
        print(f"[!] {message}. Elastic Security may be unavailable in this deployment.")
    else:
        print(f"[+] Installed or updated {installed} disabled detection rules.")
    return {"installed": installed, "errors": len(errors)}


def main():
    parser = argparse.ArgumentParser(
        description="Import Conpot suite Kibana dashboards"
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_KIBANA_URL,
        help="Kibana Base URL (e.g. http://localhost:5601)",
    )
    parser.add_argument(
        "--file",
        default=None,
        help="Import one saved-objects NDJSON file instead of every bundled dashboard file",
    )
    parser.add_argument(
        "--no-wait", action="store_true", help="Do not wait for Kibana availability"
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=30,
        help="Max retry attempts when waiting for Kibana",
    )
    parser.add_argument(
        "--delay", type=int, default=5, help="Delay in seconds between retries"
    )
    parser.add_argument(
        "--no-legacy-cleanup",
        action="store_true",
        help="Keep explicit retired saved objects, including the former V2 preview",
    )
    parser.add_argument(
        "--skip-detection-rules",
        action="store_true",
        help="Do not create or update the bundled Elastic Security rules",
    )
    parser.add_argument(
        "--require-detection-rules",
        action="store_true",
        help="Fail if Elastic Security rule installation is unavailable",
    )
    parser.add_argument(
        "--dark-mode",
        action="store_true",
        help="Explicitly enable the native dark theme for this Kibana space",
    )
    args = parser.parse_args()

    if not args.no_wait:
        if not wait_for_kibana(
            args.url, max_retries=args.retries, retry_delay=args.delay
        ):
            print("[!] Kibana did not become available in time.")
            sys.exit(1)

    try:
        files = (
            [args.file]
            if args.file
            else [
                os.path.join(DEFAULT_DASHBOARDS_DIR, filename)
                for filename in BUNDLED_DASHBOARD_FILENAMES
            ]
        )
        if not files:
            raise FileNotFoundError(
                f"No saved-object NDJSON files found in {DEFAULT_DASHBOARDS_DIR}"
            )

        total_imported = 0
        for ndjson_path in files:
            print(f"[*] Importing {os.path.basename(ndjson_path)}...")
            res = import_saved_objects(args.url, ndjson_path, overwrite=True)
            if not res.get("success", False) or res.get("errors"):
                print("[!] Import completed with unexpected response:", res)
                sys.exit(1)
            total_imported += res.get("successCount", 0)

        if not args.file and not args.no_legacy_cleanup:
            cleanup_legacy_saved_objects(args.url)

        if not args.file and not args.skip_detection_rules:
            install_detection_rules(args.url, required=args.require_detection_rules)

        if args.dark_mode:
            configure_dark_mode(args.url)

        print(
            f"[SUCCESS] Dashboards successfully deployed to Kibana "
            f"({total_imported} saved objects)."
        )
        sys.exit(0)
    except Exception as e:
        print(f"[FATAL] Import failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
