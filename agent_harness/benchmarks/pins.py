"""Frozen workstation hashes for historical campaigns."""

from ..common import Record, ensure

PIN = {
    "rootfs_sha256": "2920c9186f3e757d58f136372e5d793b4f16be7a88aff203a8c961638a56f54d",
    "model_sha256": "a90f21c70921458da108357979c21fbd076e5064de3e162476c308f379005424",
    "template_sha256": "32bf2564d2245b98298677d3ac2332ab50bc3279740c13c3974689464b38aa3c",
    "schema_sha256": "207a4c6a8ec533eea1c1d01a65fcd185aebce383bd60f05cd33b43e7dc30a0ff",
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
