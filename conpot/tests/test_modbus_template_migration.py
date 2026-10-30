"""Validate shipped templates through the same schema gate used at startup."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from schema import SchemaError

from conpot.core.protocol_startup import _create_protocol_from_toml
from conpot.protocols import schemas as protocol_schemas
from conpot.templates.parse import parse_toml_config
from conpot.templates.validate import base_schema, validate_toml_template

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
TOML_FILES = sorted(TEMPLATES.rglob("*.toml"))


@pytest.mark.parametrize(
    "path", TOML_FILES, ids=lambda path: str(path.relative_to(TEMPLATES))
)
def test_all_shipped_templates_pass_startup_schema(path):
    if path.stem == "template":
        schema = base_schema
    else:
        name = "proxies" if path.stem == "proxy" else path.stem
        schema = getattr(protocol_schemas, name)
    validate_toml_template(parse_toml_config(path), schema)


def test_default_modbus_plant_flag_reaches_server_through_startup():
    constructed = []

    def server_factory(config, root, args):
        constructed.append(config)
        return object()

    result = _create_protocol_from_toml(
        "modbus",
        server_factory,
        str(TEMPLATES / "default" / "modbus.toml"),
        str(TEMPLATES / "default"),
        SimpleNamespace(config="testing.cfg"),
    )
    assert result is not None
    assert len(constructed) == 1
    assert constructed[0]["ai_plant_enabled"] is True


def test_modbus_plant_flag_is_optional_and_boolean():
    template = parse_toml_config(TEMPLATES / "default" / "modbus.toml")
    template["modbus"].pop("ai_plant_enabled")
    validate_toml_template(template, protocol_schemas.modbus)
    template["modbus"]["ai_plant_enabled"] = "true"
    with pytest.raises(SchemaError):
        validate_toml_template(template, protocol_schemas.modbus)
