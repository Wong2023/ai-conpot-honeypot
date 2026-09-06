"""Presentation-only SOC helpers. These do not change honeypot evidence."""

import json

FIELD_LABELS = {
    "soc.evidence": "Evidence",
    "@timestamp": "Time",
    "event.start": "Native session start",
    "source.ip": "Source IP",
    "source.port": "Source port",
    "destination.port": "Destination port",
    "network.protocol": "Protocol",
    "event_type": "Native / recorded event type",
    "session.id": "Session ID",
    "conpot.request_raw": "Request",
    "conpot.response_raw": "Response",
    "ics.function_name": "Function",
    "source.geo.country_name": "Country",
    "source.as.number": "ASN",
    "source.as.organization.name": "Network / provider",
    "soc.operation": "Operation",
    "soc.target": "Target",
    "soc.change": "Change (before -> after)",
    "soc.result": "Result",
    "experiment.id": "Experiment",
    "deployment.variant": "Variant",
    "benchmark.protocol": "Protocol",
    "benchmark.operation": "Operation",
    "benchmark.workload": "Workload",
    "benchmark.concurrency": "Concurrency",
    "benchmark.condition": "Protocol / workload / clients",
    "benchmark.round": "Round",
    "benchmark.cpu_percent": "CPU (%)",
    "benchmark.memory_mb": "Memory (MB)",
    "cache.outcome": "Cache decision",
    "cache.ai_available": "AI available",
    "benchmark.request_count": "Requests",
    "benchmark.error_count": "Failed",
    "benchmark.success_rate": "Success (%)",
    "benchmark.latency_p50_ms": "p50 latency (ms)",
    "benchmark.latency_p95_ms": "p95 latency (ms)",
    "benchmark.throughput_rps": "Throughput (req/s)",
    "benchmark.validation_status": "Validation",
    "benchmark.physics_status": "Physics",
    "benchmark.synthetic": "Synthetic",
    "provenance.runner_version": "Runner",
    "provenance.git_commit": "Git commit",
    "provenance.git_dirty": "Uncommitted changes",
    "provenance.image_digest": "Image digest",
    "provenance.upstream_ref": "Original Conpot ref",
    "provenance.ai_mode": "AI mode",
    "provenance.ai_model": "AI model",
}

# Runtime fields are display helpers only. Missing evidence is left missing;
# no AI judgement, success outcome, or attacker identity is invented.
RUNTIME_FIELDS = {
    "soc.evidence": "emit(doc['_index'].value.contains('mock') ? 'demo' : 'recorded');",
    "soc.operation": """
def s = params._source; def i = s.ics;
if (s.event_type == 'hacker_action') { emit('Plant manipulation'); return; }
if (s.event_type == 'plant_state_change') { emit('Plant state change'); return; }
if (i == null) return;
def p = s.network == null ? '' : s.network.protocol;
if (p == 'modbus' && i.function_code != null) {
  def names = ['1':'Read coils','4':'Read input registers','5':'Write single coil',
               '6':'Write single register','15':'Write multiple coils','16':'Write multiple registers'];
  def code = i.function_code.toString();
  emit('FC' + code + ' - ' + (names.containsKey(code) ? names[code] : 'Other operation')); return;
}
if (i.function_name != null) emit(i.function_name.toString().replace('_', ' '));
else if (i.request_type != null) emit(i.request_type.toString());
else if (i.action != null) emit(i.action.toString());
""",
    "soc.target": """
def s = params._source; def i = s.ics;
if (s.action != null && s.action.target != null) { emit(s.action.target.toString()); return; }
if (i == null) return;
if (i.s7_db != null && i.s7_offset != null) {
  def label = ''; def offset = i.s7_offset.intValue();
  if (i.s7_db == 1) {
    if (offset == 0) label = ' - temperature';
    else if (offset == 4) label = ' - pressure';
    else if (offset == 8) label = ' - water level';
    else if (offset == 12) label = ' - pump bits';
  }
  emit('DB' + i.s7_db + ' byte ' + i.s7_offset + label); return;
}
if (i.register_address != null) {
  def a = i.register_address.toString(); def code = i.function_code;
  def coil = i.target_type == 'coil' || code == 1 || code == 5 || code == 15;
  def names = coil
    ? ['1':'cooling pump','2':'water-feed pump']
    : ['30001':'temperature','30002':'pressure','30003':'water level'];
  emit((coil ? 'Coil ' : 'Register ') + a
       + (names.containsKey(a) ? ' - ' + names[a] : '')); return;
}
if (i.target_name != null) emit(i.target_name.toString());
""",
    "soc.change": """
def a = params._source.action;
if (a != null && a.old_value != null && a.new_value != null)
  emit(a.old_value.toString() + ' -> ' + a.new_value.toString());
""",
    "soc.result": """
def s = params._source; def i = s.ics;
if (s.deployment != null && s.deployment.variant == 'original') return;
if (i != null && i.write_accepted != null) {
  emit(i.write_accepted == true ? 'Write accepted' : 'Request rejected'); return;
}
if (s.event != null && s.event.outcome != null) emit(s.event.outcome.toString());
""",
}


