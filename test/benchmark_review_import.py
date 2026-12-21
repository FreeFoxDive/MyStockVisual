"""Offline Windows import benchmark. Run in a fresh process, never inside a live server."""
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import sys
import tempfile

VISUAL = Path(__file__).resolve().parents[1]
ARCHIVE = VISUAL.parent / "data/kline_history"


def limit_process():
    """Keep the job handle until this single test process exits."""
    size = ctypes.c_size_t
    qword = ctypes.c_uint64

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("process_time", qword), ("job_time", qword), ("flags", wintypes.DWORD),
            ("ws_min", size), ("ws_max", size), ("active", wintypes.DWORD),
            ("affinity", size), ("priority", wintypes.DWORD), ("scheduler", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimits), ("io", qword * 6), ("process_max", size),
            ("job_max", size), ("process_peak", size), ("job_peak", size),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    job = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))
    process = wintypes.HANDLE(kernel.GetCurrentProcess())
    info = ExtendedLimits()
    info.basic.flags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
    info.process_max = 400 << 20
    args = (job, 9, ctypes.byref(info), ctypes.sizeof(info))
    if not kernel.SetInformationJobObject(*args) or not kernel.AssignProcessToJobObject(job, process):
        raise ctypes.WinError(ctypes.get_last_error())

    def report(label):
        import psutil
        if not kernel.QueryInformationJobObject(*args, None):
            raise ctypes.WinError(ctypes.get_last_error())
        rss = psutil.Process().memory_info().peak_wset
        print(f"{label}  commitment {info.process_peak / 2**20:.2f} MiB  working set {rss / 2**20:.2f} MiB")
    return report


def exercise(temp, report):
    sys.path.insert(0, str(VISUAL))
    import app  # Apply the normal service environment before numpy is loaded.
    import factors
    import review_history
    import security
    import trades

    factors.CACHE_DIR = temp
    trades.init_db(temp / "test.sqlite3")
    client = app.create_app().test_client()
    uid = trades.create_user("benchmark", "local-test-only")
    client.set_cookie(security.SESSION_COOKIE, trades.create_session(uid)[0])
    client.get("/api/auth/me")
    headers = {"X-Review-User": str(uid)}

    def get(path):
        response = client.get("/api/review-history" + path, headers=headers)
        if response.status_code != 200:
            raise RuntimeError(response.get_json())
        return response.get_json()

    paths = sorted((ARCHIVE / "raw/cn/1m/qm1/2007").glob("*.QM1"))
    if len(paths) != 2:
        raise RuntimeError("需要已验证的 2007 年上下半年两个原包")
    report("baseline")
    for n in range(6):
        data = review_history.import_qm1(paths, user="benchmark", symbol="000001.SH",
                                         start="2007-01-04", end="2007-12-28",
                                         volume_unit="手", amount_unit="元")
        key, cov = data["id"], data["coverage"]
        assert (cov["bars"], cov["days"], len(cov["missing"])) == (56640, 236, 6), json.dumps(cov)
        selected = get(f"/datasets/{key}/bars?start=2007-06-14&end=2007-06-21")["bars"]
        assert len(selected) == 1440 and selected[-1]["time"] == "2007-06-21 15:00"
        report(f"round {n + 1}, {data['parts']} parts")
        if n < 5:
            # This is the disposable temporary DB. Exercise a fresh import every round.
            review_history.remove(uid, key)

    after = ""
    count = 0
    while True:
        page = get(f"/datasets/{key}/bars?after={after}")
        assert 0 < len(page["bars"]) <= review_history.PAGE
        count += len(page["bars"])
        if not page["hasMore"]:
            break
        after = page["bars"][-1]["time"]
    assert count == 56640
    report("one year, paged reads")


if __name__ == "__main__":
    if sys.platform != "win32":
        raise SystemExit("Windows only. Use a memory-limited test container on Linux.")
    with tempfile.TemporaryDirectory() as folder:
        exercise(Path(folder), limit_process())
