"""
Unit and Integration Test Suite for Elastic Stack (ELK 8.17.0) Components.
Verifies docker-compose.yml configuration, Elasticsearch index templates,
Logstash ingestion pipeline, Kibana dashboards NDJSON, and the automated import script.
"""

import os
import sys
import json
import unittest
from unittest.mock import patch, MagicMock
import io
import urllib.error

# Project root path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from kibana.import_dashboards import (
    check_kibana_health,
    import_saved_objects,
    wait_for_kibana,
)


class TestDockerComposeConfiguration(unittest.TestCase):
    """Verifies docker-compose.yml structure, services, networks, and volumes."""

    def setUp(self):
        self.compose_path = os.path.join(PROJECT_ROOT, "docker-compose.yml")
        self.assertTrue(
            os.path.exists(self.compose_path), "docker-compose.yml must exist"
        )
        with open(self.compose_path, "r", encoding="utf-8") as f:
            self.content = f.read()

    def test_required_services_present(self):
        """Verify producers, indexing, and automatic bootstrap are declared."""
        for service in (
            "  aiconpot:",
            "  conpot-original:",
            "  elasticsearch:",
            "  logstash:",
            "  kibana:",
            "  elastic-bootstrap:",
            "  dashboard-importer:",
            "  data-init:",
        ):
            self.assertIn(
                service,
                self.content,
                f"Service '{service}' missing from docker-compose.yml",
            )

    def test_elasticsearch_configuration(self):
        """Verify Elasticsearch 8.17.0 single-node, healthcheck, and memory limits."""
        self.assertIn(
            "docker.elastic.co/elasticsearch/elasticsearch:8.17.0", self.content
        )
        self.assertIn("discovery.type: single-node", self.content)
        self.assertIn('xpack.security.enabled: "false"', self.content)
        self.assertIn("ES_JAVA_OPTS: -Xms512m -Xmx512m", self.content)
        self.assertIn("es_data:/usr/share/elasticsearch/data", self.content)
        self.assertIn("127.0.0.1:${ELASTICSEARCH_PORT:-9200}:9200", self.content)
        self.assertIn("http://localhost:9200/_cluster/health", self.content)

    def test_logstash_configuration(self):
        """Verify Logstash 8.17.0 volume mounts, dependency on healthy ES, and memory."""
        self.assertIn("docker.elastic.co/logstash/logstash:8.17.0", self.content)
        self.assertIn("ELASTICSEARCH_HOSTS: http://elasticsearch:9200", self.content)
        self.assertIn("LS_JAVA_OPTS: -Xms256m -Xmx256m", self.content)
        self.assertIn(
            "./logstash/pipeline:/usr/share/logstash/pipeline:ro", self.content
        )
        self.assertIn(
            "./logstash/config/logstash.yml:/usr/share/logstash/config/logstash.yml:ro",
            self.content,
        )
        self.assertIn("./data:/usr/share/logstash/ingest:ro", self.content)
        self.assertIn("logstash_sincedb:/usr/share/logstash/data", self.content)
        self.assertIn("condition: service_healthy", self.content)

    def test_kibana_configuration(self):
        """Verify Kibana 8.17.0 port 5601, healthcheck, and ES connectivity."""
        self.assertIn("docker.elastic.co/kibana/kibana:8.17.0", self.content)
        self.assertIn("SERVER_NAME: conpot-kibana", self.content)
        self.assertIn("127.0.0.1:${KIBANA_PORT:-5601}:5601", self.content)
        self.assertIn("http://localhost:5601/api/status", self.content)

    def test_conpot_volumes_and_networks(self):
        """Verify conpot service maintains unified_logger and data mounts."""
        self.assertIn("./config/aiconpot.cfg:/etc/conpot/aiconpot.cfg:ro", self.content)
        self.assertIn("./data/original:/data", self.content)
        self.assertIn("required: false", self.content)
        self.assertIn("./data:/data", self.content)
        self.assertIn("conpot-elk-net", self.content)


