#!/usr/bin/env python3
"""METU Power Lab KiCad library standards checker.

Checks symbol libraries (.kicad_sym) and footprint libraries (.pretty /
.kicad_mod) against HowToCreateNewDesign/DesignRules.md.

Usage:
    python tools/check_library.py PATH [PATH ...]   # files / .pretty folders
    python tools/check_library.py --all              # whole library
    python tools/check_library.py --changed origin/main
    python tools/check_library.py --list-rules

Only the Python 3 standard library is used. Exit code is 1 if any ERROR was
found (unless --exit-zero), otherwise 0. When GITHUB_ACTIONS=true the findings
are printed as GitHub Actions annotations.
"""

import argparse
import fnmatch
import json
import math
import os
import re
import subprocess
import sys
from collections import Counter, OrderedDict, defaultdict

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SYMBOLS_DIR = os.path.join(REPO_ROOT, "symbols")
FOOTPRINTS_DIR = os.path.join(REPO_ROOT, "footprints")

LIB_PREFIX = "METUPowerLab_"
MODEL_VAR = "${METUPOWERLAB_3D}/"

ERROR = "error"
WARNING = "warning"

# rule id -> (severity, short description). Severity is ERROR only for rules
# that are unambiguous in DesignRules.md and already satisfied by the library.
RULES = OrderedDict([
    ("parse", (ERROR, "File must be a valid KiCad S-expression file of the expected kind")),
    ("lib-name", (ERROR, "Library file/folder name must be METUPowerLab_Xxxxx_Yyyy (exact prefix, letters/digits/'-' segments)")),
    ("lib-name-style", (WARNING, "Name segments should start with an uppercase letter (Xxxxx_Yyyy style)")),
    ("sym-reference", (ERROR, "Reference must be a bare allowed prefix (R C L D Q U J Y F FB SW TP; #PWR/#FLG for power symbols, NT for net ties, JP for solder jumpers)")),
    ("sym-datasheet", (ERROR, "Datasheet field must not be blank")),
    ("sym-manufacturer", (ERROR, "Manufacturer field must be present (not required for power symbols and (in_bom no) parts)")),
    ("sym-manufacturer-empty", (WARNING, "Manufacturer field should not be empty")),
    ("sym-manufacturer-number", (WARNING, "Manufacturer Number field should be present and filled")),
    ("sym-description", (WARNING, "Description field should be present and filled")),
    ("field-name-spaces", (ERROR, "Field names must not have leading, trailing or doubled spaces")),
    ("field-name-near-duplicate", (WARNING, "Field name looks like a near-duplicate (case/spacing/plural/typo) of another field name in the library")),
    ("sym-keywords", (WARNING, "ki_keywords should be present, lowercase, without leading/trailing/doubled spaces")),
    ("sym-footprint-linkage", (ERROR, "Footprint and ki_fp_filters must not both be empty")),
    ("sym-footprint-ref", (ERROR, "Footprint field pointing at a METUPowerLab library must reference an existing footprint")),
    ("sym-footprint-format", (WARNING, "Footprint field should be LibraryNickname:FootprintName")),
    ("sym-fp-filter", (WARNING, "ki_fp_filters entries for METUPowerLab libraries should match at least one footprint")),
    ("sym-hidden-fields", (ERROR, "Footprint, Datasheet and Description fields must be hidden")),
    ("sym-visible-fields", (WARNING, "Only Reference, Value and the key rating fields (KEY_RATING_FIELDS) should be visible")),
    ("sym-flags", (WARNING, "Symbols should be (in_bom yes) (on_board yes) (exclude_from_sim no)")),
    ("sym-text-size", (WARNING, "Reference/Value text should be (size 1.27 1.27); visible rating fields (size 1 1)")),
    ("sym-body-style", (WARNING, "Body rectangles should use (stroke (width 0)) and fill background or none")),
    ("sym-pin-grid", (ERROR, "Pin connection points must be on the 1.27 mm grid")),
    ("sym-pin-number", (ERROR, "Every symbol pin must have a number")),
    ("sym-pin-duplicate", (WARNING, "A pin number should be used once per symbol (OK for Kelvin sense + force pins on one pad)")),
    ("sym-pin-pad", (ERROR, "Every symbol pin number must exist as a pad in the linked METUPowerLab footprint")),
    ("sym-pad-unused", (WARNING, "Every numbered copper pad of the linked footprint should have a symbol pin (else it gets no net)")),
    ("fp-file-name", (ERROR, ".kicad_mod names must not contain spaces or be 'Untitled', and must live in a .pretty folder")),
    ("fp-name-mismatch", (WARNING, "Footprint name inside the file should match the file name")),
    ("fp-3d-model-path", (ERROR, "3D model paths must not be absolute or relative paths; use ${METUPOWERLAB_3D}/...")),
    ("fp-3d-model-var", (WARNING, "3D model paths should use ${METUPOWERLAB_3D}/ rather than another variable (e.g. ${KICAD10_3DMODEL_DIR})")),
    ("fp-3d-model-missing", (WARNING, "3D model file referenced by the footprint should exist in 3dmodels/powerlab.3dshapes")),
    ("fp-3d-model-none", (WARNING, "Component footprints should have a 3D model")),
    ("fp-attr", (ERROR, "(attr smd|through_hole) must match the signal pad types (np_thru_hole ignored)")),
    ("fp-pad-mask-margin", (WARNING, "Every pad should have (solder_mask_margin 0.1)")),
    ("fp-silk-width", (WARNING, "Silkscreen body outline (fp_line/fp_rect on SilkS) should be width 0.1")),
    ("fp-ref-text", (WARNING, "Reference text should be (size 1 1) (thickness 0.1)")),
    ("fp-value-text", (WARNING, "Value text should be (size 1 1) (thickness 0.15)")),
    ("fp-courtyard-keepout", (WARNING, "Courtyard / keepout only allowed for RF/magnetic sensitive areas (and the between-pads keepout of inductors)")),
    ("fp-inductor-keepout", (WARNING, "Inductor footprints with >= 0.6 mm between their pads need an F.Cu keepout (no tracks/vias/copper pour) between the pads")),
    ("fp-courtyard-width", (WARNING, "Courtyard lines (when allowed) should be width 0.05")),
    ("fp-smd-pad-shape", (WARNING, "SMD pads should default to rect (roundrect only with a specific reason)")),
    ("fp-thermal-via", (WARNING, "Thermal vias should be thru_hole circle, size 0.5, drill 0.3, layers *.Cu *.Mask, remove_unused_layers no")),
    ("fp-thermal-via-number", (WARNING, "Via-like thru_hole pads on an SMD footprint should share the number of the pad they cool")),
    ("fp-npth-signal", (WARNING, "np_thru_hole pads are for mechanical holes only (should have no pad number)")),
    ("fp-pad-size", (ERROR, "Pads must have a positive size; holes must have a drill smaller than the pad")),
    ("fp-annular-ring", (WARNING, "Plated holes should have an annular ring of at least 0.1 mm")),
    ("fp-pad-overlap", (ERROR, "Copper pads with different numbers must not overlap (that is a short); "
                               "exactly stacked identical pads are one land with two pin numbers and allowed")),
    ("fp-pad-clearance", (WARNING, "Copper pads with different numbers should be at least 0.15 mm apart (PCBWay standard)")),
    ("sym-pin-label", (ERROR, "A pin whose name is only a number must carry its own pin number")),
    ("sym-datasheet-mismatch", (ERROR, "Pin numbers and names must match the maker's pin table recorded in "
                                       "symbols/datasheet_checks/")),
    ("sym-datasheet-unchecked", (ERROR, "ICs, transistors, diodes, crystals and other parts with named pins need the "
                                        "maker's pin table in symbols/datasheet_checks/")),
    ("fp-datasheet-mismatch", (ERROR, "Pad numbers, positions and sizes must match the maker's drawing recorded in "
                                      "footprints/datasheet_checks/")),
    ("fp-datasheet-unchecked", (WARNING, "Pads not yet compared with the maker's drawing: no entry in "
                                         "footprints/datasheet_checks/ (an ERROR for a footprint that a pull "
                                         "request adds or changes)")),
])

ALLOWED_REFERENCES = {"R", "C", "L", "D", "Q", "U", "J", "Y", "F", "FB", "SW", "TP", "AE", "FL"}
POWER_REFERENCES = {"#PWR", "#FLG"}
NET_TIE_REFERENCE = "NT"  # KiCad's net-tie prefix; tolerated only on net-tie symbols
SOLDER_JUMPER_REFERENCE = "JP"  # KiCad's jumper prefix; tolerated only on solder-jumper symbols

# Rating fields that may be shown under the Value (DesignRules.md, "Visible key ratings").
KEY_RATING_FIELDS = {
    "Power", "Tolerance", "Voltage Rating", "Current Rating", "Saturation Current",
    "Impedance @ Frequency", "VDS", "ID", "RDSon", "DC Reverse Voltage",
    "Reverse Standoff Voltage", "Clamping Voltage", "Current - Hold", "Current - Trip",
    "Forward Voltage", "Zener Voltage", "Load Capacitance", "Output Voltage", "Voltage Input Rating",
}

GRID = 1.27
EPS = 1e-6

# Inductor footprints (libraries METUPowerLab_Inductors_*) get a keepout between
# their pads when a track could fit there: lab default track 0.2 + 2 x 0.2 clearance.
INDUCTOR_LIB_RE = re.compile(r"^METUPowerLab_Inductors_")
INDUCTOR_KEEPOUT_MIN_GAP = 0.6

# Pad geometry limits (PCBWay standard-price spec; thermal vias 0.5/0.3 leave a 0.1 mm ring).
MIN_PAD_CLEARANCE = 0.15
MIN_ANNULAR_RING = 0.1
# Pins closer than this need a mask margin under 0.1 mm to keep a 0.1 mm mask web between them.
FINE_PITCH_GAP = 0.3


# --------------------------------------------------------------------------
# S-expression parser
# --------------------------------------------------------------------------

class SExprError(Exception):
    def __init__(self, message, line):
        Exception.__init__(self, message)
        self.message = message
        self.line = line


class SList(list):
    """A parenthesised list; `line` is the line of its opening parenthesis."""
    __slots__ = ("line",)


class QStr(str):
    """A quoted string atom (bare atoms are plain str)."""
    __slots__ = ()


_TOKEN_RE = re.compile(r'\s+|\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+', re.S)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"'}


