"""Assemble a source-by-source research report from saved screening evidence."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def read(path):
    return json.loads((ROOT / path).read_text(encoding='utf-8-sig'))


def cell(text):
    return str(text).replace('|', '/').replace('\n', ' ')


def readable(text):
    # Normalize compact research notes while preserving URLs, hashes and file names.
    protected = r'(https?://[^\s)]+|`[^`]+`|SHA256[0-9a-f]{64}|[0-9a-f]{40,}|\b[\w./-]+\.(?:py|json|md|csv|xlsx|dat|gz|zip|pdf)\b|\b(?:3B|2T|ID2T|S7|H[12]|PU\d+|VFD\d+(?:-\d+)?|A\d+)\b)'
    chunks = re.split(protected, text)
    for i in range(0, len(chunks), 2):
        value = re.sub(r'(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])', ' ', chunks[i])
        value = re.sub(r'([,;])(?=[A-Za-z])', r'\1 ', value)
        value = re.sub(r'(?<=[A-Za-z])([,;])(?=\d)', r'\1 ', value)
        value = re.sub(r';(?=\S)', '; ', value)
        value = re.sub(r'([.!?])(?=[A-Z])', r'\1 ', value)
        for old, new in {'Fiveinputs':'Five inputs','threeoutputs':'three outputs','Twoheater':'Two heater','twotemperatures':'two temperatures','onecontinuous':'one continuous','fourdiscrete':'four discrete','otherrecords':'other records','AllIDrecords':'All ID records','trainchanges':'training changes','testchanges':'test changes','steamflow':'steam flow','publishedMD':'published MD','IDxlsx':'ID XLSX','MBarchive':'MB archive','v 2correctsKi':'v2 corrects Ki'}.items():
            value = value.replace(old,new)
        chunks[i] = value
    return ''.join(chunks).replace('SHA2566b9e', 'SHA-256 6b9e').replace('UDCv 2', 'UDC v2').replace('InTaSet-ID2T', 'InTaSet-ID 2T')


def main():
    physical = read('physical/review.json')['items']
    ics = read('ics/source_screening.json')['sources']
    simulators = read('simulators/review.json')['rows']
    records = []
    for row in physical:
        records.append(dict(name=row['name'], group='physical', verdict=row['verdict'], inspection=row['tested'], evidence=row['details'], access=row['license'], sources=[row['url']]))
    for row in records:
        if row['name'] == 'InTaSet-ID / InTaSet-FD':
            row['verdict'] = 'Relevant real-data candidate, already difficult in prior project testing; CSTR is the preferred first Llama feasibility trial.'
            row['evidence'] += ' Prior SUBNET qualification on this source failed all six accuracy gates; the official test has already been used, beyond this screening. Later development improved selected folds but was not qualified. No SUBNET work is resumed.'
    for row in ics:
        records.append(dict(name=row['name'], group='ics', verdict=row['verdict'], inspection=row['evidence'], evidence=row['limits'], access=row['access'], sources=row['urls']))
    for row in simulators:
        records.append(dict(name=row['name'], group='complex_and_simulators', verdict=row['rank'], inspection=row['inspection'], evidence=row['facts']+' '+row['fit'], access=row['access'], sources=row['sources']))
    records.extend([
        dict(name='HAI / HAIEnd', group='prior_and_llmpot', verdict='Existing full16 plan remains failed; narrower tasks require a new contract.', inspection='Reused the prior pinned full audit of paired normal recordings 1–3: 698,400 canonical rows, 194 hours. This review reread its report; it did not rerun those CSVs.', evidence='Seven required Boolean commands never switch; zero all16-held180s windows. The declared complete-event format exceeded4096tokens. These are contract-specific failures, not a rejection of every HAI task. See the existing qualification/hai_p1 report in the migration worktree.', access='Pinned README and metadata contain differing CC BY-SA4.0 versus CC BY4.0 notices; discrepancy remains unresolved.', sources=['https://github.com/icsdataset/hai/tree/2a814cebc9a66b06c9e5cd545e2d72e65d383737']),
        dict(name='LLMPot protocol and process data', group='prior_and_llmpot', verdict='Useful related work and protocol benchmark; inspected files not sufficient for autonomous plant training.', inspection='Pinned full Git tree plus three complete CSVs:4096 anaerobic,4095 chemical,1600 fixed-setpoint desalination examples. Generator/parser source inspected, not executed.', evidence='Hex write/read pairs or time/read-response examples. Chemical generator links its two inputs exactly. No long autonomous Llama process test established. See llmpot/findings.md for exact scope.', access='Repository advertises GPL-3.0; external data/weights require separate checks.', sources=['https://github.com/momalab/LLMPot/tree/9568b5ffe6f3626c70078e53eacaac4a9fcf1b9e','https://arxiv.org/html/2405.05999v3']),
    ])
    assert len(records) == 50
    assert len({r['name'] for r in records}) == 50
    coverage = {'date':'2026-10-30','listed_source_groups':50,'model_priority':'Existing Llama 3.2 3B','model_inference_or_training':False,'records':records}
    (ROOT/'coverage.json').write_text(json.dumps(coverage,indent=2,ensure_ascii=False),encoding='utf-8')
    sections = [INTRO]
    groups = [('prior_and_llmpot','HAI and LLMPot'),('physical','Compact physical process datasets'),('ics','ICS and security benchmarks'),('complex_and_simulators','Complex processes and simulation resources')]
    for group, title in groups:
        sections.append('\n## '+title+'\n\n| Source | Decision for our goal | Evidence and remaining gap | Access or reuse |\n|---|---|---|---|')
        for row in records:
            if row['group'] != group:
                continue
            source = '['+row['name']+']('+row['sources'][0]+')'
            extra = ' '.join('[Additional primary source '+str(i+2)+']('+url+')' for i,url in enumerate(row['sources'][1:]))
            detail = row['inspection']+' '+row['evidence']+' '+extra
            sections.append('| '+source+' | '+cell(row['verdict'])+' | '+cell(detail)+' | '+cell(row['access'])+' |')
    sections.append(OUTRO)
    (ROOT/'README.md').write_text(readable('\n'.join(sections)),encoding='utf-8')
    print('Wrote README.md and coverage.json; 50 unique source groups.')


INTRO = '''# Dataset suitability for a Llama driven ICS plant

Reviewed 30 October 2026 for the **existing Llama 3.2 3B first**, as confirmed by the user. The best immediate feasibility dataset is **DaISy CSTR**; the strongest compact real-data candidate is **InTaSet-ID 2T**, subject to resolving its units; **Cascaded Tanks** is a useful independent free-rollout benchmark. **SMPL ReactorEnv** and **Modelica DrumBoiler** are the preferred offline generation routes. None has passed a trained Llama or deployment qualification.

## Goal and decision criteria

The desired model receives past measurements, accepted controls and elapsed time and generates subsequent sensor values. It must keep evolving without future recorded sensor inputs and react to new controls. A process/persona redesign is allowed. Deterministic protocol handling and one shared Modbus/S7 state remain appropriate. Real recordings and offline simulator data are both permitted; a simulator used as an offline teacher does not require handwritten physics in the deployed inference path.

Prior project evidence matters: the saved SUBNET/InTaSet experiment failed all six accuracy gates (full-test normalized RMSE0.83033/1.16601). Its curves settled too rapidly. That is failure of the tested model recipe, not a proof that the dataset or all learned models fail. It is also not evidence that Llama will solve the problem. Later SUBNET development was not qualified and remains stopped. See the saved SUBNET_TWO_TANK_RESULTS.md in the migration worktree. InTaSet's official test is already exposed through that earlier experiment; a future comparison must disclose this.

The relevant questions are whether the data identify applied commands, physical measurements, time, units and important boundary inputs; whether commands vary sufficiently in both directions and combinations; whether held commands or explicit planned schedules match the intended runtime behavior; whether independent episodes support evaluation; and whether examples fit the model and its execution budget. No universal180s hold rule or universal signal-count cutoff was imposed on every dataset. Exact transition counts are descriptive; observational correlations and low error under recorded controllers alone do not establish causal response.

## Recommended shortlist

| Role | Candidate | Why it advances | What prevents approval now |
|---|---|---|---|
| First small synthetic Llama experiment | DaISy CSTR98-002 | One coolant-flow input, concentration and temperature outputs;7500samples at6s;749input changes,361up and388down, with60s holds | Narrow coolant range89.8–111.1L/min; no coolant-off evidence; single record needs a predeclared chronological split and gap; reuse terms unresolved |
| First real-data process candidate | InTaSet-ID2T | One pump and two level signals;21000training/3000test rows,72/15pump transitions | Engineering units/time scale/configuration need authoritative recovery; separate files alone do not prove experiment independence; observed test values were inspected during screening |
| Additional autonomous-rollout benchmark | Cascaded Tanks | Real nonlinear overflow;1024estimation plus1024test rows at4s; established free-simulation evaluation | Small corpus; only lower-level sensor voltage observed, hidden upper-tank state, uncalibrated output; no invented physical centimetres |
| Small synthetic data generator | SMPL ReactorEnv | Three states and two controls with explicit transition source; can design held-control experiments | Environment was not run; dependencies, units, valid region and termination need qualification |
| Boiler-specific data generator | Modelica DrumBoiler | Fuel and steam-valve inputs, pressure/temperature/flow/liquid-volume outputs | Internal PI feed-water controller introduces memory; default startup example is not sufficient training coverage; no run/build validation |
| Existing boiler recording fallback | DaISy Steam Generator | Small simulated boiler record; tested compact Llama encoding fits | Level reference is a controller setpoint, not feed-pump action; load is a boundary input; all four inputs change every sample; several range semantics unresolved |

The source links and complete qualifications for these recommendations appear in the source tables below. Selection is an engineering judgment about the next experiment, not measured Llama accuracy. Do not combine unrelated plants or tank configurations into one unlabelled corpus.

## What was actually tested

- Screened all50 listed source groups using primary descriptions, source files, artifact inventories or author papers. Inaccessible exact artifacts are identified individually; metadata review is not represented as a raw-data test.
- Parsed895694numeric rows across the seven DaISy files, complete InTaSet-ID tables, UDCv2, Cascaded Tanks and TCLab. SLIDe and EDS received bounded prefixes only; InTaSet-FD was inventoried, not treated as physical truth. See physical/review.json and its numeric reports.
- Parsed all9 WDSEventDB workbooks,25165rows, and the complete clean BATADAL dataset03,8761rows. Parsed three LLMPot CSVs,9791rows, and two separate SMPL PenSim examples,2300rows. These PenSim examples are not an audit of the Mendeley100-batch release.
- Reused the existing pinned HAI audit rather than redownloading it. No model weights were called or trained, no simulator was run, and no services or Conpot application/configuration were changed.

This is source suitability and bounded numeric screening. It is not a claim that every large dataset was downloaded, every field was semantically qualified, or any model's accuracy/latency was tested. Download manifests and checksums are retained alongside the reports.

## Llama representation screen

Used the previously saved exact tokenizer, SHA2566b9e4e7fb171f92fd137b777cc2714bf87d11576700a1dcd7a399e7bbe39537b. The declared chat format includes31consecutive history rows,10future input rows and10target rows, rounded to4decimal places. Every history/input event at the source cadence is retained. This is a candidate format; the production template and numerical precision requirements remain unqualified.

| Dataset | History / forecast seconds | Sampled windows | Input plus actual output tokens | Fit with1536output reservation and128token margin |
|---|---:|---:|---:|---:|
| CSTR |180 /60|75|799–830|75/75|
| Steam Generator |90 /30|96|1830–1858|96/96|
| Heat Exchanger |30 /10|40|579–616|40/40|

An independent review recomputed all211windows and matched the reported ranges. Inputs contain no future sensor values. However, recorded future controls may depend on future feedback: including them establishes serialization size, not their availability during a live rollout. These different horizons are not a common accuracy benchmark. Token fit does not establish sufficient memory, causal fidelity, generation speed or long-run stability. Details and executable screen: representation_screen.py and representation_screen.json.

## Findings that change the choice

The most useful distinction is controlled input/output evidence versus volume or an ICS label. UDCv2 has765000rows, but every run uses the same upward setpoint staircase, valve opening stays fixed within each run, and15764zero readings are flagged sensor dropouts. The actual pump command does vary; this finding does not mean all actuator values are constant. WDSEventDB's clean file has four fixed VFD columns and no timestamp column. BATADAL's clean file is hourly and includes four fixed pump statuses. TCLab's inspected demonstration has only seven control transitions. These are useful resources with narrower roles than unrestricted plant training.

Network datasets remain useful for protocol coverage, event parsing and monitoring evaluation. They do not establish that generated sensor trajectories follow accepted controls. ICS-Flow and TON_IoT should not be labelled network-only: they contain process/telemetry data, but their suitability still depends on the specific action/state evidence. Festo predicts commands from sensors; our plant model predicts sensors from commands. IPC-Bench contains optimization-formulation problems rather than trajectories.
'''

OUTRO = '''
## Proposed qualification before any training

1. Choose CSTR for the smallest synthetic feasibility trial, or InTaSet-ID2T for real recordings after recovering the units and experiment configuration. Keep coolant-flow CSTR and SMPL's coolant-temperature/outlet-flow reactor separate; their states and units differ.
2. Freeze a complete interface: which registers are writable, which are generated, time step, units, boundary conditions, control ownership and supported ranges. Do not promise controls absent from the data. Preserve sensor spoofing as observation tampering rather than redefining physical truth.
3. Freeze chronological or experiment-level fitting/development/test partitions before tuning. Prevent overlapping history/forecast windows across partitions. Some published test values were inspected here, and InTaSet's official test was already evaluated in the earlier SUBNET experiment. Do not claim those tests have never been viewed or used. Add fresh intervention episodes if the simulator route is chosen.
4. Audit sustained increases/decreases, joint action combinations, initial states, command/measurement timing and all external drivers. Coarse rounding cannot silently turn changing controls into held commands. Check the final exact model template/tokenizer and full reserved output budget.
5. Only after those gates, conduct a separately authorized small Llama adaptation/feasibility trial. Measure recursive sensor generation without future recorded sensors, held and changed controls, direction/delay/settling, long-run drift, unseen action sequences, malformed outputs, stale prediction invalidation and measured CPU latency. Compare against persistence and a simple identified-process baseline to isolate any learned benefit. Model training and deployment remain outside this review.

## Evidence map

- coverage.json: all50 normalized source assessments and direct primary links.
- physical/review.json, numeric_screen.json, udc_numeric_screen.json, inspect_data.py and download manifests:14physical-data sources.
- ics/source_screening.json, small_dataset_audit.json and inspect_small_datasets.py:21ICS/traffic source groups.
- simulators/review.json:13complex-process/generator sources and the bounded SMPL sample checks.
- llmpot/findings.md, raw_audit.json, tree.json and download_manifest.json: pinned repository/sample audit.
- representation_screen.py/json: reproducible tokenizer screen only, no saved training corpus.
- Prior HAI report: C:/Users/minns/.codex/worktrees/conpot-1-migration/Ai Honeypot/qualification/hai_p1/README.md. The migration hold and SUBNET stop remain active.
'''


if __name__ == '__main__':
    main()
