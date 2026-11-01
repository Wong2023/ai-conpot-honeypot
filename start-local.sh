#!/bin/sh
# Start from any working directory; all required tools run inside Docker.
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"

honeypot_only=0
with_original=0
build=--build
timeout=1800
while [ "$#" -gt 0 ]; do
    case "$1" in
        --honeypot-only) honeypot_only=1 ;;
        --with-original) with_original=1 ;;
        --no-build) build= ;;
        --timeout)
            shift
            timeout=${1:?--timeout requires a positive number of seconds}
            ;;
        --help|-h)
            echo "Usage: sh start-local.sh [--honeypot-only | --with-original] [--no-build] [--timeout SECONDS]"
            exit 0
            ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done
if [ "$honeypot_only" -eq 1 ] && [ "$with_original" -eq 1 ]; then
    echo "--honeypot-only and --with-original cannot be combined." >&2
    exit 2
fi
case "$timeout" in ''|*[!0-9]*|0) echo "Timeout must be a positive integer" >&2; exit 2 ;; esac

if ! command -v docker >/dev/null 2>&1; then
    echo "Install Docker Engine/Desktop with Compose 2.24 or newer, then rerun this script." >&2
    exit 1
fi
if ! engine=$(docker info --format '{{.OSType}}'); then
    echo "Start Docker and enable its Linux engine, then rerun this script." >&2
    exit 1
fi
if [ "$engine" != linux ]; then
    echo "This stack requires Docker's Linux engine." >&2
    exit 1
fi
version=$(docker compose version --short)
version=${version#v}
major=${version%%.*}
remaining=${version#*.}
minor=${remaining%%.*}
if [ "$major" -lt 2 ] || { [ "$major" -eq 2 ] && [ "$minor" -lt 24 ]; }; then
    echo "Docker Compose 2.24 or newer is required (found $version)." >&2
    exit 1
fi

compose() {
    docker compose -f docker-compose.yml -f docker-compose.local.yml "$@"
}
compose config --quiet
echo "Starting the local-model honeypot. First run builds images and downloads the 2 GB model."
echo "Model setup progress: docker compose -f docker-compose.yml -f docker-compose.local.yml logs -f model-init"
set -- aiconpot
if [ "$honeypot_only" -eq 0 ]; then
    set -- "$@" elasticsearch logstash kibana
fi
if [ "$with_original" -eq 1 ]; then set -- "$@" conpot-original; fi
# The only intentionally split variable is our fixed optional --build flag.
if ! compose up -d ${build:+"$build"} --wait --wait-timeout "$timeout" "$@"; then
    echo "Startup failed. Existing model files and application data are retained; rerun after fixing the error." >&2
    exit 1
fi
compose run --rm --no-deps --entrypoint python model-init /opt/local-model/check.py
if [ "$honeypot_only" -eq 0 ]; then
    compose run --rm --no-deps dashboard-importer
fi
echo "Local model and honeypot are ready. HMI host address:"
compose port aiconpot 9999
if [ "$honeypot_only" -eq 0 ]; then
    echo "Kibana host address (open Dashboards):"
    compose port kibana 5601
fi
echo "To stop while keeping data: docker compose -f docker-compose.yml -f docker-compose.local.yml down"
