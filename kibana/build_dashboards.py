#!/usr/bin/env python3
"""Build the three reproducible Kibana 8.17 dashboard bundles."""

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
DASHBOARD_DIR = os.path.join(HERE, "dashboards")
EVENT_VIEW = "conpot-events-view"
TELEMETRY_VIEW = "aiconpot-telemetry-view"
SESSION_VIEW = "conpot-sessions-view"
SOURCE_VIEW = "conpot-sources-view"
BENCHMARK_VIEW = "conpot-benchmarks-view"
BENCHMARK_SAMPLE_VIEW = "conpot-benchmark-samples-view"
CORE_VERSION = "8.17.0"


def encoded(value):
    return json.dumps(value, separators=(",", ":"))


def data_view(object_id, title, name):
    return {
        "id": object_id,
        "type": "index-pattern",
        "namespaces": ["default"],
        "attributes": {
            "title": title,
            "timeFieldName": "@timestamp",
            "name": name,
            "fields": "[]",
        },
        "references": [],
        "typeMigrationVersion": "8.0.0",
        "coreMigrationVersion": CORE_VERSION,
    }


def search_source(query, view):
    return encoded(
        {
            "indexRefName": "kibanaSavedObjectMeta.searchSourceJSON.index",
            "query": {"query": query, "language": "kuery"},
            "filter": [],
        }
    )


def visualization(
    object_id, title, vis_type, aggs, query, description, view=EVENT_VIEW, params=None
):
    if params is None:
        params = {}
    state = {"title": title, "type": vis_type, "params": params, "aggs": aggs}
    return {
        "id": object_id,
        "type": "visualization",
        "attributes": {
            "title": title,
            "visState": encoded(state),
            "uiStateJSON": "{}",
            "description": description,
            "kibanaSavedObjectMeta": {"searchSourceJSON": search_source(query, view)},
        },
        "references": [
            {
                "id": view,
                "name": "kibanaSavedObjectMeta.searchSourceJSON.index",
                "type": "index-pattern",
            }
        ],
        "typeMigrationVersion": "8.5.0",
        "coreMigrationVersion": CORE_VERSION,
    }


def metric(
    object_id,
    title,
    query,
    description,
    metric_type="count",
    field=None,
    label=None,
    view=EVENT_VIEW,
):
    metric_params = {"customLabel": label or title}
    if field:
        metric_params["field"] = field
    return visualization(
        object_id,
        title,
        "metric",
        [
            {
                "id": "1",
                "enabled": True,
                "type": metric_type,
                "schema": "metric",
                "params": metric_params,
            }
        ],
        query,
        description,
        view,
        {
            "addTooltip": True,
            "addLegend": False,
            "metric": {
                "colorSchema": "Green to Red",
                "metricColorMode": "None",
                "style": {
                    "bgFill": "#000",
                    "fontSize": 48,
                    "bgColor": False,
                    "labelColor": False,
                    "subText": "",
                },
                "percentageMode": False,
                "useRanges": False,
                "labels": {"show": True},
                "invertColors": False,
                "colorsRange": [{"to": 1000000, "from": 0}],
            },
        },
    )


def percentile_metric(
    object_id,
    title,
    query,
    description,
    field,
    percentile=95,
    label=None,
    view=EVENT_VIEW,
):
    return visualization(
        object_id,
        title,
        "table",
        [
            {
                "id": "1",
                "enabled": True,
                "type": "percentiles",
                "schema": "metric",
                "params": {
                    "field": field,
                    "percents": [percentile],
                    "customLabel": label or title,
                },
            }
        ],
        query,
        description,
        view,
        {"perPage": 5, "showTotal": False, "showPartialRows": False},
    )


def markdown_panel(object_id, title, markdown, description, view=BENCHMARK_VIEW):
    return visualization(
        object_id,
        title,
        "markdown",
        [],
        "*",
        description,
        view,
        {"markdown": markdown, "openLinksInNewTab": True, "fontSize": 12},
    )


def benchmark_error_table():
    return visualization(
        "bench-error-breakdown",
        "Benchmark | Failure Breakdown",
        "table",
        [
            {
                "id": "1",
                "enabled": True,
                "type": "sum",
                "schema": "metric",
                "params": {"field": "benchmark.error_count", "customLabel": "Failures"},
            },
            {
                "id": "2",
                "enabled": True,
                "type": "sum",
                "schema": "metric",
                "params": {
                    "field": "benchmark.timeout_count",
                    "customLabel": "Timeouts",
                },
            },
            {
                "id": "3",
                "enabled": True,
                "type": "sum",
                "schema": "metric",
                "params": {
                    "field": "benchmark.protocol_error_count",
                    "customLabel": "Protocol errors",
                },
            },
            {
                "id": "4",
                "enabled": True,
                "type": "terms",
                "schema": "bucket",
                "params": {
                    "field": "deployment.variant",
                    "size": 2,
                    "order": "desc",
                    "orderBy": "1",
                },
            },
        ],
        "event_type: benchmark_result",
        "Summed failed requests, timeouts, and valid protocol exceptions by variant.",
        BENCHMARK_VIEW,
        {"perPage": 10, "showTotal": True},
    )


def terms_chart(
    object_id,
    title,
    query,
    field,
    description,
    vis_type="pie",
    view=EVENT_VIEW,
    size=10,
    extra_buckets=None,
):
    aggs = [
        {"id": "1", "enabled": True, "type": "count", "schema": "metric", "params": {}},
        {
            "id": "2",
            "enabled": True,
            "type": "terms",
            "schema": "bucket" if vis_type == "table" else "segment",
            "params": {"field": field, "size": size, "order": "desc", "orderBy": "1"},
        },
    ]
    for index, bucket_field in enumerate(extra_buckets or [], start=3):
        aggs.append(
            {
                "id": str(index),
                "enabled": True,
                "type": "terms",
                "schema": "bucket",
                "params": {
                    "field": bucket_field,
                    "size": size,
                    "order": "desc",
                    "orderBy": "1",
                },
            }
        )
    params = (
        {
            "legendPosition": "right",
            "isDonut": True,
            "legendDisplay": "show",
            "legendSize": "auto",
        }
        if vis_type == "pie"
        else {"perPage": 10, "showTotal": True}
    )
    return visualization(
        object_id, title, vis_type, aggs, query, description, view, params
    )


