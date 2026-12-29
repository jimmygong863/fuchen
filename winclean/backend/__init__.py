import os
import sys

from .base import Backend  # noqa: F401


def get_backend(sim_root: str | None = None) -> Backend:
    """Windows 上默认用真机后端；指定 sim_root 或环境变量 WINCLEAN_SIM 时用模拟后端。"""
    sim_root = sim_root or os.environ.get("WINCLEAN_SIM")
    if sim_root or sys.platform != "win32":
        from .sim import SimBackend
        return SimBackend(sim_root or os.path.expanduser("~/.winclean_sim"))
    from .windows import WindowsBackend
    return WindowsBackend()
