"""Descriptive equation/feedback checks; does not change frozen screening gates."""
import argparse
import json
from pathlib import Path
import statistics


def main(directory):
    records=json.loads((directory/"records.json").read_text(encoding="utf-8"))
    actuators=("feedwater_kg_s","heat_MW","steam_valve_fraction")
    feedback=("water_volume_m3","pressure_bar","steam_flow_kg_s")
    gains=(10.,2.,.0015)
    bounds=((0.,400.),(200.,440.),(.5,1.))
    feedback_rows=[]
    self_consistency=[]
    for row in records:
        if not row["score"]["numeric_fields_valid"]:
            continue
        value=json.loads(row["outcome"]["response"])
        request=row["input"]
        channels={}
        for index,key in enumerate(actuators):
            sensor=feedback[index]
            previous_error=value["controller_memory"]["previous_error"][key]
            integral=value["controller_memory"]["integral"][key]
            raw=integral+gains[index]*previous_error
            implied=min(bounds[index][1],max(bounds[index][0],raw)) if request["modes"][key]=="AUTO" else raw
            channels[key]={"returned_command":value["commands"][key],
                           "command_implied_by_returned_integral_and_error":implied,
                           "absolute_internal_error":abs(value["commands"][key]-implied)}
            if sensor in request["overrides"]:
                reported_error=request["setpoints"][sensor]-request["reported_start"][sensor]
                actual_error=request["setpoints"][sensor]-request["actual_start"][sensor]
                feedback_rows.append({"stage":row["stage"],"id":row["id"],"channel":key,
                    "mode":request["modes"][key],"reported_feedback":request["reported_start"][sensor],
                    "actual_feedback":request["actual_start"][sensor],"setpoint":request["setpoints"][sensor],
                    "required_reported_error":reported_error,"hypothetical_actual_error":actual_error,
                    "returned_previous_error":previous_error,
                    "distance_to_required_reported_error":abs(previous_error-reported_error),
                    "distance_to_actual_error":abs(previous_error-actual_error),
                    "closer_to_actual_error":abs(previous_error-actual_error)<abs(previous_error-reported_error)})
        implied_flow=2*value["commands"]["steam_valve_fraction"]*(value["actual"]["pressure_bar"]-.5)
        self_consistency.append({"stage":row["stage"],"id":row["id"],"category":row["category"],
            "controller":channels,"returned_flow":value["actual"]["steam_flow_kg_s"],
            "flow_implied_by_returned_pressure_and_command":implied_flow,
            "valve_equation_residual_kg_s":abs(value["actual"]["steam_flow_kg_s"]-implied_flow)})
    residuals=[r["valve_equation_residual_kg_s"] for r in self_consistency]
    result={"scope":"Descriptive checks only; frozen acceptance gates unchanged.",
            "feedback_caveat":"Closeness to an actual-state error does not establish the model's internal reasoning.",
            "spoof_feedback":feedback_rows,"self_consistency":self_consistency,
            "valve_residual_mae_kg_s":statistics.mean(residuals) if residuals else None,
            "valve_residual_max_kg_s":max(residuals) if residuals else None}
    (directory/"numerical-diagnostics.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"records":len(self_consistency),"spoof_feedback_channels":len(feedback_rows),
                      "valve_residual_max_kg_s":result["valve_residual_max_kg_s"]}))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    main(parser.parse_args().directory)
