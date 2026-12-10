"""CPU / RAM of the worker and its FFmpeg children, GPU and VRAM through NVML."""

from __future__ import annotations

import os

import psutil

try:
    import pynvml
except ImportError:  # nvidia-ml-py not installed: GPU fields stay null
    pynvml = None


class ResourceSampler:
    def __init__(self, gpu_index: int = 0):
        self.proc = psutil.Process(os.getpid())
        self.ncpu = psutil.cpu_count() or 1
        self._known: dict[int, psutil.Process] = {}
        self.proc.cpu_percent(None)
        psutil.cpu_percent(None)
        self.gpu = None
        if pynvml is not None:
            try:
                pynvml.nvmlInit()
                self.gpu = pynvml.nvmlDeviceGetHandleByIndex(gpu_index)
            except pynvml.NVMLError:
                self.gpu = None

    def _tree(self) -> list[psutil.Process]:
        procs = [self.proc]
        try:
            for c in self.proc.children(recursive=True):
                p = self._known.get(c.pid)
                if p is None:
                    p = self._known[c.pid] = c
                    p.cpu_percent(None)
                procs.append(p)
        except psutil.Error:
            pass
        return procs

    def sample(self) -> dict:
        cpu = rss = 0.0
        alive = set()
        for p in self._tree():
            try:
                cpu += p.cpu_percent(None)
                rss += p.memory_info().rss
                alive.add(p.pid)
            except psutil.Error:
                continue
        self._known = {k: v for k, v in self._known.items() if k in alive}
        out = {
            "cpu_percent": round(min(cpu / self.ncpu, 100.0), 1),  # share of all logical cores, 0..100
            "system_cpu_percent": psutil.cpu_percent(None),
            "ram_bytes": int(rss),
            "system_ram_used_bytes": int(psutil.virtual_memory().used),
            "gpu_percent": None,
            "vram_used_bytes": None,
            "vram_total_bytes": None,
        }
        if self.gpu is not None:
            try:
                out["gpu_percent"] = float(pynvml.nvmlDeviceGetUtilizationRates(self.gpu).gpu)
                mem = pynvml.nvmlDeviceGetMemoryInfo(self.gpu)
                out["vram_used_bytes"], out["vram_total_bytes"] = int(mem.used), int(mem.total)
            except pynvml.NVMLError:
                pass
        return out
