"""Windows 10+/Server 2016+ probe owned by the supervising service process.

JOB_LIST binds the child during CreateProcess, before any child instruction.
Only the parent holds the unnamed, non-inheritable Job handle: forced parent
termination closes it in the kernel and kills the probe, including blocked I/O.
An unsupported/restricted Job environment fails closed; there is no Popen fallback.
"""
import ctypes as c
from ctypes import wintypes as t
import math
import os
from pathlib import Path
import subprocess
import sys
import sysconfig


class Basic(c.Structure):
    _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", t.DWORD), ("min_ws", c.c_size_t), ("max_ws", c.c_size_t), ("processes", t.DWORD), ("affinity", c.c_size_t), ("priority", t.DWORD), ("scheduling", t.DWORD)]


class IO(c.Structure):
    _fields_ = [(name, c.c_uint64) for name in ("read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")]


class Extended(c.Structure):
    _fields_ = [("basic", Basic), ("io", IO), ("process_memory", c.c_size_t), ("job_memory", c.c_size_t), ("peak_process", c.c_size_t), ("peak_job", c.c_size_t)]


class Startup(c.Structure):
    _fields_ = [("cb", t.DWORD), ("reserved", t.LPWSTR), ("desktop", t.LPWSTR), ("title", t.LPWSTR), ("x", t.DWORD), ("y", t.DWORD), ("xsize", t.DWORD), ("ysize", t.DWORD), ("xchars", t.DWORD), ("ychars", t.DWORD), ("fill", t.DWORD), ("flags", t.DWORD), ("show", t.WORD), ("reserved_size", t.WORD), ("reserved_bytes", c.c_void_p), ("stdin", t.HANDLE), ("stdout", t.HANDLE), ("stderr", t.HANDLE)]


class StartupEx(c.Structure):
    _fields_ = [("startup", Startup), ("attributes", c.c_void_p)]


class ProcessInfo(c.Structure):
    _fields_ = [("process", t.HANDLE), ("thread", t.HANDLE), ("pid", t.DWORD), ("tid", t.DWORD)]


def _kernel():
    k = c.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([c.c_void_p, t.LPCWSTR], t.HANDLE),
        "SetInformationJobObject": ([t.HANDLE, c.c_int, c.c_void_p, t.DWORD], t.BOOL),
        "GetCurrentProcess": ([], t.HANDLE),
        "DuplicateHandle": ([t.HANDLE, t.HANDLE, t.HANDLE, c.POINTER(t.HANDLE), t.DWORD, t.BOOL, t.DWORD], t.BOOL),
        "InitializeProcThreadAttributeList": ([c.c_void_p, t.DWORD, t.DWORD, c.POINTER(c.c_size_t)], t.BOOL),
        "UpdateProcThreadAttribute": ([c.c_void_p, t.DWORD, c.c_size_t, c.c_void_p, c.c_size_t, c.c_void_p, c.c_void_p], t.BOOL),
        "DeleteProcThreadAttributeList": ([c.c_void_p], None),
        "CreateProcessW": ([t.LPCWSTR, t.LPWSTR, c.c_void_p, c.c_void_p, t.BOOL, t.DWORD, c.c_void_p, t.LPCWSTR, c.POINTER(StartupEx), c.POINTER(ProcessInfo)], t.BOOL),
        "WaitForSingleObject": ([t.HANDLE, t.DWORD], t.DWORD),
        "GetExitCodeProcess": ([t.HANDLE, c.POINTER(t.DWORD)], t.BOOL),
        "TerminateJobObject": ([t.HANDLE, t.UINT], t.BOOL),
        "CloseHandle": ([t.HANDLE], t.BOOL),
    }
    for name, (args, result) in signatures.items():
        method = getattr(k, name)
        method.argtypes, method.restype = args, result
    return k


def _checked(result):
    if not result:
        raise c.WinError(c.get_last_error())
    return result


