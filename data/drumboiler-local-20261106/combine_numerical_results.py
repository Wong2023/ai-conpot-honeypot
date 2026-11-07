"""Combine completed primary checks with provenance; retain RAM interruptions."""
import copy
from pathlib import Path
import shutil

import numerical_suite as s

ROOT=Path(__file__).resolve().parent
FIRST=ROOT/"numerical-checks-01"
SECOND=ROOT/"numerical-checks-02-paged"
DEST=ROOT/"numerical-results-combined"


def main():
    for source in [FIRST,SECOND]:
        s.verify_sources(source)
        assert s.load(source/"audit.json")["verified"]
    assert s.load(SECOND/"status.json")["state"]=="completed", "Continuation has not completed"
    DEST.mkdir(exist_ok=False)
    (DEST/"attempts").mkdir()
    old,new=s.load(FIRST/"records.json"),s.load(SECOND/"records.json")
    selected=[(FIRST,row) for row in old if row["stage"]=="independent"]+[(SECOND,row) for row in new]
    interrupted=[(FIRST,row) for row in old if row["stage"]!="independent"]
    assert len([row for source,row in selected if row["stage"]=="independent"])==16
    assert all(row["outcome"].get("resource_stop") for source,row in interrupted)
    assert all(not row["outcome"].get("resource_stop") for source,row in selected)
    records=[]
    for number,(source,original) in enumerate(selected,1):
        path=source/"attempts"/f"{original['number']:03}.json"
        assert s.load(path)==original
        row=copy.deepcopy(original)
        row["number"]=number
        row["provenance"]={"primary_run":source.name,"primary_number":original["number"],
                           "primary_record_path":str(path),"primary_record_sha256":s.sha(path)}
        restored=copy.deepcopy(row);restored.pop("provenance");restored["number"]=original["number"]
        assert restored==original
        records.append(row)
        s.dump(DEST/"attempts"/f"{number:03}.json",row)
    s.dump(DEST/"records.json",records)
    s.dump(DEST/"resource-interrupted-attempts.json",[
        {"primary_run":source.name,"record":row,"record_sha256":s.sha(source/"attempts"/f"{row['number']:03}.json")}
        for source,row in interrupted])
    plan=s.load(FIRST/"cases.json")
    s.dump(DEST/"cases.json",plan)
    settings=s.load(FIRST/"settings.json")
    settings["resource_continuation"]={"original_run":str(FIRST),"rollout_run":str(SECOND),
        "reason":"Original RAM guard interrupted first rollout reply before any accepted generated-history step",
        "math_changed":False,"weights_changed":False,"precision_changed":False,
        "policy_amendments":["Initial current-process paging cap","Adaptive residency v1","Actual-RSS-budgeted adaptive residency v2"],
        "model_attempts_in_primary_runs":len(old)+len(new),"resource_interrupted_attempts":len(interrupted)}
    s.dump(DEST/"settings.json",settings)
    s.dump(DEST/"status.json",{"state":"completed","composed_report":True,"completed_generation_attempts":len(records)})
    result=s.summary(DEST,records,plan,"completed",s.load(SECOND/"summary.json")["sequence_stops"])
    result.update(primary_model_attempts=len(old)+len(new),resource_interrupted_attempts=len(interrupted),
                  provenance="Completed original individual checks plus untouched rollout continuation; each row links to its immutable primary record")
    s.dump(DEST/"summary.json",result)
    resource_runs=[]
    for source in [FIRST,SECOND]:
        resource_runs.append({"run":source.name,**s.load(source/"resource_summary.json")})
    resources={"minimum_available_ram_bytes":min(r["minimum_available_ram_bytes"] for r in resource_runs),
               "peak_process_rss_bytes":max(r["peak_process_rss_bytes"] for r in resource_runs),"runs":resource_runs}
    s.dump(DEST/"resource_summary.json",resources)
    for name in ["reference-valve-check.json","repeatability.json"]:
        if (FIRST/name).exists():shutil.copy2(FIRST/name,DEST/name)
    evidence=DEST/"resource-policy";evidence.mkdir()
    extra=[]
    for name in ["paging-policy.json","paging-events.json","paging-policy-final.json","residency-amendment.json",
                 "adaptive-residency-events.json","residency-v1-replaced.json","residency-amendment-v2.json",
                 "adaptive-residency-events-v2.json","adaptive-residency-final-v2.json","input-output-parity.json"]:
        path=SECOND/name
        if path.exists():
            shutil.copy2(path,evidence/name);extra.append(path)
    reporting=DEST/"reporting_source";reporting.mkdir()
    helpers=[Path(__file__),ROOT/"report_numerical_suite.py",ROOT/"diagnose_numerical_suite.py",
             ROOT/"plot_numerical_suite.py",ROOT/"working_set_limit.py",ROOT/"adaptive_model_residency.py",
             ROOT/"adaptive_model_residency_v2.py"]
    for path in helpers:shutil.copy2(path,reporting/path.name)
    paths=s.frozen_paths()+helpers+extra+[FIRST/p for p in ["sources.json","records.json","audit.json"]]+[
        SECOND/p for p in ["sources.json","records.json","audit.json"]]+[
        DEST/p for p in ["cases.json","settings.json","records.json","resource-interrupted-attempts.json"]]+list(reporting.iterdir())+list(evidence.iterdir())
    s.dump(DEST/"sources.json",{str(p.resolve()):s.sha(p) for p in paths})
    s.audit(DEST)
    print("COMBINED_VERIFIED",DEST,len(records),"completed;",len(interrupted),"resource interruption(s)")


if __name__=="__main__":
    main()