def configure_data_view(obj, include_runtime=True):
    obj["attributes"]["fieldAttrs"] = json.dumps(
        {field: {"customLabel": label} for field, label in FIELD_LABELS.items()}
    )
    obj["attributes"]["fieldFormatMap"] = json.dumps(
        {
            field: {"id": "number", "params": {"pattern": pattern}}
            for field, pattern in {
                "destination.port": "0",
                "source.port": "0",
                "source.as.number": "0",
                "benchmark.round": "0",
                "benchmark.concurrency": "0",
                "benchmark.latency_p50_ms": "0,0.[00]",
                "benchmark.latency_p95_ms": "0,0.[00]",
                "benchmark.throughput_rps": "0,0.[00]",
                "benchmark.success_rate": "0.[00]",
                "benchmark.cpu_percent": "0.[00]",
                "benchmark.memory_mb": "0,0.[00]",
            }.items()
        }
    )
    if include_runtime:
        scripts = dict(RUNTIME_FIELDS)
        if obj["id"] == "conpot-benchmarks-view":
            scripts = {
                "soc.evidence": RUNTIME_FIELDS["soc.evidence"],
                "benchmark.condition": """
def b = params._source.benchmark;
if (b == null || b.protocol == null || b.workload == null || b.concurrency == null) return;
def label = b.protocol + ' / ' + b.workload;
if (b.protocol == 'modbus' && b.workload == 'tcp_connect_read_close') label = 'Modbus FC4';
if (b.protocol == 's7comm' && b.workload == 'iso_tcp_connect_negotiate_close') label = 'S7 setup';
emit(label + ' / C' + b.concurrency);
""",
            }
        elif obj["id"] == "aiconpot-telemetry-view":
            scripts = {"soc.evidence": RUNTIME_FIELDS["soc.evidence"]}
        obj["attributes"]["runtimeFieldMap"] = json.dumps(
            {
                field: {"type": "keyword", "script": {"source": script.strip()}}
                for field, script in scripts.items()
            }
        )


