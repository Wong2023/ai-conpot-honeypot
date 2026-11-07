"""Validate the Windows provider-worker import path without contacting an API.

Launch with PYTHONPATH set to this repository's qualification directory and
python -m drumboiler_joint_v1.spawn_check. The active checkout has a different
regular qualification package, so the top-level drumboiler_joint_v1 name matters.
"""

import json
import multiprocessing
from pathlib import Path

from . import gpt41_validation as g


def child(pipe):
    import openai
    pipe.send({"contract":str(Path(g.c.__file__).resolve()), "sdk":openai.__version__})
    pipe.close()


def main():
    context = multiprocessing.get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    process = context.Process(target=child, args=(writer,))
    try:
        process.start()
        writer.close()
        if not reader.poll(15):
            raise RuntimeError("Worker import preflight timed out")
        result = reader.recv()
        process.join(5)
        assert process.exitcode == 0
        assert result["contract"] == str((g.WORKTREE / "conpot/core/drumboiler_contract.py").resolve())
        print(json.dumps({"status":"passed", "model_calls":0, **result}))
    finally:
        if process.is_alive():
            process.terminate(); process.join(5)
        reader.close(); writer.close()


if __name__ == "__main__":
    main()