def _unescape(body):
    if "\\" not in body:
        return body
    out = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            out.append(_ESCAPES.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def parse_sexpr(text):
    """Parse one top-level S-expression. Returns an SList tree."""
    pos = 0
    line = 1
    n = len(text)
    stack = []
    root = None
    while pos < n:
        m = _TOKEN_RE.match(text, pos)
        if m is None:
            if text[pos] == '"':
                raise SExprError("unterminated quoted string", line)
            raise SExprError("unexpected character %r" % text[pos], line)
        tok = m.group(0)
        pos = m.end()
        c = tok[0]
        if c.isspace():
            line += tok.count("\n")
            continue
        if c == "(":
            node = SList()
            node.line = line
            if stack:
                stack[-1].append(node)
            elif root is not None:
                raise SExprError("more than one top-level expression", line)
            else:
                root = node
            stack.append(node)
        elif c == ")":
            if not stack:
                raise SExprError("unbalanced ')'", line)
            stack.pop()
        else:
            if c == '"':
                atom = QStr(_unescape(tok[1:-1]))
                line_inc = tok.count("\n")
            else:
                atom = tok
                line_inc = 0
            if not stack:
                raise SExprError("atom outside of any list", line)
            stack[-1].append(atom)
            line += line_inc
    if stack:
        raise SExprError("unclosed '(' opened at line %d" % stack[-1].line, line)
    if root is None:
        raise SExprError("empty file", line)
    return root


def head(node):
    if isinstance(node, SList) and node and isinstance(node[0], str) and not isinstance(node[0], QStr):
        return node[0]
    return None


def children(node, name):
    return [c for c in node[1:] if isinstance(c, SList) and head(c) == name]


def child(node, name):
    for c in node[1:]:
        if isinstance(c, SList) and head(c) == name:
            return c
    return None


def atoms(node):
    return [x for x in node[1:] if isinstance(x, str)]


def walk(node, name=None):
    """Depth-first iteration over all SList descendants (including node)."""
    stack = [node]
    while stack:
        cur = stack.pop()
        if name is None or head(cur) == name:
            yield cur
        for c in reversed(cur):
            if isinstance(c, SList):
                stack.append(c)


def to_float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def child_value(node, name, default=None):
    c = child(node, name) if node is not None else None
    if c is None or len(c) < 2 or not isinstance(c[1], str):
        return default
    return c[1]


def numbers(node):
    return [to_float(a) for a in atoms(node) if to_float(a) is not None] if node is not None else []


def feq(a, b):
    return a is not None and b is not None and abs(a - b) < 1e-6


# --------------------------------------------------------------------------
# Findings / reporting
# --------------------------------------------------------------------------

class Finding(object):
    __slots__ = ("severity", "rule", "path", "line", "message")

    def __init__(self, severity, rule, path, line, message):
        self.severity = severity
        self.rule = rule
        self.path = path
        self.line = line
        self.message = message


# Warnings that were checked by hand and are correct by design. Each entry is
# (rule, path glob, message regex or None, reason). Only WARNINGs can be waived;
# errors are always reported. Add an entry only after checking the datasheet.
REVIEWED = [
    ("lib-name-style", "*METUPowerLab_CircuitProtections_eFuses*", None,
     "'eFuses' is the usual spelling; renaming the library would break existing designs' library tables"),
    ("sym-pin-duplicate", "symbols/METUPowerLab_Resistors_ShuntResistors.kicad_sym", None,
     "Kelvin shunts: force and sense pins share each pad on purpose"),
    ("fp-pad-clearance", "*/USB4105.kicad_mod", None,
     "GCT USB4105 land pattern: the close pairs (A1/B12, A12/B1 GND; A4/B9, A9/B4 VBUS) are the same net"),
    ("fp-courtyard-keepout", "*/ESP32-WROOM-32E.kicad_mod", None, "antenna keepout from the Espressif datasheet"),
    ("fp-courtyard-keepout", "*/47948-0001.kicad_mod", None, "chip antenna: keepout and courtyard round the radiating area"),
    ("fp-courtyard-keepout", "*/U.FL-R-SMT-1.kicad_mod", None, "U.FL connector: no-trace area under the body from the Hirose drawing"),
    ("fp-courtyard-keepout", "*/RLC2HD.kicad_mod", None, "magnetic encoder readhead: keepout/outline from the datasheet"),
    ("fp-courtyard-keepout", "*/RaspberryPi_CM4_*.kicad_mod", None,
     "PCB antenna: no metal under it, 8 x 15 mm cutout from the CM4 datasheet section 3.1"),
    ("fp-smd-pad-shape", "*/F32Q-1A7x1-11022.kicad_mod", r"custom x2",
     "Amphenol F32Q: L-shaped anchor pads from the PCB layout in the maker's drawing"),
    ("fp-silk-width", "footprints/METUPowerLab_Graphics.pretty/*", None, "artwork, not a component outline"),
    ("fp-pad-mask-margin", "footprints/METUPowerLab_Mechanicals_Fiducials.pretty/*", None,
     "fiducials need a wide mask opening around the copper"),
    ("fp-smd-pad-shape", "footprints/METUPowerLab_Mechanicals_Fiducials.pretty/*", None, "fiducials are round"),
    ("fp-smd-pad-shape", "footprints/METUPowerLab_TestPoints_*", None, "round test pads"),
    ("fp-3d-model-none", "footprints/METUPowerLab_TestPoints_*", None, "bare copper test point, nothing is placed"),
    ("fp-3d-model-none", "footprints/METUPowerLab_NetTies_*", None, "net tie is copper only"),
    ("fp-3d-model-none", "footprints/METUPowerLab_Jumpers_SolderJumpers.pretty/*", None, "solder jumper is copper only"),
    ("sym-flags", "symbols/METUPowerLab_TestPoints_*", r"\(in_bom no\)", "test points are not purchased"),
    ("sym-flags", "symbols/METUPowerLab_NetTies_*", r"\(in_bom no\)", "net ties are not purchased"),
    ("sym-flags", "symbols/METUPowerLab_Jumpers_SolderJumpers.kicad_sym", r"\(in_bom no\)",
     "solder jumpers are not purchased"),
    ("fp-3d-model-none", "*/SolderPad_*.kicad_mod", None, "wire solder pad is copper only, nothing is placed"),
    ("sym-flags", "symbols/METUPowerLab_Connectors_PowerConnectors.kicad_sym", r"symbol 'SolderPad[^']*': \(in_bom no\)",
     "wire solder pads are not purchased"),
    ("fp-pad-mask-margin", "*/4-X2SON(1x1mm).kicad_mod", None,
     "TI DQN0004A: pins are 0.22 mm from the exposed pad; a 0.1 mm margin would leave no mask web, 0.05 mm leaves 0.12 mm"),
    ("fp-smd-pad-shape", "*/4-X2SON(1x1mm).kicad_mod", None,
     "TI DQN0004A: diamond exposed pad and chamfered pins from the TLV755P datasheet land pattern"),
    ("fp-datasheet-unchecked", "footprints/METUPowerLab_TestPoints_*", None, "bare copper, no maker document"),
    ("fp-datasheet-unchecked", "footprints/METUPowerLab_NetTies_*", None, "copper only, no maker document"),
    ("fp-datasheet-unchecked", "footprints/METUPowerLab_Jumpers_SolderJumpers.pretty/*", None,
     "copper only, no maker document"),
    ("fp-datasheet-unchecked", "footprints/METUPowerLab_Mechanicals_MountingHoles.pretty/*", None,
     "holes for screws, no maker document"),
    ("fp-datasheet-unchecked", "*/Axial_L7.1mm_D2.8mm_P10.16mm_Horizontal.kicad_mod", None,
     "axial leads are bent on assembly: the 10.16 mm hole pitch is our choice"),
    ("fp-datasheet-unchecked", "footprints/METUPowerLab_Mechanicals_Fiducials.pretty/*", None,
     "copper only, no maker document"),
    ("fp-datasheet-unchecked", "footprints/METUPowerLab_Graphics.pretty/*", None, "artwork, no maker document"),
    ("fp-datasheet-unchecked", "*/SolderPad_*.kicad_mod", None, "copper only, no maker document"),
    ("sym-body-style", "symbols/METUPowerLab_NetTies_*", None, "filled copper drawing, KiCad net-tie style"),
    ("sym-body-style", "symbols/METUPowerLab_Jumpers_SolderJumpers.kicad_sym", None,
     "filled pad drawing, KiCad solder-jumper style"),
]


def reviewed_reason(rule, path, message):
    for r, glob, pattern, reason in REVIEWED:
        if r == rule and fnmatch.fnmatchcase(path, glob) and (pattern is None or re.search(pattern, message)):
            return reason
    return None


class Reporter(object):
    def __init__(self):
        self.findings = []
        self.reviewed = []

    def add(self, rule, path, line, message, severity=None):
        sev = severity or RULES[rule][0]
        f = Finding(sev, rule, path, line or 1, message)
        if sev == WARNING and reviewed_reason(rule, path, message):
            self.reviewed.append(f)
        else:
            self.findings.append(f)

    def count(self, severity):
        return sum(1 for f in self.findings if f.severity == severity)


def _gh_escape_data(s):
    return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _gh_escape_prop(s):
    return _gh_escape_data(s).replace(":", "%3A").replace(",", "%2C")


def rel(path):
    """Repo-relative path (what GitHub annotations expect); paths outside the
    repo are shown relative to the current directory when possible."""
    ap = os.path.abspath(path)
    for base in (REPO_ROOT, os.getcwd()):
        try:
            r = os.path.relpath(ap, base)
        except ValueError:  # different drive on Windows
            continue
        if not r.startswith(".."):
            return r.replace("\\", "/")
    return ap.replace("\\", "/")


# --------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------

_SEGMENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*\Z")


def check_lib_name(name, path, rep, kind):
    if not name.startswith(LIB_PREFIX):
        if name.lower().startswith(LIB_PREFIX.lower()) or name.lower().startswith("metupowerlab"):
            rep.add("lib-name", path, 1, "%s name '%s' must start with exactly 'METUPowerLab_' "
                    "(capital M, P, L)" % (kind, name))
        else:
            rep.add("lib-name", path, 1, "%s name '%s' must start with 'METUPowerLab_'" % (kind, name))
        return
    rest = name[len(LIB_PREFIX):]
    segments = rest.split("_")
    bad = [s for s in segments if not _SEGMENT_RE.match(s)]
    if bad:
        rep.add("lib-name", path, 1, "%s name '%s' must be METUPowerLab_Xxxxx_Yyyy: segments may only contain "
                "letters, digits and '-' (no spaces, empty or doubled '_'); offending: %s"
                % (kind, name, ", ".join("'%s'" % s for s in bad)))
        return
    lower = [s for s in segments if not s[0].isupper()]
    if lower:
        rep.add("lib-name-style", path, 1, "%s name '%s': segment(s) %s should start with an uppercase letter"
                % (kind, name, ", ".join("'%s'" % s for s in lower)))


def read_and_parse(path, rep, expected_heads):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except UnicodeDecodeError as exc:
        rep.add("parse", rel(path), 1, "file is not valid UTF-8 (%s)" % exc)
        return None
    except OSError as exc:
        rep.add("parse", rel(path), 1, "cannot read file (%s)" % exc)
        return None
    try:
        root = parse_sexpr(text)
    except SExprError as exc:
        rep.add("parse", rel(path), exc.line, "S-expression syntax error: %s" % exc.message)
        return None
    if head(root) not in expected_heads:
        rep.add("parse", rel(path), root.line, "expected a (%s ...) file, found (%s ...)"
                % (" / ".join(expected_heads), head(root)))
        return None
    return root


def library_root(path):
    """Root of the library checkout containing `path` (a file in symbols/ or a
    .pretty in footprints/); falls back to this repository."""
    parts = os.path.abspath(path).replace("\\", "/").split("/")
    for anchor in ("symbols", "footprints"):
        if anchor in parts[:-1]:
            i = len(parts) - 1 - parts[::-1].index(anchor)
            root = "/".join(parts[:i]) or "/"
            if os.path.isdir(os.path.join(root, "footprints")):
                return root
    return REPO_ROOT


_footprint_cache = {}


def footprints_in_lib(nickname, root=REPO_ROOT):
    """Footprint names available in <root>/footprints/<nickname>.pretty (None if missing)."""
    key = (root, nickname)
    if key not in _footprint_cache:
        d = os.path.join(root, "footprints", nickname + ".pretty")
        if os.path.isdir(d):
            _footprint_cache[key] = set(f[:-len(".kicad_mod")] for f in os.listdir(d)
                                        if f.endswith(".kicad_mod"))
        else:
            _footprint_cache[key] = None
    return _footprint_cache[key]


_pad_number_cache = {}


def footprint_pad_numbers(nickname, name, root=REPO_ROOT):
    """Numbers of the copper pads (not np_thru_hole) of <root>/footprints/<nickname>.pretty/<name>.kicad_mod,
    or None if the file is missing or does not parse."""
    key = (root, nickname, name)
    if key not in _pad_number_cache:
        path = os.path.join(root, "footprints", nickname + ".pretty", name + ".kicad_mod")
        tree = read_and_parse(path, Reporter(), ("footprint", "module")) if os.path.isfile(path) else None
        if tree is None:
            _pad_number_cache[key] = None
        else:
            _pad_number_cache[key] = set(p.number for p in (Pad(n) for n in children(tree, "pad"))
                                         if p.number and p.type != "np_thru_hole")
    return _pad_number_cache[key]


_UNIT_RE = re.compile(r"_(\d+)_(\d+)\Z")


def symbol_pins(sym, by_name, _depth=0):
    """[(number, name, line)] of the pins of a top-level symbol, body style 1 only (the
    De Morgan style 2 repeats the same numbers). Derived symbols take their parent's pins."""
    pins = []
    for sub in children(sym, "symbol"):
        sub_name = sub[1] if len(sub) > 1 and isinstance(sub[1], str) else ""
        m = _UNIT_RE.search(sub_name)
        if m and int(m.group(2)) > 1:
            continue
        for pin in walk(sub, "pin"):
            num = child(pin, "number")
            nm = child(pin, "name")
            pins.append((num[1] if num is not None and len(num) > 1 and isinstance(num[1], str) else "",
                         nm[1] if nm is not None and len(nm) > 1 and isinstance(nm[1], str) else "",
                         pin.line))
    parent = child_value(sym, "extends")
    if not pins and parent and parent in by_name and _depth < 5:
        return symbol_pins(by_name[parent], by_name, _depth + 1)
    return pins


# --------------------------------------------------------------------------
# Field name index (library-wide) for near-duplicate detection
# --------------------------------------------------------------------------

def _norm_field(name):
    key = re.sub(r"[^0-9a-z]", "", name.lower())
    if len(key) > 3 and key.endswith("s") and not key.endswith("ss"):
        key = key[:-1]
    return key


def _is_typo_pair(a, b):
    """True for a single transposition, insertion or deletion of a letter
    (substitutions are skipped: 'Min Voltage' vs 'Max Voltage' is legit)."""
    la, lb = a.lower(), b.lower()
    if la == lb or min(len(la), len(lb)) < 6:
        return False
    if re.sub(r"\d", "", la) == re.sub(r"\d", "", lb):
        return False
    if len(la) == len(lb):
        diff = [i for i in range(len(la)) if la[i] != lb[i]]
        return (len(diff) == 2 and diff[1] == diff[0] + 1 and la[diff[0]] == lb[diff[1]]
                and la[diff[1]] == lb[diff[0]] and la[diff[0]].isalpha())
    if abs(len(la) - len(lb)) == 1:
        longer, shorter = (la, lb) if len(la) > len(lb) else (lb, la)
        for i in range(len(longer)):
            if longer[:i] + longer[i + 1:] == shorter:
                return longer[i].isalpha()
    return False


class FieldIndex(object):
    def __init__(self):
        self.counts = Counter()
        self._similar = None

    def add_tree(self, root):
        for sym in children(root, "symbol"):
            for prop in children(sym, "property"):
                if len(prop) > 1 and isinstance(prop[1], str) and not prop[1].startswith("ki_"):
                    self.counts[prop[1]] += 1

    def similar(self, name):
        if self._similar is None:
            self._similar = defaultdict(list)
            names = list(self.counts)
            by_norm = defaultdict(list)
            for n in names:
                by_norm[_norm_field(n)].append(n)
            for group in by_norm.values():
                for a in group:
                    for b in group:
                        if a != b:
                            self._similar[a].append((b, "differs only in case/spacing/punctuation/plural"))
            for i, a in enumerate(names):
                for b in names[i + 1:]:
                    if _norm_field(a) != _norm_field(b) and _is_typo_pair(a.strip(), b.strip()):
                        self._similar[a].append((b, "looks like a typo"))
                        self._similar[b].append((a, "looks like a typo"))
        return self._similar.get(name, [])


# --------------------------------------------------------------------------
# Symbol library checks
# --------------------------------------------------------------------------

def _prop_hidden(prop):
    if child_value(prop, "hide") == "yes":
        return True
    eff = child(prop, "effects")
    if eff is not None:
        if "hide" in atoms(eff) or child_value(eff, "hide") == "yes":
            return True
    return False


def _font_size(node):
    eff = child(node, "effects")
    font = child(eff, "font") if eff is not None else None
    size = numbers(child(font, "size")) if font is not None else []
    thick = numbers(child(font, "thickness")) if font is not None else []
    return size, (thick[0] if thick else None)


def _on_grid(v):
    q = v / GRID
    return abs(q - round(q)) < 1e-4


def check_symbol_file(path, rep, field_index, tree=None):
    rp = rel(path)
    stem = os.path.basename(path)[:-len(".kicad_sym")]
    check_lib_name(stem, rp, rep, "Symbol library")
    root = tree if tree is not None else read_and_parse(path, rep, ("kicad_symbol_lib",))
    if root is None:
        return 0

    lib_root = library_root(path)
    near_dups = OrderedDict()  # field name -> [line, [symbols], similar]
    symbols = children(root, "symbol")
    by_name = dict((s[1], s) for s in symbols if len(s) > 1 and isinstance(s[1], str))
    for sym in symbols:
        sname = sym[1] if len(sym) > 1 and isinstance(sym[1], str) else "?"
        where = "symbol '%s'" % sname
        props = OrderedDict()
        for prop in children(sym, "property"):
            if len(prop) < 3 or not isinstance(prop[1], str) or not isinstance(prop[2], str):
                rep.add("parse", rp, prop.line, "%s: malformed property" % where)
                continue
            props.setdefault(prop[1], prop)

            fname = prop[1]
            if fname != fname.strip() or "  " in fname:
                rep.add("field-name-spaces", rp, prop.line,
                        "%s: field name '%s' has leading/trailing/doubled spaces" % (where, fname))
            if not fname.startswith("ki_"):
                sims = field_index.similar(fname)
                if sims:
                    mine = field_index.counts.get(fname, 0)
                    relevant = [(o, why) for o, why in sims if field_index.counts.get(o, 0) >= mine]
                    if relevant:
                        entry = near_dups.setdefault(fname, [prop.line, [], relevant])
                        entry[1].append(sname)

        def val(name):
            p = props.get(name)
            return None if p is None else p[2]

        ref = val("Reference")
        is_power = child(sym, "power") is not None or (ref or "").startswith("#")
        not_purchased = is_power or child_value(sym, "in_bom", "yes") == "no"
        is_net_tie = "nettie" in re.sub(r"[^a-z]", "", (sname + stem).lower())
        is_solder_jumper = "solderjumper" in re.sub(r"[^a-z]", "", (sname + stem).lower())

        # Reference
        if ref is None:
            rep.add("sym-reference", rp, sym.line, "%s: Reference field is missing" % where)
        else:
            rline = props["Reference"].line
            if is_power:
                if ref not in POWER_REFERENCES:
                    rep.add("sym-reference", rp, rline, "%s: power symbol Reference '%s' must be #PWR or #FLG"
                            % (where, ref))
            elif ref.upper() == "IC":
                rep.add("sym-reference", rp, rline, "%s: Reference 'IC' is not allowed, integrated circuits use 'U'"
                        % where)
            elif re.search(r"\d", ref):
                rep.add("sym-reference", rp, rline, "%s: Reference '%s' must be the bare prefix without a "
                        "designator number (e.g. '%s')" % (where, ref, re.sub(r"[\d?]+$", "", ref) or "U"))
            elif ref not in ALLOWED_REFERENCES and not (is_net_tie and ref == NET_TIE_REFERENCE) \
                    and not (is_solder_jumper and ref == SOLDER_JUMPER_REFERENCE):
                rep.add("sym-reference", rp, rline, "%s: Reference '%s' is not an allowed prefix (%s)"
                        % (where, ref, " ".join(sorted(ALLOWED_REFERENCES))))

        check_symbol_pins(sym, symbol_pins(sym, by_name), ref, "%s/%s" % (stem, sname), rp, rep)

        # Datasheet
        ds = val("Datasheet")
        if ds is None or ds.strip() in ("", "~"):
            rep.add("sym-datasheet", rp, props["Datasheet"].line if "Datasheet" in props else sym.line,
                    "%s: Datasheet field is blank; link the manufacturer datasheet or product page" % where)

        # Description
        desc = val("Description")
        if desc is None or not desc.strip():
            rep.add("sym-description", rp, props["Description"].line if "Description" in props else sym.line,
                    "%s: Description is empty" % where)

        if not not_purchased:
            man = val("Manufacturer")
            if man is None:
                rep.add("sym-manufacturer", rp, sym.line, "%s: Manufacturer field is missing" % where)
            elif not man.strip() or man.strip() in ("-", "~"):
                rep.add("sym-manufacturer-empty", rp, props["Manufacturer"].line,
                        "%s: Manufacturer field is empty" % where)
            mpn = val("Manufacturer Number")
            if mpn is None or not mpn.strip() or mpn.strip() in ("-", "~"):
                rep.add("sym-manufacturer-number", rp,
                        props["Manufacturer Number"].line if "Manufacturer Number" in props else sym.line,
                        "%s: Manufacturer Number field is %s" % (where, "missing" if mpn is None else "empty"))

        # Keywords
        kw = val("ki_keywords")
        if kw is None or not kw.strip():
            if not is_power:
                rep.add("sym-keywords", rp, sym.line, "%s: ki_keywords is empty" % where)
        else:
            problems = []
            if kw != kw.lower():
                problems.append("not lowercase")
            if kw != kw.strip():
                problems.append("leading/trailing spaces")
            if "  " in kw:
                problems.append("doubled spaces")
            if problems:
                rep.add("sym-keywords", rp, props["ki_keywords"].line,
                        "%s: ki_keywords '%s' (%s)" % (where, kw, ", ".join(problems)))

        # Footprint linkage
        fp = val("Footprint")
        filters = val("ki_fp_filters")
        if not is_power:
            if (fp is None or not fp.strip()) and (filters is None or not filters.strip()):
                rep.add("sym-footprint-linkage", rp, props["Footprint"].line if "Footprint" in props else sym.line,
                        "%s: Footprint is blank and ki_fp_filters is empty; pre-link a footprint or add filters"
                        % where)
        if fp and fp.strip():
            fpl = props["Footprint"].line
            if ":" not in fp:
                rep.add("sym-footprint-format", rp, fpl,
                        "%s: Footprint '%s' should be LibraryNickname:FootprintName" % (where, fp))
            else:
                nick, fname = fp.split(":", 1)
                if nick.startswith(LIB_PREFIX) or nick.lower().startswith("metupowerlab"):
                    avail = footprints_in_lib(nick, lib_root)
                    if avail is None:
                        rep.add("sym-footprint-ref", rp, fpl, "%s: Footprint '%s' refers to library '%s' which "
                                "does not exist in footprints/" % (where, fp, nick))
                    elif fname not in avail:
                        rep.add("sym-footprint-ref", rp, fpl, "%s: Footprint '%s' not found in footprints/%s.pretty"
                                % (where, fp, nick))
        if filters and filters.strip():
            for flt in filters.split():
                if ":" not in flt:
                    continue
                nick, pat = flt.split(":", 1)
                if not nick.startswith("METUPowerLab"):
                    continue
                avail = footprints_in_lib(nick, lib_root)
                if avail is None or not any(fnmatch.fnmatchcase(n, pat) for n in avail):
                    rep.add("sym-fp-filter", rp, props["ki_fp_filters"].line,
                            "%s: ki_fp_filters entry '%s' matches no footprint in footprints/" % (where, flt))

        # Hidden / visible fields
        for fname in ("Footprint", "Datasheet", "Description"):
            p = props.get(fname)
            if p is not None and not _prop_hidden(p):
                rep.add("sym-hidden-fields", rp, p.line, "%s: %s field must be hidden (hide yes)" % (where, fname))
        visible = [n for n, p in props.items()
                   if n not in ("Reference", "Value", "Footprint", "Datasheet", "Description")
                   and n not in KEY_RATING_FIELDS
                   and not n.startswith("ki_") and not _prop_hidden(p)]
        if visible:
            rep.add("sym-visible-fields", rp, props[visible[0]].line,
                    "%s: field(s) %s are visible; only Reference, Value and the key rating fields "
                    "should be shown" % (where, ", ".join("'%s'" % v for v in visible)))
        if not is_power:
            for fname in ("Reference", "Value"):
                p = props.get(fname)
                if p is not None and _prop_hidden(p):
                    rep.add("sym-visible-fields", rp, p.line, "%s: %s should be visible" % (where, fname))

        # Flags
        if not is_power:
            bad = []
            for flag, want in (("in_bom", "yes"), ("on_board", "yes"), ("exclude_from_sim", "no")):
                got = child_value(sym, flag, want)
                if got != want:
                    bad.append("(%s %s)" % (flag, got))
            if bad:
                rep.add("sym-flags", rp, sym.line, "%s: %s; expected (in_bom yes) (on_board yes) "
                        "(exclude_from_sim no) unless there is a specific reason" % (where, " ".join(bad)))

        # Reference / Value text size
        for fname in ("Reference", "Value"):
            p = props.get(fname)
            if p is None:
                continue
            size, _ = _font_size(p)
            if len(size) < 2 or not (feq(size[0], 1.27) and feq(size[1], 1.27)):
                rep.add("sym-text-size", rp, p.line, "%s: %s text size %s, expected (size 1.27 1.27)"
                        % (where, fname, " ".join("%g" % s for s in size) or "missing"))
        for fname in KEY_RATING_FIELDS:
            p = props.get(fname)
            if p is None or _prop_hidden(p):
                continue
            size, _ = _font_size(p)
            if len(size) < 2 or not (feq(size[0], 1) and feq(size[1], 1)):
                rep.add("sym-text-size", rp, p.line, "%s: visible rating field %s text size %s, expected (size 1 1)"
                        % (where, fname, " ".join("%g" % s for s in size) or "missing"))

        # Body rectangles
        issues = []
        first_line = None
        for rect in walk(sym, "rectangle"):
            stroke = child(rect, "stroke")
            w = numbers(child(stroke, "width")) if stroke is not None else []
            fill_type = child_value(child(rect, "fill"), "type") if child(rect, "fill") is not None else None
            if w and not feq(w[0], 0):
                issues.append("stroke width %g" % w[0])
                first_line = first_line or rect.line
            if fill_type not in (None, "background", "none"):
                issues.append("fill %s" % fill_type)
                first_line = first_line or rect.line
        if issues:
            rep.add("sym-body-style", rp, first_line, "%s: body rectangle %s; expected (stroke (width 0)) and fill "
                    "background (or none for connectors/terminals/shunts)" % (where, ", ".join(sorted(set(issues)))))

        # Pin grid
        for pin in walk(sym, "pin"):
            at = child(pin, "at")
            xy = numbers(at)
            if len(xy) < 2:
                continue
            if not (_on_grid(xy[0]) and _on_grid(xy[1])):
                num = child(pin, "number")
                pnum = num[1] if num is not None and len(num) > 1 else "?"
                rep.add("sym-pin-grid", rp, pin.line, "%s: pin %s at (%g, %g) is not on the 1.27 mm grid"
                        % (where, pnum, xy[0], xy[1]))

        # Pin numbers, and pins vs the pads of the linked footprint
        pins = symbol_pins(sym, by_name)
        unnumbered = [(nm, ln) for num, nm, ln in pins if not num.strip()]
        if unnumbered:
            rep.add("sym-pin-number", rp, unnumbered[0][1], "%s: %d pin(s) have no number (%s)"
                    % (where, len(unnumbered), _fmt_list("'%s'" % nm for nm, _ in unnumbered)))
        by_number = OrderedDict()
        for num, nm, ln in pins:
            if num.strip():
                by_number.setdefault(num, []).append((nm, ln))
        dups = [(num, uses) for num, uses in by_number.items() if len(uses) > 1]
        if dups:
            rep.add("sym-pin-duplicate", rp, dups[0][1][1][1], "%s: pin number(s) used more than once: %s; these "
                    "pins all land on one pad (fine for Kelvin sense + force, otherwise give each pin its own number)"
                    % (where, _fmt_list("%s (%s)" % (num, "/".join(nm for nm, _ in uses)) for num, uses in dups)))
        if fp and ":" in fp and by_number and not is_power:
            nick, fname = fp.split(":", 1)
            pads = footprint_pad_numbers(nick, fname, lib_root) if nick.startswith(LIB_PREFIX) else None
            if pads is not None:
                fpl = props["Footprint"].line
                missing = [n for n in by_number if n not in pads]
                unused = sorted((n for n in pads if n not in by_number),
                                key=lambda s: (0, int(s)) if s.isdigit() else (1, s))
                if missing:
                    rep.add("sym-pin-pad", rp, fpl, "%s: pin(s) %s have no pad in footprint '%s' (pads: %s); "
                            "those pins would connect to nothing on the PCB"
                            % (where, _fmt_list("%s (%s)" % (n, by_number[n][0][0]) for n in missing), fp,
                               _fmt_list(sorted(pads, key=lambda s: (0, int(s)) if s.isdigit() else (1, s)), 12)))
                if unused:
                    rep.add("sym-pad-unused", rp, fpl, "%s: footprint '%s' pad(s) %s have no symbol pin and will "
                            "get no net; add the pins (e.g. exposed pad) or leave the pads unnumbered if mechanical"
                            % (where, fp, _fmt_list(unused)))

    for fname, (line, syms, sims) in near_dups.items():
        others = "; ".join("'%s' (used %d times, %s)" % (o, field_index.counts.get(o, 0), why) for o, why in sims)
        shown = ", ".join("'%s'" % s for s in syms[:5]) + (" and %d more" % (len(syms) - 5) if len(syms) > 5 else "")
        rep.add("field-name-near-duplicate", rp, line,
                "field '%s' (in %s) looks like a near-duplicate of %s; reuse the existing spelling"
                % (fname, shown, others))
    return len(symbols)


# --------------------------------------------------------------------------
# Comparison with the maker's pin table (symbols/datasheet_checks/)
#
# Every entry holds the pin table a person or agent READ FROM THE MAKER'S DOCUMENT (never copied
# from the symbol): {"pin number": "maker's pin name"}. Differences the library makes on purpose are
# written down next to it: "pads" (library pin number -> maker's number or numbers), "names"
# (library pin name -> maker's name, or "4:GND" for the name of pin 4 only) and "graphic" (pins whose job only the drawing shows, compared
# by eye: diode and crystal terminals, op amp inputs).
# --------------------------------------------------------------------------

PIN_CHECKS = os.path.join(SYMBOLS_DIR, "datasheet_checks")  # one <Library>.json per symbol library
PIN_FIELDS = ("part", "document", "page", "checked", "pins")
# On these a bare number as pin name still hides a function (cathode, gate, crystal ground).
PIN_TABLE_REFERENCES = {"D", "Q", "U", "Y"}
_pin_checks = None


def pin_checks():
    """{'Library/Symbol': entry}. Files that can't be read go to _list_problems (reported by main)."""
    global _pin_checks
    if _pin_checks is None:
        _pin_checks = _read_lists(PIN_CHECKS)
    return _pin_checks


def _plain_pin(number, name):
    return name in ("", "~", number)


def needs_pin_table(ref, pins):
    """Named pins, or a part whose unnamed pins have a fixed job. Not for two-terminal passives, headers and
    connectors that only count their contacts."""
    if not pins or (ref or "").startswith("#") or ref in ("JP", "NT", "TP"):
        return False
    if ref in PIN_TABLE_REFERENCES:
        return True
    return len(pins) > 2 and not all(_plain_pin(n, m) for n, m, _ in pins)


def _name_parts(name):
    """The set of names in a pin name: "~{HOLD}/IO3" -> {"HOLD", "IO3"}, "PA13-SWDIO" -> {"PA13", "SWDIO"}.
    A sign at either end stays ("IN-" is not "IN+")."""
    name = re.sub(r"~\{([^}]*)\}", r"\1", name).replace("\u2212", "-").replace("\u2013", "-").upper()
    name = re.sub(r"(?<=[A-Z0-9])-(?=[A-Z])", "/", name)
    parts = (re.sub(r"[^A-Z0-9+-]", "", p) for p in re.split(r"[/,()|]", name))
    return {p for p in parts if p}


def _as_list(value):
    return value if isinstance(value, list) else [value]


def _pin_entry_problem(entry):
    """What is wrong with a pin table entry, or None."""
    if not isinstance(entry, dict):
        return "the entry is not an object"
    missing = [k for k in PIN_FIELDS if not entry.get(k)]
    if missing:
        return "the entry has no %s" % ", ".join(missing)
    for field in ("pins", "names"):
        value = entry.get(field, {})
        if not isinstance(value, dict) or not all(isinstance(v, str) and v.strip() for v in value.values()):
            return "'%s' must be an object of text values" % field
    pads = entry.get("pads", {})
    if not isinstance(pads, dict):
        return "'pads' must be an object"
    if not isinstance(entry.get("graphic", []), list):
        return "'graphic' must be a list of pin numbers"
    for lib, makers in pads.items():
        unknown = [str(m) for m in _as_list(makers) if m not in entry["pins"]]
        if unknown:
            return "'pads' sends pin %s to %s, which is not in 'pins'" % (lib, ", ".join(unknown))
    # A new name for a pin is fine; the name of ANOTHER pin of the maker is how swapped pins would be hidden.
    makers = {frozenset(_name_parts(n)) for n in entry["pins"].values()}
    for lib, maker in entry.get("names", {}).items():
        if frozenset(_name_parts(maker)) not in makers:
            return "'names' maps '%s' to '%s', which is no pin name in 'pins'" % (lib, maker)
        if ":" in lib:  # one pin only: the entry says why
            if not entry.get("note"):
                return "'names' renames pin %s; say why in 'note'" % lib
        elif frozenset(_name_parts(lib)) in makers:
            return "'names' renames '%s', but the maker has a pin with that name" % lib
    return None


def _compare_pins(pins, entry):
    """Differences between a symbol's pins and the maker's pin table."""
    table, pads, names = entry["pins"], entry.get("pads", {}), entry.get("names", {})
    graphic = set(entry.get("graphic", []))
    diff, used = [], set()
    for number, name in sorted({(n, m) for n, m, _ in pins}):
        makers = _as_list(pads.get(number, number))
        used.update(makers)
        parts = _name_parts(names.get("%s:%s" % (number, name), names.get(name, name)))
        for m in makers:
            if m not in table:
                diff.append("pin %s (%s) is not in the maker's pin table" % (number, name))
            elif _plain_pin(number, name):
                if number not in graphic:
                    diff.append("pin %s has no name in the symbol, the maker calls it %s; compare the drawing by eye "
                                "and list the pin in 'graphic'" % (number, table[m]))
            elif not (parts and parts <= _name_parts(table[m])):
                diff.append("pin %s is '%s' in the symbol, the maker calls %s '%s'"
                            % (number, name, "it" if m == number else "pin " + m, table[m]))
    rest = sorted(set(table) - used, key=lambda s: (0, int(s)) if s.isdigit() else (1, s))
    if rest:
        diff.append("the symbol has no pin for %s" % _fmt_list("%s (%s)" % (n, table[n]) for n in rest))
    return diff


def check_symbol_pins(sym, pins, ref, key, rp, rep):
    where = "symbol '%s'" % key.partition("/")[2]
    for number, name, line in pins:
        if name.isdigit() and name != number:
            rep.add("sym-pin-label", rp, line, "%s: pin %s is named '%s'" % (where, number, name))
    entry = pin_checks().get(key)
    if entry is None:
        if needs_pin_table(ref, pins):
            rep.add("sym-datasheet-unchecked", rp, sym.line, "%s needs an entry in symbols/datasheet_checks/%s.json: "
                    "open the datasheet, read the pin table of this package (not the symbol) and add it; see "
                    "'Pin table check' in HowToCreateNewDesign/DesignRules.md" % (where, key.partition("/")[0]))
        return
    _pins_compared.add(key)
    problem = _pin_entry_problem(entry)
    diff = ["its entry in symbols/datasheet_checks/: %s" % problem] if problem else _compare_pins(pins, entry)
    if diff:
        rep.add("sym-datasheet-mismatch", rp, sym.line, "%s: %s%s" % (
            where, "; ".join(diff[:4]) + ("; ... (%d differences)" % len(diff) if len(diff) > 4 else ""),
            "" if problem else " [%s, p. %s]" % (entry["document"], entry["page"])))


_pins_compared = set()


def pin_coverage(rep):
    """(symbols compared with the maker's pin table, symbols that need it)"""
    todo = sum(1 for f in rep.findings if f.rule == "sym-datasheet-unchecked")
    return len(_pins_compared), len(_pins_compared) + todo


# --------------------------------------------------------------------------
# Footprint checks
# --------------------------------------------------------------------------

SILK_LAYERS = ("F.SilkS", "B.SilkS")
CRTYD_LAYERS = ("F.CrtYd", "B.CrtYd")
GRAPHIC_HEADS = ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly", "fp_curve")


def _stroke_width(node):
    stroke = child(node, "stroke")
    w = numbers(child(stroke, "width")) if stroke is not None else []
    if not w:
        w = numbers(child(node, "width"))
    return w[0] if w else None


def _fmt_list(items, limit=8):
    items = list(items)
    s = ", ".join(items[:limit])
    if len(items) > limit:
        s += ", ... (%d total)" % len(items)
    return s


class Pad(object):
    def __init__(self, node):
        self.node = node
        self.line = node.line
        self.number = node[1] if len(node) > 1 and isinstance(node[1], str) else ""
        self.type = node[2] if len(node) > 2 and isinstance(node[2], str) else ""
        self.shape = node[3] if len(node) > 3 and isinstance(node[3], str) else ""
        self.size = numbers(child(node, "size"))
        at = numbers(child(node, "at"))
        self.at = at[:2] if len(at) >= 2 else None
        self.rot = at[2] if len(at) >= 3 else 0.0
        d = numbers(child(node, "drill"))
        self.drill = d[0] if d else None
        layers = child(node, "layers")
        self.layers = atoms(layers) if layers is not None else []
        m = numbers(child(node, "solder_mask_margin"))
        self.mask_margin = m[0] if m else None
        self.remove_unused = child_value(node, "remove_unused_layers")

    def label(self):
        return "'%s'" % self.number if self.number else "(unnumbered)"

    def bbox(self):
        """(x0, y0, x1, y1) of the pad, or None if it isn't axis-aligned / sized."""
        if self.at is None or len(self.size) < 2:
            return None
        w, h = self.size[0], self.size[1]
        rot = round(self.rot) % 180
        if rot == 90:
            w, h = h, w
        elif rot != 0:
            return None
        x, y = self.at
        return (x - w / 2, y - h / 2, x + w / 2, y + h / 2)


def _copper_sides(pad):
    """{'F', 'B'} copper sides a pad occupies (inner layers count as both)."""
    if pad.type in ("thru_hole", "np_thru_hole"):
        return {"F", "B"}
    sides = set()
    for layer in pad.layers:
        if layer in ("*.Cu", "F&B.Cu"):
            sides.update(("F", "B"))
        elif layer == "F.Cu":
            sides.add("F")
        elif layer == "B.Cu":
            sides.add("B")
    return sides


def _drill_size(pad):
    """(w, h) of the pad's hole, or None."""
    d = numbers(child(pad.node, "drill"))
    if not d:
        return None
    return (d[0], d[1] if len(d) > 1 else d[0])


def _stacked(a, b):
    """True if two pads are drawn exactly on top of each other: same type, shape, position,
    size, angle, layers and drill. That is one land with two pin numbers (e.g. a USB-C
    receptacle's GND A1/B12 and VBUS A4/B9 pairs), not a short."""
    return (a.type == b.type and a.shape == b.shape and a.at is not None and b.at is not None
            and len(a.size) == len(b.size) and all(feq(p, q) for p, q in zip(a.size, b.size))
            and all(feq(p, q) for p, q in zip(a.at, b.at))
            and feq(a.rot % 360, b.rot % 360)
            and set(a.layers) == set(b.layers) and _drill_size(a) == _drill_size(b))


def _min_pin_gap(pads):
    """Smallest edge-to-edge gap between copper pads with different numbers (inf if none).
    Exactly stacked pads are one land, so they don't count."""
    copper = [p for p in pads if p.number and p.type in ("smd", "thru_hole") and len(p.size) >= 2 and p.at]
    best = float("inf")
    for i, a in enumerate(copper):
        for b in copper[i + 1:]:
            if a.number != b.number and _copper_sides(a) & _copper_sides(b) and not _stacked(a, b):
                g = _copper_gap(a, b)
                if g is not None:
                    best = min(best, g)
    return best


def _copper_gap(a, b):
    """Edge-to-edge distance between two pads (negative = overlap), or None if unknown
    (custom shapes, rotations that are not a multiple of 90 degrees)."""
    if "custom" in (a.shape, b.shape):
        return None
    if a.shape == "circle" and b.shape == "circle" and a.at and b.at and a.size and b.size:
        return math.hypot(a.at[0] - b.at[0], a.at[1] - b.at[1]) - a.size[0] / 2 - b.size[0] / 2
    ba, bb = a.bbox(), b.bbox()
    if ba is None or bb is None:
        return None
    dx = max(bb[0] - ba[2], ba[0] - bb[2])
    dy = max(bb[1] - ba[3], ba[1] - bb[3])
    if dx > 0 and dy > 0:
        return math.hypot(dx, dy)
    return max(dx, dy)


def _pad_gap(a, b):
    """Edge-to-edge distance between two pad bounding boxes along the axis that separates them."""
    return max(b[0] - a[2], a[0] - b[2], b[1] - a[3], a[1] - b[3])


def _keepout_rules(zone):
    ko = child(zone, "keepout")
    return dict((head(c), c[1]) for c in ko[1:] if isinstance(c, SList) and len(c) > 1) if ko is not None else {}


def _covers_gap(zone, a, b):
    """True if the zone polygon's bounding box covers the centre of the gap between pads a and b."""
    pts = [numbers(xy) for xy in walk(zone, "xy")]
    pts = [p for p in pts if len(p) >= 2]
    if not pts:
        return False
    cx = (max(a[0], b[0]) + min(a[2], b[2])) / 2
    cy = (max(a[1], b[1]) + min(a[3], b[3])) / 2
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs) - EPS <= cx <= max(xs) + EPS and min(ys) - EPS <= cy <= max(ys) + EPS


