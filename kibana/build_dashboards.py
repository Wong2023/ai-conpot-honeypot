#!/usr/bin/env python3
"""Build the three reproducible Kibana 8.17 dashboard bundles."""

import json
import os

try:
    from .soc_views import activity_spec, configure_data_view, plant_spec, polish
except ImportError:
    from soc_views import activity_spec, configure_data_view, plant_spec, polish

HERE = os.path.dirname(os.path.abspath(__file__))
DASHBOARD_DIR = os.path.join(HERE, "dashboards")
EVENT_VIEW = "conpot-events-view"
TELEMETRY_VIEW = "aiconpot-telemetry-view"
BENCHMARK_VIEW = "conpot-benchmarks-view"
BENCHMARK_PATTERN = (
    "metrics-conpot.benchmark-*,conpot-benchmarks-*,-conpot-benchmarks-samples-*"
)
CORE_VERSION = "8.17.0"


def encoded(value):
    return json.dumps(value, separators=(",", ":"))


def data_view(object_id, title, name):
    obj = {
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
    configure_data_view(obj, object_id in {EVENT_VIEW, TELEMETRY_VIEW, BENCHMARK_VIEW})
    return obj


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
                    "fontSize": 32,
                    "bgColor": False,
                    "labelColor": False,
                    "subText": "",
                },
                "percentageMode": False,
                "useRanges": False,
                "labels": {"show": False},
                "invertColors": False,
                "colorsRange": [{"to": 1000000, "from": 0}],
            },
        },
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
                    "missingBucket": True,
                    "missingBucketLabel": "Unknown / private",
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
            "rowHeight": 2,
            "rowsPerPage": 10,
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