def date_series(
    object_id,
    title,
    query,
    description,
    split_field=None,
    view=EVENT_VIEW,
    metric_field=None,
):
    metric_agg = (
        {
            "id": "1",
            "enabled": True,
            "type": "avg",
            "schema": "metric",
            "params": {"field": metric_field},
        }
        if metric_field
        else {
            "id": "1",
            "enabled": True,
            "type": "count",
            "schema": "metric",
            "params": {},
        }
    )
    aggs = [
        metric_agg,
        {
            "id": "2",
            "enabled": True,
            "type": "date_histogram",
            "schema": "segment",
            "params": {"field": "@timestamp", "interval": "auto", "min_doc_count": 1},
        },
    ]
    if split_field:
        aggs.append(
            {
                "id": "3",
                "enabled": True,
                "type": "terms",
                "schema": "group",
                "params": {
                    "field": split_field,
                    "size": 8,
                    "order": "desc",
                    "orderBy": "1",
                },
            }
        )
    return visualization(
        object_id,
        title,
        "area",
        aggs,
        query,
        description,
        view,
        {
            "addLegend": True,
            "addTimeMarker": False,
            "defaultYExtents": False,
            "scale": "linear",
        },
    )


def numeric_histogram(
    object_id,
    title,
    query,
    field,
    description,
    *,
    interval,
    view,
    split_field=None,
):
    """A simple, inspectable distribution chart for numeric evidence."""
    aggs = [
        {
            "id": "1",
            "enabled": True,
            "type": "count",
            "schema": "metric",
            "params": {},
        },
        {
            "id": "2",
            "enabled": True,
            "type": "histogram",
            "schema": "segment",
            "params": {"field": field, "interval": interval, "min_doc_count": 0},
        },
    ]
    if split_field:
        aggs.append(
            {
                "id": "3",
                "enabled": True,
                "type": "terms",
                "schema": "group",
                "params": {
                    "field": split_field,
                    "size": 4,
                    "order": "desc",
                    "orderBy": "1",
                },
            }
        )
    return visualization(
        object_id,
        title,
        "histogram",
        aggs,
        query,
        description,
        view,
        {"addLegend": True, "addTooltip": True, "scale": "linear"},
    )


def statistics_table(object_id, title, query, description, view=BENCHMARK_VIEW):
    """Show measured-run latency uncertainty beside the variant and protocol."""
    return visualization(
        object_id,
        title,
        "table",
        [
            {
                "id": "1",
                "enabled": True,
                "type": "avg",
                "schema": "metric",
                "params": {
                    "field": "benchmark.latency_mean_ms",
                    "customLabel": "Mean latency (ms)",
                },
            },
            {
                "id": "2",
                "enabled": True,
                "type": "avg",
                "schema": "metric",
                "params": {
                    "field": "benchmark.latency_stddev_ms",
                    "customLabel": "Std. dev. (ms)",
                },
            },
            {
                "id": "3",
                "enabled": True,
                "type": "avg",
                "schema": "metric",
                "params": {
                    "field": "benchmark.latency_ci95_low_ms",
                    "customLabel": "Mean CI 95% low (ms)",
                },
            },
            {
                "id": "4",
                "enabled": True,
                "type": "avg",
                "schema": "metric",
                "params": {
                    "field": "benchmark.latency_ci95_high_ms",
                    "customLabel": "Mean CI 95% high (ms)",
                },
            },
            {
                "id": "5",
                "enabled": True,
                "type": "terms",
                "schema": "bucket",
                "params": {
                    "field": "deployment.variant",
                    "size": 2,
                    "order": "asc",
                    "orderBy": "_key",
                },
            },
            {
                "id": "6",
                "enabled": True,
                "type": "terms",
                "schema": "bucket",
                "params": {
                    "field": "benchmark.protocol",
                    "size": 4,
                    "order": "asc",
                    "orderBy": "_key",
                },
            },
        ],
        query,
        description,
        view,
        {"perPage": 20, "showTotal": False, "showPartialRows": False},
    )


def map_visualization(object_id, title, query, description):
    return visualization(
        object_id,
        title,
        "tile_map",
        [
            {
                "id": "1",
                "enabled": True,
                "type": "count",
                "schema": "metric",
                "params": {},
            },
            {
                "id": "2",
                "enabled": True,
                "type": "geohash_grid",
                "schema": "segment",
                "params": {"field": "source.geo.location", "autoPrecision": True},
            },
        ],
        query,
        description,
        EVENT_VIEW,
        {
            "mapType": "Scaled Circle Markers",
            "isDesaturated": True,
            "heatClusterSize": 1.5,
        },
    )


def saved_search(object_id, title, query, columns, description, view=EVENT_VIEW):
    return {
        "id": object_id,
        "type": "search",
        "attributes": {
            "title": title,
            "description": description,
            "columns": columns,
            "sort": [["@timestamp", "desc"]],
            "kibanaSavedObjectMeta": {"searchSourceJSON": search_source(query, view)},
        },
        "references": [
            {
                "id": view,
                "name": "kibanaSavedObjectMeta.searchSourceJSON.index",
                "type": "index-pattern",
            }
        ],
        "typeMigrationVersion": "8.0.0",
        "coreMigrationVersion": CORE_VERSION,
    }


