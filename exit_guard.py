"""Exit evidence for launcher-owned processes. Never find or terminate by name."""
from pathlib import Path
import time
import uuid
import win32event
import win32job

if __package__:
    from .profiles import record
else:
    from profiles import record


def owned_job():
    job=win32job.CreateJobObject(None,"Civ6LowLoad_"+uuid.uuid4().hex)
    key=win32job.JobObjectExtendedLimitInformation
    info=win32job.QueryInformationJobObject(job,key)
    info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job,key,info)
    return job


def bind(job,process):
    win32job.AssignProcessToJobObject(job,process)
    if not win32job.IsProcessInJob(process,job):
        raise RuntimeError("Game process was not attached to the controller job")