# --------------------------------------------------------------------------
# Comparison with the maker's drawing (footprints/datasheet_checks/)
#
# Every entry holds pad positions a person or agent READ FROM THE MAKER'S DOCUMENT
# (never copied from the footprint), with the document and page. The checker then
# compares the footprint with them, so a pad number in the wrong corner is an error
# even though the file itself is consistent.
# --------------------------------------------------------------------------

DATASHEET_CHECKS = os.path.join(FOOTPRINTS_DIR, "datasheet_checks")  # one <Library>.json per footprint library
DATASHEET_TOLERANCE = 0.1  # mm, pad centre and pad size ("land" entries)
DATASHEET_FIELDS = ("part", "document", "page", "checked", "compare", "pads")
_datasheet_checks = None
_list_problems = []


def _read_lists(folder):
    """{'Library/Name': entry} of every <Library>.json in the folder."""
    found = {}
    for f in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not f.endswith(".json"):
            continue
        path = os.path.join(folder, f)
        try:
            with open(path, encoding="utf-8") as fh:
                entries = json.load(fh)
            found.update((f[:-len(".json")] + "/" + name, e) for name, e in entries.items())
        except (ValueError, AttributeError) as exc:
            _list_problems.append((path, "not a valid datasheet check list: %s" % exc))
    return found