def dashboard(object_id, title, description, panels, controls=None):
    panel_json = []
    references = []
    for index, panel in enumerate(panels):
        panel_id, panel_type, x, y, width, height = panel
        reference_name = f"panel_{index}"
        panel_json.append(
            {
                "version": CORE_VERSION,
                "gridData": {
                    "i": str(index + 1),
                    "h": height,
                    "y": y,
                    "w": width,
                    "x": x,
                },
                "panelIndex": str(index + 1),
                "embeddableConfig": {},
                "panelRefName": reference_name,
                "type": panel_type,
            }
        )
        references.append({"type": panel_type, "name": reference_name, "id": panel_id})
    attributes = {
        # Keep the bundled demo telemetry visible when a dashboard is first
        # opened. Operators can still change the global time picker.
        "timeRestore": True,
        "timeFrom": "now-7d",
        "timeTo": "now",
        "refreshInterval": {"pause": True, "value": 60000},
        "kibanaSavedObjectMeta": {
            "searchSourceJSON": encoded(
                {"query": {"query": "", "language": "kuery"}, "filter": []}
            )
        },
        "description": description,
        "optionsJSON": encoded({"hidePanelTitles": False, "useMargins": True}),
        "title": title,
        "panelsJSON": encoded(panel_json),
    }
    if controls:
        control_panels = {}
        for order, (field, label) in enumerate(controls):
            control_id = f"control-{order}-{field.replace('.', '-')}"
            control_panels[control_id] = {
                "type": "optionsListControl",
                "order": order,
                "grow": True,
                "width": "medium",
                "explicitInput": {
                    "id": control_id,
                    "dataViewId": BENCHMARK_VIEW,
                    "fieldName": field,
                    "title": label,
                    "exclude": None,
                    "existsSelected": False,
                    "selectedOptions": [],
                    "searchTechnique": "prefix",
                    "singleSelect": False,
                    "runPastTimeout": False,
                    "sort": {"by": "_count", "direction": "desc"},
                    "enhancements": {},
                },
            }
        attributes["controlGroupInput"] = {
            "chainingSystem": "HIERARCHICAL",
            "controlStyle": "oneLine",
            "ignoreParentSettingsJSON": encoded(
                {
                    "ignoreFilters": False,
                    "ignoreQuery": False,
                    "ignoreTimerange": False,
                    "ignoreValidations": False,
                }
            ),
            "panelsJSON": encoded(control_panels),
            "showApplySelections": False,
        }
    return {
        "id": object_id,
        "type": "dashboard",
        "attributes": attributes,
        "references": references,
        "typeMigrationVersion": "10.2.0",
        "coreMigrationVersion": CORE_VERSION,
    }


def ai_query(extra=""):
    base = "(deployment.variant: ai or not deployment.variant: *)"
    return f"{base} and ({extra})" if extra else base


def original_bundle():
    query = "deployment.variant: original"
    objects = [
        data_view(
            EVENT_VIEW,
            "logs-conpot.security-*,conpot-events-*",
            "Conpot Security Events",
        ),
        data_view(
            SESSION_VIEW,
            "conpot-sessions-*",
            "Conpot Session Summaries",
        ),
        data_view(
            SOURCE_VIEW,
            "conpot-sources-*",
            "Conpot Source Summaries",
        ),
    ]
    objects.extend(
        [
            metric(
                "orig-total-events",
                "Original | Raw Events",
                query,
                "Every normalized stock Conpot record; use the protocol-interaction card for attacker activity.",
            ),
            metric(
                "orig-protocol-interactions",
                "Original | Protocol Interactions",
                f"{query} and (event_type: protocol_interaction or conpot.request_raw: *)",
                "Attacker protocol requests, separated from connection lifecycle records.",
            ),
            metric(
                "orig-failed-events",
                "Original | Failed Outcomes",
                f"{query} and event.outcome: failure",
                "Session or protocol records normalized as failed outcomes.",
            ),
            metric(
                "orig-unique-attackers",
                "Original | Unique Attackers",
                f"{query} and source.ip: *",
                "Distinct attacker source addresses.",
                "cardinality",
                "source.ip",
            ),
            metric(
                "orig-observed-sessions",
                "Original | Sessions",
                f"{query} and session.id: *",
                "Distinct stock Conpot sessions.",
                "cardinality",
                "session.id",
            ),
            metric(
                "orig-targeted-services",
                "Original | Targeted Services",
                f"{query} and destination.port: *",
                "Distinct internal service ports reached.",
                "cardinality",
                "destination.port",
            ),
            map_visualization(
                "orig-threat-map",
                "Original | Attacker Geography",
                query,
                "GeoIP-enriched source locations for stock Conpot.",
            ),
            date_series(
                "orig-event-timeline",
                "Original | Event Timeline by Protocol",
                query,
                "Ingestion-ordered stock Conpot activity.",
                "network.protocol",
            ),
            terms_chart(
                "orig-protocol-distribution",
                "Original | Protocol Distribution",
                query,
                "network.protocol",
                "Traffic share across stock Conpot services.",
            ),
            terms_chart(
                "orig-top-attackers",
                "Original | Top Attacker Sources",
                f"{query} and source.ip: *",
                "source.ip",
                "Highest-volume attacker sources with country and protocol context.",
                "table",
                extra_buckets=["source.geo.country_name", "network.protocol"],
            ),
            terms_chart(
                "orig-top-asns",
                "Original | Top Source ASNs",
                f"{query} and source.as.organization.name: *",
                "source.as.organization.name",
                "Public source organizations from the GeoIP ASN database; private addresses are intentionally absent.",
                "table",
                extra_buckets=["source.as.number", "network.protocol"],
            ),
            terms_chart(
                "orig-destination-ports",
                "Original | Targeted Destination Ports",
                f"{query} and destination.port: *",
                "destination.port",
                "Most frequently reached decoy service ports.",
                "histogram",
            ),
            terms_chart(
                "orig-connection-lifecycle",
                "Original | Connection Lifecycle",
                f"{query} and event.action: *",
                "event.action",
                "New, lost, quit, terminated, timeout, and protocol interaction events.",
            ),
            terms_chart(
                "orig-event-types",
                "Original | Event Types by Protocol",
                f"{query} and event_type: *",
                "event_type",
                "Stock event classification grouped with protocol.",
                "table",
                extra_buckets=["network.protocol"],
            ),
            terms_chart(
                "orig-request-outcomes",
                "Original | Request Outcomes by Protocol",
                f"{query} and event.outcome: *",
                "event.outcome",
                "Successful, unknown, and failed stock protocol outcomes for triage.",
                "table",
                extra_buckets=["network.protocol"],
            ),
            saved_search(
                "orig-session-summary",
                "Original | Entity-Centric Sessions",
                "deployment.variant: original",
                [
                    "session.id",
                    "source.ip",
                    "first_seen",
                    "last_seen",
                    "duration_ms",
                    "event_count",
                    "protocol_count",
                    "request_count.doc_count",
                    "error_count.doc_count",
                ],
                "Continuous transform summaries; the first minute can be empty while the transform initializes.",
                SESSION_VIEW,
            ),
            saved_search(
                "orig-source-summary",
                "Original | Entity-Centric Sources",
                "deployment.variant: original",
                [
                    "source.ip",
                    "first_seen",
                    "last_seen",
                    "event_count",
                    "session_count",
                    "protocol_count",
                    "error_count.doc_count",
                ],
                "Continuous source summaries for prioritizing repeat scanners and failed activity.",
                SOURCE_VIEW,
            ),
            saved_search(
                "orig-investigation-stream",
                "Original | Investigation Stream",
                query,
                [
                    "@timestamp",
                    "event.start",
                    "source.ip",
                    "source.port",
                    "destination.port",
                    "network.protocol",
                    "event.action",
                    "session.id",
                    "conpot.request_raw",
                    "conpot.response_raw",
                ],
                "Raw stock Conpot session and request/response evidence.",
            ),
        ]
    )
    panels = [
        ("orig-total-events", "visualization", 0, 0, 8, 8),
        ("orig-protocol-interactions", "visualization", 8, 0, 8, 8),
        ("orig-unique-attackers", "visualization", 16, 0, 8, 8),
        ("orig-observed-sessions", "visualization", 24, 0, 8, 8),
        ("orig-targeted-services", "visualization", 32, 0, 8, 8),
        ("orig-failed-events", "visualization", 40, 0, 8, 8),
        ("orig-threat-map", "visualization", 0, 8, 24, 15),
        ("orig-event-timeline", "visualization", 24, 8, 24, 15),
        ("orig-protocol-distribution", "visualization", 0, 23, 16, 12),
        ("orig-top-attackers", "visualization", 16, 23, 32, 12),
        ("orig-top-asns", "visualization", 0, 35, 24, 12),
        ("orig-destination-ports", "visualization", 24, 35, 12, 12),
        ("orig-connection-lifecycle", "visualization", 36, 35, 12, 12),
        ("orig-event-types", "visualization", 0, 47, 24, 12),
        ("orig-request-outcomes", "visualization", 24, 47, 24, 12),
        ("orig-session-summary", "search", 0, 59, 48, 13),
        ("orig-source-summary", "search", 0, 72, 48, 13),
        ("orig-investigation-stream", "search", 0, 85, 48, 20),
    ]
    objects.append(
        dashboard(
            "conpot-dashboard-original-soc",
            "Original Conpot - SOC Operations",
            "Baseline SOC view for stock Conpot with semantic protocol activity, source ASN context, transform-backed entities, lifecycle evidence, and raw payload investigation.",
            panels,
        )
    )
    return objects