class TestElasticsearchIndexTemplate(unittest.TestCase):
    """Verifies Elasticsearch index template mappings and types."""

    def setUp(self):
        self.template_path = os.path.join(
            PROJECT_ROOT, "elasticsearch", "templates", "conpot_events_template.json"
        )
        self.pipeline_template_path = os.path.join(
            PROJECT_ROOT, "logstash", "pipeline", "conpot_events_template.json"
        )
        self.assertTrue(
            os.path.exists(self.template_path), "ES index template must exist"
        )
        self.assertTrue(
            os.path.exists(self.pipeline_template_path),
            "Logstash pipeline ES template copy must exist",
        )

        with open(self.template_path, "r", encoding="utf-8") as f:
            self.template = json.load(f)

    def test_index_patterns(self):
        """Verify template matches conpot-events-* pattern."""
        self.assertIn("conpot-events-*", self.template.get("index_patterns", []))

    def test_strict_field_mappings(self):
        """Verify field mappings for ECS, GeoIP, ICS, and AI metrics."""
        # Elasticsearch 8 composable index templates keep mappings below the
        # top-level ``template`` object (PUT /_index_template/<name>).
        props = (
            self.template.get("template", {}).get("mappings", {}).get("properties", {})
        )
        self.assertEqual(props.get("@timestamp", {}).get("type"), "date")
        self.assertEqual(props.get("session_id", {}).get("type"), "keyword")
        self.assertEqual(props.get("event_type", {}).get("type"), "keyword")

        # Source GeoIP mappings
        source_props = props.get("source", {}).get("properties", {})
        self.assertEqual(source_props.get("ip", {}).get("type"), "ip")
        self.assertEqual(source_props.get("port", {}).get("type"), "integer")
        geo_props = source_props.get("geo", {}).get("properties", {})
        self.assertEqual(geo_props.get("location", {}).get("type"), "geo_point")
        self.assertEqual(geo_props.get("country_name", {}).get("type"), "keyword")
        as_props = source_props.get("as", {}).get("properties", {})
        self.assertEqual(as_props.get("number", {}).get("type"), "long")
        self.assertEqual(
            as_props.get("organization", {})
            .get("properties", {})
            .get("name", {})
            .get("type"),
            "keyword",
        )

        # ICS protocol mappings
        ics_props = props.get("ics", {}).get("properties", {})
        self.assertEqual(ics_props.get("protocol", {}).get("type"), "keyword")
        self.assertEqual(ics_props.get("function_code", {}).get("type"), "integer")
        self.assertEqual(ics_props.get("register_address", {}).get("type"), "integer")
        self.assertEqual(ics_props.get("coil_value", {}).get("type"), "boolean")
        self.assertEqual(ics_props.get("write_accepted", {}).get("type"), "boolean")

        # Plant state telemetry mappings
        plant_props = props.get("plant_state", {}).get("properties", {})
        self.assertEqual(plant_props.get("temperature", {}).get("type"), "float")
        self.assertEqual(plant_props.get("pressure", {}).get("type"), "float")
        self.assertEqual(plant_props.get("water_level", {}).get("type"), "float")
        self.assertEqual(plant_props.get("cooling_pump", {}).get("type"), "boolean")
        self.assertEqual(plant_props.get("feed_pump", {}).get("type"), "boolean")
        observation_props = props.get("plant_observation", {}).get("properties", {})
        self.assertEqual(observation_props.get("reason", {}).get("type"), "keyword")
        self.assertEqual(observation_props.get("sequence", {}).get("type"), "long")

        with (
            open(self.template_path, "rb") as source,
            open(self.pipeline_template_path, "rb") as pipeline,
        ):
            self.assertEqual(source.read(), pipeline.read())

        # AI telemetry mappings
        ai_props = props.get("ai", {}).get("properties", {})
        self.assertEqual(ai_props.get("invoked", {}).get("type"), "boolean")
        self.assertEqual(ai_props.get("status", {}).get("type"), "keyword")
        self.assertEqual(ai_props.get("model", {}).get("type"), "keyword")
        self.assertEqual(ai_props.get("latency_ms", {}).get("type"), "float")
        self.assertEqual(ai_props.get("prompt_tokens", {}).get("type"), "integer")
        self.assertEqual(ai_props.get("completion_tokens", {}).get("type"), "integer")
        self.assertEqual(ai_props.get("total_tokens", {}).get("type"), "integer")
        self.assertEqual(ai_props.get("engineer_comment", {}).get("type"), "text")


