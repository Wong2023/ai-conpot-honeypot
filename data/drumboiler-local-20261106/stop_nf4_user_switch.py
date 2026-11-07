"""Stop only the identified task-owned worker at the user's request."""
import json
from datetime import datetime, timezone
from pathlib import Path
import psutil

root = Path(__file__).resolve().parent
run = root / 'numerical-checks-02-paged'
policy = json.loads((run / 'residency-amendment-v2.json').read_text())
process = psutil.Process(policy['target_pid'])
assert process.create_time() == policy['target_creation_time']
command = process.cmdline()
assert any(Path(x).resolve() == (root / 'continue_numerical_suite.py').resolve() for x in command if x.endswith('continue_numerical_suite.py'))
assert any(Path(x).resolve() == run.resolve() for x in command if 'numerical-checks-02-paged' in x)
record = {
    'utc': datetime.now(timezone.utc).isoformat(),
    'reason': 'User explicitly requested stopping NF4 evaluation and switching to the supplied GGUF model in the monitoring chat',
    'pid': process.pid, 'creation_time': process.create_time(),
    'target_script': str(root / 'continue_numerical_suite.py'),
    'action': 'Terminate this task-owned model worker; preserve all files and last progress snapshot',
    'other_applications_changed': False,
}
(run / 'user-stop-request.json').write_text(json.dumps(record, indent=2) + '\n')
process.terminate()
process.wait(timeout=30)
record['worker_exit_observed'] = True
(run / 'user-stop-result.json').write_text(json.dumps(record, indent=2) + '\n')
print('USER_REQUESTED_MODEL_STOP_CONFIRMED', process.pid)
