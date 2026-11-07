"""Read-only checks of returned adapter; no model loading or generation."""
import csv
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
from pathlib import Path

os.environ['HF_HUB_OFFLINE'] = '1'
os.environ['TRANSFORMERS_OFFLINE'] = '1'
os.environ['TOKENIZERS_PARALLELISM'] = 'false'
import numpy as np
from safetensors import safe_open
from tokenizers import Tokenizer

ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parent.parent
SNAPSHOT = ROOT / 'snapshot' / '17497bda50d9ed9acf7ad91d2f8156f6f5168b41'
HANDOFF = REPO_ROOT / 'artifacts/drumboiler-dataset-20261104-v2/handoff'
BASE = ROOT / 'base_metadata'
adapter = json.loads((SNAPSHOT / 'adapter_config.json').read_text())
base = json.loads((BASE / 'config.json').read_text())
base_repo = json.loads((BASE / 'repository.json').read_text())
report = {
    'scope': 'file integrity, adapter tensor structure/numerics and tokenizer/prompt checks; no inference',
    'dataset_provenance': 'User confirmed corrected v2 on 2026-11-05; no training notebook or manifest uploaded',
    'adapter_config': adapter,
    'base_checked': {'repository': base_repo['id'], 'revision': base_repo['sha'],
                     'training_revision_confirmed': False},
    'versions': {n: importlib.metadata.version(n) for n in
                 ['numpy', 'safetensors', 'tokenizers', 'transformers']},
}

# Check every expected LoRA A/B matrix against the declared base architecture.
hidden, intermediate = base['hidden_size'], base['intermediate_size']
kv = base['num_key_value_heads'] * base['head_dim']
rank = adapter['r']
dimensions = {'q_proj': (hidden, hidden), 'k_proj': (kv, hidden),
              'v_proj': (kv, hidden), 'o_proj': (hidden, hidden),
              'gate_proj': (intermediate, hidden), 'up_proj': (intermediate, hidden),
              'down_proj': (hidden, intermediate)}
expected = {}
for layer in range(base['num_hidden_layers']):
    for module, (out_size, in_size) in dimensions.items():
        group = 'self_attn' if module in {'q_proj', 'k_proj', 'v_proj', 'o_proj'} else 'mlp'
        prefix = f'base_model.model.model.layers.{layer}.{group}.{module}'
        expected[prefix + '.lora_A.weight'] = [rank, in_size]
        expected[prefix + '.lora_B.weight'] = [out_size, rank]
tensor_stats = []
with safe_open(SNAPSHOT / 'adapter_model.safetensors', framework='numpy') as weights:
    actual_keys = set(weights.keys())
    assert actual_keys == set(expected), {'missing': sorted(set(expected) - actual_keys),
                                          'extra': sorted(actual_keys - set(expected))}
    for key in sorted(actual_keys):
        value = weights.get_tensor(key)
        assert list(value.shape) == expected[key], key
        finite = bool(np.isfinite(value).all())
        assert finite, key
        nonzero = int(np.count_nonzero(value))
        assert nonzero > 0, key
        tensor_stats.append({'name': key, 'shape': list(value.shape), 'dtype': str(value.dtype),
                             'parameters': int(value.size), 'nonzero': nonzero,
                             'all_finite': finite, 'min': float(value.min()), 'max': float(value.max()),
                             'l2_norm': float(np.linalg.norm(value.astype(np.float64)))})
(ROOT / 'tensor_inventory.json').write_text(json.dumps(tensor_stats, indent=2), encoding='utf-8')
report['tensors'] = {'count': len(tensor_stats), 'parameters': sum(t['parameters'] for t in tensor_stats),
                     'layers': base['num_hidden_layers'], 'modules_per_layer': len(dimensions),
                     'all_expected_keys_and_shapes': True, 'all_finite': True,
                     'all_tensors_nonzero': True, 'dtypes': sorted({t['dtype'] for t in tensor_stats}),
                     'interpretation': 'Nonzero B matrices are consistent with adaptation; they do not prove training quality or provenance.'}
print('TENSORS', json.dumps(report['tensors']), flush=True)

tokenizer = Tokenizer.from_file(str(SNAPSHOT / 'tokenizer.json'))
tokenizer.no_padding()
tokenizer.no_truncation()
tokenizer_config = json.loads((SNAPSHOT / 'tokenizer_config.json').read_text())
tokenizer_sha = hashlib.sha256((SNAPSHOT / 'tokenizer.json').read_bytes()).hexdigest()
base_tokenizer = next(x for x in base_repo['siblings'] if x['rfilename'] == 'tokenizer.json')
specials = {k: {'token': tokenizer_config[k], 'id': tokenizer.token_to_id(tokenizer_config[k])}
            for k in ['bos_token', 'eos_token', 'pad_token']}
assert specials['bos_token']['id'] == base['bos_token_id']
assert specials['eos_token']['id'] == base['eos_token_id']
assert specials['pad_token']['id'] == base['pad_token_id']
assert tokenizer.get_vocab_size(with_added_tokens=True) == base['vocab_size']
assert tokenizer_sha == base_tokenizer['lfs']['sha256']
report['tokenizer'] = {'sha256': tokenizer_sha, 'identical_to_declared_base_current_revision': True,
                       'vocab_size': tokenizer.get_vocab_size(with_added_tokens=True),
                       'special_tokens': specials, 'tokenizer_class': tokenizer_config['tokenizer_class'],
                       'chat_template_present': bool(tokenizer_config.get('chat_template'))}