def plant_timeseries(view=TELEMETRY_VIEW):
    aggs = [
        {
            "id": "1",
            "enabled": True,
            "type": "avg",
            "schema": "metric",
            "params": {
                "field": "plant_state.temperature",
                "customLabel": "Temperature (C)",
            },
        },
        {
            "id": "2",
            "enabled": True,
            "type": "date_histogram",
            "schema": "segment",
            "params": {"field": "@timestamp", "interval": "auto", "min_doc_count": 1},
        },
        {
            "id": "3",
            "enabled": True,
            "type": "avg",
            "schema": "metric",
            "params": {
                "field": "plant_state.pressure",
                "customLabel": "Pressure (bar)",
            },
        },
        {
            "id": "4",
            "enabled": True,
            "type": "avg",
            "schema": "metric",
            "params": {
                "field": "plant_state.water_level",
                "customLabel": "Water level (%)",
            },
        },
    ]
    return visualization(
        "ai-plant-state",
        "AiConpot | Boiler Process Impact",
        "line",
        aggs,
        ai_query("event_type: plant_observation and plant_state.temperature: *"),
        "Low-rate process observations and alarm transitions, kept separate from attacker request volume.",
        view,
        {"addLegend": True, "addTimeMarker": False, "scale": "linear"},
    )


