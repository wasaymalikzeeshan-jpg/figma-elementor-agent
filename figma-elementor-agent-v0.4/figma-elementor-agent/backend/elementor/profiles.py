"""Version profiles: what the installed Elementor can do. Generator must consult this."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ElementorProfile:
    version: tuple[int, int, int]
    flex_containers: bool
    grid_containers: bool
    pro: bool = False

    @staticmethod
    def from_version(v: str, pro: bool = False) -> "ElementorProfile":
        parts = tuple(int(p) for p in (v.split(".") + ["0", "0"])[:3])
        return ElementorProfile(parts, parts >= (3, 16, 0), parts >= (3, 27, 0), pro)
