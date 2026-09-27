#!/usr/bin/env python3
"""
Automated Kibana Dashboard Import Script for AiConpot.
Polls Kibana REST API until available, then imports conpot_dashboards.ndjson.
"""

import os
import sys
import time
import json
import argparse
import urllib.request
import urllib.error

DEFAULT_KIBANA_URL = os.environ.get("KIBANA_URL", "http://localhost:5601")
DEFAULT_NDJSON_PATH = os.path.join(
    os.path.dirname(__file__), "dashboards", "conpot_dashboards.ndjson"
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


def main():
    parser = argparse.ArgumentParser(description="Import AiConpot Kibana Dashboards")
    parser.add_argument(
        "--url",
        default=DEFAULT_KIBANA_URL,
        help="Kibana Base URL (e.g. http://localhost:5601)",
    )
    parser.add_argument(
        "--file", default=DEFAULT_NDJSON_PATH, help="Path to saved objects NDJSON file"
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
    args = parser.parse_args()

    if not args.no_wait:
        if not wait_for_kibana(
            args.url, max_retries=args.retries, retry_delay=args.delay
        ):
            print("[!] Kibana did not become available in time.")
            sys.exit(1)

    try:
        res = import_saved_objects(args.url, args.file, overwrite=True)
        if res.get("success", False) or res.get("successCount", 0) > 0:
            print("[SUCCESS] Dashboards successfully deployed to Kibana.")
            sys.exit(0)
        else:
            print("[!] Import completed with unexpected response:", res)
            sys.exit(1)
    except Exception as e:
        print(f"[FATAL] Import failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