def ai_bundle():
    objects = [
        data_view(
            TELEMETRY_VIEW,
            "metrics-aiconpot.telemetry-*,conpot-events-*",
            "AiConpot Operational Telemetry",
        ),
        metric(
            "ai-total-events",
            "AiConpot | ICS Requests",
            ai_query("event_type: ics_request"),
            "Attacker protocol requests only; AI, cache, and plant telemetry are intentionally excluded.",
        ),
        metric(
            "ai-unique-attackers",
            "AiConpot | Unique Attackers",
            ai_query("source.ip: *"),
            "Distinct attacker source addresses.",
            "cardinality",
            "source.ip",
        ),
        metric(
            "ai-observed-sessions",
            "AiConpot | Sessions",
            ai_query("session.id: *"),
            "Distinct AiConpot sessions.",
            "cardinality",
            "session.id",
        ),
        metric(
            "ai-tamper-events",
            "AiConpot | Write & Tamper",
            ai_query(
                "event_type: (hacker_action or ICS_TAMPER_ATTACK or "
                "ICS_WRITE_ATTACK) or ics.action: write"
            ),
            "Attacker writes and explicit process-tampering events.",
        ),
        metric(
            "ai-accepted-writes",
            "AiConpot | Accepted Writes",
            ai_query("ics.write_accepted: true or event_type: hacker_action"),
            "Protocol writes accepted by the honeypot and their corresponding process actions.",
        ),
        metric(
            "ai-invalid-requests",
            "AiConpot | Invalid Requests",
            ai_query("event.outcome: failure or ics.address_valid: false"),
            "Malformed, rejected, or invalid-address requests that can indicate enumeration or fuzzing.",
        ),
        metric(
            "ai-alarm-events",
            "AiConpot | Alarm Observations",
            ai_query("event_type: plant_observation and plant_state.alarm_active: true"),
            "Low-rate process observations captured while an alarm threshold is active.",
            view=TELEMETRY_VIEW,
        ),
        percentile_metric(
            "ai-p95-latency",
            "AiConpot | AI p95 Latency",
            ai_query("event_type: ai_telemetry and ai.latency_ms: *"),
            "95th-percentile background model inference latency in milliseconds.",
            "ai.latency_ms",
            label="AI latency p95 (ms)",
            view=TELEMETRY_VIEW,
        ),
        metric(
            "ai-ai-errors",
            "AiConpot | AI Errors",
            ai_query("event_type: ai_telemetry and ai.status: error"),
            "Failed background model refreshes; protocol responses remain cached.",
            view=TELEMETRY_VIEW,
        ),
        metric(
            "ai-total-tokens",
            "AiConpot | AI Tokens",
            ai_query("event_type: ai_telemetry and ai.total_tokens: *"),
            "Total model tokens reported by completed AI refreshes.",
            "sum",
            "ai.total_tokens",
            view=TELEMETRY_VIEW,
        ),
        percentile_metric(
            "ai-p95-ingest-delay",
            "AiConpot | Ingest Delay p95",
            ai_query("event.ingest_delay_ms: *"),
            "Pipeline freshness from event timestamp to Logstash ingestion, in milliseconds.",
            "event.ingest_delay_ms",
            label="Ingest delay p95 (ms)",
        ),
        map_visualization(
            "ai-threat-map",
            "AiConpot | Attacker Geography",
            ai_query("event_type: ics_request"),
            "GeoIP-enriched attacker origins.",
        ),
        date_series(
            "ai-event-timeline",
            "AiConpot | Threat Timeline by Protocol",
            ai_query("event_type: ics_request"),
            "Structured interaction timeline split by ICS protocol.",
            "network.protocol",
        ),
        terms_chart(
            "ai-protocol-distribution",
            "AiConpot | Protocol Distribution",
            ai_query("event_type: ics_request"),
            "network.protocol",
            "Protocol share for AiConpot events.",
        ),
        terms_chart(
            "ai-top-attackers",
            "AiConpot | Top Attacker Sources",
            ai_query("source.ip: *"),
            "source.ip",
            "Highest-volume AiConpot sources with country and protocol.",
            "table",
            extra_buckets=["source.geo.country_name", "network.protocol"],
        ),
        terms_chart(
            "ai-top-asns",
            "AiConpot | Top Source ASNs",
            ai_query("event_type: ics_request and source.as.organization.name: *"),
            "source.as.organization.name",
            "Public source organizations from ASN enrichment; private source IPs remain unclassified by design.",
            "table",
            extra_buckets=["source.as.number", "network.protocol"],
        ),
        date_series(
            "ai-hacker-actions",
            "AiConpot | Hacker Actions",
            ai_query(
                "event_type: (hacker_action or ICS_TAMPER_ATTACK or "
                "ICS_WRITE_ATTACK)"
            ),
            "Write and manipulation activity over time.",
            "action.target",
        ),
        terms_chart(
            "ai-modbus-functions",
            "AiConpot | Modbus Function Codes",
            ai_query("network.protocol: modbus and ics.function_code: *"),
            "ics.function_code",
            "Modbus operations observed by function code.",
            "histogram",
        ),
        terms_chart(
            "ai-register-targets",
            "AiConpot | Registers and Coils",
            ai_query("ics.register_address: *"),
            "ics.register_address",
            "Frequently accessed or manipulated Modbus targets.",
            "table",
            extra_buckets=["ics.function_name"],
        ),
        terms_chart(
            "ai-s7-targets",
            "AiConpot | S7 DB and Offset Access",
            ai_query("network.protocol: s7comm or ics.protocol: s7comm"),
            "ics.s7_db",
            "S7 Read Var and Write Var activity grouped by DB and offset.",
            "table",
            extra_buckets=["ics.s7_offset", "ics.function_name"],
        ),
        plant_timeseries(),
        metric(
            "ai-physics-violations",
            "AiConpot | Physics Coherence Violations",
            ai_query(
                "event_type: plant_observation and (plant_state.physics_residual > 0.35 or plant_state.physics_residual < -0.35)"
            ),
            "Plant observations whose pressure residual exceeds the configured physics tolerance.",
            view=TELEMETRY_VIEW,
        ),
        terms_chart(
            "ai-engine-status",
            "AiConpot | AI Success vs Failure",
            ai_query("event_type: ai_telemetry and ai.status: *"),
            "ai.status",
            "Background model inference outcomes.",
            view=TELEMETRY_VIEW,
        ),
        terms_chart(
            "ai-cache-health",
            "AiConpot | Cache Hit vs Miss",
            ai_query("event_type: cache_telemetry and cache.outcome: *"),
            "cache.outcome",
            "Fresh cached reads versus stale refresh decisions.",
            view=TELEMETRY_VIEW,
        ),
        terms_chart(
            "ai-cache-availability",
            "AiConpot | Cache Refresh Availability",
            ai_query("event_type: cache_telemetry and cache.ai_available: *"),
            "cache.ai_available",
            "Whether a stale read had an AI provider configured when cache telemetry was recorded.",
            "table",
            TELEMETRY_VIEW,
            extra_buckets=["cache.refresh_triggered", "cache.ai_in_flight"],
        ),
        saved_search(
            "ai-session-summary",
            "AiConpot | Entity-Centric Sessions",
            "deployment.variant: ai",
            [
                "session.id",
                "source.ip",
                "first_seen",
                "last_seen",
                "duration_ms",
                "event_count",
                "protocol_count",
                "request_count.doc_count",
                "write_count.doc_count",
                "error_count.doc_count",
                "alarm_event_count.doc_count",
            ],
            "Continuous session transform summaries; use these for attacker-session triage after its one-minute refresh.",
            SESSION_VIEW,
        ),
        saved_search(
            "ai-source-summary",
            "AiConpot | Entity-Centric Sources",
            "deployment.variant: ai",
            [
                "source.ip",
                "first_seen",
                "last_seen",
                "event_count",
                "session_count",
                "protocol_count",
                "write_count.doc_count",
                "error_count.doc_count",
            ],
            "Continuous source summaries highlight repeat scanners, write attempts, and failure-heavy sources.",
            SOURCE_VIEW,
        ),
        saved_search(
            "ai-investigation-stream",
            "AiConpot | Investigation Stream",
            ai_query("event_type: (ics_request or hacker_action or plant_state_change)"),
            [
                "@timestamp",
                "source.ip",
                "source.port",
                "network.protocol",
                "event_type",
                "ics.action",
                "ics.function_name",
                "ics.write_accepted",
                "action.target",
                "plant_state.alarm_state",
                "event.outcome",
                "session.id",
            ],
            "Correlated attacker, ICS, process-impact, AI, and cache evidence.",
        ),
    ]
    panels = [
        ("ai-total-events", "visualization", 0, 0, 8, 8),
        ("ai-unique-attackers", "visualization", 8, 0, 8, 8),
        ("ai-observed-sessions", "visualization", 16, 0, 8, 8),
        ("ai-tamper-events", "visualization", 24, 0, 8, 8),
        ("ai-accepted-writes", "visualization", 32, 0, 8, 8),
        ("ai-invalid-requests", "visualization", 40, 0, 8, 8),
        ("ai-alarm-events", "visualization", 0, 8, 8, 8),
        ("ai-p95-latency", "visualization", 8, 8, 8, 8),
        ("ai-ai-errors", "visualization", 16, 8, 8, 8),
        ("ai-total-tokens", "visualization", 24, 8, 8, 8),
        ("ai-p95-ingest-delay", "visualization", 32, 8, 8, 8),
        ("ai-physics-violations", "visualization", 40, 8, 8, 8),
        ("ai-threat-map", "visualization", 0, 16, 24, 15),
        ("ai-event-timeline", "visualization", 24, 16, 24, 15),
        ("ai-protocol-distribution", "visualization", 0, 31, 16, 12),
        ("ai-top-attackers", "visualization", 16, 31, 32, 12),
        ("ai-top-asns", "visualization", 0, 43, 24, 12),
        ("ai-hacker-actions", "visualization", 24, 43, 24, 12),
        ("ai-modbus-functions", "visualization", 0, 55, 16, 13),
        ("ai-register-targets", "visualization", 16, 55, 16, 13),
        ("ai-s7-targets", "visualization", 32, 55, 16, 13),
        ("ai-plant-state", "visualization", 0, 68, 32, 13),
        ("ai-engine-status", "visualization", 32, 68, 16, 13),
        ("ai-cache-health", "visualization", 0, 81, 24, 12),
        ("ai-cache-availability", "visualization", 24, 81, 24, 12),
        ("ai-session-summary", "search", 0, 93, 48, 13),
        ("ai-source-summary", "search", 0, 106, 48, 13),
        ("ai-investigation-stream", "search", 0, 119, 48, 20),
    ]
    objects.append(
        dashboard(
            "conpot-dashboard-aiconpot-soc",
            "AiConpot - SOC Operations",
            "AiConpot SOC view that separates attacker ICS requests from operational telemetry, adds accepted-write/error/ASN context, tracks plant coherence and cache/AI health, and provides transform-backed session and source triage.",
            panels,
        )
    )
    return objects


