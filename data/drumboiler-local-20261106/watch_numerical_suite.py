"""Read compact live progress without importing any model libraries."""
import json
import sys
from pathlib import Path

root=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path(__file__).resolve().parent/"numerical-checks-01"
def read(name):
    return json.loads((root/name).read_text(encoding="utf-8"))

if not (root/"progress.json").exists():
    result={"state":"loading","run":root.name}
    resource=root/"resources.jsonl"
    if resource.exists():
        lines=resource.read_text(encoding="utf-8").splitlines()
        if lines:
            last=json.loads(lines[-1]);result.update(stage=last["stage"],free_GiB=round(last["available_bytes"]/2**30,2),rss_GiB=round(last["process_rss_bytes"]/2**30,2))
    print(json.dumps(result));sys.exit(0)
progress=read("progress.json")
partial=progress.pop("partial_response","")
if "available_bytes" in progress:
    progress["free_GiB"]=round(progress.pop("available_bytes")/2**30,2)
summary=read("summary.json") if (root/"summary.json").exists() else {"completed_calls":0,"stages":{},"state":"running"}
report=root/"NUMERICAL-REPORT.txt"
if (root/"summary.json").exists() and (not report.exists() or report.stat().st_mtime < (root/"summary.json").stat().st_mtime):
    from report_numerical_suite import main as update_report
    update_report(root)
result={"progress":progress,"completed":summary["completed_calls"],"state":summary["state"],
        "counts":{k:{"attempted":v["attempted"],"contract":v["counts"]["runtime_contract_valid"],
                     "readings":v["counts"]["physics_within_screening_limits"],
                     "commands":v["counts"]["controller_within_screening_limits"],
                     "memory":v["counts"]["memory_within_screening_limits"],"all":v["counts"]["pass"]}
                  for k,v in summary["stages"].items() if v["attempted"]}}
attempt=read(f"attempts/{progress['attempt']:03}.json")
from numerical_suite import expected_control
online_control=expected_control(attempt["input"])
for section in ["actual","commands"]:
    try:
        value,n=json.JSONDecoder().raw_decode(partial.split('"'+section+'":',1)[1])
        target=attempt["reference_target"][section] if section=="actual" else online_control["commands"]
        result["partial_"+section+"_errors"]={k:round(abs(value[k]-target[k]),6) for k in value}
    except (ValueError,IndexError,KeyError):
        pass
for section in ["integral","previous_error"]:
    try:
        value,n=json.JSONDecoder().raw_decode(partial.split('"'+section+'":',1)[1])
        target=online_control["controller_memory"][section]
        result["partial_"+section+"_errors"]={k:round(abs(value[k]-target[k]),6) for k in value}
    except (ValueError,IndexError,KeyError):
        pass
if summary["completed_calls"]:
    last=read(f"attempts/{summary['completed_calls']:03}.json")
    score=last["score"]
    result["last_completed"]={"id":last["id"],"category":last["category"],
        "contract_error":score.get("contract_error"),"manual_errors":score.get("manual_absolute_error"),
        "control_errors":score.get("controller_absolute_error"),
        "previous_error_errors":score.get("previous_error_absolute_error")}
print(json.dumps(result))
