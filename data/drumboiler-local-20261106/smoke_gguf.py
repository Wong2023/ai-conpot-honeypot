"""Time an identical raw validation prompt against the selected GGUF."""
import json
import sys
from pathlib import Path
import numerical_suite as s
from gguf_numerical_backend import GGUFBackend

ROOT=Path(__file__).resolve().parent

def main():
    directory=ROOT/(sys.argv[1] if len(sys.argv)>1 else 'gguf-smoke-01')
    directory.mkdir(exist_ok=False)
    settings=s.load(ROOT/'numerical-checks-01/settings.json')
    settings.update(startup_minimum_free_gib=3,backend='GGUF Q4_K_M CPU')
    s.dump(directory/'settings.json',settings)
    old=s.load(ROOT/'numerical-checks-01/attempts/001.json')
    s.dump(directory/'case.json',{'input':old['input'],'reference_target':old['reference_target'],'prompt':old['prompt']})
    backend=None
    try:
        backend=GGUFBackend(directory,settings)
        s.dump(directory/'environment.json',backend.environment)
        out=backend.generate(old['prompt'],1,'smoke',old['id'])
        score=s.numerical_score(old['input'],old['reference_target'],out['response'])
        s.dump(directory/'result.json',{'outcome':out,'score':score})
        parsed=json.loads(out['response']) if score['json_valid'] else None
        prior=json.loads(old['outcome']['response'])
        differences={section:{k:parsed[section][k]-prior[section][k] for k in parsed[section]} for section in ['actual','commands']} if parsed else None
        comparison={'same_input':True,'same_prompt':True,'same_prompt_ids':out['prompt_ids']==old['outcome']['prompt_ids'],
            'same_response':out['response']==old['outcome']['response'],
            'nf4_generation_seconds':old['outcome']['generation_seconds'],'gguf_generation_seconds':out['generation_seconds'],
            'nf4_generated_tokens':old['outcome']['generated_tokens'],'gguf_returned_generated_tokens':out['generated_tokens'],
            'wall_time_speed_ratio':old['outcome']['generation_seconds']/out['generation_seconds'],
            'numerical_differences_gguf_minus_nf4':differences,'nf4_score':old['score'],'gguf_score':score,
            'caveat':'Different publisher GGUF quantization/backend, not an isolated quantization experiment; exact export/merge lineage is unrecorded'}
        s.dump(directory/'comparison.json',comparison)
        print(json.dumps({k:v for k,v in comparison.items() if k not in ['nf4_score','gguf_score']},indent=2),flush=True)
        print('GGUF_SMOKE_FLAGS',json.dumps({k:v for k,v in score.items() if isinstance(v,bool)}),flush=True)
    finally:
        if backend is not None:backend.close()

if __name__=='__main__':main()
