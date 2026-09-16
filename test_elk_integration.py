"""
Unit and Integration Test Suite for Elastic Stack (ELK 8.17.0) Components.
Verifies docker-compose.yml configuration, Elasticsearch index templates,
Logstash ingestion pipeline, Kibana dashboards NDJSON, and the automated import script.
"""

import os
import sys
import json
import glob
import re
import unittest
from unittest.mock import patch, MagicMock
import io
import urllib.error
from datetime import datetime, timezone

# Project root path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from kibana.import_dashboards import (
    LEGACY_SAVED_OBJECTS,
    OBSOLETE_SAVED_OBJECTS,
    check_kibana_health,
    configure_dark_mode,
    cleanup_legacy_saved_objects,
    import_saved_objects,
    install_detection_rules,
    wait_for_kibana,
)
from kibana.seed_mock_data import (
    BENCHMARK_INDEX,
    BENCHMARK_SAMPLE_INDEX,
    EVENT_INDEX,
    SESSION_INDEX,
    SOURCE_INDEX,
    build_benchmark_documents,
    build_benchmark_sample_documents,
    build_documents,
    build_entity_summary_documents,
    validate_mock_target,
)


class TestMockDashboardData(unittest.TestCase):
    """Verify the deterministic mock suite can populate the SOC dashboards."""

    def setUp(self):
        self.now = datetime(2026, 8, 31, 12, 0, tzinfo=timezone.utc)

    def test_event_documents_cover_original_ai_and_action_panels(self):
        documents = build_documents(self.now)
        ids = [document_id for document_id, _ in documents]
        payloads = [document for _, document in documents]

        self.assertEqual(len(documents), 248)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(
            {document["deployment"]["variant"] for document in payloads},
            {"original", "ai"},
        )
        self.assertEqual(
            sum(
                document["deployment"]["variant"] == "original" for document in payloads
            ),
            96,
        )
        self.assertEqual(
            sum(document["event_type"] == "hacker_action" for document in payloads),
            24,
        )
        self.assertEqual(
            sum(document["event_type"] == "plant_observation" for document in payloads),
            24,
        )
        session_recaps = [
            document
            for document in payloads
            if document["event_type"] == "session_summary"
        ]
        self.assertEqual(len(session_recaps), 8)
        self.assertTrue(
            all(
                document["summary"]["text"]
                and document["summary"]["reason"] == "session_closed"
                for document in session_recaps
            )
        )
        self.assertTrue(all("id" in document["event"] for document in payloads))
        self.assertTrue(
            all(document["@timestamp"].endswith("Z") for document in payloads)
        )
        writes = [
            document
            for document in payloads
            if document["event_type"] == "ics_request"
            and document["ics"]["action"] == "write"
        ]
        self.assertEqual(
            {d["network"]["protocol"] for d in writes}, {"modbus", "s7comm"}
        )
        self.assertEqual({d["ics"]["write_accepted"] for d in writes}, {True, False})
        self.assertTrue(
            all(
                d["ics"]["register_address"] in {1, 2}
                for d in writes
                if d["network"]["protocol"] == "modbus"
            )
        )

    def test_benchmark_documents_cover_both_variants_and_required_metrics(self):
        documents = build_benchmark_documents(self.now)
        ids = [document[1]["event"]["id"] for document in documents]
        payloads = [document for _, document in documents]

        self.assertEqual(len(documents), 24)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(
            {document["deployment"]["variant"] for document in payloads},
            {"original", "ai"},
        )
        self.assertEqual(
            {document["benchmark"]["protocol"] for document in payloads},
            {"modbus", "s7comm"},
        )
        self.assertEqual(
            sum("comparison" in document for document in payloads),
            12,
        )
        self.assertGreater(
            sum(document["benchmark"]["error_count"] for document in payloads),
            0,
        )
        for document in payloads:
            benchmark = document["benchmark"]
            self.assertGreater(benchmark["request_count"], 0)
            self.assertGreater(benchmark["latency_p95_ms"], 0)
            self.assertGreater(benchmark["latency_sample_count"], 0)
            self.assertGreater(benchmark["latency_mean_ms"], 0)
            self.assertGreater(benchmark["throughput_rps"], 0)
            self.assertTrue(benchmark["synthetic"])
            self.assertIn(benchmark["validation_status"], {"pass", "fail"})
            self.assertIn("runner_version", document["provenance"])
            self.assertIn("Synthetic", benchmark["notes"])

    def test_mock_request_samples_and_entity_summaries_are_available(self):
        event_documents = build_documents(self.now)
        sample_documents = build_benchmark_sample_documents(self.now)
        session_documents, source_documents = build_entity_summary_documents(
            event_documents
        )

        self.assertEqual(len(sample_documents), 24 * 16)
        self.assertTrue(
            all(
                document["event_type"] == "benchmark_sample"
                and document["benchmark_sample"]["synthetic"]
                for _, document in sample_documents
            )
        )
        self.assertGreater(len(session_documents), 0)
        self.assertGreater(len(source_documents), 0)
        self.assertIn("write_count", session_documents[0][1])
        self.assertIn("session_count", source_documents[0][1])

    def test_seeder_rejects_non_mock_index_names(self):
        validate_mock_target(EVENT_INDEX, "conpot-events-")
        validate_mock_target(BENCHMARK_INDEX, "conpot-benchmarks-")
        validate_mock_target(BENCHMARK_SAMPLE_INDEX, "conpot-benchmarks-samples-")
        validate_mock_target(SESSION_INDEX, "conpot-sessions-")
        validate_mock_target(SOURCE_INDEX, "conpot-sources-")
        with self.assertRaises(ValueError):
            validate_mock_target("conpot-events-2026.08.31", "conpot-events-")


