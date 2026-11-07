"""Immutable candidate HAIEnd profile, not an approved runtime plant map.

Instrument ranges come from printed pages 21-23 (PDF pages 22-24) of the
pinned technical manual. They describe instrumentation, not observed training
support, causal sufficiency, or physical safety. Dataset readiness must assign
supported/fixed/unresolved statuses separately; no field is qualified here.
"""

from dataclasses import asdict, dataclass
from types import MappingProxyType
from typing import Optional

MANIFEST_VERSION = "hai-p1-candidate-v1"
DATASET_REPOSITORY = "icsdataset/hai"
DATASET_COMMIT = "2a814cebc9a66b06c9e5cd545e2d72e65d383737"
DATASET_VERSION = "23.05"
CANONICAL_DIRECTORY = "haiend-23.05"
CROSSCHECK_DIRECTORY = "hai-23.05"
MANUAL_URL = (
    "https://github.com/icsdataset/hai/blob/" + DATASET_COMMIT
    + "/hai_dataset_technical_details.pdf"
)
HISTORY_SECONDS = 180
HISTORY_SAMPLE_SECONDS = 10
FORECAST_OFFSETS_SECONDS = (2, 10, 30, 60, 120, 180)
RECORDING_SPLITS = MappingProxyType({"fitting": (1, 2), "development": (3,), "final": (4,)})
MODBUS_UNIT = 1
S7_MEASUREMENT_DB = 10
S7_MEASUREMENT_DB_BYTES = 80
S7_COMMAND_DB = 11
S7_COMMAND_DB_BYTES = 40
READINESS_STATUSES = (
    "supported_command",
    "generated_measurement_or_feedback",
    "fixed_operating_condition",
    "unresolved",
)


@dataclass(frozen=True)
class Field:
    """A source field and proposed address; source rows still need validation."""

    tag: str
    role: str
    value_type: str
    unit: str
    precision: Optional[float]
    minimum: Optional[float]
    maximum: Optional[float]
    description: str
    manual_page: int
    modbus_kind: Optional[str] = None
    modbus_reference: Optional[int] = None
    modbus_offset: Optional[int] = None
    modbus_count: int = 0
    s7_db: Optional[int] = None
    s7_byte: Optional[int] = None
    s7_bit: Optional[int] = None
    bounds_status: str = "documented_instrument_range"
    readiness_status: str = "unassessed"

    @property
    def is_command(self):
        return self.role in ("analog_command", "boolean_command")

    def to_dict(self):
        return asdict(self)


def _numeric_state(index, tag, unit, precision, limits, description, page):
    return Field(
        tag, "numeric_state", "float", unit, precision, *limits, description, page,
        modbus_kind="input_register", modbus_reference=31001 + 2 * index,
        modbus_offset=1000 + 2 * index, modbus_count=2,
        s7_db=S7_MEASUREMENT_DB, s7_byte=4 * index,
    )


_STATE_SPECIFICATIONS = (
    ("DM-TIT01", "degC", 0.01, (-50, 150), "Heat-exchanger outlet temperature", 23),
    ("DM-PIT01", "bar", 0.001, (0, 10), "Heat-exchanger outlet pressure", 22),
    ("DM-LIT01", "mm", 0.1, (0, 720), "Return water tank level", 22),
    ("DM-TIT02", "degC", 0.01, (-50, 150), "Heating water tank temperature", 23),
    ("DM-TWIT-03", "degC", 0.01, (-50, 150), "Main water tank temperature", 23),
    ("DM-TWIT-04", "degC", 0.01, (-50, 150), "Return water tank temperature", 23),
    ("DM-TWIT-05", "degC", 0.01, (-50, 150), "Buffer water tank temperature", 23),
    ("DM-PIT02", "bar", 0.001, (0, 10), "Heating pump water supply pressure", 22),
    ("DM-PWIT-03", "bar", 0.001, (0, 10), "Heating water tank pressure", 22),
    ("DM-FT01Z", "L/h", 0.1, (0, 3190), "Converted return water tank inflow", 21),
    ("DM-FT02Z", "L/h", 0.1, (0, 3190), "Converted heating water tank outflow", 21),
    ("DM-FT03Z", "L/h", 0.1, (0, 3190), "Converted return water tank outflow", 21),
    ("DM-FCV01-Z", "%", 0.01, (0, 100), "FCV01 actual valve position", 21),
    ("DM-FCV02-Z", "%", 0.01, (0, 100), "FCV02 actual valve position", 21),
    ("DM-FCV03-Z", "%", 0.01, (0, 100), "FCV03 actual valve position", 21),
    ("DM-LCV01-Z", "%", 0.01, (0, 100), "LCV01 actual valve position", 21),
    ("DM-PCV01-Z", "%", 0.01, (0, 100), "PCV01 actual valve position", 22),
    ("DM-PCV02-Z", "%", 0.01, (0, 100), "PCV02 actual valve position", 22),
)
NUMERIC_STATES = tuple(_numeric_state(i, *spec) for i, spec in enumerate(_STATE_SPECIFICATIONS))