class TestLogstashPipelineConfiguration(unittest.TestCase):
    """Verifies Logstash configuration files."""

    def setUp(self):
        self.conf_path = os.path.join(
            PROJECT_ROOT, "logstash", "pipeline", "logstash.conf"
        )
        self.yml_path = os.path.join(PROJECT_ROOT, "logstash", "config", "logstash.yml")
        self.assertTrue(os.path.exists(self.conf_path), "logstash.conf must exist")
        self.assertTrue(os.path.exists(self.yml_path), "logstash.yml must exist")

        with open(self.conf_path, "r", encoding="utf-8") as f:
            self.conf = f.read()
        with open(self.yml_path, "r", encoding="utf-8") as f:
            self.yml = f.read()

    def test_logstash_conf_pipeline_sections(self):
        """Verify input, filter, and output blocks in logstash.conf."""
        self.assertIn("input {", self.conf)
        self.assertIn("/usr/share/logstash/ingest/conpot_events.json", self.conf)
        self.assertIn("/usr/share/logstash/data/.sincedb", self.conf)
        self.assertIn("codec => json { ecs_compatibility => disabled }", self.conf)

        # Filter assertions
        self.assertIn("filter {", self.conf)
        self.assertIn("date {", self.conf)
        self.assertIn('target => "@timestamp"', self.conf)
        self.assertIn("geoip {", self.conf)
        self.assertIn('target => "source"', self.conf)
        self.assertIn('default_database_type => "ASN"', self.conf)

        # ECS & type coercion
        self.assertIn('rename => { "src_ip" => "[source][ip]" }', self.conf)
        self.assertIn('"[ai][latency_ms]" => "float"', self.conf)
        self.assertIn('"[ai][total_tokens]" => "integer"', self.conf)
        self.assertIn('"[plant_state][temperature]" => "float"', self.conf)
        self.assertIn('"[ics][write_accepted]" => "boolean"', self.conf)
        self.assertIn('"[plant_observation][sequence]" => "integer"', self.conf)

        # Sensitive field sanitization
        self.assertIn('remove_field => [ "OPENAI_API_KEY"', self.conf)

        # Output assertions
        self.assertIn("output {", self.conf)
        self.assertIn(
            'hosts => ["${ELASTICSEARCH_HOSTS:http://elasticsearch:9200}"]', self.conf
        )
        self.assertIn('data_stream_dataset => "aiconpot.security"', self.conf)
        self.assertIn('data_stream_dataset => "conpot.original"', self.conf)
        self.assertIn('data_stream_dataset => "aiconpot.telemetry"', self.conf)
        self.assertIn('data_stream_dataset => "conpot.benchmark"', self.conf)

    def test_logstash_yml_settings(self):
        """Verify pipeline settings in logstash.yml."""
        self.assertIn("pipeline.workers: 2", self.yml)
        self.assertIn("pipeline.batch.size: 125", self.yml)


