"""Wait for a submitted VM operation without ever resubmitting it."""
from pyVmomi import vim, vmodl

from sessions import SessionError, TaskUncertain, wait_task


def complete(task):
    try:
        try:
            return wait_task(task)
        except OSError:
            # A lost poll response is safe to reconcile against the same task.
            return wait_task(task)
    except vim.fault.NotAuthenticated:
        raise TaskUncertain(task._moId) from None
    except vmodl.MethodFault as fault:
        raise SessionError(f"Task {task._moId} failed ({type(fault).__name__}).") from None
    except Exception:
        raise TaskUncertain(task._moId) from None