BOOLEAN_FEEDBACK = tuple(
    Field(
        tag, "boolean_feedback", "bool", "Boolean", 1.0, 0, 1,
        description, 22, modbus_kind="discrete_input", modbus_reference=11001 + i,
        modbus_offset=1000 + i, modbus_count=1, s7_db=S7_MEASUREMENT_DB,
        s7_byte=72, s7_bit=i,
    )
    for i, (tag, description) in enumerate((
        ("DM-PP01A-R", "Main water pump A running feedback"),
        ("DM-PP01B-R", "Main water pump B running feedback"),
        ("DM-PP02-R", "Heating water pump running feedback"),
    ))
)

_ANALOG_COMMAND_SPECIFICATIONS = (
    ("DM-FCV01-D", "%", "FCV01 position command", 21),
    ("DM-FCV02-D", "%", "FCV02 position command", 21),
    ("DM-FCV03-D", "%", "FCV03 position command", 21),
    ("DM-LCV01-D", "%", "LCV01 position command", 21),
    ("DM-PCV01-D", "%", "PCV01 position command", 22),
    ("DM-PCV02-D", "%", "PCV02 position command", 22),
    ("DM-PP04-AO", "Hz", "Cooling water pump speed command", 22),
)
ANALOG_COMMANDS = tuple(
    Field(
        tag, "analog_command", "float", unit, 0.01, 0, 100,
        description, page, modbus_kind="holding_register", modbus_reference=41001 + 2 * i,
        modbus_offset=1000 + 2 * i, modbus_count=2, s7_db=S7_COMMAND_DB,
        s7_byte=4 * i,
    )
    for i, (tag, unit, description, page) in enumerate(_ANALOG_COMMAND_SPECIFICATIONS)
)

_BOOLEAN_COMMAND_SPECIFICATIONS = (
    ("DM-PP01A-D", "Main water pump A start command", 22),
    ("DM-PP01B-D", "Main water pump B start command", 22),
    ("DM-PP02-D", "Heating water pump start command", 22),
    ("DM-PP04-D", "Cooling water pump start command", 22),
    ("DM-HT01-D", "Heater start command", 21),
    ("DM-SOL01-D", "Main water tank supply valve command", 22),
    ("DM-SOL02-D", "Return water tank supply valve command", 23),
    ("DM-SOL03-D", "Main water tank drain valve command", 23),
    ("DM-SOL04-D", "Return water tank drain valve command", 23),
)
BOOLEAN_COMMANDS = tuple(
    Field(
        tag, "boolean_command", "bool", "Boolean", 1.0, 0, 1,
        description, page, modbus_kind="coil", modbus_reference=1001 + i,
        modbus_offset=1000 + i, modbus_count=1, s7_db=S7_COMMAND_DB,
        s7_byte=32 + i // 8, s7_bit=i % 8,
    )
    for i, (tag, description, page) in enumerate(_BOOLEAN_COMMAND_SPECIFICATIONS)
)

