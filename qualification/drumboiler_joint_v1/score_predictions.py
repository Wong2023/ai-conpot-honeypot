"""Score one-step model replies against frozen examples; no model is invoked.

python score_predictions.py validation.csv predictions.jsonl
Prediction rows: {"episode_id":"episode-116","step":0,"response":{...}}
Use one output per input row. Missing/malformed replies count as failures.
"""

import argparse
import csv
import json
from pathlib import Path

import drumboiler_contract as contract


def score(reference, predictions):
    replies = {}
    for line in Path(predictions).read_text(encoding="utf-8").splitlines():
        value = json.loads(line)
        key = (value["episode_id"],int(value["step"]))
        if key in replies:
            raise ValueError("Duplicate prediction ID")
        replies[key] = value["response"]
    errors = {k:[] for k in contract.SENSORS+contract.ACTUATORS}
    total,valid,failures,known = 0,0,[],set()
    with open(reference,newline="",encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            total += 1
            key = (row["episode_id"],int(row["step"]))
            known.add(key)
            request,target = json.loads(row["input_json"]),json.loads(row["target_json"])
            try:
                response = replies[key]
                if isinstance(response,str):
                    response = json.loads(response)
                result = contract.validate_result(request,response)
            except (KeyError,ValueError,TypeError) as error:
                failures.append({"episode_id":key[0],"step":key[1],"reason":type(error).__name__})
                continue
            valid += 1
            for section,keys in (("actual",contract.SENSORS),("commands",contract.ACTUATORS)):
                for name in keys:
                    errors[name].append(abs(result[section][name]-target[section][name]))
    if set(replies)-known:
        raise ValueError("Predictions contain unknown example IDs")
    return {"total":total,"schema_and_manual_valid":valid,"invalid_or_missing":total-valid,
            "valid_only_errors":{k:{"mae":sum(v)/len(v),"max":max(v)} for k,v in errors.items() if v},
            "failures":failures,"qualified":False,
            "next_gate":"Also test generated-history multi-step rollouts, memory accuracy, spoof/release recovery, local latency and live protocols before promotion."}


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("reference")
    parser.add_argument("predictions")
    args=parser.parse_args()
    print(json.dumps(score(args.reference,args.predictions),indent=2))
