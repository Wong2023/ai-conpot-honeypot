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
    "soc.connection_state": "Connection state",
    "soc.target": "Target",
    "soc.cache_state": "Serving mode",
    "soc.provider_state": "AI provider",
    "soc.change": "What changed",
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
    # Shadows the one historical text mapping while preserving its source value.
    # Current writers and templates already store this compatibility field as keyword.
    "outcome": "if (params._source.outcome != null) emit(params._source.outcome.toString());",
    "cache.result": "if (params._source.cache != null && params._source.cache.result != null) emit(params._source.cache.result.toString());",
    "soc.connection_state": """
def s = params._source;
def value = s.event == null ? null : s.event.action;
if (value == null && s.event_type != null) value = s.event_type;
if (value == null) return;
def action = value.toString();
if (action == 'NEW_CONNECTION' || action == 'connection_start') emit('Connection accepted');
else if (action == 'CONNECTION_LOST' || action == 'connection_lost') emit('Connection lost');
else if (action == 'CONNECTION_QUIT' || action == 'CONNECTION_CLOSED' || action == 'connection_end' || action == 'connection_closed') emit('Closed normally');
else if (action == 'CONNECTION_FAILED' || action == 'connection_failed') emit('Connection failed');
else if (action == 'CONNECTION_TERMINATED' || action == 'connection_terminated') emit('Terminated');
else if (action == 'CONNECTION_TIMEOUT' || action == 'connection_timeout') emit('Timed out');
""",
    "soc.operation": """
def s = params._source; def i = s.ics;
if (s.event_type == 'hacker_action') { emit('Plant manipulation'); return; }
if (s.event_type == 'plant_state_change') { emit('Plant state change'); return; }
if (i == null) {
  if (s.conpot != null && s.conpot.request_raw != null) { emit('Native request'); return; }
  if (s.event != null && s.event.action != null) {
    emit(s.event.action.toString().replace('_', ' ')); return;
  }
  if (s.event_type != null) {
    def action = s.event_type.toString();
    if (action == 'NEW_CONNECTION') emit('Connection accepted');
    else if (action == 'CONNECTION_LOST') emit('Connection lost');
    else if (action == 'CONNECTION_QUIT' || action == 'CONNECTION_CLOSED') emit('Closed normally');
    else if (action == 'CONNECTION_FAILED') emit('Connection failed');
    else if (action == 'CONNECTION_TERMINATED') emit('Connection terminated');
    else if (action == 'CONNECTION_TIMEOUT') emit('Connection timed out');
    else emit(action.replace('_', ' '));
  }
  return;
}
def p = s.network == null ? '' : s.network.protocol;
if (p == 'modbus' && i.function_code != null) {
  def names = ['1':'Read coils','4':'Read inputs','5':'Write coil',
               '6':'Write register','15':'Write coils','16':'Write registers'];
  def code = i.function_code.toString();
  emit('FC' + code + ' · ' + (names.containsKey(code) ? names[code] : 'Other')); return;
}
if (i.function_name != null) emit(i.function_name.toString().replace('_', ' '));
else if (i.request_type != null) emit(i.request_type.toString());
else if (i.action != null) emit(i.action.toString());
""",
    "soc.target": """
def s = params._source; def i = s.ics;
if (s.action != null && s.action.target != null) { emit(s.action.target.toString()); return; }
if (i == null) {
  if (s.destination != null && s.destination.port != null) emit('Service port ' + s.destination.port);
  return;
}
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
def s = params._source; def a = s.action; def i = s.ics;
if (a == null || a.old_value == null || a.new_value == null) {
  if (i != null && i.write_accepted != null) {
    emit(i.write_accepted == true ? 'Before/after not recorded' : 'Request rejected'); return;
  }
  def operation = i == null ? '' : (i.function_name == null ? '' : i.function_name.toString().toLowerCase());
  def code = i == null ? null : i.function_code;
  if (operation.contains('read') || (s.network != null && s.network.protocol == 'modbus' && (code == 1 || code == 4))) {
    emit('Read only'); return;
  }
  if (s.conpot != null && s.conpot.request_raw != null) {
    emit('Native request · no plant delta'); return;
  }
  if (s.conpot != null && s.conpot.response_raw != null) {
    emit('Native response · no plant delta'); return;
  }
  def eventAction = s.event != null && s.event.action != null
    ? s.event.action.toString() : (s.event_type == null ? '' : s.event_type.toString());
  if (eventAction.toLowerCase().contains('connection')) {
    emit('Connection event'); return;
  }
  emit('Before/after not recorded'); return;
}
def target = a.target == null ? '' : a.target.toString().toLowerCase();
def before = a.old_value.toString(); def after = a.new_value.toString();
if (target.contains('pump') && (before == '0' || before == '1' || before == '0.0' || before == '1.0')
    && (after == '0' || after == '1' || after == '0.0' || after == '1.0')) {
  def wasOn = before == '1' || before == '1.0'; def isOn = after == '1' || after == '1.0';
  emit((wasOn ? 'ON' : 'OFF') + ' → ' + (isOn ? 'ON' : 'OFF')
       + (wasOn == isOn ? ' · unchanged' : (isOn ? ' · activated' : ' · stopped'))); return;
}
def unit = target.contains('temperature') || target.contains('30001') ? ' °C'
  : (target.contains('pressure') || target.contains('30002') ? ' bar'
  : (target.contains('water_level') || target.contains('water level') || target.contains('30003') ? '%' : ''));
if (unit != '') {
  try {
    double oldNumber = Double.parseDouble(before); double newNumber = Double.parseDouble(after);
    if (!Double.isNaN(oldNumber) && !Double.isInfinite(oldNumber) && !Double.isNaN(newNumber) && !Double.isInfinite(newNumber)) {
      double delta = Math.round((newNumber - oldNumber) * 100.0) / 100.0;
      def change = delta == 0 ? 'unchanged' : (delta > 0 ? '↑ +' : '↓ ') + delta + (unit == '%' ? ' pp' : unit);
      emit((Math.round(oldNumber * 100.0) / 100.0) + ' → ' + (Math.round(newNumber * 100.0) / 100.0) + unit + ' · ' + change); return;
    }
  } catch (NumberFormatException e) { }
}
emit(before + ' → ' + after + (before == after ? ' · unchanged' : ''));
""",
    "soc.result": """
def s = params._source; def i = s.ics;
if (s.deployment != null && s.deployment.variant == 'original') return;
if (i != null && i.write_accepted != null) {
  emit(i.write_accepted == true ? 'Write accepted' : 'Request rejected'); return;
}
if (s.event != null && s.event.outcome != null) emit(s.event.outcome.toString());
else if (s.conpot != null && s.conpot.response_raw != null) emit('Response recorded');
else if (s.conpot != null && s.conpot.request_raw != null) emit('Outcome not recorded');
else {
  def eventAction = s.event != null && s.event.action != null
    ? s.event.action.toString() : (s.event_type == null ? '' : s.event_type.toString());
  if (eventAction.toLowerCase().contains('connection')) emit('Connection event');
}
""",
    "soc.cache_state": """
def c = params._source.cache;
if (c == null || c.outcome == null) return;
if (c.outcome == 'hit') emit('Fresh cached state');
else if (c.refresh_triggered == true) emit('Stale · AI refresh queued');
else if (c.ai_available == true && c.ai_in_flight == true) emit('Stale · refresh in progress');
else if (c.ai_available == true) emit('Stale · AI available');
else emit('Stale · local physics active');
""",
    "soc.provider_state": """
def c = params._source.cache;
if (c == null || c.ai_available == null) return;
emit(c.ai_available == true ? 'AI available' : 'AI unavailable · local physics active');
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
            scripts = {
                "soc.evidence": RUNTIME_FIELDS["soc.evidence"],
                "outcome": RUNTIME_FIELDS["outcome"],
                "cache.result": RUNTIME_FIELDS["cache.result"],
                "soc.cache_state": RUNTIME_FIELDS["soc.cache_state"],
                "soc.provider_state": RUNTIME_FIELDS["soc.provider_state"],
            }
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
        labels = ["Requests", "Invalid requests", "Manipulations", "Alarm-active samples"]
        queries = [
            "event_type:ics_request OR (tags:aiconpot_native AND _exists_:conpot.request_raw AND NOT network.protocol:(modbus OR s7comm))",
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
    """Three recorded, plant-wide trends that retain context during attacker filtering."""
    body = {
        "size": 0,
        "query": {
            "bool": {
                "must_not": [{"wildcard": {"_index": "*mock*"}}],
                "filter": [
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


def current_alarm_spec():
    """Latest recorded plant alarm state, independent of attacker filters."""
    body = {
        "size": 1,
        "_source": ["@timestamp", "plant_state.alarm_active", "plant_state.active_alarms"],
        "query": {
            "bool": {
                "must_not": [{"wildcard": {"_index": "*mock*"}}],
                "filter": [
                    {"term": {"deployment.variant": "ai"}},
                    {"term": {"event_type": "plant_observation"}},
                    {"range": {"@timestamp": {"%timefilter%": True}}},
                ],
            }
        },
        "sort": [{"@timestamp": {"order": "desc"}}],
    }
    return {
        "$schema": "https://vega.github.io/schema/vega/v5.json",
        "autosize": {"type": "fit", "contains": "padding"},
        "padding": 4,
        "data": [
            {
                "name": "latest",
                "url": {
                    "index": "metrics-aiconpot.telemetry-*,conpot-events-*",
                    "body": body,
                },
                "format": {"property": "hits.hits"},
            },
            {
                "name": "status",
                "values": [{}],
                "transform": [
                    {
                        "type": "formula",
                        "as": "state",
                        "expr": "length(data('latest')) == 0 ? 'NO DATA' : data('latest')[0]._source.plant_state.alarm_active ? 'ALARM ACTIVE' : 'NORMAL'",
                    },
                    {
                        "type": "formula",
                        "as": "count",
                        "expr": "length(data('latest')) == 0 || !isArray(data('latest')[0]._source.plant_state.active_alarms) ? 0 : length(data('latest')[0]._source.plant_state.active_alarms)",
                    },
                ],
            },
        ],
        "marks": [
            {
                "type": "text",
                "from": {"data": "status"},
                "encode": {
                    "update": {
                        "x": {"signal": "width / 2"},
                        "y": {"signal": "height * 0.38"},
                        "align": {"value": "center"},
                        "baseline": {"value": "middle"},
                        "fontSize": {"value": 24},
                        "fontWeight": {"value": "bold"},
                        "fill": {
                            "signal": "datum.state == 'ALARM ACTIVE' ? '#E76672' : datum.state == 'NORMAL' ? '#54BFC2' : '#8493A8'"
                        },
                        "text": {"field": "state"},
                    }
                },
            },
            {
                "type": "text",
                "from": {"data": "status"},
                "encode": {
                    "update": {
                        "x": {"signal": "width / 2"},
                        "y": {"signal": "height * 0.72"},
                        "align": {"value": "center"},
                        "baseline": {"value": "middle"},
                        "fontSize": {"value": 12},
                        "fill": {"value": "#A7B3C5"},
                        "text": {
                            "signal": "datum.state == 'NO DATA' ? 'No recorded plant sample in range' : datum.count + ' active threshold' + (datum.count == 1 ? '' : 's')"
                        },
                    }
                },
            },
        ],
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
