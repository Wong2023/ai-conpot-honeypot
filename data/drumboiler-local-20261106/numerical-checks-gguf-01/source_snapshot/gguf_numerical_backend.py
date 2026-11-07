"""CPU llama.cpp backend; exact raw prompts and independent sequential requests."""
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

import psutil
from tokenizers import Tokenizer

ROOT=Path(__file__).resolve().parent

class GGUFBackend:
    def __init__(self,directory,settings):
        import numerical_suite as s
        self.s,self.directory,self.settings=s,directory,settings
        if psutil.virtual_memory().available<settings['startup_minimum_free_gib']*1024**3:
            raise RuntimeError('Insufficient available RAM for GGUF startup')
        self.tokenizer=Tokenizer.from_file(str(s.ADAPTER/'tokenizer.json'))
        self.minimum_available=psutil.virtual_memory().available
        self.peak_rss=0;self.low_samples=0;self.low_memory=False;self.resource_error=None
        self.stopped=threading.Event();self.stage='launching GGUF CPU runtime'
        self.process=psutil.Process();self.server=None
        self.thread=threading.Thread(target=self.monitor,daemon=True);self.thread.start()
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        manifest=s.load(ROOT/'gguf-manifest.json')
        executable=ROOT/'llama-cpp-b12110/runtime/llama-server.exe'
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));self.port=sock.getsockname()[1]
        self.url=f'http://127.0.0.1:{self.port}'
        args=[str(executable),'-m',manifest['file'],'--host','127.0.0.1','--port',str(self.port),
              '-ngl','0','--device','none','--ctx-size',str(settings['context_tokens']),
              '--parallel','1','--threads',str(settings['threads']),'--threads-batch',str(settings['threads']),
              '--batch-size','128','--ubatch-size','64','--cache-type-k','f16','--cache-type-v','f16',
              '--fit','off','--no-context-shift','--no-webui','--check-tensors','--seed',str(settings['seed'])]
        self.s.dump(directory/'server-command.json',{'args':args,'loopback_only':True,'generation_requests_parallel':1})
        self.server_log=(directory/'server.log').open('wb')
        env={k:v for k,v in os.environ.items() if not k.startswith('LLAMA_ARG_')}
        self.server=subprocess.Popen(args,stdout=self.server_log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,
                                     env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.server_process=psutil.Process(self.server.pid)
        self.s.dump(directory/'server-process.json',{'pid':self.server.pid,'creation_time':self.server_process.create_time(),
                    'executable':str(executable),'evaluator_pid':self.process.pid})
        try:
            while True:
                if self.server.poll() is not None:raise RuntimeError('GGUF server exited during startup; see server.log')
                if self.low_memory:raise RuntimeError('Available RAM below memory guard during startup')
                if self.resource_error:raise RuntimeError(self.resource_error)
                try:
                    if self.request('/health',None,timeout=2).get('status')=='ok':break
                except urllib.error.URLError as exc:
                    if getattr(exc.reason,'winerror',None)==10013:raise
                except TimeoutError:pass
                time.sleep(1)
            props=self.request('/props')
            self.s.dump(directory/'server-props.json',props)
            self.environment={'backend':'llama.cpp Windows CPU','model':manifest,
                'version':subprocess.check_output([str(executable),'--version'],stderr=subprocess.STDOUT,text=True),
                'cache_types':{'K':'f16','V':'f16'},'precision':'publisher GGUF Q4_K_M; native CPU kernels',
                'gpu_layers':0,'threads':settings['threads'],'server_pid':self.server.pid,'server_url':self.url,
                'notes':'Separate model artifact and backend; output equality with NF4 is not assumed'}
            self.stage='ready'
        except BaseException:
            self.close();raise

    def request(self,path,payload=None,timeout=30):
        body=None if payload is None else json.dumps(payload,allow_nan=False).encode()
        request=urllib.request.Request(self.url+path,data=body,headers={'Content-Type':'application/json'})
        with self.opener.open(request,timeout=timeout) as response:return json.load(response)

    def monitor(self):
        with (self.directory/'resources.jsonl').open('w',encoding='utf-8') as f:
            while not self.stopped.is_set():
                available=psutil.virtual_memory().available
                rss=self.process.memory_info().rss
                try:
                    if self.server is not None:rss+=psutil.Process(self.server.pid).memory_info().rss
                except psutil.NoSuchProcess:pass
                except psutil.AccessDenied as exc:
                    self.resource_error=f'Memory sampling denied for task-owned server: {exc}'
                    return
                self.minimum_available=min(self.minimum_available,available);self.peak_rss=max(self.peak_rss,rss)
                self.low_samples=self.low_samples+1 if available<self.settings['minimum_free_mib']*1024**2 else 0
                self.low_memory=self.low_samples>=self.settings['minimum_free_samples']
                f.write(json.dumps({'time':time.time(),'stage':self.stage,'available_bytes':available,
                                   'process_rss_bytes':rss,'low_memory':self.low_memory})+'\n');f.flush()
                self.stopped.wait(1)

    def generate(self,prompt,number,stage,case_id):
        if self.low_memory:raise RuntimeError('Available memory below guard before generation')
        if self.resource_error:raise RuntimeError(self.resource_error)
        ids=self.tokenizer.encode(prompt,add_special_tokens=True).ids
        assert ids.count(128000)==1
        server_ids=self.request('/tokenize',{'content':prompt,'add_special':True,'parse_special':False})['tokens']
        assert ids==server_ids,'GGUF tokenizer differs from the original tokenizer on this prompt'
        assert len(ids)+self.settings['max_new_tokens']<=self.settings['context_tokens']
        self.stage=f'{number} {stage} {case_id}'
        payload={'prompt':ids,'n_predict':self.settings['max_new_tokens'],'stream':True,
                 'temperature':0.0,'top_k':1,'top_p':1.0,'min_p':0.0,'typical_p':1.0,
                 'repeat_penalty':1.0,'presence_penalty':0.0,'frequency_penalty':0.0,'dry_multiplier':0.0,
                 'xtc_probability':0.0,'mirostat':0,'samplers':['temperature'],'seed':self.settings['seed'],
                 'cache_prompt':False,'return_tokens':True,'return_progress':True,'stop':[],
                 'ignore_eos':False,'grammar':'','n_probs':0}
        self.s.dump(self.directory/f'request-{number:03}.json',payload)
        request=urllib.request.Request(self.url+'/completion',data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
        started=time.perf_counter();first=None;last=started;parts=[];generated=[];final=None;reason=None
        with (self.directory/f'events-{number:03}.jsonl').open('w',encoding='utf-8') as events:
            with self.opener.open(request,timeout=None) as response:
                for line in response:
                    if not line.startswith(b'data: '):continue
                    if line.strip()==b'data: [DONE]':break
                    item=json.loads(line[6:]);events.write(json.dumps(item,ensure_ascii=False)+'\n');events.flush()
                    if 'error' in item:raise RuntimeError(str(item['error']))
                    # Progress events contain a dummy token 0, not generated text.
                    if 'prompt_progress' in item:
                        continue
                    content=item.get('content','');parts.append(content);generated.extend(item.get('tokens',[]))
                    if content and first is None:first=time.perf_counter()-started
                    if item.get('stop'):final=item
                    if time.perf_counter()-last>10 or item.get('stop'):
                        self.s.dump(self.directory/'progress.json',{'state':'reply_complete' if item.get('stop') else 'generating',
                            'attempt':number,'stage':stage,'case':case_id,'generated_tokens':len(generated),
                            'elapsed_seconds':time.perf_counter()-started,'available_bytes':psutil.virtual_memory().available,
                            'partial_response':''.join(parts)})
                        last=time.perf_counter()
                    if self.low_memory:
                        reason='Available RAM below 512 MiB for three samples';break
        elapsed=time.perf_counter()-started
        text=''.join(parts)
        assert self.tokenizer.decode(generated,skip_special_tokens=True)==text,'Returned tokens and response differ'
        if reason is None:
            assert final is not None and not final.get('truncated',False)
            assert final['tokens_evaluated']==len(ids),'Runtime prompt token count changed'
        return {'response':text,'prompt_ids':ids,'generated_ids':generated,'prompt_tokens':len(ids),
                'generated_tokens':len(generated),'generation_seconds':elapsed,'first_token_seconds':first,
                'ended_with_eos':bool(final and final.get('stop_type')=='eos'),'resource_stop':reason,
                'server_final':final,'prompt_tokenizer_parity':True,'backend':'GGUF Q4_K_M / llama.cpp b12110'}

    def close(self):
        if self.server is not None and self.server.poll() is None:
            self.server.terminate()
            try:self.server.wait(timeout=20)
            except subprocess.TimeoutExpired:self.server.kill();self.server.wait(timeout=10)
        self.stopped.set();self.thread.join(timeout=5)
        if hasattr(self,'server_log'):self.server_log.close()
        self.s.dump(self.directory/'resource_summary.json',{'minimum_available_ram_bytes':self.minimum_available,
                    'peak_process_rss_bytes':self.peak_rss,'memory_scope':'Python evaluator plus native server RSS'})
