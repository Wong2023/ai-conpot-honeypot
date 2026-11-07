"""Teacher-forced target scoring with the same loaded NF4 model, adapter on/off."""
import contextlib
import gc
import json
import math
import os
from pathlib import Path
import sys
import threading
import time

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.path.insert(0,str(ROOT))
import numerical_suite as s
from working_set_limit import apply_limit, memory_status

def numeric_spans(text):
    decoder=json.JSONDecoder();spans=[]
    def walk(index,path):
        if text[index]=='{':
            index+=1
            while text[index]!='}':
                key,end=decoder.raw_decode(text,index);assert text[end]==':'
                index=walk(end+1,path+[key])
                if text[index]==',':index+=1
            return index+1
        value,end=decoder.raw_decode(text,index)
        if isinstance(value,(int,float)) and not isinstance(value,bool):
            group=path[0] if path[0]!='controller_memory' else {'integral':'integral_memory','previous_error':'previous_error_memory','last_decision_seconds':'clock'}[path[1]]
            spans.append((index,end,group))
        return end
    assert walk(0,[])==len(text)
    return spans

def main():
    directory=HERE/'nf4-ablation-02';directory.mkdir(exist_ok=False)
    training=s.load(HERE/'training-probe-cases.json')[0]
    prior=s.load(ROOT/'numerical-checks-gguf-01/attempts/001.json')
    cases=[{'name':'training_start','input':training['input'],'target':training['target']},
           {'name':'validation_start','input':prior['input'],'target':prior['reference_target']}]
    settings=s.load(ROOT/'numerical-checks-01/settings.json');settings['startup_minimum_free_gib']=1.5
    memory=memory_status()
    assert memory['ram_available_bytes']>1.75*1024**3 and memory['commit_available_bytes']>6*1024**3
    cap=min(3*1024**3,max(1024**3,((memory['ram_available_bytes']-768*1024**2)//(128*1024**2))*(128*1024**2)))
    settings['resident_cap_bytes']=cap
    s.dump(directory/'settings.json',settings);s.dump(directory/'cases.json',cases)
    paths=s.frozen_paths()+[Path(__file__),ROOT/'working_set_limit.py',directory/'settings.json',directory/'cases.json']
    s.dump(directory/'sources.json',{str(p.resolve()):s.sha(p) for p in paths})
    s.dump(directory/'resource-policy.json',{'applied':apply_limit(cap),'initial_memory':memory,'other_applications_changed':False,'math_changed':False})
    done=threading.Event()
    def guard():
        count=0
        while not done.wait(1):
            m=memory_status();count=count+1 if m['ram_available_bytes']<512*1024**2 else 0
            if count>=3:
                s.dump(directory/'resource-halt.json',{'reason':'Available RAM below 512 MiB for three samples','memory':m,'numerical_failure':False})
                os._exit(75)
    guardian=threading.Thread(target=guard,daemon=True);guardian.start()
    backend=None;records=[]
    try:
        from cpu_numerical_backend import CPUBackend
        backend=CPUBackend(directory,settings)
        s.dump(directory/'environment.json',backend.environment)
        torch=backend.torch;model=backend.model
        layers=[(n,m) for n,m in model.named_modules() if hasattr(m,'lora_A') and 'default' in m.lora_A]
        assert len(layers)==196
        layer_status=[{'name':n,'active_adapters':m.active_adapters,'scaling':float(m.scaling['default']),
                       'disabled':bool(m.disable_adapters)} for n,m in layers]
        assert all(x['scaling']==1 and not x['disabled'] for x in layer_status)
        s.dump(directory/'lora-layer-state.json',layer_status)
        configuration=model.get_base_model().config
        s.dump(directory/'runtime-rope.json',{'rope_scaling':configuration.rope_scaling,'rope_theta':configuration.rope_theta,
                    'inverse_frequencies':model.get_base_model().model.rotary_emb.inv_freq.detach().cpu().tolist()})
        for case in cases:
            prompt=s.c.render_prompt(case['input']);target=s.c.compact(case['target'])
            prompt_ids=backend.tokenizer(prompt,add_special_tokens=True)['input_ids']
            inputs=backend.tokenizer(prompt+target+'<|end_of_text|>',add_special_tokens=True,return_tensors='pt',
                                     return_token_type_ids=False,return_offsets_mapping=True)
            offsets=inputs.pop('offset_mapping')[0].tolist();ids=inputs['input_ids'][0].tolist();start=len(prompt_ids)
            assert ids[:start]==prompt_ids and ids.count(128000)==1 and ids[-1]==128001 and len(ids)<=4096
            spans=numeric_spans(target)
            groups=[]
            for lo,hi in offsets[start:]:
                groups.append(next((group for a,z,group in spans if lo<len(prompt)+z and hi>len(prompt)+a),'non_numeric'))
            for mode in ['adapter_on','base_only']:
                backend.stage=case['name']+' '+mode
                s.dump(directory/'progress.json',{'case':case['name'],'mode':mode,'state':'forward','full_tokens':len(ids)})
                print('FORWARD_START',case['name'],mode,len(ids),flush=True)
                context=model.disable_adapter() if mode=='base_only' else contextlib.nullcontext()
                started=time.perf_counter()
                with context,torch.inference_mode():
                    positions=torch.arange(start-1,len(ids)-1)
                    out=model(**inputs,use_cache=False,logits_to_keep=positions)
                    logits=out.logits[0]
                    assert logits.shape[0]==len(ids)-start
                    losses=[];top=[]
                    for i in range(0,len(groups),16):
                        block=logits[i:i+16].float();labels=inputs['input_ids'][0,start+i:start+i+16]
                        loss=torch.nn.functional.cross_entropy(block,labels,reduction='none')
                        losses.extend(loss.cpu().tolist());top.extend(block.argmax(dim=-1).cpu().tolist())
                    assert all(math.isfinite(x) for x in losses)
                elapsed=time.perf_counter()-started
                expected_ids=ids[start:]
                tokens=[{'target_id':gold,'top1_id':pred,'nll':loss,'group':group,'target_piece':backend.tokenizer.decode([gold])}
                        for gold,pred,loss,group in zip(expected_ids,top,losses,groups,strict=True)]
                metrics={}
                for group in ['all','numeric','non_numeric','actual','commands','integral_memory','previous_error_memory','clock']:
                    picked=[x for x in tokens if group=='all' or (group=='numeric' and x['group']!='non_numeric') or x['group']==group]
                    if picked:metrics[group]={'n':len(picked),'mean_nll':sum(x['nll'] for x in picked)/len(picked),
                                            'top1_accuracy':sum(x['target_id']==x['top1_id'] for x in picked)/len(picked)}
                record={'case':case['name'],'mode':mode,'prompt_ids':prompt_ids,'full_ids':ids,'teacher_forced':True,
                        'generation_performed':False,'seconds':elapsed,'metrics':metrics,'tokens':tokens}
                records.append(record);s.dump(directory/'records.json',records)
                print('FORWARD_DONE',case['name'],mode,json.dumps(metrics),flush=True)
                del out,logits,block,labels,loss;gc.collect()
            del inputs;gc.collect()
        assert all(not m.disable_adapters for n,m in layers)
        s.dump(directory/'status.json',{'state':'completed','forward_passes':len(records),'teacher_forced':True,'heldout_accessed':False})
    finally:
        done.set();guardian.join(timeout=5)
        if backend is not None:backend.close()
        s.verify_sources(directory)

if __name__=='__main__':main()

