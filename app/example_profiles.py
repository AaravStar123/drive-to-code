# Python 3.11+; app/example_profiles.py; downloadable, inspection-only PID examples.
"""Build portable example profiles without reading or changing active settings."""
import copy

from .pid_profile import analyze_source
from .settings import DEFAULTS, ROOT

BLOCKS_PID_PATH = ROOT / "hub" / "examples" / "blocks_pid.py"


def blocks_profile():
    source = BLOCKS_PID_PATH.read_text(encoding="utf8")
    analysis = analyze_source(source)
    values = copy.deepcopy(DEFAULTS)
    values.pop("pid_file")
    values["pid"].update({"name": "Blocks P controller", "source": source,
                          "distance_unit": "degrees", "source_ports": analysis["source_ports"],
                          "startup_calls": []})
    values["hub"].update({"left_port": analysis["source_ports"]["left"],
                          "right_port": analysis["source_ports"]["right"]})
    values["attachments"].update({"att1_port": analysis["source_ports"]["attachment_1"],
                                  "att2_port": analysis["source_ports"]["attachment_2"],
                                  "att_max_deg": analysis["constants"]["ATT_MAX_DEG"]})
    for name in values["calibration"]:
        if name in analysis["constants"]:
            values["calibration"][name] = analysis["constants"][name]
    return values