class TestKibanaDashboardsSavedObjects(unittest.TestCase):
    """Verifies the current three-dashboard Kibana saved-object suite."""

    def setUp(self):
        self.paths = {
            "ai": os.path.join(
                PROJECT_ROOT, "kibana", "dashboards", "aiconpot_soc.ndjson"
            ),
            "original": os.path.join(
                PROJECT_ROOT, "kibana", "dashboards", "original_conpot_soc.ndjson"
            ),
            "benchmark": os.path.join(
                PROJECT_ROOT, "kibana", "dashboards", "comparative_benchmark.ndjson"
            ),
        }
        self.bundles = {}
        for name, path in self.paths.items():
            self.assertTrue(os.path.exists(path), f"{name} dashboard bundle must exist")
            with open(path, "r", encoding="utf-8") as handle:
                self.bundles[name] = [
                    json.loads(line) for line in handle if line.strip()
                ]

    def test_ndjson_valid_json_lines(self):
        """Verify all lines in ndjson are valid JSON objects."""
        for objects in self.bundles.values():
            self.assertGreater(
                len(objects), 5, "NDJSON must contain multiple saved objects"
            )

    def test_index_pattern_present(self):
        """Verify Data View / Index Pattern object."""
        for objects in self.bundles.values():
            index_patterns = [o for o in objects if o.get("type") == "index-pattern"]
            self.assertGreaterEqual(len(index_patterns), 1)
            self.assertTrue(
                all(
                    ip.get("attributes", {}).get("timeFieldName") == "@timestamp"
                    for ip in index_patterns
                )
            )

    def test_three_core_dashboards_present(self):
        """Verify each suite bundle contains its intended dashboard."""
        expected = {
            "ai": ("conpot-dashboard-aiconpot-soc", "AiConpot - SOC Operations"),
            "original": (
                "conpot-dashboard-original-soc",
                "Original Conpot - SOC Operations",
            ),
            "benchmark": (
                "conpot-dashboard-comparative-benchmark",
                "Original Conpot vs AiConpot - Benchmark",
            ),
        }
        for name, (dashboard_id, title) in expected.items():
            dashboards = {
                o.get("id"): o
                for o in self.bundles[name]
                if o.get("type") == "dashboard"
            }
            self.assertEqual(
                dashboards[dashboard_id].get("attributes", {}).get("title"), title
            )

    def test_visualizations_and_searches_integrity(self):
        """Verify every panel reference resolves within its own bundle."""
        for objects in self.bundles.values():
            by_key = {(obj["type"], obj["id"]) for obj in objects}
            for obj in objects:
                for reference in obj.get("references", []):
                    self.assertIn((reference["type"], reference["id"]), by_key)

    def test_soc_sources_are_isolated_in_data_views_and_vega(self):
        """A panel cannot silently query the other producer's old shared stream."""
        for name, forbidden in (
            (
                "ai",
                ("logs-conpot.security-", "logs-conpot.original-", "conpot-events-*"),
            ),
            (
                "original",
                (
                    "logs-conpot.security-",
                    "logs-aiconpot.",
                    "metrics-aiconpot.",
                    "conpot-events-*",
                ),
            ),
        ):
            encoded = json.dumps(self.bundles[name])
            for pattern in forbidden:
                self.assertNotIn(pattern, encoded)
        views = {
            obj["id"]: obj["attributes"]["title"]
            for bundle in self.bundles.values()
            for obj in bundle
            if obj["type"] == "index-pattern"
        }
        self.assertEqual(views["aiconpot-events-view"], "logs-aiconpot.security-*")
        self.assertEqual(views["conpot-events-view"], "logs-conpot.original-*")


