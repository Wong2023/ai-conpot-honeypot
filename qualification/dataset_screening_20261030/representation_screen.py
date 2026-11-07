"""Bounded serialization screen; no inference or persisted training examples.

This is a proposed common format for screening, not a qualified plant contract.
Full consecutive history and full future input schedules avoid hiding inputs.
"""
import gzip
import hashlib
import json
from pathlib import Path

import numpy as np
from tokenizers import Tokenizer

ROOT = Path(__file__).resolve().parent
TOKENIZER = Path(r'C:\Users\minns\.codex\worktrees\conpot-1-migration\Ai Honeypot\qualification\evidence\prompt-study-02\tokenizer.json')
TOKENIZER_SHA256 = '6b9e4e7fb171f92fd137b777cc2714bf87d11576700a1dcd7a399e7bbe39537b'
SPECS = {
    'cstr': {'inputs': ['coolant_l_min'], 'outputs': ['concentration_mol_l', 'temperature_K'], 'dt_seconds': 6},
    'steamgen': {'inputs': ['fuel_scaled', 'air_scaled', 'level_reference_inches', 'load_disturbance'], 'outputs': ['pressure_PSI', 'oxygen_pct', 'drum_level', 'steam_kg_s'], 'dt_seconds': 3},
    'exchanger': {'inputs': ['liquid_flow'], 'outputs': ['outlet_temperature'], 'dt_seconds': 1},
}
SYSTEM = ('Predict measurements from process history and the supplied future input schedule. '
          'History rows are consecutive and contain relative seconds, inputs, then measurements in schema order. '
          'Future inputs are prescribed, not predictions. Return JSON rows containing relative seconds and '
          'measurements only. Do not change commands. Use no future measurements as input.')


def compact(obj):
    return json.dumps(obj, separators=(',', ':'), allow_nan=False)


def chat(user, answer=None):
    result = '<|begin_of_text|><|start_header_id|>system<|end_header_id|>\n\n' + SYSTEM
    result += '<|eot_id|><|start_header_id|>user<|end_header_id|>\n\n' + compact(user)
    result += '<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n\n'
    if answer is not None:
        result += compact(answer) + '<|eot_id|>'
    return result


def main():
    digest = hashlib.sha256(TOKENIZER.read_bytes()).hexdigest()
    assert digest == TOKENIZER_SHA256
    tok = Tokenizer.from_file(str(TOKENIZER))
    result = {
        'scope': 'Serialization only; no model execution, trained accuracy, causal sufficiency or approved runtime contract.',
        'tokenizer_sha256': digest,
        'format': 'Declared Llama chat wrapper; production template not reverified.',
        'history_rows': 31, 'future_rows': 10, 'anchor_stride_rows': 100,
        'decimal_places': 4, 'context_budget': 4096, 'output_reserve': 1536, 'safety_margin': 128,
        'semantics': 'Known recorded future inputs included explicitly; does not claim constant-command targets or future sensors available at runtime.',
        'causal_limit': 'Recorded future controls can depend on future feedback. This screen does not establish exogeneity or runtime availability of those schedules. Horizons differ across datasets and are not comparable accuracy tests.',
        'results': {},
    }
    for name, spec in SPECS.items():
        path = ROOT / 'physical' / (name + '.dat.gz')
        with gzip.open(path, 'rt') as stream:
            values = np.loadtxt(stream)
        assert np.isfinite(values).all()
        n_u = len(spec['inputs'])
        n_y = len(spec['outputs'])
        assert values.shape[1] == 1 + n_u + n_y
        counts = []
        for anchor in range(30, len(values)-10, 100):
            history = [[(i-anchor)*spec['dt_seconds'], *np.round(values[i, 1:], 4).tolist()] for i in range(anchor-30, anchor+1)]
            future = [[(i-anchor)*spec['dt_seconds'], *np.round(values[i, 1:1+n_u], 4).tolist()] for i in range(anchor+1, anchor+11)]
            answer = {'rows': [[(i-anchor)*spec['dt_seconds'], *np.round(values[i, 1+n_u:], 4).tolist()] for i in range(anchor+1, anchor+11)]}
            user = {'schema': spec, 'history': history, 'future_inputs': future}
            inp = len(tok.encode(chat(user), add_special_tokens=False).ids)
            total = len(tok.encode(chat(user, answer), add_special_tokens=False).ids)
            counts.append([inp, total-inp, total])
        a = np.array(counts)
        result['results'][name] = {
            'file_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'source_rows': len(values), 'sample_windows': len(counts), 'schema': spec,
            'history_seconds': 30*spec['dt_seconds'], 'future_seconds': 10*spec['dt_seconds'],
            'input_token_min_max': [int(a[:, 0].min()), int(a[:, 0].max())],
            'output_token_min_max': [int(a[:, 1].min()), int(a[:, 1].max())],
            'total_token_min_max': [int(a[:, 2].min()), int(a[:, 2].max())],
            'actual_fits_with_margin': int((a[:, 2]+128 <= 4096).sum()),
            'reserved_output_fits_with_margin': int((a[:, 0]+1536+128 <= 4096).sum()),
        }
    target = ROOT / 'representation_screen.json'
    target.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