spec = importlib.util.spec_from_file_location('handoff_contract', HANDOFF / 'drumboiler_contract.py')
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)
active_contract = Path(r'C:\Users\minns\.codex\worktrees\conpot-1-api-release\Ai Honeypot\conpot\core\drumboiler_contract.py')
report['active_contract_matches_handoff_bytes'] = active_contract.read_bytes() == (HANDOFF / 'drumboiler_contract.py').read_bytes()

def summarize(values):
    return {'min': min(values), 'max': max(values), 'mean': sum(values) / len(values)}

report['datasets'] = {}
for split in ['train', 'validation']:
    prompt_lengths, full_lengths, completion_lengths = [], [], []
    bos_counts, eos_counts, prefix_mismatches = set(), set(), 0
    roundtrip_failures = 0
    with (HANDOFF / f'{split}.jsonl').open(encoding='utf-8') as source, \
            (HANDOFF / f'{split}.csv').open(encoding='utf-8', newline='') as csv_source:
        csv_reader = csv.DictReader(csv_source)
        for line, csv_row in zip(source, csv_reader, strict=True):
            row = json.loads(line)
            request = json.loads(csv_row['input_json'])
            result = json.loads(csv_row['target_json'])
            assert row['prompt'] == contract.render_prompt(request)
            assert json.loads(row['completion']) == result
            contract.validate_result(request, result)
            prompt_ids = tokenizer.encode(row['prompt'], add_special_tokens=True).ids
            full_ids = tokenizer.encode(row['prompt'] + row['completion'] + specials['eos_token']['token'],
                                        add_special_tokens=True).ids
            completion_ids = tokenizer.encode(row['completion'], add_special_tokens=False).ids
            prompt_lengths.append(len(prompt_ids))
            full_lengths.append(len(full_ids))
            completion_lengths.append(len(completion_ids) + 1)
            bos_counts.add(full_ids.count(specials['bos_token']['id']))
            eos_counts.add(full_ids.count(specials['eos_token']['id']))
            prefix_mismatches += int(full_ids[:len(prompt_ids)] != prompt_ids)
            roundtrip_failures += int(tokenizer.decode(prompt_ids, skip_special_tokens=True) != row['prompt'])
    stats = {'rows': len(prompt_lengths), 'prompt_tokens_including_bos': summarize(prompt_lengths),
             'completion_tokens_including_eos': summarize(completion_lengths),
             'combined_tokens_including_bos_eos': summarize(full_lengths),
             'prompts_exceeding_4096_with_1024_reserved': sum(n + 1024 > 4096 for n in prompt_lengths),
             'completions_exceeding_1024': sum(n > 1024 for n in completion_lengths),
             'combined_exceeding_4096': sum(n > 4096 for n in full_lengths),
             'bos_counts': sorted(bos_counts), 'eos_counts': sorted(eos_counts),
             'prompt_prefix_mismatches': prefix_mismatches, 'prompt_roundtrip_failures': roundtrip_failures,
             'prompt_contract_and_target_schema_valid': True}
    report['datasets'][split] = stats
    print(split.upper(), json.dumps(stats), flush=True)

# Reproduce local loader compatibility without downloading or executing model code.
from transformers import AutoTokenizer, PreTrainedTokenizerFast
try:
    loaded = AutoTokenizer.from_pretrained(str(SNAPSHOT), local_files_only=True, trust_remote_code=False)
    report['local_autotokenizer'] = {'loaded': True, 'class': type(loaded).__name__}
except Exception as error:
    report['local_autotokenizer'] = {'loaded': False, 'error_type': type(error).__name__, 'message': str(error)}
explicit = PreTrainedTokenizerFast(tokenizer_file=str(SNAPSHOT / 'tokenizer.json'),
                                  bos_token=specials['bos_token']['token'], eos_token=specials['eos_token']['token'],
                                  pad_token=specials['pad_token']['token'])
with (HANDOFF / 'validation.jsonl').open(encoding='utf-8') as source:
    sample = json.loads(next(source))['prompt']
report['explicit_fast_tokenizer'] = {'loaded': True, 'sample_ids_match':
                                    explicit.encode(sample) == tokenizer.encode(sample).ids}
report['inference'] = {'performed': False, 'reason': 'Base weights absent; only about 2.35GB RAM available and no CUDA in installed torch. Exact training base revision and training pipeline not supplied.'}
report['missing_training_evidence'] = ['exact base revision', 'training notebook/config and software versions',
                                       'training dataset manifest/hashes', 'training logs and validation predictions',
                                       'actual training prompt/completion masking and BOS/EOS/truncation settings']
report['status'] = 'artifact integrity and structural checks passed; numerical model behavior not evaluated'
(ROOT / 'verification.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
print('LOCAL_AUTO_TOKENIZER', json.dumps(report['local_autotokenizer']), flush=True)
print('EXPLICIT_FAST_TOKENIZER', json.dumps(report['explicit_fast_tokenizer']), flush=True)
print('REPORT', str(ROOT / 'verification.json'), flush=True)