class WindowsProbe:
    def __init__(self, fd, settings, env, *, script=None, output_fd=None, extra_args=()):
        import msvcrt
        self.k = k = _kernel()
        self.job = self.process = None
        inherited, attributes = [], None
        try:
            # NULL security attributes make this handle non-inheritable.
            self.job = _checked(k.CreateJobObjectW(None, None))
            limits = Extended()
            limits.basic.flags = 0x2000 | 0x100 | 0x8  # kill on close, memory, active process
            limits.basic.processes = 1
            limits.process_memory = settings.pdf_memory_bytes
            _checked(k.SetInformationJobObject(self.job, 9, c.byref(limits), c.sizeof(limits)))
            current = k.GetCurrentProcess()

            def duplicate(handle):
                result = t.HANDLE()
                _checked(k.DuplicateHandle(current, handle, current, c.byref(result), 0, True, 2))
                inherited.append(result.value)
                return result.value

            # Never toggle the caller's shared descriptor's inheritance bit.
            pdf_handle = duplicate(msvcrt.get_osfhandle(fd))
            with open(os.devnull, "r+b") as null:
                null_handle = duplicate(msvcrt.get_osfhandle(null.fileno()))
            output_handle = duplicate(msvcrt.get_osfhandle(output_fd)) if output_fd is not None else None
            handles = (t.HANDLE * len(inherited))(*inherited)
            jobs = (t.HANDLE * 1)(self.job)
            size = c.c_size_t()
            k.InitializeProcThreadAttributeList(None, 2, 0, c.byref(size))
            buffer = c.create_string_buffer(size.value)
            _checked(k.InitializeProcThreadAttributeList(buffer, 2, 0, c.byref(size)))
            attributes = buffer
            _checked(k.UpdateProcThreadAttribute(attributes, 0, 0x20002, handles, c.sizeof(handles), None, None))
            _checked(k.UpdateProcThreadAttribute(attributes, 0, 0x2000D, jobs, c.sizeof(jobs), None, None))
            startup = StartupEx()
            startup.startup.cb = c.sizeof(startup)
            startup.startup.flags = 0x100  # STARTF_USESTDHANDLES
            startup.startup.stdin = startup.startup.stdout = startup.startup.stderr = null_handle
            startup.attributes = c.cast(attributes, c.c_void_p)
            # Bypass Windows venv redirectors: the one process in the Job must
            # be the interpreter that actually owns the validation descriptor.
            interpreter = getattr(sys, "_base_executable", None) or sys.executable
            args = [interpreter, "-I", "-S", "-B", str(script or Path(__file__).with_name("pdf_probe.py")), str(pdf_handle), str(settings.pdf_max_pages), str(settings.pdf_memory_bytes), sysconfig.get_path("purelib")]
            if output_handle is not None:
                args.append(str(output_handle))
            args.extend(extra_args)
            command = c.create_unicode_buffer(subprocess.list2cmdline(args))
            environment = c.create_unicode_buffer("\0".join(f"{key}={value}" for key, value in sorted(env.items(), key=lambda item: item[0].upper())) + "\0\0")
            info = ProcessInfo()
            # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
            _checked(k.CreateProcessW(interpreter, command, None, None, True, 0x80000 | 0x400 | 0x8000000, environment, None, c.byref(startup), c.byref(info)))
            self.process, self.pid = info.process, info.pid
            k.CloseHandle(info.thread)
        except BaseException:
            self.close()
            raise
        finally:
            if attributes is not None:
                k.DeleteProcThreadAttributeList(attributes)
            for handle in inherited:
                k.CloseHandle(handle)

    def wait(self, timeout=None):
        milliseconds = 0xFFFFFFFF if timeout is None else min(math.ceil(timeout * 1000), 0xFFFFFFFE)
        status = self.k.WaitForSingleObject(self.process, milliseconds)
        if status == 258:
            raise subprocess.TimeoutExpired("PDF probe", timeout)
        if status != 0:
            raise c.WinError(c.get_last_error())
        code = t.DWORD()
        _checked(self.k.GetExitCodeProcess(self.process, c.byref(code)))
        return code.value

    def kill(self):
        _checked(self.k.TerminateJobObject(self.job, 1))

    def close(self):
        if self.job is not None:
            self.k.CloseHandle(self.job)
            self.job = None
        if self.process is not None:
            try:
                self.wait(timeout=5)
            finally:
                self.k.CloseHandle(self.process)
                self.process = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
