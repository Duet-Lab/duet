"""One running backend per DuetData: the lifetime lock of `instance.py`."""

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import instance

HOLDER = textwrap.dedent("""
    import sys, time
    sys.path.insert(0, {backend!r})
    import instance
    from pathlib import Path
    instance.hold(Path({data!r}), 4242)
    print("held", flush=True)
    time.sleep(30)
""")


def _hold(backend: str, data: Path) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", HOLDER.format(backend=backend, data=str(data))],
                            stdout=subprocess.PIPE, text=True)


def test_a_second_backend_of_the_same_duet_data_is_refused(tmp_path: Path) -> None:
    backend = str(Path(instance.__file__).parent)
    with _hold(backend, tmp_path) as holder:
        try:
            assert holder.stdout.readline().strip() == "held"
            record = json.loads(instance.lock_path(tmp_path).read_text(encoding="utf-8"))
            assert record == {"pid": holder.pid, "port": 4242}
            refused = subprocess.run([sys.executable, "-c", HOLDER.format(backend=backend, data=str(tmp_path))],
                                     capture_output=True, text=True, timeout=30)
            assert refused.returncode != 0 and "another backend" in refused.stderr
            assert str(holder.pid) in refused.stderr
        finally:
            holder.kill()
    # The lock goes with the process, however it ended.
    with _hold(backend, tmp_path) as again:
        try:
            assert again.stdout.readline().strip() == "held"
        finally:
            again.kill()
