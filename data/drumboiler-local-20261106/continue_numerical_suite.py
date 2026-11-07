"""Continue the two untouched rollouts using OS paging, unchanged model math."""
import argparse
import copy
import json
from pathlib import Path
import threading
import time
import traceback

import numerical_suite as suite
from working_set_limit import apply_limit, memory_status

ROOT=Path(__file__).resolve().parent
ORIGINAL=ROOT/"numerical-checks-01"
MIB=1024**2


def prepare(directory):
    suite.verify_sources(ORIGINAL)
    original=suite.load(ORIGINAL/"records.json")
    assert len([r for r in original if r["stage"]=="independent"])==16
    assert not any(r["stage"]!="independent" and r["score"]["runtime_contract_valid"] for r in original)
    directory.mkdir(parents=True,exist_ok=False)
    plan=suite.load(ORIGINAL/"cases.json")
    plan["independent"]=[]
    plan["planned_calls"]=sum(len(rows) for rows in plan["rollouts"].values())
    settings=copy.deepcopy(suite.load(ORIGINAL/"settings.json"))
    settings.update(startup_minimum_free_gib=1.5,
        continuation_of=str(ORIGINAL),completed_independent_cases_in_original=16,
        memory_policy={"scope":"Current model process only; no global paging configuration changes",
            "maximum_resident_bytes":1024*MIB,"minimum_resident_cap_bytes":512*MIB,
            "startup_available_reserve_bytes":1024*MIB,"minimum_commit_available_bytes":6*1024**3,
            "enforcement":"Windows SetProcessWorkingSetSizeEx hard maximum, flag 0x4; hard minimum disabled",
            "governor":"If available RAM is below 1 GiB, reduce cap by 128 MiB; below 768 MiB reduce to 512 MiB. Never increase. Existing 512-MiB generation guard retained.",
            "numerical_effect":"None: unchanged weights, precision, model code, prompts and decoding; only resident pages and disk paging change"})
    suite.dump(directory/"cases.json",plan)
    suite.dump(directory/"settings.json",settings)
    snapshot=directory/"source_snapshot";snapshot.mkdir()
    paths=suite.frozen_paths()+[Path(__file__),ROOT/"working_set_limit.py",
        ORIGINAL/"sources.json",ORIGINAL/"records.json",ORIGINAL/"audit.json",
        ORIGINAL/"cases.json",ORIGINAL/"settings.json"]
    for p in paths:
        if p.suffix==".py":(snapshot/p.name).write_bytes(p.read_bytes())
    paths += [directory/"cases.json",directory/"settings.json"]+list(snapshot.iterdir())
    suite.dump(directory/"sources.json",{str(p.resolve()):suite.sha(p) for p in paths})
    suite.dump(directory/"status.json",{"state":"prepared","planned_calls":plan["planned_calls"]})
    print("CONTINUATION_PREPARED",directory,plan["planned_calls"],flush=True)


def run(directory):
    suite.verify_sources(directory)
    settings=suite.load(directory/"settings.json")
    available=memory_status()
    policy=settings["memory_policy"]
    if available["commit_available_bytes"]<policy["minimum_commit_available_bytes"]:
        raise RuntimeError("Insufficient available commit for unchanged full model plus runtime buffers")
    if available["ram_available_bytes"]<settings["startup_minimum_free_gib"]*1024**3:
        raise RuntimeError("At least 1.5 GiB currently available RAM is needed for the paging-backed run")
    budget=available["ram_available_bytes"]-policy["startup_available_reserve_bytes"]
    cap=min(policy["maximum_resident_bytes"],max(policy["minimum_resident_cap_bytes"],(budget//(128*MIB))*(128*MIB)))
    applied=apply_limit(cap)
    suite.dump(directory/"paging-policy.json",{"initial_memory":available,"applied":applied,"settings":policy})
    stop=threading.Event()
    governor_events=[]

    def govern():
        nonlocal cap
        while not stop.wait(2):
            current=memory_status()
            desired=cap
            if current["ram_available_bytes"]<768*MIB:
                desired=policy["minimum_resident_cap_bytes"]
            elif current["ram_available_bytes"]<1024*MIB:
                desired=max(policy["minimum_resident_cap_bytes"],cap-128*MIB)
            if desired<cap:
                try:
                    applied=apply_limit(desired)
                    event={"time":time.time(),"available_bytes_before":current["ram_available_bytes"],"applied":applied}
                    cap=desired
                    governor_events.append(event)
                    suite.dump(directory/"paging-events.json",governor_events)
                    print("RESIDENT_CAP_REDUCED_MIB",cap//MIB,flush=True)
                except Exception:
                    suite.dump(directory/"paging-governor-error.json",{"traceback":traceback.format_exc()})
                    return

    thread=threading.Thread(target=govern,daemon=True);thread.start()
    try:
        print("PAGING_BACKED_RUN",json.dumps(applied),flush=True)
        suite.run(directory)
    finally:
        stop.set();thread.join(timeout=5)
        suite.dump(directory/"paging-policy-final.json",{"final_cap_bytes":cap,"changes":governor_events,
            "weights_or_math_changed":False,"global_settings_changed":False})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["prepare","run"])
    parser.add_argument("directory",type=Path)
    args=parser.parse_args()
    {"prepare":prepare,"run":run}[args.action](args.directory.resolve())