class TestDockerComposeConfiguration(unittest.TestCase):
    """Verifies docker-compose.yml structure, services, networks, and volumes."""

    def setUp(self):
        self.compose_path = os.path.join(PROJECT_ROOT, "docker-compose.yml")
        self.deploy_compose_path = os.path.join(
            PROJECT_ROOT, "docker-compose.deploy.yml"
        )
        self.dual_ip_compose_path = os.path.join(
            PROJECT_ROOT, "docker-compose.dual-ip.yml"
        )
        self.assertTrue(
            os.path.exists(self.compose_path), "docker-compose.yml must exist"
        )
        self.assertTrue(
            os.path.exists(self.deploy_compose_path),
            "docker-compose.deploy.yml must exist",
        )
        self.assertTrue(
            os.path.exists(self.dual_ip_compose_path),
            "docker-compose.dual-ip.yml must exist",
        )
        with open(self.compose_path, "r", encoding="utf-8") as f:
            self.content = f.read()

    def test_required_services_present(self):
        """Verify both honeypots, analytics, and dashboard bootstrap exist."""
        for service in [
            "aiconpot:",
            "conpot-original:",
            "elasticsearch:",
            "elastic-bootstrap:",
            "logstash:",
            "kibana:",
            "dashboard-importer:",
        ]:
            self.assertIn(
                service,
                self.content,
                f"Service '{service}' missing from docker-compose.yml",
            )

    def test_default_compose_is_complete_all_in_one_suite(self):
        """Plain Compose must deploy both honeypots and the analytics tier."""
        self.assertIn("name: aihoneypot", self.content)
        self.assertNotIn("profiles:", self.content)
        for service in (
            "aiconpot",
            "conpot-original",
            "elasticsearch",
            "logstash",
            "kibana",
        ):
            match = re.search(
                rf"(?ms)^  {service}:\n.*?(?=^  [a-zA-Z0-9_-]+:|\Z)",
                self.content,
            )
            self.assertIsNotNone(match)
            block = match.group(0)
            self.assertIn("restart: unless-stopped", block)

    def test_deployment_overlay_enables_tpot_restart_policy(self):
        """Dedicated deployments may opt into T-Pot's always-on policy."""
        with open(self.deploy_compose_path, "r", encoding="utf-8") as f:
            deploy_content = f.read()
        for service in (
            "aiconpot",
            "conpot-original",
            "elasticsearch",
            "logstash",
            "kibana",
        ):
            self.assertRegex(
                deploy_content,
                rf"(?ms)^  {service}:\n    restart: always$",
            )

    def test_dual_ip_overlay_reuses_standard_ports(self):
        """Two assigned host IPs may expose both variants on standard ports."""
        with open(self.dual_ip_compose_path, "r", encoding="utf-8") as handle:
            content = handle.read()
        self.assertEqual(content.count("ports: !override"), 2)
        self.assertIn("AICONPOT_DEPLOY_IP:?", content)
        self.assertIn("ORIGINAL_CONPOT_DEPLOY_IP:?", content)
        for mapping in (
            ":80:8800",
            ":102:10201",
            ":502:5020",
            ":161:16100/udp",
            ":47808:47808/udp",
            ":623:6230/udp",
            ":21:2121",
            ":69:6969/udp",
            ":44818:44818",
        ):
            self.assertEqual(content.count(mapping), 2)

    def test_project_images_and_original_baseline(self):
        """Project services must support GHCR pulls and reproducible local builds."""
        self.assertIn("ghcr.io/wong2023/aiconpot-honeypot:latest", self.content)
        self.assertIn("ghcr.io/wong2023/conpot-original:latest", self.content)
        self.assertIn(
            "ghcr.io/wong2023/aiconpot-dashboard-importer:latest", self.content
        )
        self.assertIn("dockerfile: Dockerfile.original", self.content)
        self.assertIn("32fc03bbdbbcbbb685c8d7e086210e0ecdcd7044", self.content)
        self.assertIn("./data/original:/data", self.content)
        self.assertIn("./config/aiconpot.cfg:/etc/conpot/aiconpot.cfg:ro", self.content)
        self.assertIn("/data/aiconpot.log", self.content)

        original_config = os.path.join(PROJECT_ROOT, "original-conpot", "conpot.cfg")
        original_dockerfile = os.path.join(PROJECT_ROOT, "Dockerfile.original")
        with open(original_config, "r", encoding="utf-8") as handle:
            config = handle.read()
        with open(original_dockerfile, "r", encoding="utf-8") as handle:
            dockerfile = handle.read()
        self.assertIn("enabled = True", config)
        self.assertIn("filename = /data/original_conpot.json", config)
        self.assertIn("enabled = False\nurls = []", config)
        self.assertIn("https://github.com/mushorg/conpot.git", dockerfile)
        self.assertIn('"setuptools<81"', dockerfile)

        ai_config = os.path.join(PROJECT_ROOT, "config", "aiconpot.cfg")
        with open(ai_config, "r", encoding="utf-8") as handle:
            config = handle.read()
        self.assertIn("sensorid = aiconpot", config)
        self.assertIn("enabled = True", config)
        self.assertIn("filename = /data/aiconpot_native.json", config)

        with open(os.path.join(PROJECT_ROOT, "Dockerfile"), encoding="utf-8") as handle:
            self.assertIn('"setuptools<81"', handle.read())
        with open(
            os.path.join(PROJECT_ROOT, ".dockerignore"), encoding="utf-8"
        ) as handle:
            dockerignore = handle.read().splitlines()
        self.assertIn(".env", dockerignore)
        self.assertNotIn("socket.create_connection", self.content)

    def test_elasticsearch_configuration(self):
        """Verify Elasticsearch 8.17.0 single-node, healthcheck, and memory limits."""
        self.assertIn(
            "docker.elastic.co/elasticsearch/elasticsearch:8.17.0", self.content
        )
        self.assertIn("discovery.type: single-node", self.content)
        self.assertIn('xpack.security.enabled: "false"', self.content)
        self.assertIn("ES_JAVA_OPTS: -Xms512m -Xmx512m", self.content)
        self.assertIn("es_data:/usr/share/elasticsearch/data", self.content)
        self.assertIn('"127.0.0.1:${ELASTICSEARCH_PORT:-9200}:9200"', self.content)
        self.assertIn("http://localhost:9200/_cluster/health", self.content)

    def test_logstash_configuration(self):
        """Verify Logstash starts after the additive Elastic resource bootstrap."""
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
        self.assertIn(
            "./logstash/config/pipelines.yml:/usr/share/logstash/config/pipelines.yml:ro",
            self.content,
        )
        self.assertIn("./data:/usr/share/logstash/ingest:ro", self.content)
        self.assertIn("logstash_sincedb:/usr/share/logstash/data", self.content)
        self.assertIn("condition: service_completed_successfully", self.content)
        logstash_settings = os.path.join(
            PROJECT_ROOT, "logstash", "config", "logstash.yml"
        )
        with open(logstash_settings, encoding="utf-8") as handle:
            settings = handle.read()
        self.assertIn("queue.type: persisted", settings)
        self.assertIn("queue.max_bytes: 512mb", settings)
        self.assertIn("dead_letter_queue.enable: true", settings)
        self.assertIn("dead_letter_queue.max_bytes: 256mb", settings)
        self.assertIn('api.http.host: "0.0.0.0"', settings)
        self.assertIn("pipeline.buffer.type: direct", settings)

    def test_hmi_is_private_and_ftp_uses_portable_default(self):
        self.assertIn(
            '"${AICONPOT_HMI_BIND_ADDRESS:-127.0.0.1}:${AICONPOT_HMI_PORT:-8080}:9999"',
            self.content,
        )
        self.assertIn(
            '"${AICONPOT_BIND_ADDRESS:-0.0.0.0}:${AICONPOT_FTP_PORT:-2120}:2121"',
            self.content,
        )
        self.assertIn('max-size: "10m"', self.content)
        self.assertIn('max-file: "3"', self.content)

    def test_entity_transforms_are_explicitly_opt_in(self):
        setup_path = os.path.join(PROJECT_ROOT, "elasticsearch", "setup_resources.py")
        with open(setup_path, encoding="utf-8") as handle:
            setup = handle.read()
        self.assertIn("install_transforms=False", setup)
        self.assertIn('"--with-transforms"', setup)
        self.assertNotIn('"--no-start-transforms"', setup)

    def test_kibana_configuration(self):
        """Verify Kibana 8.17.0 port 5601, healthcheck, and ES connectivity."""
        self.assertIn("docker.elastic.co/kibana/kibana:8.17.0", self.content)
        self.assertIn("SERVER_NAME: conpot-kibana", self.content)
        self.assertIn('"127.0.0.1:${KIBANA_PORT:-5601}:5601"', self.content)
        self.assertIn("http://localhost:5601/api/status", self.content)
        self.assertIn("XPACK_ENCRYPTEDSAVEDOBJECTS_ENCRYPTIONKEY", self.content)

    def test_production_images_are_self_contained_and_development_mounts_are_separate(
        self,
    ):
        """The default image must not require local Python source bind mounts."""
        self.assertNotIn("./conpot/core/unified_logger.py", self.content)
        self.assertIn("./data:/data", self.content)
        self.assertIn("aiconpot-net", self.content)
        self.assertIn("original-conpot-net", self.content)
        self.assertIn("conpot-elk-net", self.content)
        dev_overlay = os.path.join(PROJECT_ROOT, "docker-compose.dev.yml")
        with open(dev_overlay, "r", encoding="utf-8") as handle:
            dev_content = handle.read()
        self.assertIn("./conpot/core/unified_logger.py", dev_content)

    def test_image_publish_workflow_covers_all_project_images(self):
        workflow = os.path.join(
            PROJECT_ROOT, ".github", "workflows", "container-images.yml"
        )
        with open(workflow, "r", encoding="utf-8") as handle:
            content = handle.read()
        for image in (
            "aiconpot-honeypot",
            "conpot-original",
            "aiconpot-dashboard-importer",
        ):
            self.assertIn(f"image: {image}", content)
        self.assertIn("docker/build-push-action@v6", content)

    def test_quality_workflows_run_for_pull_requests(self):
        for filename in ("python.yml", "xmllint.yml"):
            workflow = os.path.join(PROJECT_ROOT, ".github", "workflows", filename)
            with open(workflow, "r", encoding="utf-8") as handle:
                content = handle.read()
            self.assertRegex(content, r"(?m)^on:.*pull_request")


