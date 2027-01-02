"""Separate process for native replay. Consumes synthetic contexts over stdin."""
import json
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.conditional import ConditionalWorker
from core import compute


def run():
    if len(sys.argv)>3:
        compute.CUDA_LIBS=Path(sys.argv[3])
    worker=ConditionalWorker(Path(sys.argv[1]),sys.argv[2],cpu_only=len(sys.argv)>4 and sys.argv[4]=="1")
    worker.start()
    if not worker.ready.wait(20):
        raise RuntimeError(worker.last_error)
    def polling():
        while not worker.done.wait(.012):
            worker.poll()
    t=threading.Thread(target=polling,daemon=True)
    t.start()
    try:
        print("Device",worker.device,worker.threads,worker.fallback,file=sys.stderr,flush=True)
        start=time.process_time()
        print("ready",flush=True)
        for line in sys.stdin:
            scope,prompt=json.loads(line)
            worker.context(scope,prompt,reset=True,allow_pairs=True)
            print("ack",flush=True)
    finally:
        print("Worker CPU s",round(time.process_time()-start,4),file=sys.stderr)
        worker.stop()
        t.join()
    if worker.last_error:
        raise RuntimeError(worker.last_error)


if __name__=="__main__":
    run()