# These source signals are audited as context, not silently assumed constant.
# No protocol address or future-input access is granted to them by this manifest.
_CONTEXT_SPECIFICATIONS = (
    ("DM-SS01-RM", "DCS operation mode from control panel", 23),
    ("DM-ST-SP", "DCS start/stop command", 23),
    ("DM-SW01-ST", "DCS start command from control panel", 23),
    ("DM-SW02-SP", "DCS stop command from control panel", 23),
    ("DM-SW03-EM", "Local emergency command", 23),
    ("DM-PP01-R", "Boiler process running state", 22),
    ("DM-LSH-03", "Return tank high-level alarm", 22),
    ("DM-LSH-04", "Buffer tank high-level alarm", 22),
    ("DM-LSH01", "Main tank high-level alarm", 22),
    ("DM-LSH02", "Heating tank high-level alarm", 22),
    ("DM-LSL-04", "Buffer tank low-level alarm", 22),
    ("DM-LSL01", "Main tank low-level alarm", 22),
    ("DM-LSL02", "Heating tank low-level alarm", 22),
)
CONTEXT_FIELDS = tuple(
    Field(tag, "context", "bool", "Boolean", 1.0, 0, 1, description, page)
    for tag, description, page in _CONTEXT_SPECIFICATIONS
)

FIELDS = NUMERIC_STATES + BOOLEAN_FEEDBACK + ANALOG_COMMANDS + BOOLEAN_COMMANDS + CONTEXT_FIELDS
BY_TAG = MappingProxyType({field.tag: field for field in FIELDS})
COMMANDS = ANALOG_COMMANDS + BOOLEAN_COMMANDS
GENERATED_FIELDS = NUMERIC_STATES + BOOLEAN_FEEDBACK

# Same-experiment cross-checks, not permission to combine sources or convert units.
# Do not add PP04: ordinary HAI calls it %, whereas HAIEnd documents AO as Hz.
CROSSCHECK_ALIASES = MappingProxyType({
    "DM-TIT01": "P1_TIT01",
    "DM-PIT01": "P1_PIT01",
    "DM-LIT01": "P1_LIT01",
    "DM-TIT02": "P1_TIT02",
    "DM-TWIT-03": "P1_TIT03",
    "DM-PIT02": "P1_PIT02",
    **{f"DM-FT{i:02}Z": f"P1_FT{i:02}Z" for i in range(1, 4)},
    **{f"DM-{v}-{suffix}": f"P1_{v}{suffix}" for v in (
        "FCV01", "FCV02", "FCV03", "LCV01", "PCV01", "PCV02"
    ) for suffix in ("D", "Z")},
    **{f"DM-{p}-{suffix}": f"P1_{p}{suffix}" for p in (
        "PP01A", "PP01B", "PP02"
    ) for suffix in ("D", "R")},
})
UNRESOLVED_CROSSCHECK_FIELDS = MappingProxyType({
    "P1_SOL01D": "Observed invalid/encoded 524320 in inspected prefix; do not cast to bool.",
    "P1_SOL03D": "Observed invalid/encoded 524320 in inspected prefix; do not cast to bool.",
    "P1_PIT01_HH": "Observed 524320 outside documented 0-10 bar range in inspected prefix.",
    "P1_PP04": "Ordinary HAI % and HAIEnd Hz are not a verified unit conversion.",
})


def manifest_document():
    """Return a fresh JSON-compatible candidate description, never a gate pass."""
    return {
        "manifest_version": MANIFEST_VERSION,
        "profile": "hai_p1_ai",
        "integration_status": "not_implemented",
        "readiness_status": "unassessed",
        "dataset": {
            "repository": DATASET_REPOSITORY, "commit": DATASET_COMMIT,
            "version": DATASET_VERSION, "canonical_directory": CANONICAL_DIRECTORY,
            "crosscheck_directory": CROSSCHECK_DIRECTORY, "manual_url": MANUAL_URL,
            "recording_splits": dict(RECORDING_SPLITS),
        },
        "history_seconds": HISTORY_SECONDS,
        "history_sample_seconds": HISTORY_SAMPLE_SECONDS,
        "forecast_offsets_seconds": list(FORECAST_OFFSETS_SECONDS),
        "modbus_unit": MODBUS_UNIT,
        "modbus_float_encoding": "IEEE754-binary32-big-endian-high-word-first",
        "s7_db_sizes": {str(S7_MEASUREMENT_DB): S7_MEASUREMENT_DB_BYTES,
                        str(S7_COMMAND_DB): S7_COMMAND_DB_BYTES},
        "bounds_meaning": "Documented instrument ranges, not observed training support or physical safety.",
        "fields": [field.to_dict() for field in FIELDS],
        "crosscheck_aliases": dict(CROSSCHECK_ALIASES),
        "unresolved_crosschecks": dict(UNRESOLVED_CROSSCHECK_FIELDS),
    }