class TestElasticsearchIndexTemplate(unittest.TestCase):
    """Verifies Elasticsearch index template mappings and types."""

    def setUp(self):
        self.template_path = os.path.join(
            PROJECT_ROOT, "elasticsearch", "templates", "conpot_events_template.json"
        )
        self.pipeline_template_path = os.path.join(
            PROJECT_ROOT, "logstash", "pipeline", "conpot_events_template.json"
        )
        self.benchmark_template_path = os.path.join(
            PROJECT_ROOT,
            "elasticsearch",
            "templates",
            "conpot_benchmarks_template.json",
        )
        self.pipeline_benchmark_template_path = os.path.join(
            PROJECT_ROOT, "logstash", "pipeline", "conpot_benchmarks_template.json"
        )
        self.assertTrue(
            os.path.exists(self.template_path), "ES index template must exist"
        )
        self.assertTrue(
            os.path.exists(self.pipeline_template_path),
            "Logstash pipeline ES template copy must exist",
        )
        self.assertTrue(
            os.path.exists(self.benchmark_template_path),
            "Benchmark template must exist",
        )
        self.assertTrue(
            os.path.exists(self.pipeline_benchmark_template_path),
            "Logstash benchmark template copy must exist",
        )
        self.benchmark_sample_template_path = os.path.join(
            PROJECT_ROOT,
            "elasticsearch",
            "templates",
            "conpot_benchmark_samples_template.json",
        )
        self.pipeline_benchmark_sample_template_path = os.path.join(
            PROJECT_ROOT,
            "logstash",
            "pipeline",
            "conpot_benchmark_samples_template.json",
        )

        with open(self.template_path, "r", encoding="utf-8") as f:
            self.template = json.load(f)

    def test_index_patterns(self):
        """Verify template matches conpot-events-* pattern."""
        self.assertIn("conpot-events-*", self.template.get("index_patterns", []))
        with open(self.benchmark_template_path, "r", encoding="utf-8") as handle:
            benchmark_template = json.load(handle)
        self.assertIn(
            "conpot-benchmarks-*", benchmark_template.get("index_patterns", [])
        )

    def test_runtime_and_canonical_templates_are_identical(self):
        with (
            open(self.template_path, "rb") as canonical,
            open(self.pipeline_template_path, "rb") as runtime,
        ):
            self.assertEqual(canonical.read(), runtime.read())
        with (
            open(self.benchmark_template_path, "rb") as canonical,
            open(self.pipeline_benchmark_template_path, "rb") as runtime,
        ):
            self.assertEqual(canonical.read(), runtime.read())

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
        self.assertEqual(
            props.get("deployment", {})
            .get("properties", {})
            .get("variant", {})
            .get("type"),
            "keyword",
        )
        self.assertEqual(
            props.get("conpot", {})
            .get("properties", {})
            .get("request_raw", {})
            .get("type"),
            "wildcard",
        )

        # Source GeoIP mappings
        source_props = props.get("source", {}).get("properties", {})
        self.assertEqual(source_props.get("ip", {}).get("type"), "ip")
        self.assertEqual(source_props.get("port", {}).get("type"), "integer")
        geo_props = source_props.get("geo", {}).get("properties", {})
        self.assertEqual(geo_props.get("location", {}).get("type"), "geo_point")
        self.assertEqual(geo_props.get("country_name", {}).get("type"), "keyword")

        # ICS protocol mappings
        ics_props = props.get("ics", {}).get("properties", {})
        self.assertEqual(ics_props.get("protocol", {}).get("type"), "keyword")
        self.assertEqual(ics_props.get("function_code", {}).get("type"), "integer")
        self.assertEqual(ics_props.get("register_address", {}).get("type"), "integer")
        self.assertEqual(ics_props.get("coil_value", {}).get("type"), "boolean")
        self.assertEqual(ics_props.get("raw_pdu_hex", {}).get("type"), "keyword")

        # Plant state telemetry mappings
        plant_props = props.get("plant_state", {}).get("properties", {})
        self.assertEqual(plant_props.get("temperature", {}).get("type"), "float")
        self.assertEqual(plant_props.get("pressure", {}).get("type"), "float")
        self.assertEqual(plant_props.get("water_level", {}).get("type"), "float")
        self.assertEqual(plant_props.get("cooling_pump", {}).get("type"), "boolean")
        self.assertEqual(plant_props.get("feed_pump", {}).get("type"), "boolean")
        self.assertEqual(plant_props.get("alarm_state", {}).get("type"), "keyword")
        self.assertEqual(plant_props.get("active_alarms", {}).get("type"), "keyword")

        # Shared plant-state cache telemetry mappings
        cache_props = props.get("cache", {}).get("properties", {})
        self.assertEqual(cache_props.get("outcome", {}).get("type"), "keyword")
        self.assertEqual(cache_props.get("age_ms", {}).get("type"), "float")
        self.assertEqual(
            cache_props.get("refresh_triggered", {}).get("type"), "boolean"
        )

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

    def test_benchmark_field_mappings(self):
        with open(self.benchmark_template_path, "r", encoding="utf-8") as handle:
            template = json.load(handle)
        props = template["template"]["mappings"]["properties"]
        benchmark = props["benchmark"]["properties"]
        self.assertEqual(props["experiment"]["properties"]["id"]["type"], "keyword")
        self.assertEqual(
            props["deployment"]["properties"]["variant"]["type"], "keyword"
        )
        self.assertEqual(props["service"]["properties"]["name"]["type"], "keyword")
        self.assertEqual(props["event"]["properties"]["id"]["type"], "keyword")
        self.assertEqual(benchmark["round"]["type"], "integer")
        self.assertEqual(benchmark["execution_order"]["type"], "integer")
        self.assertEqual(benchmark["latency_p95_ms"]["type"], "float")
        self.assertEqual(benchmark["request_count"]["type"], "integer")
        self.assertEqual(benchmark["consistency_passed"]["type"], "boolean")
        self.assertEqual(benchmark["failure_rate"]["type"], "float")
        self.assertEqual(benchmark["validation_status"]["type"], "keyword")
        self.assertEqual(benchmark["synthetic"]["type"], "boolean")
        self.assertEqual(
            props["provenance"]["properties"]["git_commit"]["type"], "keyword"
        )
        self.assertEqual(
            props["comparison"]["properties"]["pair_complete"]["type"],
            "boolean",
        )
        self.assertEqual(
            props["comparison"]["properties"]["latency_p95_overhead_percent"]["type"],
            "float",
        )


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
        self.assertIn("/usr/share/logstash/ingest/aiconpot_native.json", self.conf)
        self.assertIn(
            "/usr/share/logstash/ingest/original/original_conpot.json", self.conf
        )
        self.assertIn(
            "/usr/share/logstash/ingest/benchmark/benchmark_results.json", self.conf
        )
        self.assertIn("/usr/share/logstash/data/.sincedb", self.conf)
        self.assertIn("/usr/share/logstash/data/.sincedb-original", self.conf)
        self.assertIn("/usr/share/logstash/data/.sincedb-aiconpot-native", self.conf)
        self.assertIn("/usr/share/logstash/data/.sincedb-benchmark", self.conf)
        self.assertEqual(
            self.conf.count("codec => json { ecs_compatibility => disabled }"), 5
        )

        # Filter assertions
        self.assertIn("filter {", self.conf)
        self.assertIn("date {", self.conf)
        self.assertIn('target => "@timestamp"', self.conf)
        self.assertIn('target => "[event][start]"', self.conf)
        self.assertIn("geoip {", self.conf)
        self.assertIn('target => "source"', self.conf)
        self.assertIn('default_database_type => "ASN"', self.conf)
        self.assertNotIn('fields => [ "asn", "as_org" ]', self.conf)
        self.assertIn('event.set("[error]", { "message" => error.to_s })', self.conf)
        self.assertIn("LogStash::Timestamp.new(Time.at(stamp.to_f).utc)", self.conf)
        self.assertIn('"[deployment][variant]" => "original"', self.conf)
        self.assertIn('"[deployment][variant]" => "ai"', self.conf)
        self.assertIn('event.set("[conpot][request_raw]"', self.conf)
        self.assertIn('"[event][dataset]" => "conpot.ai_native"', self.conf)
        self.assertIn('add_tag => [ "aiconpot", "aiconpot_native" ]', self.conf)

        # ECS & type coercion
        self.assertIn('rename => { "src_ip" => "[source][ip]" }', self.conf)
        self.assertIn('"[ai][latency_ms]" => "float"', self.conf)
        self.assertIn('"[ai][total_tokens]" => "integer"', self.conf)
        self.assertIn('"[plant_state][temperature]" => "float"', self.conf)
        self.assertIn('"[cache][age_ms]" => "float"', self.conf)
        self.assertIn('"[cache][refresh_triggered]" => "boolean"', self.conf)
        self.assertIn('"[benchmark][round]" => "integer"', self.conf)
        self.assertIn('"[benchmark][latency_p95_ms]" => "float"', self.conf)
        self.assertIn('"[benchmark][consistency_passed]" => "boolean"', self.conf)
        self.assertIn('"[benchmark][failure_rate]" => "float"', self.conf)
        self.assertIn('"[benchmark][synthetic]" => "boolean"', self.conf)
        self.assertIn('"[comparison][pair_complete]" => "boolean"', self.conf)
        self.assertIn(
            '"[comparison][latency_p95_overhead_percent]" => "float"', self.conf
        )
        self.assertIn('"[provenance][git_dirty]" => "boolean"', self.conf)

        # Sensitive field sanitization
        self.assertIn('remove_field => [ "OPENAI_API_KEY"', self.conf)

        # Output assertions
        self.assertIn("output {", self.conf)
        self.assertIn(
            'hosts => ["${ELASTICSEARCH_HOSTS:http://elasticsearch:9200}"]', self.conf
        )
        self.assertNotIn('index => "conpot-events-%{+YYYY.MM.dd}"', self.conf)
        self.assertIn("data_stream => true", self.conf)
        self.assertIn('data_stream_dataset => "conpot.security"', self.conf)
        self.assertIn('data_stream_dataset => "aiconpot.telemetry"', self.conf)
        self.assertIn('data_stream_dataset => "conpot.benchmark"', self.conf)
        self.assertIn('data_stream_dataset => "conpot.benchmark_samples"', self.conf)
        self.assertIn('ecs_compatibility => "v8"', self.conf)
        self.assertIn("manage_template => false", self.conf)

    def test_logstash_yml_settings(self):
        """Verify pipeline settings in logstash.yml."""
        self.assertIn("pipeline.workers: 2", self.yml)
        self.assertIn("pipeline.batch.size: 125", self.yml)


