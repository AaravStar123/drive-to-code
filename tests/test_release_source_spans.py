# Python 3.11+; tests/test_release_source_spans.py; offline source-edit regressions.
# ruff: noqa: S102 - execution is limited to controlled marker-only exports.
import ast

import pytest

from app.code_generator import build_program
from app.pid_profile import source_span, validate_profile
from app.route_model import Movement, Route

NEWLINES = [pytest.param("\n", id="lf"), pytest.param("\r\n", id="crlf"), pytest.param("\r", id="cr")]
SEPARATORS = [pytest.param(chr(code), id=f"u{code:04x}")
              for code in (0x0B, 0x0C, 0x1C, 0x1D, 0x1E, 0x85, 0x2028, 0x2029)]


def configure_marker_profile(settings, source):
    settings.data["pid"] = validate_profile({
        "source": source, "constants": {"GAIN": 3.25}, "functions": {"drive": "travel"},
    })
    settings.section("codegen")["reset_gyro_at_start"] = False
    settings.section("startup").update(att1_mode="none", att2_mode="none")


@pytest.mark.parametrize("newline", NEWLINES)
@pytest.mark.parametrize("separator", SEPARATORS)
def test_full_export_preserves_literal_separators_and_semicolon_neighbors(settings, newline, separator):
    literal = f"é{separator}😀"
    source = newline.join([
        f'DOC="{literal}"; GAIN=1; KEEP="keep;é😀"',
        "events=[]",
        "def travel(distance,speed,heading): events.append((DOC,GAIN,KEEP,distance))",
        "def run5(): events.append('old mission')",
        'run5(); AFTER="after;é😀"',
        "",
    ])
    configure_marker_profile(settings, source)
    route = Route("Literal marker")
    route.add(Movement(type="forward", distance_cm=2))

    exported = build_program(source, route, settings)
    namespace = {}
    exec(exported.text, namespace)

    assert namespace["DOC"] == literal
    assert namespace["GAIN"] == 3.25
    assert namespace["KEEP"] == "keep;é😀"
    assert namespace["AFTER"] == "after;é😀"
    assert namespace["events"] == [(literal, 3.25, "keep;é😀", 2)]
    assert f'DOC="{literal}"; GAIN=3.25; KEEP="keep;é😀"' in exported.text
    assert 'pass; AFTER="after;é😀"' in exported.text
    assert settings.section("pid")["source"] == source


@pytest.mark.parametrize("newlines", [
    pytest.param(("\n",) * 3, id="lf"),
    pytest.param(("\r\n",) * 3, id="crlf"),
    pytest.param(("\r",) * 3, id="cr"),
    pytest.param(("\r\n", "\r", "\n"), id="mixed"),
])
def test_full_export_multiline_spans_keep_utf8_columns_and_physical_newlines(settings, newlines):
    first, second, third = newlines
    doc = f'"""é\u2028😀{first}GAIN=99\u2029keep\f{second}"""'
    expression = f"1 +{second} 2 +{third} 3"
    source = (
        f'{doc}{third}PREFIX="é😀\v"; GAIN = ({expression}); KEEP="é😀"{first}'
        f'GAIN: float = 7; AFTER="unchanged\u2028é😀"'
    )
    tree = ast.parse(source)
    gain = next(node for node in tree.body if isinstance(node, ast.Assign) and node.targets[0].id == "GAIN")
    start, end = source_span(source, gain.value)
    assert source[start:end] == expression
    assert gain.value.end_lineno == gain.value.lineno + 2
    after = tree.body[-1].value
    start, end = source_span(source, after)
    assert source[start:end] == '"unchanged\u2028é😀"'

    configure_marker_profile(settings, source)
    exported = build_program(source, Route("Multiline marker"), settings)
    namespace = {}
    exec(exported.text, namespace)

    assert namespace["__doc__"] == "é\u2028😀\nGAIN=99\u2029keep\f\n"
    assert namespace["PREFIX"] == "é😀\v"
    assert namespace["GAIN"] == 3.25
    assert namespace["KEEP"] == "é😀"
    assert namespace["AFTER"] == "unchanged\u2028é😀"
    expected = source.replace(expression, "3.25").replace("GAIN: float = 7", "GAIN: float = 3.25")
    assert expected in exported.text
    assert settings.section("pid")["source"] == source