def benchmark_bar(object_id, title, field, description):
    return visualization(
        object_id,
        title,
        "histogram",
        [
            {
                "id": "1",
                "enabled": True,
                "type": "avg",
                "schema": "metric",
                "params": {"field": field},
            },
            {
                "id": "2",
                "enabled": True,
                "type": "terms",
                "schema": "segment",
                "params": {
                    "field": "deployment.variant",
                    "size": 2,
                    "order": "desc",
                    "orderBy": "1",
                },
            },
        ],
        "event_type: benchmark_result",
        description,
        BENCHMARK_VIEW,
        {"addLegend": True, "addTooltip": True, "scale": "linear", "mode": "grouped"},
    )


def benchmark_bundle():
    objects = [
        data_view(
            BENCHMARK_VIEW,
            "metrics-conpot.benchmark-*,conpot-benchmarks-*",
            "Conpot Controlled Benchmarks",
        ),
        data_view(
            BENCHMARK_SAMPLE_VIEW,
            "metrics-conpot.benchmark_samples-*,conpot-benchmarks-samples-*",
            "Conpot Benchmark Request Samples",
        ),
    ]
    objects.extend(
        [
            markdown_panel(
                "bench-evidence-warning",
                "Benchmark | Evidence Status",
                "**Synthetic demo records are not thesis evidence.** Use the "
                "`Synthetic` control to select `false` before exporting results. "
                "Only compare rows from the same experiment, protocol, operation, "
                "workload, concurrency, request count, and round. The bundled runner "
                "measures Modbus FC4 reads and S7comm connection/PDU negotiation; it "
                "also validates AiConpot Modbus/S7 state consistency and pressure "
                "physics before each measured run. Request-level samples are "
                "operational evidence with a short retention window; retain exported "
                "summaries and provenance for thesis evidence.",
                "Visible guardrail separating demonstration data from controlled research evidence.",
            ),
            metric(
                "bench-request-count",
                "Benchmark | Requests",
                "event_type: benchmark_result",
                "Total controlled requests represented by selected result rows.",
                "sum",
                "benchmark.request_count",
                view=BENCHMARK_VIEW,
            ),
            metric(
                "bench-success-rate",
                "Benchmark | Mean Success Rate",
                "event_type: benchmark_result",
                "Mean success percentage across selected runs.",
                "avg",
                "benchmark.success_rate",
                view=BENCHMARK_VIEW,
            ),
            metric(
                "bench-total-failures",
                "Benchmark | Failed Requests",
                "event_type: benchmark_result",
                "Failed requests summed across selected controlled result rows.",
                "sum",
                "benchmark.error_count",
                view=BENCHMARK_VIEW,
            ),
            metric(
                "bench-validation-failures",
                "Benchmark | Validation Failures",
                "event_type: benchmark_result and benchmark.validation_status: fail",
                "Rows that failed response, cross-protocol, or physics validation.",
                view=BENCHMARK_VIEW,
            ),
            metric(
                "bench-p95-overhead",
                "Benchmark | Ai p95 Overhead",
                "event_type: benchmark_result and comparison.pair_complete: true",
                "Mean paired AiConpot p95 latency overhead relative to Original.",
                "avg",
                "comparison.latency_p95_overhead_percent",
                view=BENCHMARK_VIEW,
            ),
            metric(
                "bench-mean-overhead",
                "Benchmark | Ai Mean Overhead",
                "event_type: benchmark_result and comparison.pair_complete: true",
                "Mean AiConpot latency overhead based on measured-request arithmetic means.",
                "avg",
                "comparison.latency_mean_overhead_percent",
                view=BENCHMARK_VIEW,
            ),
            metric(
                "bench-standardized-effect",
                "Benchmark | Ai Latency Effect Size",
                "event_type: benchmark_result and comparison.pair_complete: true",
                "Independent-sample Cohen's d of Ai vs Original request latency; it is not a paired effect size.",
                "avg",
                "comparison.latency_cohens_d",
                view=BENCHMARK_VIEW,
            ),
            metric(
                "bench-throughput-change",
                "Benchmark | Ai Throughput Change",
                "event_type: benchmark_result and comparison.pair_complete: true",
                "Mean paired AiConpot throughput change relative to Original.",
                "avg",
                "comparison.throughput_change_percent",
                view=BENCHMARK_VIEW,
            ),
            metric(
                "bench-cpu-overhead",
                "Benchmark | Ai CPU Overhead",
                "event_type: benchmark_result and comparison.pair_complete: true",
                "Mean paired AiConpot CPU overhead relative to Original.",
                "avg",
                "comparison.cpu_overhead_percent",
                view=BENCHMARK_VIEW,
            ),
            metric(
                "bench-memory-overhead",
                "Benchmark | Ai Memory Overhead",
                "event_type: benchmark_result and comparison.pair_complete: true",
                "Mean paired AiConpot memory overhead relative to Original.",
                "avg",
                "comparison.memory_overhead_percent",
                view=BENCHMARK_VIEW,
            ),
            metric(
                "bench-request-samples",
                "Benchmark | Request Samples",
                "event_type: benchmark_sample",
                "Count of measured per-request latency/outcome records retained in the short-lived sample stream.",
                view=BENCHMARK_SAMPLE_VIEW,
            ),
            percentile_metric(
                "bench-sample-p95",
                "Benchmark | Request p95 Latency",
                "event_type: benchmark_sample and benchmark_sample.latency_ms: *",
                "95th percentile of individual measured request latencies, including actual client/network behavior.",
                "benchmark_sample.latency_ms",
                label="Request latency p95 (ms)",
                view=BENCHMARK_SAMPLE_VIEW,
            ),
            benchmark_bar(
                "bench-p50-compare",
                "Benchmark | p50 Latency by Variant",
                "benchmark.latency_p50_ms",
                "Median response latency for original and AiConpot.",
            ),
            benchmark_bar(
                "bench-p95-compare",
                "Benchmark | p95 Latency by Variant",
                "benchmark.latency_p95_ms",
                "Tail response latency for original and AiConpot.",
            ),
            benchmark_bar(
                "bench-p99-compare",
                "Benchmark | p99 Latency by Variant",
                "benchmark.latency_p99_ms",
                "Extreme-tail response latency for original and AiConpot.",
            ),
            benchmark_bar(
                "bench-throughput-compare",
                "Benchmark | Throughput by Variant",
                "benchmark.throughput_rps",
                "Requests per second under identical controlled workloads.",
            ),
            benchmark_bar(
                "bench-cpu-compare",
                "Benchmark | CPU by Variant",
                "benchmark.cpu_percent",
                "Mean container CPU utilization.",
            ),
            benchmark_bar(
                "bench-memory-compare",
                "Benchmark | Memory by Variant",
                "benchmark.memory_mb",
                "Mean container memory consumption in MiB.",
            ),
            benchmark_error_table(),
            statistics_table(
                "bench-latency-statistics",
                "Benchmark | Mean Latency and 95% CI",
                "event_type: benchmark_result",
                "Per-run arithmetic mean, standard deviation, and normal-approximation 95% confidence interval by variant and protocol.",
            ),
            terms_chart(
                "bench-quality-status",
                "Benchmark | Validation & Physics Status",
                "event_type: benchmark_result",
                "deployment.variant",
                "Validation and physics outcomes grouped by deployment variant.",
                "table",
                BENCHMARK_VIEW,
                extra_buckets=[
                    "benchmark.validation_status",
                    "benchmark.physics_status",
                ],
            ),
            date_series(
                "bench-latency-timeline",
                "Benchmark | p95 Latency Timeline",
                "event_type: benchmark_result",
                "Run-to-run p95 latency split by deployment variant.",
                "deployment.variant",
                BENCHMARK_VIEW,
                "benchmark.latency_p95_ms",
            ),
            numeric_histogram(
                "bench-sample-latency-distribution",
                "Benchmark | Request Latency Distribution",
                "event_type: benchmark_sample and benchmark_sample.latency_ms: *",
                "benchmark_sample.latency_ms",
                "Distribution of individual request latencies. Use it to inspect tails that an aggregate percentile can hide.",
                interval=1,
                view=BENCHMARK_SAMPLE_VIEW,
                split_field="deployment.variant",
            ),
            date_series(
                "bench-sample-latency-timeline",
                "Benchmark | Request Latency Timeline",
                "event_type: benchmark_sample and benchmark_sample.latency_ms: *",
                "Mean individual request latency split by variant; controls share common experiment fields.",
                "deployment.variant",
                BENCHMARK_SAMPLE_VIEW,
                "benchmark_sample.latency_ms",
            ),
            saved_search(
                "bench-results-stream",
                "Benchmark | Result Records",
                "event_type: benchmark_result",
                [
                    "@timestamp",
                    "experiment.id",
                    "deployment.variant",
                    "benchmark.protocol",
                    "benchmark.operation",
                    "benchmark.concurrency",
                    "benchmark.request_count",
                    "benchmark.successful_request_count",
                    "benchmark.error_count",
                    "benchmark.timeout_count",
                    "benchmark.protocol_error_count",
                    "benchmark.latency_p50_ms",
                    "benchmark.latency_p95_ms",
                    "benchmark.latency_p99_ms",
                    "benchmark.latency_mean_ms",
                    "benchmark.latency_stddev_ms",
                    "benchmark.latency_ci95_low_ms",
                    "benchmark.latency_ci95_high_ms",
                    "benchmark.throughput_rps",
                    "benchmark.success_rate",
                    "benchmark.cpu_percent",
                    "benchmark.memory_mb",
                    "benchmark.validation_status",
                    "benchmark.physics_status",
                    "benchmark.synthetic",
                    "comparison.latency_p95_overhead_percent",
                    "comparison.latency_mean_overhead_percent",
                    "comparison.latency_cohens_d",
                    "comparison.throughput_change_percent",
                ],
                "Controlled result summaries with failure, quality, and paired-delta evidence.",
                BENCHMARK_VIEW,
            ),
            saved_search(
                "bench-samples-stream",
                "Benchmark | Request Sample Evidence",
                "event_type: benchmark_sample",
                [
                    "@timestamp",
                    "experiment.id",
                    "deployment.variant",
                    "benchmark_sample.protocol",
                    "benchmark_sample.operation",
                    "benchmark_sample.round",
                    "benchmark_sample.execution_order",
                    "benchmark_sample.transaction_id",
                    "benchmark_sample.concurrency",
                    "benchmark_sample.status",
                    "benchmark_sample.latency_ms",
                    "benchmark_sample.synthetic",
                ],
                "Individual non-warm-up requests. This evidence is intentionally retained for a shorter period than summaries.",
                BENCHMARK_SAMPLE_VIEW,
            ),
            saved_search(
                "bench-provenance-stream",
                "Benchmark | Reproducibility Provenance",
                "event_type: benchmark_result",
                [
                    "@timestamp",
                    "experiment.id",
                    "deployment.variant",
                    "benchmark.protocol",
                    "benchmark.operation",
                    "provenance.runner_version",
                    "provenance.git_commit",
                    "provenance.git_dirty",
                    "provenance.container_name",
                    "provenance.image_reference",
                    "provenance.image_digest",
                    "provenance.upstream_ref",
                    "provenance.host_os",
                    "provenance.host_architecture",
                    "provenance.ai_mode",
                    "provenance.ai_model",
                ],
                "Versions, images, host, upstream source, and AI mode needed to reproduce a run.",
                BENCHMARK_VIEW,
            ),
        ]
    )
    panels = [
        ("bench-evidence-warning", "visualization", 0, 0, 48, 8),
        ("bench-request-count", "visualization", 0, 8, 8, 8),
        ("bench-success-rate", "visualization", 8, 8, 8, 8),
        ("bench-total-failures", "visualization", 16, 8, 8, 8),
        ("bench-validation-failures", "visualization", 24, 8, 8, 8),
        ("bench-request-samples", "visualization", 32, 8, 8, 8),
        ("bench-sample-p95", "visualization", 40, 8, 8, 8),
        ("bench-p95-overhead", "visualization", 0, 16, 8, 8),
        ("bench-mean-overhead", "visualization", 8, 16, 8, 8),
        ("bench-standardized-effect", "visualization", 16, 16, 8, 8),
        ("bench-throughput-change", "visualization", 24, 16, 8, 8),
        ("bench-cpu-overhead", "visualization", 32, 16, 8, 8),
        ("bench-memory-overhead", "visualization", 40, 16, 8, 8),
        ("bench-p50-compare", "visualization", 0, 24, 16, 12),
        ("bench-p95-compare", "visualization", 16, 24, 16, 12),
        ("bench-p99-compare", "visualization", 32, 24, 16, 12),
        ("bench-throughput-compare", "visualization", 0, 36, 16, 12),
        ("bench-cpu-compare", "visualization", 16, 36, 16, 12),
        ("bench-memory-compare", "visualization", 32, 36, 16, 12),
        ("bench-error-breakdown", "visualization", 0, 48, 24, 12),
        ("bench-quality-status", "visualization", 24, 48, 24, 12),
        ("bench-latency-statistics", "visualization", 0, 60, 48, 12),
        ("bench-latency-timeline", "visualization", 0, 72, 48, 15),
        ("bench-sample-latency-distribution", "visualization", 0, 87, 24, 12),
        ("bench-sample-latency-timeline", "visualization", 24, 87, 24, 12),
        ("bench-results-stream", "search", 0, 99, 48, 20),
        ("bench-samples-stream", "search", 0, 119, 48, 20),
        ("bench-provenance-stream", "search", 0, 139, 48, 15),
    ]
    objects.append(
        dashboard(
            "conpot-dashboard-comparative-benchmark",
            "Original Conpot vs AiConpot - Benchmark",
            "Controlled paired research comparison with synthetic-data guardrails, validation evidence, latency uncertainty/effect size, short-lived request samples, direct Ai overhead, and reproducibility provenance.",
            panels,
            controls=[
                ("experiment.id", "Experiment"),
                ("benchmark.synthetic", "Synthetic"),
                ("deployment.variant", "Variant"),
                ("benchmark.protocol", "Protocol"),
                ("benchmark.operation", "Operation"),
                ("benchmark.workload", "Workload"),
                ("benchmark.concurrency", "Concurrency"),
            ],
        )
    )
    return objects


def write_bundle(filename, objects):
    path = os.path.join(DASHBOARD_DIR, filename)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for item in objects:
            handle.write(json.dumps(item, separators=(",", ":"), ensure_ascii=False))
            handle.write("\n")


def main():
    os.makedirs(DASHBOARD_DIR, exist_ok=True)
    write_bundle("conpot_dashboards.ndjson", original_bundle())
    write_bundle("unified_operations.ndjson", ai_bundle())
    write_bundle("comparative_benchmark.ndjson", benchmark_bundle())
    print("Built 3 Kibana dashboards.")


if __name__ == "__main__":
    main()