class TestKibanaImportScript(unittest.TestCase):
    """Verifies kibana/import_dashboards.py functionality and error handling."""

    @patch("urllib.request.urlopen")
    def test_check_kibana_health_success(self, mock_urlopen):
        """Test healthy status response parsing."""
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps(
            {"status": {"overall": {"level": "available"}}}
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        healthy, msg = check_kibana_health("http://localhost:5601")
        self.assertTrue(healthy)
        self.assertIn("available", msg)

    @patch("urllib.request.urlopen")
    def test_check_kibana_health_failure(self, mock_urlopen):
        """Test healthcheck error handling when Kibana is unreachable."""
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        healthy, msg = check_kibana_health("http://localhost:5601")
        self.assertFalse(healthy)
        self.assertIn("Connection refused", msg)

    @patch("urllib.request.urlopen")
    def test_import_saved_objects_success(self, mock_urlopen):
        """Test multipart import execution and response validation."""
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps(
            {"success": True, "successCount": 17, "errors": []}
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        ndjson_path = os.path.join(
            PROJECT_ROOT, "kibana", "dashboards", "aiconpot_soc.ndjson"
        )
        res = import_saved_objects("http://localhost:5601", ndjson_path)
        self.assertTrue(res.get("success"))
        self.assertEqual(res.get("successCount"), 17)


class TestEventSchemaAlignmentWithTemplate(unittest.TestCase):
    """Verifies that unified logger emitted events align with the Elasticsearch template."""

    def setUp(self):
        from conpot.core.unified_logger import (
            log_ics_request,
            log_hacker_action,
            log_plant_state_change,
            log_ai_telemetry,
            get_plant_state_snapshot,
            unified_logger,
        )

        self.log_ics_request = log_ics_request
        self.log_hacker_action = log_hacker_action
        self.log_plant_state_change = log_plant_state_change
        self.log_ai_telemetry = log_ai_telemetry
        self.get_plant_state_snapshot = get_plant_state_snapshot
        self.unified_logger = unified_logger

        template_path = os.path.join(
            PROJECT_ROOT, "elasticsearch", "templates", "conpot_events_template.json"
        )
        with open(template_path, "r", encoding="utf-8") as f:
            self.template = json.load(f)
        self.props = (
            self.template.get("template", {}).get("mappings", {}).get("properties", {})
        )

    def test_modbus_event_schema_alignment(self):
        """Verify Modbus write attack event keys align with template properties."""
        self.log_ics_request(
            session_id="test-session-modbus-1",
            src_ip="203.0.113.50",
            src_port=49152,
            dst_ip="172.20.0.5",
            dst_port=5020,
            protocol="modbus",
            unit_id=1,
            function_code=5,
            function_name="WRITE_SINGLE_COIL",
            request_type="WRITE",
            register_address=1,
            register_count=1,
            raw_pdu_hex="01050000ff00",
            response_pdu_hex="01050000ff00",
            plant_state={
                "temperature": 75.0,
                "pressure": 3.0,
                "water_level": 50.0,
                "cooling_pump": 1,
                "feed_pump": 0,
            },
        )
        recent = self.unified_logger.get_recent_events(1)
        self.assertTrue(len(recent) > 0)
        event = recent[-1]
        self.assertIn("@timestamp", event)
        self.assertIn("session_id", event)
        self.assertEqual(event["event_type"], "ics_request")
        self.assertIn("ics", event)
        self.assertEqual(event["ics"]["function_code"], 5)
        self.assertEqual(event["network"]["protocol"], "modbus")

    def test_s7_event_schema_alignment(self):
        """Verify S7comm read process image event keys align with template properties."""
        self.log_ics_request(
            session_id="test-session-s7-1",
            src_ip="198.51.100.22",
            src_port=52000,
            dst_ip="172.20.0.5",
            dst_port=102,
            protocol="s7comm",
            function_code=4,
            function_name="READ_VAR",
            s7_db=1,
            s7_offset=0,
            s7_data_type="REAL_ARRAY",
            plant_state={
                "temperature": 82.5,
                "pressure": 3.3,
                "water_level": 48.0,
                "cooling_pump": 1,
                "feed_pump": 0,
            },
        )
        recent = self.unified_logger.get_recent_events(1)
        self.assertTrue(len(recent) > 0)
        event = recent[-1]
        self.assertEqual(event["ics"]["s7_db"], 1)
        self.assertEqual(event["network"]["protocol"], "s7comm")

    def test_ai_telemetry_schema_alignment(self):
        """Verify AI inference telemetry event keys align with template properties."""
        self.log_ai_telemetry(
            session_id="test-session-ai-1",
            src_ip="203.0.113.50",
            src_port=49152,
            model="gpt-4o-mini",
            latency_ms=750.2,
            prompt_tokens=150,
            completion_tokens=30,
            total_tokens=180,
            engineer_comment="Cooling pump engaged. Temp decreasing.",
            jitter_delta=0.15,
            status="success",
        )
        recent = self.unified_logger.get_recent_events(1)
        self.assertTrue(len(recent) > 0)
        event = recent[-1]
        self.assertIn("ai", event)
        self.assertEqual(event["ai"]["model"], "gpt-4o-mini")
        self.assertEqual(event["ai"]["latency_ms"], 750.2)
        self.assertEqual(event["ai"]["total_tokens"], 180)
        self.assertEqual(
            event["ai"]["engineer_comment"], "Cooling pump engaged. Temp decreasing."
        )


if __name__ == "__main__":
    unittest.main()