def dashboard(
    object_id, title, description, panels, controls=None, control_view=BENCHMARK_VIEW
):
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
        "timeRestore": True,
        "timeFrom": "now-7d" if control_view == BENCHMARK_VIEW else "now-24h",
        "timeTo": "now",
        "refreshInterval": {"pause": control_view == BENCHMARK_VIEW, "value": 30000},
        "kibanaSavedObjectMeta": {
            "searchSourceJSON": encoded(
                {
                    "query": {
                        "query": (
                            "benchmark.synthetic: false"
                            if control_view == BENCHMARK_VIEW
                            else (
                                "soc.evidence: recorded and deployment.variant: original"
                                if object_id == "conpot-dashboard-original-soc"
                                else "soc.evidence: recorded and (deployment.variant: ai or not deployment.variant: *)"
                            )
                        ),
                        "language": "kuery",
                    },
                    "filter": [],
                }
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
                "width": "small" if control_view == BENCHMARK_VIEW else "medium",
                "explicitInput": {
                    "id": control_id,
                    "dataViewId": control_view,
                    "fieldName": field,
                    "title": label,
                    "exclude": None,
                    "existsSelected": False,
                    "selectedOptions": [],
                    "searchTechnique": "prefix",
                    "singleSelect": field == "experiment.id",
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


def markdown_panel(object_id, title, text, view=EVENT_VIEW):
    return visualization(
        object_id,
        title,
        "markdown",
        [],
        "*",
        text,
        view,
        {"markdown": text, "openLinksInNewTab": False},
    )


def navigation_panel(variant):
    links = (
        "[Original SOC](#/view/conpot-dashboard-original-soc) · "
        "[AiConpot SOC](#/view/conpot-dashboard-aiconpot-soc) · "
        "[Benchmark](#/view/conpot-dashboard-comparative-benchmark)"
    )
    note = (
        "Native JSON evidence · Times are received times · GeoIP/ASN need public source IPs."
        if variant == "orig"
        else "Structured Modbus/S7 evidence · Writes, actions and observations are distinct records."
    )
    return markdown_panel(
        f"{variant}-navigation", "Conpot observatory", links + "\n\n" + note
    )


def activity_panel(variant):
    return visualization(
        f"{variant}-recent-activity",
        "Recent activity - live logs / last 5 minutes",
        "vega",
        [],
        "*",
        "On-screen activity only, not background alerts. Independent of dashboard filters and historical time range. Mock indices excluded. Zero does not prove sensor health.",
        params={
            "spec": encoded(activity_spec("original" if variant == "orig" else "ai"))
        },
    )


def original_bundle():
    query = "deployment.variant: original"
    objects = [
        data_view(
            EVENT_VIEW,
            "logs-conpot.security-*,conpot-events-*",
            "Conpot Security Events",
        ),
    ]
    objects.extend(
        [
            metric(
                "orig-protocol-interactions",
                "Original | Protocol Interactions",
                f"{query} and (event_type: protocol_interaction or conpot.request_raw: *)",
                "Attacker protocol requests, separated from connection lifecycle records.",
            ),
            metric(
                "orig-unique-attackers",
                "Original | Unique Source IPs",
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
                "Original | Source Geography",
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
                "Original | Top Source IPs",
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
            saved_search(
                "orig-investigation-stream",
                "Original | Investigation Stream",
                query,
                [
                    "@timestamp",
                    "source.ip",
                    "network.protocol",
                    "destination.port",
                    "event_type",
                    "conpot.request_raw",
                    "conpot.response_raw",
                ],
                "Native stock evidence. Time is received time, not native per-request time. Expand rows for session ID, native session start, source port and complete payloads. No inferred success/failure.",
            ),
        ]
    )
    objects.append(activity_panel("orig"))
    objects.append(navigation_panel("orig"))
    panels = [
        ("orig-recent-activity", "visualization", 0, 0, 48, 6),
        ("orig-protocol-interactions", "visualization", 0, 6, 12, 5),
        ("orig-unique-attackers", "visualization", 12, 6, 12, 5),
        ("orig-observed-sessions", "visualization", 24, 6, 12, 5),
        ("orig-targeted-services", "visualization", 36, 6, 12, 5),
        ("orig-event-timeline", "visualization", 0, 11, 24, 14),
        ("orig-threat-map", "visualization", 24, 11, 24, 14),
        ("orig-top-attackers", "visualization", 0, 25, 24, 12),
        ("orig-top-asns", "visualization", 24, 25, 24, 12),
        ("orig-protocol-distribution", "visualization", 0, 37, 16, 12),
        ("orig-destination-ports", "visualization", 16, 37, 16, 12),
        ("orig-connection-lifecycle", "visualization", 32, 37, 16, 12),
        ("orig-investigation-stream", "search", 0, 49, 48, 18),
    ]
    panels = [(pid, kind, x, y + 5, w, h) for pid, kind, x, y, w, h in panels]
    panels.insert(0, ("orig-navigation", "visualization", 0, 0, 48, 5))
    objects.append(
        dashboard(
            "conpot-dashboard-original-soc",
            "Original Conpot - SOC Operations",
            "Unmodified Original Conpot native JSON evidence, enriched in Logstash with GeoIP/ASN. Received-time timelines include connection events. Performance comparisons are on the Benchmark dashboard.",
            panels,
            controls=[("source.ip", "Source IP"), ("network.protocol", "Protocol")],
            control_view=EVENT_VIEW,
        )
    )
    return objects


def plant_timeseries(view=TELEMETRY_VIEW):
    return visualization(
        "ai-plant-state",
        "Boiler process / alarm thresholds",
        "vega",
        [],
        "*",
        "Mean plant observations in each time bucket. Separate scales preserve degrees C, bar and percent; dashed lines show alarm thresholds. Low water is an alarm below the line. Dashboard time, evidence and source filters apply.",
        view,
        {"spec": encoded(plant_spec())},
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
            "AiConpot | Unique Source IPs",
            ai_query("event_type: ics_request and source.ip: *"),
            "Distinct attacker source addresses.",
            "cardinality",
            "source.ip",
        ),
        metric(
            "ai-observed-sessions",
            "AiConpot | Sessions",
            ai_query("event_type: ics_request and session.id: *"),
            "Distinct AiConpot sessions.",
            "cardinality",
            "session.id",
        ),
        metric(
            "ai-tamper-events",
            "AiConpot | Write Operations",
            ai_query(
                "event_type: ics_request and (ics.request_type: WRITE or ics.action: write or ics.write_accepted: true or (network.protocol: modbus and ics.function_code: (5 or 6 or 15 or 16 or 21 or 22 or 23)) or (network.protocol: s7comm and ics.function_code: 5))"
            ),
            "Recorded write-operation events including rejected writes with an identified write function. Excludes related action/state records. S7 can emit per-item events, so this is not a count of packets or unique attacks.",
        ),
        metric(
            "ai-accepted-writes",
            "AiConpot | Accepted Writes",
            ai_query("event_type: ics_request and ics.write_accepted: true"),
            "Accepted protocol write events only. Related action/state records are excluded. S7 events can be per item, not per packet.",
        ),
        metric(
            "ai-invalid-requests",
            "AiConpot | Invalid Requests",
            ai_query(
                "event_type: ics_request and (event.outcome: failure or ics.address_valid: false)"
            ),
            "Malformed, rejected, or invalid-address requests that can indicate enumeration or fuzzing.",
        ),
        metric(
            "ai-alarm-events",
            "AiConpot | Alarm Observations",
            ai_query(
                "event_type: plant_observation and plant_state.alarm_active: true"
            ),
            "Low-rate process observations captured while an alarm threshold is active.",
            view=TELEMETRY_VIEW,
        ),
        metric(
            "ai-ai-errors",
            "AiConpot | AI Errors",
            ai_query("event_type: ai_telemetry and ai.status: error"),
            "Failed background model refreshes; protocol responses remain cached.",
            view=TELEMETRY_VIEW,
        ),
        map_visualization(
            "ai-threat-map",
            "AiConpot | Source Geography",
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
            "ai-top-attackers",
            "AiConpot | Top Source IPs",
            ai_query("event_type: ics_request and source.ip: *"),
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
            "AiConpot | Plant Manipulation Timeline",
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
            ai_query(
                "event_type: ics_request and network.protocol: modbus and ics.function_code: *"
            ),
            "soc.operation",
            "Modbus operations observed by function code.",
            "histogram",
        ),
        terms_chart(
            "ai-register-targets",
            "AiConpot | Registers and Coils",
            ai_query(
                "event_type: ics_request and network.protocol: modbus and ics.register_address: *"
            ),
            "soc.target",
            "Frequently accessed or manipulated Modbus targets.",
            "table",
            extra_buckets=["ics.function_name"],
        ),
        terms_chart(
            "ai-s7-targets",
            "AiConpot | S7 DB and Offset Access",
            ai_query("network.protocol: s7comm or ics.protocol: s7comm"),
            "soc.target",
            "S7 Read Var and Write Var activity grouped by DB and offset.",
            "table",
            extra_buckets=["ics.function_name"],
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
        saved_search(
            "ai-investigation-stream",
            "AiConpot | Investigation Stream",
            ai_query(
                "event_type: (ics_request or hacker_action or plant_state_change)"
            ),
            [
                "@timestamp",
                "source.ip",
                "network.protocol",
                "soc.operation",
                "soc.target",
                "soc.change",
                "soc.result",
            ],
            "Requests, manipulation and related state changes. Expand rows for session ID, source port, raw request/response and plant snapshot. Before/after values appear only when actually recorded; AI/cache diagnostics are excluded.",
        ),
    ]
    objects.append(activity_panel("ai"))
    objects.append(navigation_panel("ai"))
    objects.append(
        terms_chart(
            "ai-cache-health",
            "Cache / provider availability",
            ai_query("event_type: cache_telemetry"),
            "cache.outcome",
            "Recorded cache decisions by provider availability. False means deterministic physics is serving cached state without an available AI client; a cache miss is not a failed protocol reply.",
            "table",
            TELEMETRY_VIEW,
            extra_buckets=["cache.ai_available"],
        )
    )
    panels = [
        ("ai-recent-activity", "visualization", 0, 0, 48, 6),
        ("ai-total-events", "visualization", 0, 6, 12, 5),
        ("ai-unique-attackers", "visualization", 12, 6, 12, 5),
        ("ai-observed-sessions", "visualization", 24, 6, 12, 5),
        ("ai-tamper-events", "visualization", 36, 6, 12, 5),
        ("ai-accepted-writes", "visualization", 0, 11, 12, 5),
        ("ai-invalid-requests", "visualization", 12, 11, 12, 5),
        ("ai-alarm-events", "visualization", 24, 11, 12, 5),
        ("ai-physics-violations", "visualization", 36, 11, 12, 5),
        ("ai-event-timeline", "visualization", 0, 16, 24, 14),
        ("ai-threat-map", "visualization", 24, 16, 24, 14),
        ("ai-top-attackers", "visualization", 0, 30, 24, 12),
        ("ai-top-asns", "visualization", 24, 30, 24, 12),
        ("ai-modbus-functions", "visualization", 0, 42, 16, 13),
        ("ai-register-targets", "visualization", 16, 42, 16, 13),
        ("ai-s7-targets", "visualization", 32, 42, 16, 13),
        ("ai-hacker-actions", "visualization", 0, 55, 24, 12),
        ("ai-cache-health", "visualization", 24, 55, 16, 12),
        ("ai-ai-errors", "visualization", 40, 55, 8, 12),
        ("ai-plant-state", "visualization", 0, 67, 48, 13),
        ("ai-investigation-stream", "search", 0, 80, 48, 18),
    ]
    panels = [(pid, kind, x, y + 5, w, h) for pid, kind, x, y, w, h in panels]
    panels.insert(0, ("ai-navigation", "visualization", 0, 0, 48, 5))
    objects.append(
        dashboard(
            "conpot-dashboard-aiconpot-soc",
            "AiConpot - SOC Operations",
            "ICS investigation, GeoIP/ASN, accepted writes, process impact, physical consistency and AI/cache availability. Performance comparisons are on the Benchmark dashboard.",
            panels,
            controls=[("source.ip", "Source IP"), ("network.protocol", "Protocol")],
            control_view=EVENT_VIEW,
        )
    )
    return objects


def benchmark_bar(
    object_id, title, field, description, query="event_type: benchmark_result"
):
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
                "params": {"field": field, "customLabel": title},
            },
            {
                "id": "2",
                "enabled": True,
                "type": "terms",
                "schema": "segment",
                "params": {
                    "field": "benchmark.condition",
                    "size": 20,
                    "order": "asc",
                    "orderBy": "_term",
                },
            },
            {
                "id": "3",
                "enabled": True,
                "type": "terms",
                "schema": "group",
                "params": {
                    "field": "deployment.variant",
                    "size": 2,
                    "order": "desc",
                    "orderBy": "_term",
                },
            },
        ],
        query,
        description,
        BENCHMARK_VIEW,
        {
            "addLegend": True,
            "addTooltip": True,
            "legendPosition": "top",
            "type": "histogram",
            "grid": {"categoryLines": False},
            "categoryAxes": [
                {
                    "id": "CategoryAxis-1",
                    "type": "category",
                    "position": "bottom",
                    "show": True,
                    "scale": {"type": "linear"},
                    "labels": {
                        "show": True,
                        "rotate": 0,
                        "filter": True,
                        "truncate": 28,
                    },
                    "title": {"text": "Workload / concurrent clients"},
                }
            ],
            "valueAxes": [
                {
                    "id": "ValueAxis-1",
                    "name": "LeftAxis-1",
                    "type": "value",
                    "position": "left",
                    "show": True,
                    "scale": {"type": "linear", "mode": "normal"},
                    "labels": {"show": True, "rotate": 0, "filter": False},
                    "title": {"text": ""},
                }
            ],
            "seriesParams": [
                {
                    "show": True,
                    "type": "histogram",
                    "mode": "normal",
                    "data": {"label": title, "id": "1"},
                    "valueAxis": "ValueAxis-1",
                }
            ],
        },
    )


def benchmark_bundle():
    query = "event_type: benchmark_result"
    objects = [
        data_view(BENCHMARK_VIEW, BENCHMARK_PATTERN, "Conpot Controlled Benchmarks"),
        markdown_panel(
            "bench-evidence-warning",
            "Controlled comparison · thesis workbench",
            "[Original SOC](#/view/conpot-dashboard-original-soc) · "
            "[AiConpot SOC](#/view/conpot-dashboard-aiconpot-soc)\n\n"
            "**Select one experiment, then matching workload and concurrency.** "
            "Default: `benchmark.synthetic: false`. For layout preview, replace it with "
            "`benchmark.synthetic: true`; demo rows are never thesis results. "
            "Smoke/check runs also need excluding from thesis exports.\n\n"
            "Bars show **means of per-trial summaries**, grouped by protocol/workload/concurrency. "
            "p50 = typical response; p95 = slower-tail response. Compare matching rounds, "
            "request counts and environments in the tables below.",
            BENCHMARK_VIEW,
        ),
        metric(
            "bench-request-count",
            "Measured requests",
            query,
            "Sum of measured requests; warm-up is excluded.",
            "sum",
            "benchmark.request_count",
            view=BENCHMARK_VIEW,
        ),
        metric(
            "bench-trial-count",
            "Trial summaries",
            query,
            "One row per variant, protocol and round. Not a count of paired experiments.",
            view=BENCHMARK_VIEW,
        ),
        metric(
            "bench-total-failures",
            "Failed requests",
            query,
            "Total failed requests across the selected trials.",
            "sum",
            "benchmark.error_count",
            view=BENCHMARK_VIEW,
        ),
        metric(
            "bench-demo-count",
            "Demo rows · exclude for thesis",
            query + " and benchmark.synthetic: true",
            "Must be zero for thesis exports. Non-synthetic smoke runs still require an experiment filter.",
            view=BENCHMARK_VIEW,
        ),
    ]
    comparisons = [
        ("p50", "Typical response · p50 (ms)", "latency_p50_ms"),
        ("p95", "Tail response · p95 (ms)", "latency_p95_ms"),
        ("throughput", "Throughput (requests/s)", "throughput_rps"),
        ("success", "Validated responses (%)", "success_rate"),
        ("cpu", "Container CPU (%)", "cpu_percent"),
        ("memory", "Container memory (MB)", "memory_mb"),
    ]
    for suffix, title, field in comparisons:
        resource = suffix in {"cpu", "memory"}
        objects.append(
            benchmark_bar(
                f"bench-{suffix}-compare",
                title,
                f"benchmark.{field}",
                "Mean of the per-trial values for each variant and condition. "
                + (
                    "Only trials with resource samples are included; missing samples are not zero."
                    if resource
                    else "Select one experiment and check matched trial metadata before drawing conclusions."
                ),
                query
                + (" and benchmark.resource_sample_count > 0" if resource else ""),
            )
        )
    objects.extend(
        [
            terms_chart(
                "bench-quality-status",
                "Response validation / physical consistency",
                query,
                "deployment.variant",
                "Counts of trial summaries by validation and physics-preflight status. Original physics is not_applicable; it is not a failed check. A pass is a bounded preflight, not proof of deception.",
                "table",
                BENCHMARK_VIEW,
                extra_buckets=[
                    "benchmark.validation_status",
                    "benchmark.physics_status",
                ],
            ),
            saved_search(
                "bench-results-stream",
                "Trial results · expand for full evidence",
                query,
                [
                    "@timestamp",
                    "experiment.id",
                    "deployment.variant",
                    "benchmark.round",
                    "benchmark.condition",
                    "benchmark.request_count",
                    "benchmark.success_rate",
                    "benchmark.latency_p50_ms",
                    "benchmark.latency_p95_ms",
                    "benchmark.throughput_rps",
                    "benchmark.validation_status",
                    "benchmark.synthetic",
                ],
                "One row per trial. Expand for failures, physical checks, execution order, warm-up and resource counts. Export with provenance.",
                BENCHMARK_VIEW,
            ),
            saved_search(
                "bench-provenance-stream",
                "Reproducibility · environment and baseline",
                query,
                [
                    "experiment.id",
                    "deployment.variant",
                    "benchmark.round",
                    "benchmark.protocol",
                    "provenance.ai_mode",
                    "provenance.ai_model",
                    "provenance.git_commit",
                    "provenance.git_dirty",
                    "provenance.upstream_ref",
                    "provenance.image_digest",
                ],
                "Check the pinned Original upstream commit and matching images/client conditions. Expanded rows include all recorded provenance; missing digest is not verification of image identity.",
                BENCHMARK_VIEW,
            ),
            markdown_panel(
                "bench-research-coverage",
                "What this evidence answers",
                "| Thesis area | Evidence available / next step |\n"
                "|---|---|\n"
                "| RQ1 · Deception and consistency | Response validation and Ai process preflight here. Dwell time, fingerprinting and believable attack reactions still need controlled scenarios and reviewer feedback. |\n"
                "| RQ2 · LLM security | No adversarial pass rate is recorded by this runner. Use separate LLM01/02/05 test cases with expected outcomes; AI errors alone do not measure security. |\n"
                "| RQ3 · Operator visibility | Use both SOC dashboards to trace source → request → result; Ai also shows manipulation and process impact. Evaluate with an investigation checklist and reviewer survey. |\n"
                "| RQ4 · Practical deployment | CPU, memory and protocol performance here. Record provider billing for API cost and use a separate deployment/control checklist for regulatory alignment. |\n\n"
                "**Measured workloads:** identical Modbus FC4 connect/read/close and S7 connection/PDU negotiation. "
                "S7 process reads and writes are not timed by this runner. No dashboard score establishes compliance.",
                BENCHMARK_VIEW,
            ),
        ]
    )
    panels = [("bench-evidence-warning", "visualization", 0, 0, 48, 9)]
    for i, object_id in enumerate(
        [
            "bench-request-count",
            "bench-trial-count",
            "bench-total-failures",
            "bench-demo-count",
        ]
    ):
        panels.append((object_id, "visualization", i * 12, 9, 12, 5))
    for i, (suffix, _, _) in enumerate(comparisons):
        panels.append(
            (
                f"bench-{suffix}-compare",
                "visualization",
                (i % 2) * 24,
                14 + (i // 2) * 13,
                24,
                13,
            )
        )
    panels.extend(
        [
            ("bench-quality-status", "visualization", 0, 53, 48, 10),
            ("bench-results-stream", "search", 0, 63, 48, 17),
            ("bench-provenance-stream", "search", 0, 80, 48, 16),
            ("bench-research-coverage", "visualization", 0, 96, 48, 17),
        ]
    )
    objects.append(
        dashboard(
            "conpot-dashboard-comparative-benchmark",
            "Original Conpot vs AiConpot - Benchmark",
            "Bachelor thesis workbench: matched protocol performance, reliability, resources, validation and provenance. Synthetic data excluded by default. Research coverage and limitations are explicit.",
            panels,
            controls=[
                ("experiment.id", "Experiment"),
                ("benchmark.protocol", "Protocol"),
                ("benchmark.workload", "Workload"),
                ("benchmark.concurrency", "Concurrency"),
            ],
        )
    )
    return objects


def write_bundle(filename, objects):
    polish(objects)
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
    print("Built 3 Kibana dashboards: Original SOC, AiConpot SOC and Benchmark.")


if __name__ == "__main__":
    main()