def activity_spec(variant):
    """A fixed five-minute, non-mock overview; never a background alert rule.

    Intentionally independent of the historical dashboard time picker/filters.
    This is stated on the panel so historical/demo browsing cannot raise alarms.
    """
    if variant == "ai":
        labels = ["Requests", "Invalid requests", "Manipulations", "Alarm observations"]
        queries = [
            "event_type:ics_request",
            "event_type:ics_request AND (event.outcome:failure OR ics.address_valid:false)",
            "event_type:hacker_action",
            "event_type:plant_observation AND plant_state.alarm_active:true",
        ]
        colors = ["#54BFC2", "#E6AA50", "#E76672", "#E76672"]
    else:
        labels = ["Native events", "Requests recorded"]
        queries = ["*", "_exists_:conpot.request_raw"]
        colors = ["#54BFC2", "#54BFC2"]
    base = {
        "bool": {
            "filter": [{"term": {"deployment.variant": variant}}],
            "must_not": [{"wildcard": {"_index": "*mock*"}}],
        }
    }
    url = {
        "index": "logs-conpot.security-*,metrics-aiconpot.telemetry-*,conpot-events-*",
        "body": {
            "size": 0,
            "query": base,
            "aggs": {
                "signals": {
                    "filters": {
                        "filters": [
                            {
                                "bool": {
                                    "filter": [
                                        {
                                            "range": {
                                                "@timestamp": {
                                                    "gte": "now-5m",
                                                    "lte": "now",
                                                }
                                            }
                                        },
                                        {"query_string": {"query": query}},
                                    ]
                                }
                            }
                            for query in queries
                        ]
                    }
                },
                "last_received": {"max": {"field": "event.ingested"}},
                "last_plant_observation": {
                    "filter": {"term": {"event_type": "plant_observation"}},
                    "aggs": {"timestamp": {"max": {"field": "@timestamp"}}},
                },
            },
        },
    }
    spec = {
        "$schema": "https://vega.github.io/schema/vega/v5.json",
        "autosize": {"type": "fit", "contains": "padding"},
        "padding": 8,
        "data": [
            {"name": "response", "url": url, "format": {"property": "aggregations"}},
            {
                "name": "cards",
                "source": "response",
                "transform": [
                    {
                        "type": "flatten",
                        "fields": ["signals.buckets"],
                        "as": ["bucket"],
                    },
                    {"type": "window", "ops": ["row_number"], "as": ["row"]},
                    {
                        "type": "formula",
                        "expr": json.dumps(labels) + "[datum.row - 1]",
                        "as": "label",
                    },
                    {
                        "type": "formula",
                        "expr": json.dumps(colors) + "[datum.row - 1]",
                        "as": "color",
                    },
                ],
            },
        ],
        "marks": [
            {
                "type": "text",
                "from": {"data": "cards"},
                "encode": {
                    "update": {
                        "x": {
                            "signal": "(datum.row - 1) * width / " + str(len(labels))
                        },
                        "y": {"value": 12},
                        "text": {"field": "label"},
                        "fill": {"value": "#A7B3C5"},
                        "fontSize": {"value": 13},
                    }
                },
            },
            {
                "type": "text",
                "from": {"data": "cards"},
                "encode": {
                    "update": {
                        "x": {
                            "signal": "(datum.row - 1) * width / " + str(len(labels))
                        },
                        "y": {"value": 48},
                        "text": {"field": "bucket.doc_count"},
                        "fill": {
                            "signal": "datum.bucket.doc_count > 0 ? datum.color : '#8493A8'"
                        },
                        "fontSize": {"value": 30},
                        "fontWeight": {"value": "bold"},
                        "tooltip": {
                            "signal": "datum.label + ': ' + datum.bucket.doc_count + ' recorded events in the last 5 minutes'"
                        },
                    }
                },
            },
            {
                "type": "text",
                "from": {"data": "response"},
                "encode": {
                    "update": {
                        "x": {"value": 0},
                        "y": {"value": 74},
                        "text": {
                            "signal": "datum.last_received.value != null ? 'Last received: ' + timeFormat(datum.last_received.value, '%d %b %H:%M:%S') : 'No ingestion timestamp available'"
                        },
                        "fill": {"value": "#A7B3C5"},
                        "fontSize": {"value": 12},
                    }
                },
            },
            {
                "type": "text",
                "encode": {
                    "update": {
                        "x": {"value": 0},
                        "y": {"value": 96},
                        "text": {
                            "value": "All sources | Live logs only | Fixed last 5 min | Zero does not confirm sensor health"
                        },
                        "fill": {"value": "#8493A8"},
                        "fontSize": {"value": 11},
                    }
                },
            },
        ],
    }
    if variant == "ai":
        spec["marks"].append(
            {
                "type": "text",
                "from": {"data": "response"},
                "encode": {
                    "update": {
                        "x": {"signal": "width"},
                        "y": {"value": 74},
                        "align": {"value": "right"},
                        "text": {
                            "signal": "datum.last_plant_observation.timestamp.value == null ? 'Plant telemetry: NO DATA' : now() - datum.last_plant_observation.timestamp.value <= 90000 ? 'Plant telemetry: FRESH' : 'Plant telemetry: STALE'"
                        },
                        "fill": {
                            "signal": "datum.last_plant_observation.timestamp.value == null ? '#8493A8' : now() - datum.last_plant_observation.timestamp.value <= 90000 ? '#54BFC2' : '#E6AA50'"
                        },
                        "fontSize": {"value": 12},
                        "fontWeight": {"value": "bold"},
                        "tooltip": {
                            "signal": "datum.last_plant_observation.timestamp.value == null ? 'No recorded plant observation' : 'Last plant observation: ' + timeFormat(datum.last_plant_observation.timestamp.value, '%d %b %H:%M:%S')"
                        },
                    }
                },
            }
        )
    return spec


