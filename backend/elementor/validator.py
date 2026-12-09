"""Structural validation of generated Elementor documents (pre-export / pre-preview gate)."""
import re
from .profiles import ElementorProfile

HEX7 = re.compile(r"^[0-9a-f]{7}$")
WIDGETS = {"heading", "text-editor", "image", "button", "icon", "html", "counter"}


def validate_document(elements: list[dict], profile: ElementorProfile | None = None) -> list[str]:
    errs: list[str] = []; seen: set[str] = set()

    def walk(el: dict, path: str):
        eid = el.get("id")
        if not isinstance(eid, str) or not HEX7.match(eid): errs.append(f"{path}: bad id {eid!r}")
        elif eid in seen: errs.append(f"{path}: duplicate id {eid}")
        else: seen.add(eid)
        et = el.get("elType")
        if et not in ("container", "widget"): errs.append(f"{path}: bad elType {et!r}")
        st = el.get("settings")
        if not isinstance(st, dict): errs.append(f"{path}: settings must be object"); st = {}
        if et == "widget":
            if el.get("widgetType") not in WIDGETS: errs.append(f"{path}: unknown widget {el.get('widgetType')!r}")
            if el.get("elements"): errs.append(f"{path}: widget has children")
        if profile is not None and et == "container":
            if st.get("container_type") == "grid" and not profile.grid_containers:
                errs.append(f"{path}: grid container not supported by Elementor {profile.version}")
        for i, c in enumerate(el.get("elements", [])): walk(c, f"{path}/{i}")

    for i, e in enumerate(elements): walk(e, f"[{i}]")
    return errs