class TestKibanaDashboardsSavedObjects(unittest.TestCase):
    """Verifies Kibana dashboards and visualizations in conpot_dashboards.ndjson."""

    def setUp(self):
        self.ndjson_path = os.path.join(
            PROJECT_ROOT, "kibana", "dashboards", "conpot_dashboards.ndjson"
        )
        self.ndjson_paths = sorted(
            glob.glob(os.path.join(PROJECT_ROOT, "kibana", "dashboards", "*.ndjson"))
        )
        self.assertTrue(
            os.path.exists(self.ndjson_path), "conpot_dashboards.ndjson must exist"
        )
        self.assertEqual(
            {os.path.basename(path) for path in self.ndjson_paths},
            {
                "conpot_dashboards.ndjson",
                "unified_operations.ndjson",
                "comparative_benchmark.ndjson",
            },
        )

        self.objects = []
        for ndjson_path in self.ndjson_paths:
            with open(ndjson_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        self.objects.append(json.loads(line))

    def test_ndjson_valid_json_lines(self):
        """Verify all lines in ndjson are valid JSON objects."""
        self.assertGreater(
            len(self.objects), 5, "NDJSON must contain multiple saved objects"
        )

    def test_index_pattern_present(self):
        """Verify the data views used by the three retained dashboards."""
        index_patterns = {
            o.get("id"): o for o in self.objects if o.get("type") == "index-pattern"
        }
        self.assertEqual(
            set(index_patterns),
            {
                "conpot-events-view",
                "aiconpot-telemetry-view",
                "conpot-benchmarks-view",
            },
        )
        self.assertEqual(
            index_patterns["conpot-events-view"]["attributes"]["title"],
            "logs-conpot.security-*,conpot-events-*",
        )
        self.assertEqual(
            index_patterns["conpot-benchmarks-view"]["attributes"]["title"],
            "metrics-conpot.benchmark-*,conpot-benchmarks-*,-conpot-benchmarks-samples-*",
        )
        self.assertEqual(
            index_patterns["aiconpot-telemetry-view"]["attributes"]["title"],
            "metrics-aiconpot.telemetry-*,conpot-events-*",
        )
        self.assertEqual(
            index_patterns["conpot-events-view"]["attributes"]["timeFieldName"],
            "@timestamp",
        )

    def test_exactly_three_dashboards_are_present(self):
        """Verify the two SOC views and the comparative Benchmark dashboard."""
        dashboards = {
            o.get("id"): o for o in self.objects if o.get("type") == "dashboard"
        }
        self.assertEqual(
            set(dashboards),
            {
                "conpot-dashboard-original-soc",
                "conpot-dashboard-aiconpot-soc",
                "conpot-dashboard-comparative-benchmark",
            },
        )
        expected = {
            "conpot-dashboard-original-soc": ("Original Conpot - SOC Operations", 12),
            "conpot-dashboard-aiconpot-soc": ("AiConpot - SOC Operations", 18),
            "conpot-dashboard-comparative-benchmark": (
                "Original Conpot vs AiConpot - Benchmark",
                15,
            ),
        }
        for object_id, (title, panel_count) in expected.items():
            dashboard_object = dashboards[object_id]
            self.assertEqual(dashboard_object["attributes"]["title"], title)
            self.assertTrue(dashboard_object["attributes"]["timeRestore"])
            is_benchmark = object_id.endswith("comparative-benchmark")
            self.assertEqual(
                dashboard_object["attributes"]["timeFrom"],
                "now-7d" if is_benchmark else "now-24h",
            )
            self.assertEqual(
                dashboard_object["attributes"]["refreshInterval"]["pause"], is_benchmark
            )
            self.assertEqual(dashboard_object["attributes"]["timeTo"], "now")
            self.assertEqual(
                len(json.loads(dashboard_object["attributes"]["panelsJSON"])),
                panel_count,
            )

    def test_ai_dashboard_combines_security_plant_and_ai_evidence(self):
        """Keep one concise AiConpot SOC with its operational investigation flow."""
        by_id = {o["id"]: o for o in self.objects}
        dashboard_object = next(
            item
            for item in self.objects
            if item.get("id") == "conpot-dashboard-aiconpot-soc"
        )
        panel_ids = {ref["id"] for ref in dashboard_object["references"]}
        expected = {
            "ai-recent-activity",
            "ai-total-events",
            "ai-unique-attackers",
            "ai-observed-sessions",
            "ai-accepted-writes",
            "ai-invalid-requests",
            "ai-ai-errors",
            "ai-recorded-boiler-state",
            "ai-plant-history-writes",
            "ai-control-changes",
            "ai-event-timeline",
            "ai-threat-map",
            "ai-top-attackers",
            "ai-targeted-services",
            "ai-ics-targets",
            "ai-session-recaps",
            "ai-cache-health",
            "ai-investigation-stream",
        }
        self.assertEqual(panel_ids, expected)
        self.assertFalse(
            any(item["id"].startswith("ai-v2-") for item in self.objects)
        )
        self.assertNotIn("aiconpot-v2-events-view", by_id)
        self.assertNotIn("aiconpot-v2-telemetry-view", by_id)
        self.assertNotIn("conpot-dashboard-aiconpot-soc-v2", by_id)
        self.assertFalse(
            panel_ids
            & {
                "ai-alarm-events",
                "ai-physics-violations",
                "ai-hacker-actions",
                "ai-modbus-functions",
                "ai-register-targets",
                "ai-s7-targets",
                "ai-plant-state",
            }
        )
        ai_attackers = by_id["ai-top-attackers"]
        ai_state = json.loads(ai_attackers["attributes"]["visState"])
        ai_bucket_fields = [
            agg["params"]["field"]
            for agg in ai_state["aggs"]
            if agg["schema"] == "bucket"
        ]
        self.assertIn("source.as.organization.name", ai_bucket_fields)
        self.assertIn("source.as.number", ai_bucket_fields)

    def test_unified_ai_dashboard_keeps_plant_and_control_context_readable(self):
        """Plant state, writes, targets, and AI recaps remain inspectable together."""
        by_id = {o["id"]: o for o in self.objects}
        live_state = json.loads(
            by_id["ai-recorded-boiler-state"]["attributes"]["visState"]
        )
        live_spec = json.loads(live_state["params"]["spec"])
        live_body = live_spec["data"][0]["url"]["body"]
        self.assertEqual(live_body["size"], 1)
        self.assertIn(
            {"term": {"event_type": "plant_observation"}},
            live_body["query"]["bool"]["filter"],
        )
        self.assertIn(
            {"range": {"@timestamp": {"gte": "now-10m", "lte": "now"}}},
            live_body["query"]["bool"]["filter"],
        )
        self.assertIn("SIMULATED BOILER", json.dumps(live_spec))

        process_state = json.loads(
            by_id["ai-plant-history-writes"]["attributes"]["visState"]
        )
        process_spec = json.loads(process_state["params"]["spec"])
        self.assertEqual(process_state["type"], "vega")
        process_text = json.dumps(process_spec).lower()
        self.assertIn("recorded write", process_text)
        self.assertIn("hacker_action", process_text)
        self.assertIn("plant_observation", process_text)
        self.assertIn("%timefilter%", process_text)
        self.assertNotIn("now-60m", process_text)

        control_columns = by_id["ai-control-changes"]["attributes"]["columns"]
        self.assertEqual(
            control_columns,
            [
                "@timestamp",
                "source.ip",
                "network.protocol",
                "soc.target",
                "soc.change",
                "soc.result",
                "session.id",
            ],
        )

        recaps = by_id["ai-session-recaps"]
        self.assertEqual(recaps["type"], "search")
        self.assertIn("session.id", recaps["attributes"]["columns"])

        services = json.loads(by_id["ai-targeted-services"]["attributes"]["visState"])
        self.assertEqual(services["type"], "table")
        service_fields = [
            agg["params"]["field"]
            for agg in services["aggs"]
            if agg["schema"] == "bucket"
        ]
        self.assertIn("network.protocol", service_fields)
        self.assertIn("destination.port", service_fields)

        targets = json.loads(by_id["ai-ics-targets"]["attributes"]["visState"])
        self.assertEqual(targets["type"], "table")
        target_fields = [
            agg["params"]["field"]
            for agg in targets["aggs"]
            if agg["schema"] == "bucket"
        ]
        self.assertIn("soc.target", target_fields)
        self.assertIn("network.protocol", target_fields)
        self.assertIn("soc.operation", target_fields)

    def test_dashboard_layouts_have_no_overlapping_panels(self):
        """Repacking a dashboard must preserve valid, non-overlapping grid cells."""
        for item in self.objects:
            if item.get("type") != "dashboard":
                continue
            occupied = set()
            for panel in json.loads(item["attributes"]["panelsJSON"]):
                grid = panel["gridData"]
                self.assertGreater(grid["w"], 0)
                self.assertGreater(grid["h"], 0)
                self.assertGreaterEqual(grid["x"], 0)
                self.assertGreaterEqual(grid["y"], 0)
                self.assertLessEqual(grid["x"] + grid["w"], 48)
                cells = {
                    (x, y)
                    for x in range(grid["x"], grid["x"] + grid["w"])
                    for y in range(grid["y"], grid["y"] + grid["h"])
                }
                self.assertFalse(occupied.intersection(cells), item["id"])
                occupied.update(cells)

    def test_original_uses_native_evidence_and_keeps_geo_asn(self):
        by_id = {o["id"]: o for o in self.objects}
        panels = {r["id"] for r in by_id["conpot-dashboard-original-soc"]["references"]}
        removed = {
            "orig-total-events",
            "orig-event-types",
            "orig-request-outcomes",
            "orig-failed-events",
            "orig-session-summary",
            "orig-source-summary",
            "orig-top-asns",
            "orig-navigation",
        }
        self.assertFalse(panels & removed)
        self.assertFalse(removed.intersection(by_id))
        self.assertTrue(
            {
                "orig-top-attackers",
                "orig-threat-map",
                "orig-recent-activity",
                "orig-connection-lifecycle",
            }.issubset(panels)
        )
        orig_attackers = by_id["orig-top-attackers"]
        orig_state = json.loads(orig_attackers["attributes"]["visState"])
        orig_bucket_fields = [
            agg["params"]["field"]
            for agg in orig_state["aggs"]
            if agg["schema"] == "bucket"
        ]
        self.assertIn("source.as.organization.name", orig_bucket_fields)
        self.assertIn("source.as.number", orig_bucket_fields)
        columns = by_id["orig-investigation-stream"]["attributes"]["columns"]
        self.assertEqual(len(columns), 7)
        self.assertNotIn("event.outcome", columns)
        self.assertIn("event_type", columns)

        timeline = by_id["orig-event-timeline"]
        self.assertEqual(timeline["attributes"]["title"], "Protocol Requests Over Time")
        state = json.loads(timeline["attributes"]["visState"])
        self.assertEqual(state["type"], "line")
        self.assertEqual(state["aggs"][1]["params"]["interval"], "auto")
        self.assertEqual(state["aggs"][1]["params"]["min_doc_count"], 0)
        self.assertEqual(state["aggs"][2]["params"]["field"], "network.protocol")
        self.assertEqual(state["params"]["seriesParams"][0]["mode"], "normal")
        self.assertEqual(state["params"]["categoryAxes"][0]["title"]["text"], "Time")
        self.assertEqual(
            state["params"]["valueAxes"][0]["title"]["text"], "Request count"
        )
        original_query = json.loads(
            timeline["attributes"]["kibanaSavedObjectMeta"]["searchSourceJSON"]
        )["query"]["query"]
        self.assertIn("event_type: protocol_interaction", original_query)

        ai_timeline = by_id["ai-event-timeline"]
        self.assertEqual(
            ai_timeline["attributes"]["title"], "Protocol Requests Over Time"
        )
        ai_state = json.loads(ai_timeline["attributes"]["visState"])
        self.assertEqual(ai_state["type"], "line")
        self.assertEqual(ai_state["aggs"][1]["params"]["interval"], "auto")
        self.assertEqual(ai_state["aggs"][2]["params"]["field"], "network.protocol")

    def test_investigation_has_display_helpers_not_diagnostic_clutter(self):
        by_id = {o["id"]: o for o in self.objects}
        columns = by_id["ai-investigation-stream"]["attributes"]["columns"]
        self.assertEqual(len(columns), 7)
        self.assertIn("soc.change", columns)
        self.assertNotIn("session.id", columns)
        runtime = json.loads(
            by_id["conpot-events-view"]["attributes"]["runtimeFieldMap"]
        )
        self.assertTrue(
            {
                "soc.operation",
                "soc.connection_state",
                "soc.target",
                "soc.change",
                "soc.result",
                "outcome",
            }.issubset(runtime)
        )
        self.assertEqual(runtime["outcome"]["type"], "keyword")
        self.assertIn("params._source.outcome", runtime["outcome"]["script"]["source"])
        self.assertIn("code == 5", runtime["soc.target"]["script"]["source"])
        self.assertIn("s.event.action", runtime["soc.operation"]["script"]["source"])
        self.assertIn("Service port", runtime["soc.target"]["script"]["source"])
        self.assertIn("Native request", runtime["soc.change"]["script"]["source"])
        self.assertIn("Response recorded", runtime["soc.result"]["script"]["source"])
        self.assertIn("Outcome not recorded", runtime["soc.result"]["script"]["source"])
        self.assertIn(
            "CONNECTION_CLOSED", runtime["soc.connection_state"]["script"]["source"]
        )
        self.assertIn(
            "CONNECTION_FAILED", runtime["soc.connection_state"]["script"]["source"]
        )
        for field in runtime.values():
            self.assertEqual(field["type"], "keyword")

    def test_activity_strips_are_fixed_window_live_only_not_rules(self):
        from kibana.soc_views import activity_spec

        for variant in ("ai", "original"):
            spec = activity_spec(variant)
            body = spec["data"][0]["url"]["body"]
            self.assertEqual(
                body["query"]["bool"]["filter"],
                [{"term": {"deployment.variant": variant}}],
            )
            self.assertIn(
                {"wildcard": {"_index": "*mock*"}}, body["query"]["bool"]["must_not"]
            )
            for condition in body["aggs"]["signals"]["filters"]["filters"]:
                self.assertIn(
                    {"range": {"@timestamp": {"gte": "now-5m", "lte": "now"}}},
                    condition["bool"]["filter"],
                )
            self.assertIn("last_received", body["aggs"])
            self.assertIn("last_plant_observation", body["aggs"])
            if variant == "ai":
                self.assertIn("Plant telemetry: FRESH", json.dumps(spec))
                self.assertIn("Alarm-active samples", json.dumps(spec))
        rules_path = os.path.join(
            PROJECT_ROOT, "kibana", "detection_rules", "aiconpot_rules.json"
        )
        with open(rules_path, encoding="utf-8") as handle:
            self.assertTrue(all(not rule["enabled"] for rule in json.load(handle)))

    def test_serial_invalid_unit_requests_are_structured(self):
        from conpot.protocols.modbus import slave_db

        databank = slave_db.SlaveBase(None)
        context = {
            "session_id": "serial-invalid-unit",
            "src_ip": "192.0.2.10",
            "src_port": 40000,
            "dst_ip": "192.0.2.20",
            "dst_port": 5020,
        }
        for unit_id in (5, 248):
            query = MagicMock()
            query.parse_request.return_value = (unit_id, b"\x04\x00\x00\x00\x01")
            query.build_response.side_effect = lambda response: response
            with (
                self.subTest(unit_id=unit_id),
                patch.object(slave_db, "log_ics_request") as structured_log,
            ):
                response, _ = databank.handle_request(
                    query, b"request", "serial", context
                )
                self.assertIsNotNone(response)
                structured_log.assert_called_once()
                fields = structured_log.call_args.kwargs
                self.assertEqual(fields["unit_id"], unit_id)
                self.assertEqual(fields["request_type"], "ERROR")
                self.assertTrue(fields["extra"]["is_error"])
                self.assertFalse(fields["extra"]["address_valid"])

    def test_visualizations_and_searches_integrity(self):
        """Every dashboard panel and saved-object data view reference resolves."""
        vis_ids = {
            o.get("id")
            for o in self.objects
            if o.get("type") in ("visualization", "search")
        }
        data_view_ids = {
            o.get("id") for o in self.objects if o.get("type") == "index-pattern"
        }
        for item in self.objects:
            if item.get("type") == "dashboard":
                for reference in item.get("references", []):
                    self.assertIn(reference["id"], vis_ids)
            elif item.get("type") in ("visualization", "search"):
                self.assertEqual(len(item.get("references", [])), 1)
                self.assertIn(item["references"][0]["id"], data_view_ids)

    def test_dashboard_queries_keep_soc_variants_separate(self):
        original_objects = []
        ai_objects = []
        for path in self.ndjson_paths:
            with open(path, "r", encoding="utf-8") as handle:
                content = handle.read()
            if path.endswith("conpot_dashboards.ndjson"):
                original_objects.append(content)
            elif path.endswith("unified_operations.ndjson"):
                ai_objects.append(content)
        self.assertIn("deployment.variant: original", original_objects[0])
        self.assertIn("orig-connection-lifecycle", original_objects[0])
        self.assertIn("Connection Events", original_objects[0])
        self.assertIn("soc.connection_state", original_objects[0])
        self.assertNotIn(
            "deployment.variant: original and event.action: *", original_objects[0]
        )
        self.assertNotIn("benchmark_result", original_objects[0])
        self.assertNotIn("original-benchmark-p95", original_objects[0])
        self.assertIn("deployment.variant: ai", ai_objects[0])
        self.assertIn("aiconpot_native", ai_objects[0])
        self.assertIn("conpot.request_raw", ai_objects[0])
        self.assertIn("ICS_TAMPER_ATTACK", ai_objects[0])
        self.assertIn("ICS_WRITE_ATTACK", ai_objects[0])
        for object_id in (
            "ai-accepted-writes",
            "ai-recorded-boiler-state",
            "ai-plant-history-writes",
            "ai-control-changes",
            "ai-targeted-services",
            "ai-ics-targets",
            "ai-session-recaps",
            "ai-cache-health",
        ):
            self.assertIn(object_id, ai_objects[0])
        self.assertNotIn("ai-v2-", ai_objects[0])

    def test_benchmark_evidence_defaults_and_aggregation_meaning(self):
        by_id = {o["id"]: o for o in self.objects}
        dashboard = by_id["conpot-dashboard-comparative-benchmark"]["attributes"]
        query = json.loads(dashboard["kibanaSavedObjectMeta"]["searchSourceJSON"])[
            "query"
        ]["query"]
        self.assertEqual(query, "benchmark.synthetic: false")
        for object_id, field in {
            "bench-request-count": "benchmark.request_count",
            "bench-trial-count": None,
            "bench-total-failures": "benchmark.error_count",
            "bench-demo-count": None,
        }.items():
            obj = by_id[object_id]
            state = json.loads(obj["attributes"]["visState"])
            self.assertEqual(state["type"], "vega")
            spec = json.loads(state["params"]["spec"])
            body = spec["data"][0]["url"]["body"]
            unique = body["aggs"]["unique_trials"]
            self.assertEqual(unique["terms"]["field"], "event.id")
            self.assertIn("summary", {data["name"] for data in spec["data"]})
            if field:
                self.assertEqual(unique["aggs"]["value"]["max"]["field"], field)
            self.assertIn("event ID", obj["attributes"]["description"])
        quality = json.loads(by_id["bench-quality-status"]["attributes"]["visState"])
        self.assertEqual(quality["aggs"][0]["type"], "cardinality")
        self.assertEqual(quality["aggs"][0]["params"]["field"], "event.id")
        self.assertIn(
            "event.id", by_id["bench-results-stream"]["attributes"]["columns"]
        )
        self.assertIn(
            "event.id", by_id["bench-provenance-stream"]["attributes"]["columns"]
        )
        for suffix in ("p50", "p95", "throughput", "success", "cpu", "memory"):
            obj = by_id[f"bench-{suffix}-compare"]
            state = json.loads(obj["attributes"]["visState"])
            self.assertEqual(state["type"], "vega")
            self.assertEqual(state["aggs"], [])
            spec = json.loads(state["params"]["spec"])
            body = spec["data"][0]["url"]["body"]
            variants = body["aggs"]["conditions"]["aggs"]["variants"]
            unique = variants["aggs"]["unique_trials"]
            self.assertEqual(unique["terms"]["field"], "event.id")
            self.assertEqual(
                variants["aggs"]["mean"]["avg_bucket"]["buckets_path"],
                "unique_trials>value",
            )
            self.assertIn("unique per-trial", obj["attributes"]["description"])
            if suffix in {"cpu", "memory"}:
                self.assertIn(
                    {"range": {"benchmark.resource_sample_count": {"gt": 0}}},
                    body["query"]["bool"]["filter"],
                )
            else:
                self.assertNotIn(
                    {"range": {"benchmark.resource_sample_count": {"gt": 0}}},
                    body["query"]["bool"]["filter"],
                )
        self.assertIn(
            "not timed", by_id["bench-research-coverage"]["attributes"]["description"]
        )
        for name in ("original", "ai"):
            self.assertNotIn(f"{name}-benchmark-p95", by_id)

    def test_accepted_writes_exclude_related_action_records(self):
        obj = next(o for o in self.objects if o["id"] == "ai-accepted-writes")
        query = json.loads(
            obj["attributes"]["kibanaSavedObjectMeta"]["searchSourceJSON"]
        )["query"]["query"]
        self.assertIn("event_type: ics_request and ics.write_accepted: true", query)
        self.assertNotIn("hacker_action", query)

    def test_only_relevant_runtime_helpers_on_benchmark_and_telemetry(self):
        by_id = {o["id"]: o for o in self.objects}
        telemetry_helpers = {
            "soc.evidence",
            "outcome",
            "cache.result",
            "soc.cache_state",
            "soc.provider_state",
        }
        for view, expected in {
            "conpot-benchmarks-view": {"soc.evidence", "benchmark.condition"},
            "aiconpot-telemetry-view": telemetry_helpers,
        }.items():
            fields = json.loads(by_id[view]["attributes"]["runtimeFieldMap"])
            self.assertEqual(set(fields), expected)

    def test_soc_refinements_preserve_request_and_process_meaning(self):
        by_id = {o["id"]: o for o in self.objects}
        request_clause = "event_type: protocol_interaction or conpot.request_raw: *"
        for object_id in (
            "orig-threat-map",
            "orig-protocol-distribution",
            "orig-top-attackers",
            "orig-destination-ports",
        ):
            source = json.loads(
                by_id[object_id]["attributes"]["kibanaSavedObjectMeta"][
                    "searchSourceJSON"
                ]
            )
            self.assertIn(request_clause, source["query"]["query"])

        plant = json.loads(
            json.loads(
                by_id["ai-plant-history-writes"]["attributes"]["visState"]
            )["params"]["spec"]
        )
        serialized_plant_spec = json.dumps(plant).lower()
        self.assertNotIn("%dashboard_context", serialized_plant_spec)
        self.assertNotIn("now-60m", serialized_plant_spec)
        self.assertIn("deployment", serialized_plant_spec)
        self.assertIn("plant_observation", serialized_plant_spec)
        self.assertIn("hacker_action", serialized_plant_spec)
        self.assertIn("%timefilter%", serialized_plant_spec)
        self.assertIn("recorded write", serialized_plant_spec)

        cache = json.loads(by_id["ai-cache-health"]["attributes"]["visState"])
        self.assertEqual(cache["aggs"][1]["params"]["field"], "soc.cache_state")
        self.assertEqual(cache["aggs"][2]["params"]["field"], "soc.provider_state")

        targets = json.loads(by_id["ai-ics-targets"]["attributes"]["visState"])
        self.assertEqual(targets["type"], "table")
        self.assertEqual(targets["aggs"][1]["params"]["field"], "soc.target")

        investigation_query = json.loads(
            by_id["ai-investigation-stream"]["attributes"]["kibanaSavedObjectMeta"][
                "searchSourceJSON"
            ]
        )["query"]["query"]
        self.assertIn("tags: aiconpot_native", investigation_query)

    def test_legacy_cleanup_ids_do_not_overlap_current_bundle(self):
        current = {(item["type"], item["id"]) for item in self.objects}
        self.assertEqual(len(LEGACY_SAVED_OBJECTS), 24)
        self.assertFalse(current.intersection(OBSOLETE_SAVED_OBJECTS))
        self.assertTrue(
            {
                ("dashboard", "conpot-dashboard-aiconpot-soc-v2"),
                ("visualization", "ai-v2-live-boiler-process"),
                ("index-pattern", "aiconpot-v2-events-view"),
                ("index-pattern", "aiconpot-v2-telemetry-view"),
            }.issubset(OBSOLETE_SAVED_OBJECTS)
        )


class TestKibanaImportScript(unittest.TestCase):
    """Verifies kibana/import_dashboards.py functionality and error handling."""

    @patch("urllib.request.urlopen")
    def test_dark_theme_changes_only_the_requested_setting(self, mock_urlopen):
        mock_urlopen.return_value.__enter__.return_value.read.return_value = b"{}"
        configure_dark_mode("http://localhost:5601")
        request = mock_urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            json.loads(request.data), {"changes": {"theme:darkMode": True}}
        )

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
            PROJECT_ROOT, "kibana", "dashboards", "conpot_dashboards.ndjson"
        )
        res = import_saved_objects("http://localhost:5601", ndjson_path)
        self.assertTrue(res.get("success"))
        self.assertEqual(res.get("successCount"), 17)

    @patch("urllib.request.urlopen")
    def test_cleanup_legacy_saved_objects_deletes_only_explicit_ids(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = b"{}"
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        deleted = cleanup_legacy_saved_objects("http://localhost:5601")

        self.assertEqual(deleted, len(OBSOLETE_SAVED_OBJECTS))
        self.assertEqual(mock_urlopen.call_count, len(OBSOLETE_SAVED_OBJECTS))
        for call in mock_urlopen.call_args_list:
            request = call.args[0]
            self.assertEqual(request.get_method(), "DELETE")


class TestEventSchemaAlignmentWithTemplate(unittest.TestCase):
    """Verifies that unified logger emitted events align with the Elasticsearch template."""

    def setUp(self):
        from conpot.core.unified_logger import (
            log_ics_request,
            log_hacker_action,
            log_plant_state_change,
            log_ai_telemetry,
            log_cache_telemetry,
            get_plant_state_snapshot,
            unified_logger,
        )

        self.log_ics_request = log_ics_request
        self.log_hacker_action = log_hacker_action
        self.log_plant_state_change = log_plant_state_change
        self.log_ai_telemetry = log_ai_telemetry
        self.log_cache_telemetry = log_cache_telemetry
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
        event = self.log_ics_request(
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
        self.assertIsNotNone(event)
        self.assertIn("@timestamp", event)
        self.assertIn("session_id", event)
        self.assertEqual(event["event_type"], "ics_request")
        self.assertIn("ics", event)
        self.assertEqual(event["ics"]["function_code"], 5)
        self.assertEqual(event["network"]["protocol"], "modbus")

    def test_s7_event_schema_alignment(self):
        """Verify S7comm read process image event keys align with template properties."""
        event = self.log_ics_request(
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
        self.assertIsNotNone(event)
        self.assertEqual(event["ics"]["s7_db"], 1)
        self.assertEqual(event["network"]["protocol"], "s7comm")

    def test_ai_telemetry_schema_alignment(self):
        """Verify AI inference telemetry event keys align with template properties."""
        event = self.log_ai_telemetry(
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
        self.assertIsNotNone(event)
        self.assertIn("ai", event)
        self.assertEqual(event["ai"]["model"], "gpt-4o-mini")
        self.assertEqual(event["ai"]["latency_ms"], 750.2)
        self.assertEqual(event["ai"]["total_tokens"], 180)
        self.assertEqual(
            event["ai"]["engineer_comment"], "Cooling pump engaged. Temp decreasing."
        )

    def test_cache_telemetry_schema_alignment(self):
        """Verify cache hit/miss telemetry aligns with template properties."""
        event = self.log_cache_telemetry(
            session_id="test-session-cache-1",
            src_ip="203.0.113.50",
            src_port=49152,
            dst_ip="172.20.0.5",
            dst_port=5020,
            protocol="modbus",
            outcome="miss",
            age_ms=17250.0,
            cooldown_ms=15000.0,
            refresh_triggered=True,
            ai_available=True,
            ai_in_flight=True,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["event_type"], "cache_telemetry")
        self.assertEqual(event["cache"]["outcome"], "miss")
        self.assertEqual(event["cache"]["age_ms"], 17250.0)
        self.assertTrue(event["cache"]["refresh_triggered"])


if __name__ == "__main__":
    unittest.main()