def plant_spec():
    """Three aligned trends with separate physical units; dashboard filters apply."""
    body = {
        "size": 0,
        "runtime_mappings": {
            "soc.evidence": {
                "type": "keyword",
                "script": {"source": RUNTIME_FIELDS["soc.evidence"]},
            }
        },
        "query": {
            "bool": {
                "must": ["%dashboard_context-must_clause%"],
                "must_not": ["%dashboard_context-must_not_clause%"],
                "filter": [
                    "%dashboard_context-filter_clause%",
                    {"term": {"deployment.variant": "ai"}},
                    {"term": {"event_type": "plant_observation"}},
                    {"range": {"@timestamp": {"%timefilter%": True}}},
                ],
            }
        },
        "aggs": {
            "trend": {
                "date_histogram": {
                    "field": "@timestamp",
                    "interval": {"%autointerval%": 40},
                    "min_doc_count": 0,
                },
                "aggs": {
                    field: {"avg": {"field": "plant_state." + field}}
                    for field in ("temperature", "pressure", "water_level")
                },
            }
        },
    }
    marks = []
    for i, (field, title, maximum, threshold, color) in enumerate(
        [
            ("temperature", "Temperature (°C)", 100, 85, "#E6AA50"),
            ("pressure", "Pressure (bar)", 5, 3.5, "#54BFC2"),
            ("water_level", "Water level (%)", 100, 10, "#6092C0"),
        ]
    ):
        marks.append(
            {
                "type": "group",
                "encode": {
                    "update": {
                        "x": {"signal": f"{i} * (plotWidth + 65) + 42"},
                        "y": {"value": 22},
                        "width": {"signal": "plotWidth"},
                        "height": {"signal": "plotHeight"},
                    }
                },
                "title": {"text": title, "color": color, "fontSize": 13},
                "signals": [
                    {"name": "width", "update": "plotWidth"},
                    {"name": "height", "update": "plotHeight"},
                ],
                "scales": [
                    {
                        "name": "x",
                        "type": "time",
                        "domain": {"data": "trend", "field": "key"},
                        "range": "width",
                    },
                    {
                        "name": "y",
                        "type": "linear",
                        "domain": [0, maximum],
                        "range": "height",
                        "zero": True,
                    },
                ],
                "axes": [
                    {
                        "orient": "bottom",
                        "scale": "x",
                        "format": "%H:%M",
                        "tickCount": 3,
                        "labelColor": "#A7B3C5",
                    },
                    {
                        "orient": "left",
                        "scale": "y",
                        "tickCount": 4,
                        "grid": True,
                        "gridOpacity": 0.15,
                        "labelColor": "#A7B3C5",
                    },
                ],
                "marks": [
                    {
                        "type": "rule",
                        "encode": {
                            "update": {
                                "x": {"value": 0},
                                "x2": {"signal": "width"},
                                "y": {"scale": "y", "value": threshold},
                                "stroke": {"value": "#E76672"},
                                "strokeDash": {"value": [4, 4]},
                                "tooltip": {"value": f"Alarm threshold: {threshold}"},
                            }
                        },
                    },
                    {
                        "type": "line",
                        "from": {"data": "trend"},
                        "encode": {
                            "update": {
                                "x": {"scale": "x", "field": "key"},
                                "y": {"scale": "y", "field": field + ".value"},
                                "defined": {"signal": f"isValid(datum.{field}.value)"},
                                "stroke": {"value": color},
                                "strokeWidth": {"value": 2},
                                "tooltip": {
                                    "signal": f"timeFormat(datum.key, '%d %b %H:%M') + ': ' + format(datum.{field}.value, '.2f')"
                                },
                            }
                        },
                    },
                ],
            }
        )
    return {
        "$schema": "https://vega.github.io/schema/vega/v5.json",
        "autosize": {"type": "fit", "contains": "padding"},
        "padding": 8,
        "signals": [
            {"name": "plotWidth", "update": "width / 3 - 65"},
            {"name": "plotHeight", "update": "height - 64"},
        ],
        "data": [
            {
                "name": "trend",
                "url": {
                    "index": "metrics-aiconpot.telemetry-*,conpot-events-*",
                    "body": body,
                },
                "format": {"property": "aggregations.trend.buckets"},
            }
        ],
        "marks": marks,
    }


def polish(objects):
    """Consistent short titles without destroying reusable library objects."""
    for obj in objects:
        if obj["type"] not in {"visualization", "search"}:
            continue
        attrs = obj["attributes"]
        old_title = attrs["title"]
        title = old_title.split(" | ", 1)[-1]
        attrs["title"] = title
        if "visState" in attrs:
            attrs["uiStateJSON"] = json.dumps(
                {
                    "vis": {
                        "colors": {
                            "modbus": "#54BFC2",
                            "s7comm": "#6092C0",
                            "original": "#8593B3",
                            "ai": "#54BFC2",
                            "Temperature (C)": "#E6AA50",
                            "Pressure (bar)": "#54BFC2",
                            "Water level (%)": "#6092C0",
                            "Cooling Pump (Coil 1)": "#E6AA50",
                            "Feed Pump (Coil 2)": "#E76672",
                        }
                    }
                }
            )
            state = json.loads(attrs["visState"])
            state["title"] = title
            for agg in state.get("aggs", []):
                params = agg.get("params", {})
                if params.get("customLabel") == old_title:
                    params["customLabel"] = title
            attrs["visState"] = json.dumps(state, separators=(",", ":"))