def datasheet_checks():
    """{'Library/Footprint': entry}. Files that can't be read go to _list_problems (reported by main)."""
    global _datasheet_checks
    if _datasheet_checks is None:
        _datasheet_checks = _read_lists(DATASHEET_CHECKS)
    return _datasheet_checks


def _entry_problem(entry):
    """What is wrong with a list entry, or None."""
    if not isinstance(entry, dict):
        return "the entry is not an object"
    missing = [k for k in DATASHEET_FIELDS if not entry.get(k)]
    if missing:
        return "the entry has no %s" % ", ".join(missing)
    if entry["compare"] not in ("land", "leads"):
        return "'compare' must be 'land' (the maker's land pattern) or 'leads' (lead positions from the package drawing)"
    if "tolerance" in entry and not entry.get("note"):
        return "a different 'tolerance' needs a 'note' with the reason"
    want = 5 if entry["compare"] == "land" else 3
    for p in entry["pads"]:
        if (not isinstance(p, list) or len(p) != want or not isinstance(p[0], str)
                or not all(isinstance(v, (int, float)) for v in p[1:])):
            return "pad %r must be %s" % (p, '["number", x, y, width, height]' if want == 5 else '["number", x, y]')
    return None


def _turn(x, y, quarter, mirror=False):
    if mirror:
        x = -x
    for _ in range(quarter):
        x, y = y, -x
    return x, y


