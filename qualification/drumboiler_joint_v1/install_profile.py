"""Apply scoped opt-in changes to the existing 1.0 worktree; preserve snapshots."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise RuntimeError(f"Expected exactly one source anchor: {old[:90]!r}")
    return text.replace(old,new,1)


def install(target):
    target = Path(target).resolve()
    if target.name != "Ai Honeypot" or not (target/"migration"/"api_protocol_scope.py").is_file():
        raise ValueError("Expected active Conpot 1.0 worktree")
    edits = {}
    file = "conpot/protocols/modbus/ai_honeypot.py"
    text = (target/file).read_text(encoding="utf-8")
    text = replace_once(text,"from conpot.core.plant_models import OpenAIBackend, OllamaBackend", "from conpot.core.drumboiler_runtime import enabled as drum_enabled, DrumBoilerStore, DrumBoilerBackend\nfrom conpot.core import drumboiler_io\nfrom conpot.core.plant_models import OpenAIBackend, OllamaBackend")
    text = replace_once(text,'STATE_FILE = os.environ.get("STATE_FILE_PATH", "/data/factory_state.json")','STATE_FILE = os.environ.get("STATE_FILE_PATH", "/data/drumboiler_state.json" if drum_enabled() else "/data/factory_state.json")')
    text = replace_once(text,'if _client_key and not _client_key.startswith("YOUR_"):', 'if not drum_enabled() and _client_key and not _client_key.startswith("YOUR_"):')
    text = replace_once(text,'            _STORE = PlantStore(\n', '            if drum_enabled():\n                _STORE = DrumBoilerStore(STATE_FILE, lock=STATE_LOCK)\n                return _STORE\n            _STORE = PlantStore(\n')
    text = replace_once(text,'def make_backend():\n', 'def make_backend():\n    if drum_enabled():\n        return DrumBoilerBackend(\n            os.environ.get("OLLAMA_URL") or AI_BASE_URL.removesuffix("/v1") or "http://ollama:11434",\n            AI_MODEL, float(os.environ.get("AI_REQUEST_TIMEOUT_SECONDS", "30")),\n        )\n')
    text = replace_once(text,'        elif kind in {"override", "release"}:\n            target = f"Boiler Sensor {key} (DB1.DBD{SENSORS.index(key) * 4})"','        elif kind in {"override", "release"} and not drum_enabled():\n            target = f"Boiler Sensor {key} (DB1.DBD{SENSORS.index(key) * 4})"')
    text = replace_once(text,'"applied_sensors": list(SENSORS) if status == "success" else [],','"applied_sensors": list(view["analog_inputs"]) if status == "success" else [],')
    text = replace_once(text,'        base_url=AI_BASE_URL or "https://api.openai.com/v1",','        base_url=((os.environ.get("OLLAMA_URL") or AI_BASE_URL.removesuffix("/v1") or "http://ollama:11434") if drum_enabled() else (AI_BASE_URL or "https://api.openai.com/v1")),')
    text = replace_once(text,'def s7_apply_db_write(offset, raw_bytes, session_context=None, bit_mask=None):\n','def s7_apply_db_write(offset, raw_bytes, session_context=None, bit_mask=None):\n    if drum_enabled():\n        try:\n            commands = drumboiler_io.db_write(offset, raw_bytes, bit_mask)\n            _apply(commands, dict(session_context or {}, protocol="s7comm"))\n            return True\n        except (ValueError, PermissionError, struct.error):\n            return False\n')
    text = replace_once(text,'if os.environ.get("AI_SESSION_SUMMARIES", "1").lower() in {"0", "false", "no"}:','if drum_enabled() or os.environ.get("AI_SESSION_SUMMARIES", "1").lower() in {"0", "false", "no"}:')
    edits[file] = text
    file = "conpot/protocols/modbus/slave.py"
    text = (target/file).read_text(encoding="utf-8")
    anchor = '        if function_code in (3, 6, 16) and self._id == 2:'
    text = replace_once(text,anchor,'        if ai_honeypot.drum_enabled():\n            return ai_honeypot.drumboiler_io.modbus(\n                self._id, request_pdu, ai_honeypot, session_context, request_snapshot\n            )\n'+anchor)
    anchor = '            if path in ("/", "/index.html", "/hmi"):'
    text = replace_once(text,anchor,'            if ai_honeypot.drum_enabled():\n                if path in ("/", "/index.html", "/hmi"):\n                    from conpot.core.drumboiler_dashboard import HTML\n                    self._send_html(HTML)\n                    return\n                if path == "/api/state":\n                    self._send_json(load_permanent_state())\n                    return\n                if path == "/api/thesis_eval":\n                    self._send_json({"profile": "drumboiler-joint-v1", "status": "awaiting_trained_model_qualification"})\n                    return\n\n'+anchor)
    edits[file] = text
    file = "conpot/protocols/s7comm/s7.py"
    text = (target/file).read_text(encoding="utf-8")
    text = replace_once(text,'S7_AI_DB_SIZE = 24','S7_AI_DB_SIZE = 64 if plant.drum_enabled() else 24')
    text = replace_once(text,'    def _build_db_image(session_context=None, refresh=True):\n','    def _build_db_image(session_context=None, refresh=True):\n        if plant.drum_enabled():\n            return plant.drumboiler_io.db_image(plant.load_permanent_state())\n')
    edits[file] = text
    file = "conpot/core/unified_logger.py"
    text = (target/file).read_text(encoding="utf-8")
    text = replace_once(text,'    analog = raw_state.get("analog_inputs", {})','    if raw_state.get("profile") == "drumboiler-joint-v1":\n        return {"profile": raw_state["profile"], "reported": raw_state["reported"],\n                "commands": raw_state["commands"], "modes": raw_state["modes"],\n                "setpoints": raw_state["setpoints"], "simulation": raw_state["simulation"]}\n\n    analog = raw_state.get("analog_inputs", {})')
    edits[file] = text
    for path in (ROOT/"runtime_files").iterdir():
        if path.is_file() and path.suffix in {".py",".json"}:
            name = "conpot/core/"+path.name
            if (target/name).exists():
                raise FileExistsError(name)
            edits[name] = path.read_text(encoding="utf-8")
    edits["conpot/core/drumboiler_contract.py"] = (ROOT/"profile.py").read_text(encoding="utf-8")
    for name,source in edits.items():
        if name.endswith(".py"):
            compile(source,name,"exec")
    backup = ROOT/"runs"/"software-before"
    backup.mkdir(exist_ok=False)
    hashes = {}
    for name in edits:
        path = target/name
        if path.exists():
            destination = backup/name
            destination.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(path,destination)
            hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    for name,source in edits.items():
        path = target/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(source,encoding="utf-8",newline="\n")
    (backup/"manifest.json").write_text(json.dumps({"target":str(target),"before":hashes,"written":list(edits)},indent=2),encoding="utf-8")
    print(json.dumps({"target":str(target),"files":list(edits),"backup":str(backup)},indent=2))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("target")
    install(parser.parse_args().target)
