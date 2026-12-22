"""Bound the private test jobs and record only their own local UDP sockets."""
import ctypes as ct
import json
import threading
import time

import psutil
import win32job


class Memory(ct.Structure):
    _fields_ = [("size", ct.c_ulong), ("load", ct.c_ulong)] + [
        (key, ct.c_ulonglong) for key in "total avail commit headroom virtual free extended".split()]


def memory():
    row = Memory()
    row.size = ct.sizeof(row)
    if not ct.windll.kernel32.GlobalMemoryStatusEx(ct.byref(row)):
        raise OSError("Cannot verify memory reserve")
    return row.avail // 1048576, row.headroom // 1048576