def _centroid(items):
    """Mean of the mean position per pad number, so split pads and thermal vias count once."""
    groups = defaultdict(list)
    for number, x, y in items:
        groups[number].append((x, y))
    means = [(sum(p[0] for p in g) / len(g), sum(p[1] for p in g) / len(g)) for g in groups.values()]
    return sum(m[0] for m in means) / len(means), sum(m[1] for m in means) / len(means)


def _pad_extent(pad):
    """(x0, y0, x1, y1) including custom-pad primitives, or None for odd angles."""
    box = pad.bbox()
    if box is None or pad.shape != "custom":
        return box
    pts = [numbers(xy) for xy in walk(pad.node, "xy")]
    pts = [_turn(p[0], p[1], int(round(pad.rot / 90.0)) % 4) for p in pts if len(p) >= 2]
    xs = [box[0], box[2]] + [pad.at[0] + p[0] for p in pts]
    ys = [box[1], box[3]] + [pad.at[1] + p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _compare_pads(pads, entry, quarter, shifted, mirror=False):
    """Differences between the footprint and the entry, for one orientation of the drawing."""
    land = entry["compare"] == "land"
    tol = entry.get("tolerance", DATASHEET_TOLERANCE)
    want = []
    for p in entry["pads"]:
        x, y = _turn(p[1], p[2], quarter, mirror)
        w, h = (p[3], p[4]) if land else (0, 0)
        want.append((p[0], x, y) + ((h, w) if quarter % 2 else (w, h)))
    have = []
    for p in pads:
        box = _pad_extent(p)
        if box is None:
            return ["pad %s has an angle the check can't compare" % p.label()]
        have.append((p.number, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2, box[2] - box[0], box[3] - box[1]))
    if shifted:
        a, b = _centroid([h[:3] for h in have]), _centroid([w[:3] for w in want])
        want = [(n, x + a[0] - b[0], y + a[1] - b[1], w, h) for n, x, y, w, h in want]
    out = []
    for n, x, y, w, h in want:
        same = [q for q in have if q[0] == n]
        if not same:
            out.append("pad '%s' is missing" % n)
            continue
        # Nearest pad; where several sit on the same spot (thermal pad and its vias), the best size.
        q = min(same, key=lambda q: (round(math.hypot(q[1] - x, q[2] - y), 3), abs(q[3] - w) + abs(q[4] - h)))
        if land:
            if max(abs(q[1] - x), abs(q[2] - y)) > tol + EPS:
                out.append("pad '%s' is at (%.3g, %.3g), the drawing puts it at (%.3g, %.3g)" % (n, q[1], q[2], x, y))
            elif max(abs(q[3] - w), abs(q[4] - h)) > tol + EPS:
                out.append("pad '%s' is %.3g x %.3g mm, the drawing says %.3g x %.3g" % (n, q[3], q[4], w, h))
        elif not any(abs(q[1] - x) <= q[3] / 2 + EPS and abs(q[2] - y) <= q[4] / 2 + EPS for q in same):
            out.append("lead '%s' at (%.3g, %.3g) is not on its pad (nearest is at (%.3g, %.3g))" % (n, x, y, q[1], q[2]))
    # Pads the drawing doesn't have there (a second pad '2' in a wrong corner). Thermal vias and
    # paste windows inside an expected pad are fine.
    for n, x, y, w, h in have:
        same = [q for q in want if q[0] == n]
        if not same:
            out.append("pad '%s' is not in the drawing" % n)
        elif land and not any(abs(q[1] - x) <= max(q[3] / 2, tol) + EPS and abs(q[2] - y) <= max(q[4] / 2, tol) + EPS
                              for q in same):
            out.append("pad '%s' at (%.3g, %.3g) is not in the drawing" % (n, x, y))
    if not land:
        # A pad is fine if a lead stands on it, or if it touches a fine pad of the same number
        # (split pads, thermal vias): it is then the same piece of copper.
        ok = [any(q[0] == h[0] and abs(q[1] - h[1]) <= h[3] / 2 + EPS and abs(q[2] - h[2]) <= h[4] / 2 + EPS
                  for q in want) for h in have]
        grew = True
        while grew:
            grew = False
            for i, a in enumerate(have):
                if not ok[i] and any(ok[j] and a[0] == b[0] and abs(a[1] - b[1]) <= (a[3] + b[3]) / 2 + EPS
                                     and abs(a[2] - b[2]) <= (a[4] + b[4]) / 2 + EPS for j, b in enumerate(have)):
                    ok[i] = grew = True
        for h, good in zip(have, ok):
            if not good and any(q[0] == h[0] for q in want):
                out.append("pad '%s' at (%.3g, %.3g) has no lead on it in the drawing" % h[:3])
    return out


def _fit_distance(pads, entry, quarter, shifted, mirror=False):
    """Mean distance in mm from the drawing's leads to the nearest pad with the same number."""
    want = [(p[0],) + tuple(_turn(p[1], p[2], quarter, mirror)) for p in entry["pads"]]
    have = []
    for p in pads:
        box = _pad_extent(p)
        have.append((p.number, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2))
    if shifted:
        a, b = _centroid(have), _centroid(want)
        want = [(n, x + a[0] - b[0], y + a[1] - b[1]) for n, x, y in want]
    return sum(min(math.hypot(q[1] - x, q[2] - y) for q in have if q[0] == n) for n, x, y in want) / len(want)


# Footprints a pull request adds or changes (--changed): these must be in the list.
_must_be_listed = set()


def check_against_datasheet(root, pads, key, path, rp, rep):
    entry = datasheet_checks().get(key)
    if entry is None and path in _must_be_listed and not reviewed_reason(
            "fp-datasheet-unchecked", rp, ""):
        rep.add("fp-datasheet-unchecked", rp, root.line, "a new or changed footprint needs an entry in "
                "footprints/datasheet_checks/%s.json: open the maker's drawing, read the pad numbers and positions from it "
                "(not from the footprint) and add them; see 'Datasheet check' in HowToCreateNewDesign/DesignRules.md"
                % key.partition("/")[0], severity=ERROR)
        return
    if entry is None:
        rep.add("fp-datasheet-unchecked", rp, root.line, "pads not yet compared with the maker's drawing; read the "
                "positions from the datasheet and add them to footprints/datasheet_checks/ (DesignRules.md)")
        return
    problem = _entry_problem(entry)
    if problem:
        rep.add("fp-datasheet-mismatch", rp, root.line, "its entry in footprints/datasheet_checks/: %s" % problem)
        return
    copper = [p for p in pads if p.number and p.at is not None and len(p.size) >= 2 and _copper_sides(p)]
    if not copper:
        rep.add("fp-datasheet-mismatch", rp, root.line, "the footprint has no numbered copper pads")
        return
    # The drawing may be turned or have another origin; it may never be mirrored. On a nearly square part
    # with big pads a mirrored footprint also "fits" once the drawing is turned by 90 degrees (a crystal with
    # its two pairs of pads swapped), so when the mirrored drawing fits closer, that is an error too.
    best, close, mirrored = None, None, None
    for quarter in range(4):
        for shifted in (False, True):
            diff = _compare_pads(copper, entry, quarter, shifted)
            if not diff:
                off = _fit_distance(copper, entry, quarter, shifted)
                close = off if close is None else min(close, off)
            if best is None or len(diff) < len(best):
                best = diff
            if not _compare_pads(copper, entry, quarter, shifted, True):
                off = _fit_distance(copper, entry, quarter, shifted, True)
                mirrored = off if mirrored is None else min(mirrored, off)
    if close is not None:
        if mirrored is None or mirrored > close - 0.02:
            return
        best = ["turned to fit, its leads are %.2f mm off the pad centres, mirrored only %.2f mm" % (close, mirrored)]
    rep.add("fp-datasheet-mismatch", rp, root.line, "%s%s [%s, p. %s]" % (
        "the footprint is a MIRROR image of the drawing (bottom view read as top view, or pads swapped?): " if mirrored is not None else "",
        "; ".join(best[:4]) + ("; ... (%d differences)" % len(best) if len(best) > 4 else ""),
        entry["document"], entry["page"]))


_checked_pretty = set()


def check_footprint_file(path, rep):
    rp = rel(path)
    fname = os.path.basename(path)
    stem = fname[:-len(".kicad_mod")]
    parent = os.path.basename(os.path.dirname(os.path.abspath(path)))

    if not parent.endswith(".pretty"):
        rep.add("fp-file-name", rp, 1, "footprint file is not inside a .pretty library folder")
    else:
        key = os.path.dirname(os.path.abspath(path))
        if key not in _checked_pretty:
            _checked_pretty.add(key)
            check_lib_name(parent[:-len(".pretty")], rel(key), rep, "Footprint library")
    if " " in fname:
        rep.add("fp-file-name", rp, 1, "file name '%s' contains spaces; use underscores" % fname)
    if stem.lower().startswith("untitled"):
        rep.add("fp-file-name", rp, 1, "footprint still has KiCad's default name '%s'; rename it to describe the part"
                % fname)

    root = read_and_parse(path, rep, ("footprint", "module"))
    if root is None:
        return
    name = root[1] if len(root) > 1 and isinstance(root[1], str) else ""
    if name.split(":", 1)[-1] != stem:
        rep.add("fp-name-mismatch", rp, root.line, "footprint name '%s' differs from file name '%s'" % (name, stem))

    attr = child(root, "attr")
    attr_tokens = atoms(attr) if attr is not None else []
    attr_type = "smd" if "smd" in attr_tokens else ("through_hole" if "through_hole" in attr_tokens else None)
    board_only = "board_only" in attr_tokens

    # 3D models
    models = children(root, "model")
    for model in models:
        mpath = model[1] if len(model) > 1 and isinstance(model[1], str) else ""
        if not mpath.startswith(MODEL_VAR):
            if mpath.startswith("${") or mpath.startswith("$("):
                rep.add("fp-3d-model-var", rp, model.line, "3D model path '%s' should use ${METUPOWERLAB_3D}/"
                        "Category/Subcategory/file.step (copy the model into 3dmodels/powerlab.3dshapes)" % mpath)
            else:
                kind = "hardcoded absolute" if re.match(r"([A-Za-z]:|/|\\)", mpath) else "relative"
                rep.add("fp-3d-model-path", rp, model.line, "3D model path '%s' is a %s path that only works on "
                        "one machine; use ${METUPOWERLAB_3D}/Category/Subcategory/file.step" % (mpath, kind))
        else:
            target = os.path.join(library_root(path), "3dmodels", "powerlab.3dshapes",
                                  *mpath[len(MODEL_VAR):].split("/"))
            if not os.path.isfile(target):
                rep.add("fp-3d-model-missing", rp, model.line, "3D model '%s' not found at %s"
                        % (mpath, rel(target)))
    pads = [Pad(p) for p in children(root, "pad")]
    if not models and pads and not board_only:
        rep.add("fp-3d-model-none", rp, root.line, "footprint has no (model ...) 3D model")

    # attr vs pad types
    smd_pads = [p for p in pads if p.type == "smd"]
    th_pads = [p for p in pads if p.type == "thru_hole"]
    smd_numbers = set(p.number for p in smd_pads if p.number)
    thermal_vias = [p for p in th_pads if p.number and p.number in smd_numbers]
    th_signal = [p for p in th_pads if p not in thermal_vias]
    expected = None
    if smd_pads and not th_signal:
        expected = ("smd",)
    elif th_signal and not smd_pads:
        expected = ("through_hole",)
    elif smd_pads and th_signal:
        expected = ("smd", "through_hole")
    if expected and attr_type not in expected:
        rep.add("fp-attr", rp, attr.line if attr is not None else root.line,
                "(attr %s) does not match the pads: %d smd and %d thru_hole signal pad(s) -> expected (attr %s)"
                % (" ".join(attr_tokens) or "missing", len(smd_pads), len(th_signal), " or ".join(expected)))

    # solder mask margin. Paste-only apertures have no mask. Fine-pitch parts (pins closer
    # than 0.3 mm) may use a smaller margin so a solder mask web stays between the pins.
    copper_pads = [p for p in pads if p.type == "np_thru_hole" or _copper_sides(p)]
    fine_pitch = _min_pin_gap(copper_pads) < FINE_PITCH_GAP - EPS
    bad_mask = [p for p in copper_pads if not feq(p.mask_margin, 0.1)
                and not (fine_pitch and p.mask_margin is not None and -EPS <= p.mask_margin < 0.1)]
    if bad_mask:
        rep.add("fp-pad-mask-margin", rp, bad_mask[0].line, "%d pad(s) without (solder_mask_margin 0.1): %s"
                % (len(bad_mask), _fmt_list("%s=%s" % (p.label(), "missing" if p.mask_margin is None
                                                       else "%g" % p.mask_margin) for p in bad_mask)))

    # SMD pad shape
    non_rect = [p for p in smd_pads if p.shape != "rect"]
    if non_rect:
        shapes = Counter(p.shape for p in non_rect)
        rep.add("fp-smd-pad-shape", rp, non_rect[0].line, "%d SMD pad(s) are not rect (%s); use rect unless "
                "there is a specific reason" % (len(non_rect), ", ".join("%s x%d" % kv for kv in shapes.items())))

    # thermal vias
    bad_vias = []
    for p in thermal_vias:
        probs = []
        if p.shape != "circle":
            probs.append("shape %s" % p.shape)
        if len(p.size) < 2 or not (feq(p.size[0], 0.5) and feq(p.size[1], 0.5)):
            probs.append("size %s" % " ".join("%g" % s for s in p.size))
        if not feq(p.drill, 0.3):
            probs.append("drill %s" % ("missing" if p.drill is None else "%g" % p.drill))
        if set(p.layers) != {"*.Cu", "*.Mask"}:
            probs.append("layers %s" % " ".join(p.layers))
        if p.remove_unused != "no":
            probs.append("remove_unused_layers %s" % (p.remove_unused or "missing"))
        if probs:
            bad_vias.append((p, probs))
    if bad_vias:
        summary = Counter(pr for _, probs in bad_vias for pr in probs)
        rep.add("fp-thermal-via", rp, bad_vias[0][0].line, "%d thermal via(s) deviate from thru_hole circle size 0.5 "
                "drill 0.3 layers *.Cu *.Mask remove_unused_layers no: %s"
                % (len(bad_vias), ", ".join("%s (x%d)" % kv for kv in summary.items())))
    if smd_pads:
        orphan = [p for p in th_signal if p.drill is not None and p.drill <= 0.4 + EPS
                  and p.size and max(p.size) <= 0.8 + EPS]
        if orphan:
            rep.add("fp-thermal-via-number", rp, orphan[0].line, "%d via-like thru_hole pad(s) with number(s) %s do "
                    "not match any SMD pad; give thermal vias the number of the pad they sit under"
                    % (len(orphan), _fmt_list(sorted(set(p.label() for p in orphan)))))

    # np_thru_hole used for signals
    npth_numbered = [p for p in pads if p.type == "np_thru_hole" and p.number]
    if npth_numbered:
        rep.add("fp-npth-signal", rp, npth_numbered[0].line, "np_thru_hole pad(s) %s have a pad number; NPTH is for "
                "unplated mechanical holes only" % _fmt_list(p.label() for p in npth_numbered))

    # pad size, drill and annular ring
    thin_ring = []
    for p in pads:
        drill = _drill_size(p)
        if p.type != "np_thru_hole" and p.shape != "custom" and (len(p.size) < 2 or min(p.size[:2]) <= 0):
            rep.add("fp-pad-size", rp, p.line, "pad %s has size %s; pads need a positive width and height"
                    % (p.label(), " ".join("%g" % s for s in p.size) or "missing"))
            continue
        if p.type in ("thru_hole", "np_thru_hole") and (drill is None or min(drill) <= 0):
            rep.add("fp-pad-size", rp, p.line, "%s pad %s has no drill" % (p.type, p.label()))
            continue
        if p.type == "thru_hole" and drill and len(p.size) >= 2:
            w, h = p.size[0], p.size[1]
            ring = min(w - drill[0], h - drill[1]) / 2
            if ring <= EPS:
                rep.add("fp-pad-size", rp, p.line, "thru_hole pad %s: drill %s is not smaller than the pad %gx%g "
                        "(no copper ring)" % (p.label(), "x".join("%g" % d for d in sorted(set(drill))), w, h))
            elif ring < MIN_ANNULAR_RING - EPS:
                thin_ring.append((p, ring))
    if thin_ring:
        rep.add("fp-annular-ring", rp, thin_ring[0][0].line, "%d plated hole(s) with an annular ring under %g mm: %s"
                % (len(thin_ring), MIN_ANNULAR_RING, _fmt_list("%s=%.3f" % (p.label(), r) for p, r in thin_ring)))

    # copper pads of different numbers: overlap (short) and clearance
    copper = [p for p in pads if p.number and p.type in ("smd", "thru_hole") and len(p.size) >= 2 and p.at]
    shorts, tight = [], []
    for i, a in enumerate(copper):
        for b in copper[i + 1:]:
            if a.number == b.number or not (_copper_sides(a) & _copper_sides(b)) or _stacked(a, b):
                continue
            gap = _copper_gap(a, b)
            if gap is None:
                continue
            if gap < -EPS:
                shorts.append((a, b, gap))
            elif gap < MIN_PAD_CLEARANCE - EPS:
                tight.append((a, b, gap))
    if shorts:
        rep.add("fp-pad-overlap", rp, shorts[0][0].line, "%d pair(s) of pads with different numbers overlap: %s"
                % (len(shorts), _fmt_list("%s/%s (%.3f mm)" % (a.label(), b.label(), -g) for a, b, g in shorts)))
    if tight:
        rep.add("fp-pad-clearance", rp, tight[0][0].line, "%d pair(s) of pads closer than %g mm: %s; check the land "
                "pattern against the datasheet" % (len(tight), MIN_PAD_CLEARANCE,
                                                    _fmt_list("%s/%s (%.3f mm)" % (a.label(), b.label(), g)
                                                              for a, b, g in tight)))

    # graphics: silk width, courtyard
    silk_bad = Counter()
    silk_line = None
    crtyd = []
    for node in root[1:]:
        h = head(node)
        if h not in GRAPHIC_HEADS:
            continue
        layer = child_value(node, "layer")
        w = _stroke_width(node)
        if layer in SILK_LAYERS and h in ("fp_line", "fp_rect") and not feq(w, 0.1):
            silk_bad["%s width %s" % (h, "missing" if w is None else "%g" % w)] += 1
            silk_line = silk_line or node.line
        if layer in CRTYD_LAYERS:
            crtyd.append((node, w))
    if silk_bad:
        rep.add("fp-silk-width", rp, silk_line, "silkscreen outline should be width 0.1, found: %s"
                % ", ".join("%s (x%d)" % kv for kv in silk_bad.items()))

    keepouts = [z for z in children(root, "zone") if any(True for _ in walk(z, "keepout"))]

    # inductors: keepout between the two pads
    if INDUCTOR_LIB_RE.match(parent):
        terminals = [p for p in smd_pads if p.number]
        boxes = [p.bbox() for p in terminals]
        if len(terminals) == 2 and terminals[0].number != terminals[1].number and all(boxes):
            a, b = boxes
            gap = _pad_gap(a, b)
            ind_keepouts = [z for z in keepouts if _covers_gap(z, a, b)]
            keepouts = [z for z in keepouts if z not in ind_keepouts]
            if gap >= INDUCTOR_KEEPOUT_MIN_GAP - EPS and not ind_keepouts:
                rep.add("fp-inductor-keepout", rp, terminals[0].line, "inductor pads are %.2f mm apart but there is "
                        "no keepout between them; add an F.Cu keepout zone covering the gap with tracks, vias and "
                        "copper pour not allowed" % gap)
            for z in ind_keepouts:
                layers = atoms(child(z, "layers") or child(z, "layer") or SList())
                rules = _keepout_rules(z)
                probs = []
                if "F.Cu" not in layers and "*.Cu" not in layers and "F&B.Cu" not in layers:
                    probs.append("not on F.Cu (layers %s)" % (" ".join(layers) or "missing"))
                for item in ("tracks", "vias", "copperpour"):
                    if rules.get(item) != "not_allowed":
                        probs.append("%s %s" % (item, rules.get(item, "missing")))
                if probs:
                    rep.add("fp-inductor-keepout", rp, z.line, "inductor keepout between the pads should be on F.Cu "
                            "with tracks, vias and copperpour not_allowed: %s" % ", ".join(probs))

    if crtyd or keepouts:
        parts = []
        if crtyd:
            parts.append("%d courtyard shape(s)" % len(crtyd))
        if keepouts:
            parts.append("%d keepout zone(s)" % len(keepouts))
        first = min([n.line for n, _ in crtyd] + [z.line for z in keepouts])
        rep.add("fp-courtyard-keepout", rp, first, "footprint has %s; courtyard/keepout is only allowed for "
                "RF/magnetic sensitive areas defined in the datasheet" % " and ".join(parts))
    bad_cy = [(n, w) for n, w in crtyd if not feq(w, 0.05)]
    if bad_cy:
        rep.add("fp-courtyard-width", rp, bad_cy[0][0].line, "%d courtyard shape(s) not width 0.05 (%s)"
                % (len(bad_cy), ", ".join(sorted(set("missing" if w is None else "%g" % w for _, w in bad_cy)))))

    # Reference / Value text
    texts = []
    for prop in children(root, "property"):
        if len(prop) > 1 and prop[1] in ("Reference", "Value"):
            texts.append((prop[1], prop))
    for t in children(root, "fp_text"):
        if len(t) > 2 and t[1] in ("reference", "value"):
            texts.append((t[1].capitalize(), t))
        elif len(t) > 2 and t[1] == "user" and t[2] == "${REFERENCE}" and child_value(t, "layer") in SILK_LAYERS:
            texts.append(("Reference", t))
    if not pads and board_only:
        texts = []  # graphics/logos: no reference designator conventions
    for kind, node in texts:
        size, thick = _font_size(node)
        want_t = 0.1 if kind == "Reference" else 0.15
        if len(size) < 2 or not (feq(size[0], 1) and feq(size[1], 1)) or not feq(thick, want_t):
            rule = "fp-ref-text" if kind == "Reference" else "fp-value-text"
            rep.add(rule, rp, node.line, "%s text is size %s thickness %s; expected (size 1 1) (thickness %g)"
                    % (kind, " ".join("%g" % s for s in size) or "missing",
                       "missing" if thick is None else "%g" % thick, want_t))


    check_against_datasheet(root, pads, "%s/%s" % (parent[:-len(".pretty")], stem), os.path.abspath(path), rp, rep)


def _list_file(lib):
    return os.path.join(DATASHEET_CHECKS, lib + ".json")


def _listed_mods(keys, lib=None):
    """The existing footprint files of these "Library/Footprint" keys."""
    pairs = [k.partition("/")[::2] for k in sorted(keys)]
    files = [os.path.join(FOOTPRINTS_DIR, a + ".pretty", b + ".kicad_mod") for a, b in pairs if lib in (None, a)]
    return [f for f in files if os.path.isfile(f)]


def check_datasheet_list(rep):
    """Every entry of the list must belong to a footprint that exists."""
    for key in sorted(datasheet_checks()):
        lib, _, name = key.partition("/")
        if not os.path.isfile(os.path.join(FOOTPRINTS_DIR, lib + ".pretty", name + ".kicad_mod")):
            rep.add("fp-datasheet-mismatch", rel(_list_file(lib)), 1, "'%s' has no footprint; rename or remove the "
                    "entry" % key)


def check_pin_list(rep, trees):
    """Every pin table must belong to a symbol that exists. `trees`: {library name: parsed file}."""
    for key in sorted(pin_checks()):
        lib, _, name = key.partition("/")
        if lib not in trees or not any(s[1:2] == [name] for s in children(trees[lib], "symbol")):
            rep.add("sym-datasheet-mismatch", rel(os.path.join(PIN_CHECKS, lib + ".json")), 1,
                    "'%s' has no symbol; rename or remove the entry" % key)


def datasheet_coverage(rep, n_fp):
    """(footprints compared with a drawing, footprints that need it)"""
    skip = sum(1 for f in rep.reviewed if f.rule == "fp-datasheet-unchecked")
    todo = sum(1 for f in rep.findings if f.rule == "fp-datasheet-unchecked")
    return n_fp - skip - todo, n_fp - skip


def check_pretty_dir(path, rep):
    key = os.path.abspath(path)
    if key not in _checked_pretty:
        _checked_pretty.add(key)
        check_lib_name(os.path.basename(key)[:-len(".pretty")], rel(path), rep, "Footprint library")
    files = sorted(f for f in os.listdir(path) if f.endswith(".kicad_mod"))
    for f in files:
        check_footprint_file(os.path.join(path, f), rep)
    return len(files)


# --------------------------------------------------------------------------
# Target selection
# --------------------------------------------------------------------------

def all_targets():
    syms = sorted(os.path.join(SYMBOLS_DIR, f) for f in os.listdir(SYMBOLS_DIR) if f.endswith(".kicad_sym"))
    pretties = sorted(os.path.join(FOOTPRINTS_DIR, d) for d in os.listdir(FOOTPRINTS_DIR)
                      if d.endswith(".pretty") and os.path.isdir(os.path.join(FOOTPRINTS_DIR, d)))
    return syms, pretties, []


def _keys_before(base, name):
    """Footprints in the datasheet list file `name` (<Library>.json) where this branch left BASE_REF."""
    git = ["git", "-C", REPO_ROOT]
    try:
        fork = subprocess.check_output(git + ["merge-base", base, "HEAD"]).decode().strip()
        old = subprocess.check_output(git + ["show", fork + ":footprints/datasheet_checks/" + name],
                                      stderr=subprocess.DEVNULL)
        return {name[:-len(".json")] + "/" + k for k in json.loads(old.decode("utf-8"))}
    except (OSError, subprocess.CalledProcessError, ValueError, TypeError):
        return set()  # the list is new on this branch


def changed_targets(base):
    cmd = ["git", "-C", REPO_ROOT, "diff", "-z", "--name-only", "--no-renames", "--diff-filter=AMD", base + "...HEAD", "--"]
    try:
        out = subprocess.check_output(cmd)
    except (OSError, subprocess.CalledProcessError) as exc:
        sys.stderr.write("error: could not run %s: %s\n" % (" ".join(cmd), exc))
        sys.exit(2)
    names = [n.decode("utf-8", "surrogateescape") for n in out.split(b"\0") if n]
    syms, mods, pretties = [], [], []
    for n in names:
        full = os.path.join(REPO_ROOT, *n.split("/"))
        if n.endswith(".kicad_sym") and os.path.isfile(full):
            syms.append(full)
        elif n.endswith(".kicad_mod") and os.path.isfile(full):
            mods.append(full)
            _must_be_listed.add(os.path.abspath(full))
        elif _is_list_file(full):
            # The list changed: compare its footprints again. An entry may not be dropped while its
            # footprint stays.
            name = os.path.basename(full)
            mods.extend(_listed_mods(datasheet_checks(), name[:-len(".json")]))
            dropped = _listed_mods(_keys_before(base, name) - set(datasheet_checks()))
            mods.extend(dropped)
            _must_be_listed.update(map(os.path.abspath, dropped))
        elif _is_pin_list(full):
            syms.extend(_library_of(full))
    syms = list(OrderedDict.fromkeys(os.path.normpath(s) for s in syms))
    mods = list(OrderedDict.fromkeys(os.path.normpath(m) for m in mods))
    return sorted(syms), pretties, sorted(mods)


def _in_folder(path, folder):
    return path.endswith(".json") and os.path.dirname(os.path.abspath(path)) == os.path.abspath(folder)


def _is_list_file(path):
    return _in_folder(path, DATASHEET_CHECKS)


def _is_pin_list(path):
    return _in_folder(path, PIN_CHECKS)


def _library_of(pin_list):
    """[the symbol library that a pin table file belongs to], [] if it is gone."""
    lib = os.path.join(SYMBOLS_DIR, os.path.basename(pin_list)[:-len(".json")] + ".kicad_sym")
    return [lib] if os.path.isfile(lib) else []


def classify_paths(paths):
    syms, pretties, mods = [], [], []
    for p in paths:
        p = os.path.normpath(p)
        if os.path.isdir(p):
            if p.endswith(".pretty"):
                pretties.append(p)
            else:
                for dirpath, dirnames, filenames in os.walk(p):
                    for d in sorted(dirnames):
                        if d.endswith(".pretty"):
                            pretties.append(os.path.join(dirpath, d))
                    dirnames[:] = [d for d in dirnames if not d.endswith(".pretty") and not d.startswith(".")]
                    syms.extend(os.path.join(dirpath, f) for f in sorted(filenames) if f.endswith(".kicad_sym"))
        elif os.path.isfile(p) and p.endswith(".kicad_sym"):
            syms.append(p)
        elif os.path.isfile(p) and p.endswith(".kicad_mod"):
            # Named one by one: these are the footprints about to be shared, so they need an entry.
            mods.append(p)
            _must_be_listed.add(os.path.abspath(p))
        elif os.path.isfile(p) and _is_list_file(p):
            mods.extend(_listed_mods(datasheet_checks(), os.path.basename(p)[:-len(".json")]))
        elif os.path.isfile(p) and _is_pin_list(p):
            syms.extend(_library_of(p))
        else:
            sys.stderr.write("error: '%s' is not a .kicad_sym file, .kicad_mod file or directory\n" % p)
            sys.exit(2)
    syms = list(OrderedDict((os.path.abspath(s), s) for s in reversed(syms)).values())[::-1]
    return syms, pretties, list(OrderedDict.fromkeys(os.path.normpath(os.path.abspath(m)) for m in mods))


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Check METU Power Lab KiCad libraries against DesignRules.md")
    ap.add_argument("paths", nargs="*", help=".kicad_sym files, .kicad_mod files, .pretty folders or directories")
    ap.add_argument("--all", action="store_true", help="check the whole library (symbols/ and footprints/)")
    ap.add_argument("--changed", metavar="BASE_REF", help="check files added/modified/renamed vs BASE_REF...HEAD")
    ap.add_argument("-q", "--quiet", action="store_true", help="do not print individual warnings")
    ap.add_argument("--exit-zero", action="store_true", help="always exit 0 (report only)")
    ap.add_argument("--list-rules", action="store_true", help="list the rules and their severity, then exit")
    ap.add_argument("--markdown", metavar="FILE", help="also write the full report as Markdown (used by the weekly audit)")
    args = ap.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    if args.list_rules:
        for rid, (sev, desc) in RULES.items():
            print("%-26s %-8s %s" % (rid, sev.upper(), desc))
        return 0

    if sum(bool(x) for x in (args.paths, args.all, args.changed)) != 1:
        ap.error("give either paths, --all or --changed BASE_REF")

    if args.all:
        syms, pretties, mods = all_targets()
    elif args.changed:
        syms, pretties, mods = changed_targets(args.changed)
    else:
        syms, pretties, mods = classify_paths(args.paths)

    rep = Reporter()
    if not (syms or pretties or mods):
        print("No symbol or footprint library files to check.")
        return 0

    # Library-wide field-name index: every repo symbol library plus the targets.
    trees = {}
    libraries = {}  # name -> tree, for the pin tables without a symbol
    field_index = FieldIndex()
    index_files = set(os.path.abspath(p) for p in syms)
    if os.path.isdir(SYMBOLS_DIR):
        index_files.update(os.path.join(SYMBOLS_DIR, f) for f in os.listdir(SYMBOLS_DIR) if f.endswith(".kicad_sym"))
    target_set = set(os.path.abspath(p) for p in syms)
    for f in sorted(index_files):
        sink = rep if f in target_set else Reporter()
        tree = read_and_parse(f, sink, ("kicad_symbol_lib",))
        if tree is not None:
            field_index.add_tree(tree)
            libraries[os.path.basename(f)[:-len(".kicad_sym")]] = tree
        if f in target_set:
            trees[f] = tree

    n_symbols = 0
    for s in syms:
        a = os.path.abspath(s)
        if trees.get(a) is not None:
            n_symbols += check_symbol_file(s, rep, field_index, tree=trees[a])
        else:
            check_lib_name(os.path.basename(s)[:-len(".kicad_sym")], rel(s), rep, "Symbol library")
    n_fp = 0
    for p in pretties:
        n_fp += check_pretty_dir(p, rep)
    for m in mods:
        check_footprint_file(m, rep)
        n_fp += 1

    if args.all or args.changed:
        check_datasheet_list(rep)
        check_pin_list(rep, libraries)
    for path, problem in _list_problems:
        rep.add("parse", rel(path), 1, problem)

    report(rep, args, len(syms), n_symbols, n_fp)
    if args.markdown:
        write_markdown(rep, args.markdown, len(syms), n_symbols, n_fp)
    if rep.count(ERROR) and not args.exit_zero:
        return 1
    return 0


def report(rep, args, n_sym_files, n_symbols, n_fp):
    gha = os.environ.get("GITHUB_ACTIONS") == "true"
    findings = sorted(rep.findings, key=lambda f: (f.path, f.line, f.severity != ERROR, f.rule))
    for f in findings:
        if args.quiet and f.severity != ERROR:
            continue
        if gha:
            print("::%s file=%s,line=%d,title=%s::%s" % (f.severity, _gh_escape_prop(f.path), f.line,
                                                         _gh_escape_prop("[%s]" % f.rule),
                                                         _gh_escape_data(f.message)))
        else:
            print("%-7s %s:%d: [%s] %s" % (f.severity.upper(), f.path, f.line, f.rule, f.message))

    per_rule = defaultdict(Counter)
    for f in rep.findings:
        per_rule[f.rule][f.severity] += 1
    n_err, n_warn = rep.count(ERROR), rep.count(WARNING)

    lines = ["", "Summary: checked %d symbol librar%s (%d symbols) and %d footprint(s)"
             % (n_sym_files, "y" if n_sym_files == 1 else "ies", n_symbols, n_fp)]
    for rid in RULES:
        if rid in per_rule:
            c = per_rule[rid]
            lines.append("  %-26s %4d error(s) %4d warning(s)" % (rid, c[ERROR], c[WARNING]))
    if n_fp:
        lines.append("Datasheet check: %d of %d footprint(s) compared with the maker's drawing"
                     % datasheet_coverage(rep, n_fp))
    if n_symbols:
        lines.append("Pin table check: %d of %d symbol(s) compared with the maker's pin table" % pin_coverage(rep))
    lines.append("Total: %d error(s), %d warning(s)" % (n_err, n_warn))
    if rep.reviewed:
        lines.append("(%d reviewed exception(s) not counted; see REVIEWED in tools/check_library.py)"
                     % len(rep.reviewed))
    if n_err:
        lines.append("Errors must be fixed before merging; see HowToCreateNewDesign/DesignRules.md.")
    print("\n".join(lines))

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if gha and summary_path:
        md = ["## Library standards check", "",
              "Checked %d symbol libraries (%d symbols) and %d footprints: **%d error(s)**, %d warning(s)."
              % (n_sym_files, n_symbols, n_fp, n_err, n_warn), ""]
        if per_rule:
            md += ["| Rule | Errors | Warnings | Description |", "|---|---:|---:|---|"]
            for rid, (sev, desc) in RULES.items():
                if rid in per_rule:
                    md.append("| `%s` | %d | %d | %s |" % (rid, per_rule[rid][ERROR], per_rule[rid][WARNING], desc))
        md.append("")
        md.append("Rules: `HowToCreateNewDesign/DesignRules.md`. Run locally with "
                  "`python tools/check_library.py <files>`.")
        try:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write("\n".join(md) + "\n")
        except OSError:
            pass


MARKDOWN_LIMIT = 60000  # GitHub issue bodies are capped at 65536 characters


def write_markdown(rep, path, n_sym_files, n_symbols, n_fp):
    """Full report as Markdown: totals, per-rule table, then every finding grouped by file."""
    n_err, n_warn = rep.count(ERROR), rep.count(WARNING)
    per_rule = defaultdict(Counter)
    for f in rep.findings:
        per_rule[f.rule][f.severity] += 1
    md = ["Checked %d symbol libraries (%d symbols) and %d footprints: **%d error(s)**, %d warning(s)."
          % (n_sym_files, n_symbols, n_fp, n_err, n_warn), "",
          "**%d of %d** footprints have been compared with the maker's drawing (`footprints/datasheet_checks/`)."
          % datasheet_coverage(rep, n_fp), "",
          "**%d of %d** symbols with named pins have been compared with the maker's pin table "
          "(`symbols/datasheet_checks/`)." % pin_coverage(rep), ""]
    if rep.reviewed:
        md += ["%d reviewed exception(s) are not counted (`REVIEWED` in `tools/check_library.py`)."
               % len(rep.reviewed), ""]
    if per_rule:
        md += ["| Rule | Errors | Warnings | Description |", "|---|---:|---:|---|"]
        for rid, (sev, desc) in RULES.items():
            if rid in per_rule:
                md.append("| `%s` | %d | %d | %s |" % (rid, per_rule[rid][ERROR], per_rule[rid][WARNING], desc))
        md.append("")
    by_file = OrderedDict()
    unchecked = [f for f in rep.findings if f.rule == "fp-datasheet-unchecked"]
    for f in sorted(rep.findings, key=lambda f: (f.severity != ERROR, f.path, f.line, f.rule)):
        if f.rule != "fp-datasheet-unchecked":  # listed once, in short, below
            by_file.setdefault(f.path, []).append(f)
    body = []
    for fpath, items in by_file.items():
        body.append("")
        body.append("#### `%s`" % fpath)
        for f in items:
            icon = ":x:" if f.severity == ERROR else ":warning:"
            body.append("- %s line %d `[%s]` %s" % (icon, f.line, f.rule, f.message.replace("|", "\\|")))
    text = "\n".join(md)
    shown = []
    used = len(text)
    for line in body:
        if used + len(line) + 1 > MARKDOWN_LIMIT:
            shown.append("")
            shown.append("_Report truncated; see the workflow run log for the full list._")
            break
        shown.append(line)
        used += len(line) + 1
    if by_file:
        text += "\n<details><summary>All findings (%d)</summary>\n%s\n\n</details>\n" % (len(rep.findings) - len(unchecked), "\n".join(shown))
    if unchecked:
        names = ["- `%s`" % f.path[len("footprints/"):].replace(".pretty/", "/").replace(".kicad_mod", "")
                 for f in sorted(unchecked, key=lambda f: f.path)]
        block = "\n<details><summary>Not yet compared with the maker's drawing (%d)</summary>\n\n%s\n\n</details>\n" % (
            len(names), "\n".join(names))
        if len(text) + len(block) <= MARKDOWN_LIMIT:
            text += block
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


if __name__ == "__main__":
    sys.exit(main())
