"""Isolated worker process for executing a restricted pure-Python function."""
import builtins
import importlib
import json
import sys


ALLOWED_MODULES = frozenset({
    "decimal",
    "math",
    "fractions",
    "typing",
    "statistics",
    "re",
    "collections",
    "itertools",
    "functools",
    "datetime",
})


def _apply_os_limits():
    """Apply OS-level process/memory limits inside the worker process."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
            JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
            JobObjectExtendedLimitInformation = 9

            job = kernel32.CreateJobObjectW(None, None)
            if job:
                info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
                info.BasicLimitInformation.LimitFlags = (
                    JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                    | JOB_OBJECT_LIMIT_PROCESS_MEMORY
                    | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                )
                info.BasicLimitInformation.ActiveProcessLimit = 1
                info.ProcessMemoryLimit = 128 * 1024 * 1024
                kernel32.SetInformationJobObject(
                    job,
                    JobObjectExtendedLimitInformation,
                    ctypes.byref(info),
                    ctypes.sizeof(info),
                )
                kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess())
                return job
        except Exception:
            return None
    else:
        try:
            import resource

            mem_limit = 128 * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (mem_limit, mem_limit))
            resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
        except Exception:
            pass
    return None


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level != 0 or name not in ALLOWED_MODULES:
        raise ImportError(f"Import of '{name}' is not permitted in the custom verifier.")
    if fromlist:
        for item in fromlist:
            if isinstance(item, str) and item.startswith("_"):
                raise ImportError("Importing private attributes is not permitted.")
    return importlib.import_module(name)


def _safe_type(obj):
    return builtins.type(obj)


SAFE_BUILTINS = {
    "__import__": _safe_import,
    "abs": builtins.abs,
    "all": builtins.all,
    "any": builtins.any,
    "bin": builtins.bin,
    "bool": builtins.bool,
    "bytes": builtins.bytes,
    "chr": builtins.chr,
    "dict": builtins.dict,
    "divmod": builtins.divmod,
    "enumerate": builtins.enumerate,
    "filter": builtins.filter,
    "float": builtins.float,
    "format": builtins.format,
    "frozenset": builtins.frozenset,
    "hex": builtins.hex,
    "int": builtins.int,
    "isinstance": builtins.isinstance,
    "issubclass": builtins.issubclass,
    "iter": builtins.iter,
    "len": builtins.len,
    "list": builtins.list,
    "map": builtins.map,
    "max": builtins.max,
    "min": builtins.min,
    "next": builtins.next,
    "oct": builtins.oct,
    "ord": builtins.ord,
    "pow": builtins.pow,
    "range": builtins.range,
    "repr": builtins.repr,
    "reversed": builtins.reversed,
    "round": builtins.round,
    "set": builtins.set,
    "slice": builtins.slice,
    "sorted": builtins.sorted,
    "str": builtins.str,
    "sum": builtins.sum,
    "tuple": builtins.tuple,
    "type": _safe_type,
    "zip": builtins.zip,
    "Exception": builtins.Exception,
    "ArithmeticError": builtins.ArithmeticError,
    "AssertionError": builtins.AssertionError,
    "IndexError": builtins.IndexError,
    "KeyError": builtins.KeyError,
    "LookupError": builtins.LookupError,
    "OverflowError": builtins.OverflowError,
    "RuntimeError": builtins.RuntimeError,
    "TypeError": builtins.TypeError,
    "ValueError": builtins.ValueError,
    "ZeroDivisionError": builtins.ZeroDivisionError,
}


def _normalize_value(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return {"__type__": "float", "repr": repr(value)}
        return value
    if isinstance(value, list):
        return [_normalize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _normalize_value(v) for k, v in value.items()}
    return {"__type__": builtins.type(value).__name__, "repr": repr(value)}


def _observe(fn, args):
    try:
        result = fn(*args)
        return {"return": _normalize_value(result)}
    except Exception as error:
        return {"error": builtins.type(error).__name__, "message": str(error)}


def main():
    _job_handle = _apply_os_limits()
    payload = json.load(sys.stdin)
    source = payload["source"]
    func_name = payload["function"]
    cases = payload["cases"]

    namespace = {"__builtins__": SAFE_BUILTINS}
    compiled = compile(source, "<custom_candidate>", "exec")
    exec(compiled, namespace, namespace)
    target = namespace.get(func_name)
    if not callable(target):
        raise ValueError(f"Function '{func_name}' not found.")

    observations = [_observe(target, case["args"]) for case in cases]
    print(json.dumps(observations))


if __name__ == "__main__":
    main()
