"""Frozen workstation hashes for historical campaigns."""

from ..common import Record, ensure

PIN = {
    "rootfs_sha256": "2c306abc3317f4b2b642881790b5f2cd227bbad8f0bbe447657c2baef011fff0",
    "model_sha256": "a90f21c70921458da108357979c21fbd076e5064de3e162476c308f379005424",
    "template_sha256": "32bf2564d2245b98298677d3ac2332ab50bc3279740c13c3974689464b38aa3c",
    "schema_sha256": "207a4c6a8ec533eea1c1d01a65fcd185aebce383bd60f05cd33b43e7dc30a0ff",
}

# Base rootfs hashes accepted for evaluation runs, with the evidence that verified them.
VERIFIED_IMAGES = {
    "2c306abc3317f4b2b642881790b5f2cd227bbad8f0bbe447657c2baef011fff0": (
        "Requalified 2026-12-14 against Phase 6 and 7 with same-code controls on the "
        "previous image (tag requal-737c85a-current-inside, commit b2da433). "
        "Gate accepted by the project owner."
    ),
}

# The helpers baked into the rootfs that PIN["rootfs_sha256"] names. A test compares
# these with the source, so a helper change cannot ship without rebuilding the rootfs
# on the reference workstation (python3 -m agent_harness phase2) and updating both.
ROOTFS_HELPERS = {
    "inside.py": "3c03349020421be74fedc27d129059ebda6738076968fc845f2e7ef39d8419d1",
    "tool_helper.py": "d67c35a76289ab13901823aa51649b060427192d541b11edbf07ae8a0d0ec9a1",
}


def qualify(devices: Record) -> Record:
    ensure(set(devices) == {"0", "1"}, "two visible GPUs required")
    ensure(
        all(v["free"] >= 13200 for v in devices.values()),
        "release existing GPU model before running the suite",
    )
    return dict(template_sha256=PIN["template_sha256"], build="b13237-e985837fb")


def verify_load(before: Record, after: Record, empty_tokens: int) -> None:
    ensure(empty_tokens == 734, "fixed prompt or schema overhead drift")
    ensure(
        all(
            after[i]["used"] - before[i]["used"] > 1024 and after[i]["free"] >= 1024
            for i in ("0", "1")
        ),
        "GPU split or headroom check failed",
    )
