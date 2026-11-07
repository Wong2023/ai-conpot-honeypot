"""Human-readable report derived from frozen numerical records; no inference."""
import argparse
import json
import math
from pathlib import Path
import statistics


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(directory):
    summary=load(directory/"summary.json")
    settings=load(directory/"settings.json")
    records=load(directory/"records.json")
    audit=load(directory/"audit.json") if (directory/"audit.json").exists() else None
    resource=load(directory/"resource_summary.json") if (directory/"resource_summary.json").exists() else None
    gguf=settings.get('model_format')=='GGUF Q4_K_M'
    model_label='Publisher GGUF Q4_K_M / llama.cpp CPU' if gguf else 'Original NF4 base plus LoRA / Transformers CPU'
    provenance=('GGUF export/merge lineage is unrecorded; these results describe the separately downloaded pinned publisher artifact.' if gguf else
                'The base revision used during training remains unrecorded; results describe this pinned local base+adapter combination.')
    lines=["Local drum boiler numerical checks", "6 November 2026", model_label, "",
           f"Run state: {summary['state']}",
           f"Joint numerical passes: {sum(bool(r['score'].get('pass')) for r in records)}/{len(records)} completed study attempts.",
           f"Completed generation attempts: {len(records)}; maximum planned: {summary['planned_calls']}",
           "No wall-time limit or latency acceptance gate was used.",
           "Final heldout data were not opened. These are previously examined validation/analytical cases, not a blind test.",
           provenance,
           ""]
    if gguf:
        lines += [f"GGUF revision: {settings['gguf_revision']}",f"GGUF SHA256: {settings['gguf_sha256']}",
                  "Fresh GGUF sequence seeds; no NF4-generated state or predictions were inserted.",""]
    if settings.get('user_stop'):
        lines += ['User-requested stop: '+settings['user_stop'],
                  'The earlier resource-interrupted reply and final user-interrupted partial reply are retained separately, not scored as completed predictions.','']
    continuation=settings.get("resource_continuation")
    if continuation:
        lines += [f"Primary generation attempts: {continuation['model_attempts_in_primary_runs']}; separately retained resource-interrupted attempts: {continuation['resource_interrupted_attempts']}.",
                  "The original first rollout reply stopped before any accepted sequence step. Completed individual cases were retained; untouched rollouts continued after resource-only paging adjustments.",
                  "Windows resident-page limits and existing disk paging were adjusted to available RAM; model weights, numerical precision, prompts and acceptance limits did not change.",""]
    flags=[("runtime_contract_valid","Contract valid"),("controller_within_screening_limits","Commands within limits"),
           ("physics_within_screening_limits","Readings within limits"),("memory_within_screening_limits","Controller memory within limits"),("pass","All checks pass")]
    lines += ["SCREENING LIMITS (inherited before this run)",
              "Sensors: temperature 0.25 C; pressure 0.5 bar; water volume 0.25 m3; steam flow 1 kg/s.",
              "Commands/integrals: feedwater 0.05 kg/s; heat 0.05 MW; valve fraction 0.0001.",
              "Previous controller errors: absolute tolerance 0.001 in each feedback's units.",
              "Mode flags and timing must match; explicit MANUAL values and zero-time continuous-state equality use 1e-7.",
              "", "RESULTS BY STAGE"]
    for stage, stage_summary in summary["stages"].items():
        rows=[r for r in records if r["stage"]==stage]
        lines += ["",stage,f"Attempted {len(rows)} of {stage_summary['planned']} planned predictions."]
        for key,label in flags:
            lines.append(f"  {label}: {stage_summary['counts'][key]}/{len(rows)}")
        items=[(r,k) for r in rows for k,v in r["input"]["modes"].items() if v=="MANUAL"]
        def manual_exact(r,key):
            try:
                value=json.loads(r['outcome']['response'])['commands'][key]
                return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and abs(value-r['input']['manual_commands'][key])<=1e-7
            except (ValueError,KeyError,TypeError):return False
        exact=sum(manual_exact(r,k) for r,k in items)
        if items:
            lines.append(f"  Field-only exact MANUAL values: {exact}/{len(items)} requested actuator writes (missing/invalid command values count as failures; other contract checks are separate).")
        for section,label in [("sensor_absolute_error","Physical readings"),("controller_absolute_error","Control commands"),
                              ("integral_absolute_error","Integral memory"),("previous_error_absolute_error","Previous-error memory")]:
            lines += ["",f"  {label}: absolute errors", "  Field                         N             MAE             RMSE              Max"]
            for key,stat in stage_summary["errors"][section].items():
                lines.append(f"  {key:<27} {stat['n']:>3} {stat['mae']:>15.7g} {stat['rmse']:>16.7g} {stat['max']:>16.7g}")
        if stage!="independent":
            stop=summary["sequence_stops"].get(stage)
            if stop:
                lines += ["",f"  Sequence stopped: {stop['reason']} at {stop['at']}.",
                          "  No reference reset, repaired reply, clipping or substituted teacher transition was used."]
            accepted=[r for r in rows if r["score"]["runtime_contract_valid"]]
            if accepted:
                last=accepted[-1]
                end=last["input"]["start_seconds"]+last["input"]["elapsed_seconds"]
                lines += [f"  Last accepted simulated endpoint: {end:.9g} seconds.",
                          "  Last accepted trajectory errors: "+json.dumps(last["score"].get("sensor_absolute_error",{}))]
            lines.append("  Physical errors here are drift from the original teacher trajectory, combining controller and dynamics errors.")
    individual=[r for r in records if r["stage"]=="independent"]
    lines += ["", "INDIVIDUAL CASES", "Category                         Contract   Control   Readings   Memory   Joint"]
    for r in individual:
        labels=["PASS" if r["score"].get(k) else "FAIL" for k,_ in flags]
        lines.append(f"{r['category']:<32}"+"".join(f"{v:>10}" for v in labels))
        if r["score"].get("contract_error"):
            lines.append("  Contract: "+r["score"]["contract_error"])
    positive=[r for r in individual if r['input']['elapsed_seconds']>0]
    zero=[r for r in individual if r['input']['elapsed_seconds']==0]
    lines += ['',f"Positive-duration individual joint passes: {sum(r['score']['pass'] for r in positive)}/{len(positive)}.",
              f"Zero-duration continuity contract passes: {sum(r['score']['runtime_contract_valid'] for r in zero)}/{len(zero)}."]
    lines += ['','DATA-DERIVED POSITIVE-DURATION CASES ONLY',
              'These 14 validation cases exclude both analytical zero-duration probes.',
              f"Contract valid: {sum(r['score']['runtime_contract_valid'] for r in positive)}/{len(positive)}; four-reading passes: {sum(r['score']['physics_within_screening_limits'] for r in positive)}/{len(positive)}; command passes: {sum(r['score']['controller_within_screening_limits'] for r in positive)}/{len(positive)}.",
              'Field                         N             MAE              Max']
    for section,keys in [('sensor_absolute_error',settings['sensor_screening_tolerances']),('controller_absolute_error',settings['control_screening_tolerances'])]:
        for key in keys:
            values=[r['score'][section][key] for r in positive if section in r['score']]
            if values:lines.append(f"{key:<28}{len(values):>3}{statistics.mean(values):>16.7g}{max(values):>17.7g}")
    residuals=[(r["score"]["steam_valve_consistency_error_kg_s"],r) for r in records
               if "steam_valve_consistency_error_kg_s" in r["score"]]
    if residuals:
        largest,row=max(residuals,key=lambda item:item[0])
        lines += ["", "WITHIN-REPLY PHYSICAL CONSISTENCY", 
                  "Reference valve equation: steam_flow_kg_s = 2 * steam_valve_fraction * (pressure_bar - 0.5).",
                  f"Model mean absolute residual: {statistics.mean(v for v,r in residuals):.7g} kg/s; maximum {largest:.7g} kg/s ({row['stage']}, {row['id']})."]
        reference_file=directory/"reference-valve-check.json"
        if reference_file.exists():
            reference=load(reference_file)
            lines.append(f"Checked all {reference['rows']} validation targets: maximum reference residual {reference['max_residual_kg_s']:.7g} kg/s.")
        manual=next((r for r in individual if r["category"]=="all_manual" and r["score"]["numeric_fields_valid"]),None)
        if manual:
            value=json.loads(manual["outcome"]["response"])
            implied=2*value["commands"]["steam_valve_fraction"]*(value["actual"]["pressure_bar"]-.5)
            lines.append(f"All-MANUAL example: returned flow {value['actual']['steam_flow_kg_s']:.7g} kg/s; own pressure and valve command imply {implied:.7g} kg/s.")
    lines += ["", "NAIVE ONE-STEP HOLD COMPARISON (individual cases only)",
              "This holds each input's actual_start fixed; it is not a competing closed-loop controller.",
              "Field                         N      Model MAE       Hold MAE"]
    for key in settings["sensor_screening_tolerances"]:
        scored=[r for r in individual if "sensor_absolute_error" in r["score"]]
        if scored:
            model=statistics.mean(r["score"]["sensor_absolute_error"][key] for r in scored)
            hold=statistics.mean(r["score"]["hold_state_absolute_error"][key] for r in scored)
            lines.append(f"{key:<28}{len(scored):>3}{model:>15.7g}{hold:>15.7g}")
    lines += ["", "RESOURCE AND EVIDENCE CHECKS"]
    if resource:
        lines += [f"Peak sampled model-process resident memory: {resource['peak_process_rss_bytes']/2**30:.3f} GiB.",
                  f"Minimum system available RAM: {resource['minimum_available_ram_bytes']/2**30:.3f} GiB."]
        for source in resource.get("runs",[]):
            lines.append(f"  {source['run']}: peak {source['peak_process_rss_bytes']/2**30:.3f} GiB resident; minimum available {source['minimum_available_ram_bytes']/2**30:.3f} GiB.")
    policy_file=directory/'native-residency-amendment.json'
    if policy_file.exists():
        policy=load(policy_file)
        lines += [f"Resource-only amendment: native server resident cap {policy['native_resident_cap_bytes']/2**30:.3f} GiB, applied during the independent stage after RAM pressure rose.",
                  "Peak/minimum samples include the period before that cap. The Python evaluator is additional to the native cap.",
                  "Existing disk paging was used; model weights, precision, prompts, numerical limits and other applications were unchanged."]
    lines.append("Offline audit: "+("passed; hashes, tokens, scores and generated-history replay verified." if audit and audit.get("verified") else "not yet verified."))
    timings=[r['outcome']['generation_seconds'] for r in records]
    if timings:
        lines += ['', 'OBSERVED WALL TIME (not an accuracy gate)',
                  f"Median completed prediction: {statistics.median(timings):.3f} s; range {min(timings):.3f} to {max(timings):.3f} s.",
                  f"Sum of completed prediction times: {sum(timings):.3f} s; startup and interrupted attempts excluded."]
    lines += ["", "INTERPRETATION AND LIMITATIONS",
              "Every attempted reply counts in stage pass/fail totals. Error means include responses with complete validated numeric fields; each N is shown.",
              "Cases were purposively selected to exercise different behaviors; their pass fraction is not a population accuracy estimate for all validation rows.",
              "The independent set contains 14 data-derived cases plus 2 analytical zero-time cases. Zero time is a valid runtime-contract edge, outside the approximately 5/10/15-second exported training windows.",
              "The screen tests synthetic reference agreement, not real-plant calibration or safety.",
              "Reading errors also include effects of wrong chosen commands. The all-MANUAL case and within-reply valve equation provide checks without that controller-choice confound.",
              "The cases share the dataset's event-order family and were previously used for engineering and GPT checks.",
              "No matched base-only ablation was run; the effect of fine-tuning is not isolated.",
              "No training, trained weights, canonical prompt text, existing Conpot/.env configuration, deployment or running service was changed.",
              "Elapsed inference time is recorded for resource description only, not used to fail numerical accuracy.",
              "Full qualification would also require broader validation, fresh heldout evaluation, longer trajectories and protocol testing.",
              "", "Evidence directory: "+str(directory.resolve())]
    (directory/"NUMERICAL-REPORT.txt").write_text("\n".join(lines)+"\n",encoding="utf-8")
    print(directory/"NUMERICAL-REPORT.txt")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    main(parser.parse_args().directory)
