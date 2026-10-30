"""Execute the pipeline's AI delta Ruby filter without an Elasticsearch server.

Uses system Ruby, or an optional ELK_TEST_RUBY_COMMAND JSON argument list.
The override can run the bundled JRuby through a read-only Docker exec.
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parent
RUBY_OVERRIDE = os.environ.get("ELK_TEST_RUBY_COMMAND")
RUBY_COMMAND = (
    json.loads(RUBY_OVERRIDE)
    if RUBY_OVERRIDE
    else ([shutil.which("ruby")] if shutil.which("ruby") else None)
)

# Only the Event field-access API is replaced. The normalization code itself is
# read from the production Logstash pipeline and evaluated by a Ruby interpreter.
RUBY_HARNESS = r"""
class FakeEvent
  attr_reader :data

  def initialize(data)
    @data = data
  end

  def keys(path)
    parts = path.scan(/\[([^\]]+)\]/).flatten
    parts.empty? ? [path] : parts
  end

  def get(path)
    keys(path).reduce(@data) { |value, key| value.is_a?(Hash) ? value[key] : nil }
  end

  def set(path, value)
    parts = keys(path)
    leaf = parts.pop
    parent = parts.reduce(@data) { |object, key| object[key] ||= {} }
    parent[leaf] = value
  end

  def remove(path)
    parts = keys(path)
    leaf = parts.pop
    parent = parts.reduce(@data) { |object, key| object.is_a?(Hash) ? object[key] : nil }
    parent.delete(leaf) if parent.is_a?(Hash)
  end
end

payload = JSON.parse(STDIN.read)
event = FakeEvent.new(payload.fetch("event"))
eval(payload.fetch("code"), binding, "logstash.conf:ai_delta_filter")
STDOUT.write(JSON.generate(event.data))
"""


@unittest.skipUnless(RUBY_COMMAND, "Ruby unavailable; set ELK_TEST_RUBY_COMMAND")
class TestAiDeltaNormalization(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pipeline = (ROOT / "logstash" / "pipeline" / "logstash.conf").read_text(
            encoding="utf-8"
        )
        ruby_blocks = re.findall(r"\bruby\s*\{\s*code\s*=>\s*'([^']*)'\s*\}", pipeline)
        matching = [code for code in ruby_blocks if "[ai][jitter_delta]" in code]
        if len(matching) != 1:
            raise AssertionError(
                f"Expected one AI delta normalization Ruby filter, found {len(matching)}"
            )
        cls.filter_code = matching[0]

    def normalize(self, event):
        result = subprocess.run(
            [*RUBY_COMMAND, "-rjson", "-e", RUBY_HARNESS],
            input=json.dumps({"code": self.filter_code, "event": event}),
            text=True,
            capture_output=True,
            timeout=60,
            cwd=ROOT,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_sensor_dictionary_becomes_mapped_numeric_fields_including_zero(self):
        event = {
            "event_type": "ai_telemetry",
            "outcome": "success",
            "ai": {
                "model": "s7-honeypot-v2",
                "jitter_delta": {"30001": -0.2, "30002": -0.04, "30003": 0.0},
                "engineer_comment": "Process remains stable.",
            },
        }
        expected = {
            "event_type": "ai_telemetry",
            "outcome": "success",
            "ai": {
                "model": "s7-honeypot-v2",
                "temperature_delta": -0.2,
                "pressure_delta": -0.04,
                "water_level_delta": 0.0,
                "engineer_comment": "Process remains stable.",
            },
        }
        self.assertEqual(self.normalize(event), expected)

    def test_partial_dictionary_preserves_zero_and_does_not_invent_missing_values(self):
        event = {"ai": {"jitter_delta": {"30001": 0, "30002": None}}}
        self.assertEqual(self.normalize(event), {"ai": {"temperature_delta": 0}})

    def test_legacy_scalar_remains_compatible_with_existing_float_mapping(self):
        event = {"ai": {"model": "fixture-model", "jitter_delta": 0.15}}
        self.assertEqual(self.normalize(event), event)

    def test_missing_delta_preserves_other_ai_fields(self):
        event = {"ai": {"status": "error", "error_message": "Server unavailable"}}
        self.assertEqual(self.normalize(event), event)

    def test_null_delta_remains_null(self):
        event = {"ai": {"jitter_delta": None, "status": "error"}}
        self.assertEqual(self.normalize(event), event)

    def test_non_ai_event_does_not_acquire_an_ai_object(self):
        event = {"event_type": "cache_telemetry", "cache": {"result": "hit"}}
        self.assertEqual(self.normalize(event), event)


if __name__ == "__main__":
    unittest.main()
