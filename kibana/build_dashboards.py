#!/usr/bin/env python3
"""Build the three reproducible Kibana 8.17 dashboard bundles."""

import json
import os

try:
    from .soc_views import (
        FIELD_LABELS,
        activity_spec,
        configure_data_view,
        current_alarm_spec,
        plant_spec,
        polish,
    )
except ImportError:
    from soc_views import (
        FIELD_LABELS,
        activity_spec,
        configure_data_view,
        current_alarm_spec,
        plant_spec,
        polish,
    )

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
    metric_type="count",
    metric_field=None,
):
    metric_params = {}
    if metric_field:
        metric_params["field"] = metric_field
    primary_params = {
        "field": field,
        "size": size,
        "order": "desc",
        "orderBy": "1",
    }
    if vis_type == "table":
        primary_params["customLabel"] = FIELD_LABELS.get(field, field)
    aggs = [
        {
            "id": "1",
            "enabled": True,
            "type": metric_type,
            "schema": "metric",
            "params": metric_params,
        },
        {
            "id": "2",
            "enabled": True,
            "type": "terms",
            "schema": "bucket" if vis_type == "table" else "segment",
            "params": primary_params,
        },
    ]
    for index, bucket_field in enumerate(extra_buckets or [], start=3):
        bucket_params = {
            "field": bucket_field,
            "size": size,
            "order": "desc",
            "orderBy": "1",
            "missingBucket": True,
            "missingBucketLabel": "Unknown / private",
        }
        if vis_type == "table":
            bucket_params["customLabel"] = FIELD_LABELS.get(
                bucket_field, bucket_field
            )
        aggs.append(
            {
                "id": str(index),
                "enabled": True,
                "type": "terms",
                "schema": "bucket",
                "params": bucket_params,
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
        "histogram",
        aggs,
        query,
        description,
        view,
        {
            "addLegend": True,
            "addTooltip": True,
            "legendPosition": "right",
            "type": "histogram",
            "mode": "stacked",
        },
    )


def deduplicated_benchmark_metric(object_id, title, field, description, extra_filter=None):
    """Vega metric that collapses replayed benchmark summaries by event.id."""
    filters = [
        "%dashboard_context-filter_clause%",
        {"term": {"event_type": "benchmark_result"}},
        {"range": {"@timestamp": {"%timefilter%": True}}},
    ]
    if extra_filter:
        filters.append(extra_filter)
    metric_agg = {"max": {"field": field}} if field else {"value_count": {"field": "event.id"}}
    body = {
        "size": 0,
        "query": {
            "bool": {
                "must": ["%dashboard_context-must_clause%"],
                "must_not": ["%dashboard_context-must_not_clause%"],
                "filter": filters,
            }
        },
        "aggs": {
            "unique_trials": {
                "terms": {"field": "event.id", "size": 10000},
                "aggs": {"value": metric_agg},
            }
        },
    }
    spec = {
        "$schema": "https://vega.github.io/schema/vega/v5.json",
        "autosize": {"type": "fit", "contains": "padding"},
        "padding": 4,
        "data": [
            {
                "name": "deduplicated",
                "url": {"index": BENCHMARK_PATTERN, "body": body},
                "format": {"property": "aggregations.unique_trials.buckets"},
                "transform": [
                    {
                        "type": "aggregate",
                        "ops": ["sum" if field else "count"],
                        "fields": ["value.value" if field else "key"],
                        "as": ["total"],
                    }
                ],
            },
            {
                "name": "summary",
                "values": [{}],
                "transform": [
                    {
                        "type": "formula",
                        "as": "total",
                        "expr": "length(data('deduplicated')) ? data('deduplicated')[0].total : 0",
                    }
                ],
            },
        ],
        "marks": [
            {
                "type": "text",
                "from": {"data": "summary"},
                "encode": {
                    "update": {
                        "x": {"signal": "width / 2"},
                        "y": {"signal": "height / 2"},
                        "align": {"value": "center"},
                        "baseline": {"value": "middle"},
                        "fontSize": {"value": 32},
                        "fontWeight": {"value": "bold"},
                        "fill": {"value": "#E8EDF5"},
                        "text": {"signal": "format(datum.total, ',.0f')"},
                    }
                },
            }
        ],
    }
    return visualization(
        object_id,
        title,
        "vega",
        [],
        "*",
        description,
        BENCHMARK_VIEW,
        {"spec": encoded(spec)},
    )


def protocol_request_timeline(object_id, title, query, description, view=EVENT_VIEW):
    """Comparable protocol-request lines with dashboard-range-aware buckets."""
    return visualization(
        object_id,
        title,
        "line",
        [
            {
                "id": "1",
                "enabled": True,
                "type": "count",
                "schema": "metric",
                "params": {"customLabel": "Requests"},
            },
            {
                "id": "2",
                "enabled": True,
                "type": "date_histogram",
                "schema": "segment",
                "params": {
                    "field": "@timestamp",
                    "interval": "auto",
                    "min_doc_count": 0,
                },
            },
            {
                "id": "3",
                "enabled": True,
                "type": "terms",
                "schema": "group",
                "params": {
                    "field": "network.protocol",
                    "size": 8,
                    "order": "desc",
                    "orderBy": "1",
                },
            },
        ],
        query,
        description,
        view,
        {
            "addLegend": True,
            "addTooltip": True,
            "legendPosition": "right",
            "type": "line",
            "grid": {"categoryLines": False},
            "categoryAxes": [
                {
                    "id": "CategoryAxis-1",
                    "type": "category",
                    "position": "bottom",
                    "show": True,
                    "scale": {"type": "linear"},
                    "labels": {"show": True, "rotate": 0, "filter": True},
                    "title": {"text": "Time"},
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
                    "title": {"text": "Request count"},
                }
            ],
            "seriesParams": [
                {
                    "show": True,
                    "type": "line",
                    "mode": "normal",
                    "data": {"label": "Requests", "id": "1"},
                    "valueAxis": "ValueAxis-1",
                    "lineWidth": 2,
                    "showCircles": True,
                }
            ],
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


def ai_protocol_requests(extra=""):
    """Structured Modbus/S7 plus non-duplicate requests from native Conpot logs."""
    base = (
        "(event_type: ics_request or "
        "(tags: aiconpot_native and conpot.request_raw: * and "
        "not network.protocol: (modbus or s7comm)))"
    )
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
    request_query = f"{query} and (event_type: protocol_interaction or conpot.request_raw: *)"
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
                request_query,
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
                request_query,
                "GeoIP-enriched source locations for recorded stock Conpot requests. Connection lifecycle events are excluded.",
            ),
            protocol_request_timeline(
                "orig-event-timeline",
                "Original | Protocol Requests Over Time",
                request_query,
                "Native JSON request events over the selected time range, shown as one line per protocol. Connection lifecycle events are excluded; time buckets adapt automatically.",
            ),
            terms_chart(
                "orig-protocol-distribution",
                "Original | Protocol Distribution",
                request_query,
                "network.protocol",
                "Share of recorded protocol requests. Connection lifecycle events are excluded.",
            ),
            terms_chart(
                "orig-top-attackers",
                "Original | Top Source IPs & ASNs",
                f"{request_query} and source.ip: *",
                "source.ip",
                "Highest-volume attacker sources with country, network provider, ASN, and protocol context.",
                "table",
                extra_buckets=[
                    "source.geo.country_name",
                    "source.as.organization.name",
                    "source.as.number",
                    "network.protocol",
                ],
            ),
            terms_chart(
                "orig-destination-ports",
                "Original | Targeted Destination Ports",
                f"{request_query} and destination.port: *",
                "destination.port",
                "Most frequently reached decoy service ports.",
                "histogram",
            ),
            terms_chart(
                "orig-connection-lifecycle",
                "Original | Connection Events",
                f"{query} and soc.connection_state: *",
                "soc.connection_state",
                "Native JSON connection events in the selected time range; counts events, not completed cycles or success rates.",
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
    panels = [
        ("orig-recent-activity", "visualization", 0, 0, 48, 6),
        ("orig-protocol-interactions", "visualization", 0, 6, 12, 5),
        ("orig-unique-attackers", "visualization", 12, 6, 12, 5),
        ("orig-observed-sessions", "visualization", 24, 6, 12, 5),
        ("orig-targeted-services", "visualization", 36, 6, 12, 5),
        ("orig-event-timeline", "visualization", 0, 11, 24, 14),
        ("orig-threat-map", "visualization", 24, 11, 24, 14),
        ("orig-top-attackers", "visualization", 0, 25, 48, 12),
        ("orig-protocol-distribution", "visualization", 0, 37, 16, 12),
        ("orig-destination-ports", "visualization", 16, 37, 16, 12),
        ("orig-connection-lifecycle", "visualization", 32, 37, 16, 12),
        ("orig-investigation-stream", "search", 0, 49, 48, 18),
    ]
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
        "Recorded plant-wide observations over the dashboard time range. Dashboard query and filter pills intentionally do not remove process context. Separate scales preserve degrees C, bar and percent; dashed lines show alarm thresholds.",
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
            "AiConpot | Protocol Requests",
            ai_query(ai_protocol_requests()),
            "Structured Modbus/S7 requests plus requests recorded by AiConpot's native logger for its other protocols. Native Modbus/S7 copies are excluded to prevent double counting.",
        ),
        metric(
            "ai-unique-attackers",
            "AiConpot | Unique Source IPs",
            ai_query(ai_protocol_requests("source.ip: *")),
            "Distinct attacker source addresses.",
            "cardinality",
            "source.ip",
        ),
        metric(
            "ai-observed-sessions",
            "AiConpot | Sessions",
            ai_query(ai_protocol_requests("session.id: *")),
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
        visualization(
            "ai-alarm-events",
            "AiConpot | Current Plant Alarm State",
            "vega",
            [],
            "*",
            "Latest recorded plant observation in the selected time range. This plant-wide state intentionally ignores dashboard query and filter pills.",
            TELEMETRY_VIEW,
            {"spec": encoded(current_alarm_spec())},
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
            ai_query(ai_protocol_requests()),
            "GeoIP-enriched attacker origins.",
        ),
        protocol_request_timeline(
            "ai-event-timeline",
            "AiConpot | Protocol Requests Over Time",
            ai_query(ai_protocol_requests()),
            "Structured Modbus/S7 and native other-protocol request events over the selected time range, shown as one line per protocol. Native Modbus/S7 copies and connection lifecycle events are excluded.",
        ),
        terms_chart(
            "ai-top-attackers",
            "AiConpot | Top Source IPs & ASNs",
            ai_query(ai_protocol_requests("source.ip: *")),
            "source.ip",
            "Highest-volume AiConpot sources with country, network provider, ASN, and protocol context.",
            "table",
            extra_buckets=[
                "source.geo.country_name",
                "source.as.organization.name",
                "source.as.number",
                "network.protocol",
            ],
        ),
        date_series(
            "ai-hacker-actions",
            "AiConpot | Plant Manipulation Timeline",
            ai_query(
                "event_type: (hacker_action or ICS_TAMPER_ATTACK or "
                "ICS_WRITE_ATTACK)"
            ),
            "Recorded manipulations per time bucket. Bars keep isolated events visible.",
            "action.target",
        ),
        terms_chart(
            "ai-modbus-functions",
            "AiConpot | Modbus Function Codes",
            ai_query(
                "event_type: ics_request and network.protocol: modbus and ics.function_code: *"
            ),
            "soc.operation",
            "Modbus operations observed by function code. Compact labels preserve the FC number and action.",
            "table",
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
                "event_type: (ics_request or hacker_action or plant_state_change) or tags: aiconpot_native"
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
            "Structured requests, native Conpot protocol events, manipulation and related state changes. What changed shows recorded pump ON/OFF transitions or sensor values with units and signed differences (pp = percentage points). Expand native rows for the original request/response evidence.",
        ),
    ]
    objects.append(activity_panel("ai"))
    objects.append(
        terms_chart(
            "ai-cache-health",
            "Serving mode / AI provider",
            ai_query("event_type: cache_telemetry"),
            "soc.cache_state",
            "How reads were served and whether AI enrichment was available. Local physics continues when AI is unavailable; this does not mean a protocol failure.",
            "table",
            TELEMETRY_VIEW,
            extra_buckets=["soc.provider_state"],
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
        ("ai-hacker-actions", "visualization", 24, 16, 24, 14),
        ("ai-investigation-stream", "search", 0, 30, 48, 18),
        ("ai-threat-map", "visualization", 0, 48, 24, 14),
        ("ai-top-attackers", "visualization", 24, 48, 24, 14),
        ("ai-cache-health", "visualization", 0, 62, 32, 12),
        ("ai-ai-errors", "visualization", 32, 62, 16, 12),
        ("ai-modbus-functions", "visualization", 0, 74, 12, 13),
        ("ai-register-targets", "visualization", 12, 74, 18, 13),
        ("ai-s7-targets", "visualization", 30, 74, 18, 13),
        ("ai-plant-state", "visualization", 0, 87, 48, 13),
    ]
    objects.append(
        dashboard(
            "conpot-dashboard-aiconpot-soc",
            "AiConpot - SOC Operations",
            "All-protocol native evidence plus detailed Modbus/S7 investigation, GeoIP/ASN, accepted writes, process impact, physical consistency and AI/cache availability. Performance comparisons are on the Benchmark dashboard.",
            panels,
            controls=[("source.ip", "Source IP"), ("network.protocol", "Protocol")],
            control_view=EVENT_VIEW,
        )
    )
    return objects


def benchmark_bar(
    object_id, title, field, description, resource_samples=False
):
    """Grouped Vega bar chart averaging unique trial summaries by event.id."""
    filters = [
        "%dashboard_context-filter_clause%",
        {"term": {"event_type": "benchmark_result"}},
        {"range": {"@timestamp": {"%timefilter%": True}}},
    ]
    if resource_samples:
        filters.append({"range": {"benchmark.resource_sample_count": {"gt": 0}}})
    body = {
        "size": 0,
        "query": {
            "bool": {
                "must": ["%dashboard_context-must_clause%"],
                "must_not": ["%dashboard_context-must_not_clause%"],
                "filter": filters,
            }
        },
        "aggs": {
            "conditions": {
                "terms": {
                    "field": "benchmark.condition",
                    "size": 100,
                    "order": {"_key": "asc"},
                },
                "aggs": {
                    "variants": {
                        "terms": {
                            "field": "deployment.variant",
                            "size": 2,
                            "order": {"_key": "asc"},
                        },
                        "aggs": {
                            "unique_trials": {
                                "terms": {"field": "event.id", "size": 10000},
                                "aggs": {"value": {"max": {"field": field}}},
                            },
                            "mean": {
                                "avg_bucket": {
                                    "buckets_path": "unique_trials>value"
                                }
                            },
                        },
                    }
                },
            }
        },
    }
    spec = {
        "$schema": "https://vega.github.io/schema/vega/v5.json",
        "autosize": {"type": "fit", "contains": "padding"},
        "padding": {"left": 58, "right": 12, "top": 12, "bottom": 62},
        "data": [
            {
                "name": "series",
                "url": {"index": BENCHMARK_PATTERN, "body": body},
                "format": {"property": "aggregations.conditions.buckets"},
                "transform": [
                    {
                        "type": "flatten",
                        "fields": ["variants.buckets"],
                        "as": ["variant_bucket"],
                    },
                    {"type": "formula", "as": "condition", "expr": "datum.key"},
                    {
                        "type": "formula",
                        "as": "variant",
                        "expr": "datum.variant_bucket.key",
                    },
                    {
                        "type": "formula",
                        "as": "value",
                        "expr": "datum.variant_bucket.mean.value",
                    },
                    {"type": "filter", "expr": "isValid(datum.value)"},
                ],
            }
        ],
        "scales": [
            {
                "name": "x",
                "type": "band",
                "domain": {"data": "series", "field": "condition"},
                "range": "width",
                "padding": 0.18,
            },
            {
                "name": "y",
                "type": "linear",
                "domain": {"data": "series", "field": "value"},
                "range": "height",
                "zero": True,
                "nice": True,
            },
            {
                "name": "color",
                "type": "ordinal",
                "domain": ["original", "ai"],
                "range": ["#6092C0", "#54BFC2"],
            },
        ],
        "axes": [
            {
                "orient": "bottom",
                "scale": "x",
                "labelAngle": -20,
                "labelLimit": 180,
                "labelColor": "#A7B3C5",
                "title": "Workload / concurrent clients",
                "titleColor": "#A7B3C5",
            },
            {
                "orient": "left",
                "scale": "y",
                "grid": True,
                "gridOpacity": 0.15,
                "labelColor": "#A7B3C5",
            },
        ],
        "legends": [
            {
                "fill": "color",
                "orient": "top",
                "title": "Variant",
                "labelColor": "#A7B3C5",
                "titleColor": "#A7B3C5",
            }
        ],
        "marks": [
            {
                "type": "rect",
                "from": {"data": "series"},
                "encode": {
                    "update": {
                        "x": {
                            "signal": "scale('x', datum.condition) + (datum.variant == 'ai' ? bandwidth('x') / 2 : 0)"
                        },
                        "width": {"signal": "max(1, bandwidth('x') / 2 - 2)"},
                        "y": {"scale": "y", "field": "value"},
                        "y2": {"scale": "y", "value": 0},
                        "fill": {"scale": "color", "field": "variant"},
                        "tooltip": {
                            "signal": "{'Condition': datum.condition, 'Variant': datum.variant, 'Mean': format(datum.value, ',.2f')}"
                        },
                    }
                },
            },
            {
                "type": "text",
                "encode": {
                    "update": {
                        "x": {"signal": "width / 2"},
                        "y": {"signal": "height / 2"},
                        "align": {"value": "center"},
                        "baseline": {"value": "middle"},
                        "fill": {"value": "#8493A8"},
                        "fontSize": {"value": 14},
                        "text": {
                            "signal": "length(data('series')) ? '' : 'No matching trial samples'"
                        },
                    }
                },
            },
        ],
    }
    return visualization(
        object_id,
        title,
        "vega",
        [],
        "*",
        description,
        BENCHMARK_VIEW,
        {"spec": encoded(spec)},
    )


def benchmark_bundle():
    query = "event_type: benchmark_result"
    objects = [
        data_view(BENCHMARK_VIEW, BENCHMARK_PATTERN, "Conpot Controlled Benchmarks"),
        markdown_panel(
            "bench-evidence-warning",
            "Controlled comparison · thesis workbench",
            "**Select one experiment, then matching workload and concurrency.** "
            "Default: `benchmark.synthetic: false`. For layout preview, replace it with "
            "`benchmark.synthetic: true`; demo rows are never thesis results. "
            "Smoke/check runs also need excluding from thesis exports. Summary cards collapse "
            "replayed storage copies by `event.id`; raw tables expose that ID for audit.\n\n"
            "Bars show **means of unique per-trial summaries**, grouped by protocol/workload/concurrency. "
            "p50 = typical response; p95 = slower-tail response. Compare matching rounds, "
            "request counts and environments in the tables below.",
            BENCHMARK_VIEW,
        ),
        deduplicated_benchmark_metric(
            "bench-request-count",
            "Measured requests",
            "benchmark.request_count",
            "Sum of unique trial summaries by event ID; warm-up is excluded and ingestion replays are collapsed.",
        ),
        deduplicated_benchmark_metric(
            "bench-trial-count",
            "Trial summaries",
            None,
            "Unique trial summaries by event ID. Not a count of paired experiments.",
        ),
        deduplicated_benchmark_metric(
            "bench-total-failures",
            "Failed requests",
            "benchmark.error_count",
            "Failed requests summed once per unique trial event ID.",
        ),
        deduplicated_benchmark_metric(
            "bench-demo-count",
            "Demo rows · exclude for thesis",
            None,
            "Unique synthetic event IDs. Must be zero for thesis exports; non-synthetic smoke runs still require an experiment filter.",
            {"term": {"benchmark.synthetic": True}},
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
                "Mean of unique per-trial event IDs for each variant and condition. "
                + (
                    "Only trials with resource samples are included; missing samples are not zero."
                    if resource
                    else "Select one experiment and check matched trial metadata before drawing conclusions."
                ),
                resource,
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
                metric_type="cardinality",
                metric_field="event.id",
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
                    "event.id",
                ],
                "Raw stored summaries. Repeated rows with the same event ID are ingestion copies and are counted once by the summary cards. Expand for failures, physical checks, execution order, warm-up and resource counts.",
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
                    "event.id",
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
