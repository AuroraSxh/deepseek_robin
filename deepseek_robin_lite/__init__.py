"""DeepSeek Robin-lite scientific discovery agent."""

from pathlib import Path

__version__ = Path(__file__).with_name("VERSION").read_text(encoding="utf-8").strip()

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.runner import run_next_cycle, run_robin_lite

__all__ = [
    "DeepSeekSettings",
    "RobinLiteConfiguration",
    "run_robin_lite",
    "run_next_cycle",
    "__version__",
]
