"""Separate frozen GGUF study using the unchanged numerical cases and gates."""
import argparse
from pathlib import Path
import numerical_suite as s
from gguf_numerical_backend import GGUFBackend

ROOT=Path(__file__).resolve().parent

def prepare(directory):
    s.prepare(directory)
    settings=s.load(directory/'settings.json')
    for key in ['base_nonquantized_dtype','nf4_compute_dtype','base_revision']:
        settings.pop(key,None)
    settings.update(backend='llama.cpp b12110 Windows CPU',model_format='GGUF Q4_K_M',
        gguf_revision='3e9fb98effd8ef2f450b614350dc1e93650a7a0a',
        gguf_sha256='5e9b06eb6db28fde47ec95e2c5d77e09e05754733ed4192accba1092450d522a',
        gguf_export_merge_lineage_confirmed=False,cache_types={'K':'f16','V':'f16'},gpu_layers=0,
        startup_minimum_free_gib=3,mathematical_gates_changed=False,
        native_prompt_cache=False,matched_base_ablation=False,
        study_separation='Fresh per-sequence seeds; no NF4-generated state or results inserted',
        prior_observed_smokes=2,maximum_planned_study_predictions=62)
    s.dump(directory/'settings.json',settings)
    paths=[Path(__file__),ROOT/'gguf_numerical_backend.py',ROOT/'numerical_suite.py',ROOT/'cpu_numerical_backend.py',ROOT/'test_numerical_suite.py',
           s.HANDOFF/'drumboiler_contract.py',s.HANDOFF/'controller_audit.py',
           s.HANDOFF/'validation.csv',s.HANDOFF/'validation.jsonl',s.ADAPTER/'tokenizer.json',
           ROOT/'gguf-manifest.json',ROOT/'gguf-metadata.json',Path(s.load(ROOT/'gguf-manifest.json')['file']),
           ROOT/'llama-cpp-b12110/manifest.json',directory/'cases.json',directory/'settings.json']
    paths+=list((ROOT/'llama-cpp-b12110/runtime').rglob('*.exe'))+list((ROOT/'llama-cpp-b12110/runtime').rglob('*.dll'))
    snapshot=directory/'source_snapshot'
    for p in paths:
        if p.suffix=='.py':(snapshot/p.name).write_bytes(p.read_bytes())
    paths+=list(snapshot.iterdir())
    s.dump(directory/'sources.json',{str(p.resolve()):s.sha(p) for p in paths})
    print('GGUF_STUDY_FROZEN',str(directory),62,flush=True)

def run(directory):
    import cpu_numerical_backend
    cpu_numerical_backend.CPUBackend=GGUFBackend
    s.run(directory)

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['prepare','run','audit'])
    parser.add_argument('directory',type=Path)
    args=parser.parse_args()
    {'prepare':prepare,'run':run,'audit':s.audit}[args.action](args.directory.resolve())
