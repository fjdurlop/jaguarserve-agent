"""Compare extracted products with the known answers.

- field score: correct fields / expected fields. Fields are sku, name, manufacturer, category (a null that
  should be null counts as correct, and "other" is an empty category) and each expected spec.
- invented: values the sheet does not contain (a filled field that should be null, or an extra spec),
  as a share of all values returned. A wrong value for a real field lowers the field score instead.
- summary: word overlap (F1), reported apart because wording can differ and still be right.
"""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from extract.schema import OTHER, ProductSheet

SCALARS = ("sku", "name", "manufacturer", "category")

# Canonical unit -> other spellings (compared in lower case, without accents or final dots).
UNITS: dict[str, tuple[str, ...]] = {
    "h": ("hr", "hrs", "hour", "hours", "hora", "horas"),
    "min": ("mins", "minute", "minutes", "minuto", "minutos"),
    "s": ("sec", "secs", "seconds", "seg", "segundos"),
    "months": ("month", "mo", "mos", "mes", "meses"),
    "years": ("year", "yr", "yrs", "ano", "anos"),
    "degrees": ("degree", "deg", "°", "º", "grado", "grados"),
    "kg": ("kgs", "kilogram", "kilograms", "kilos"),
    "g": ("gr", "grs", "grams", "gramos"),
    "w": ("watt", "watts", "vatios"),
    "db": ("dba", "decibels"),
    "in": ("inch", "inches", "pulg", "pulgadas", '"'),
    "l": ("lt", "lts", "liter", "liters", "litro", "litros"),
    "ml": ("cc",),
    "mm": (),
    "cm": (),
    "hz": (),
    "kv": (),
    "j": ("joule", "joules", "julios"),
    "rpm": ("r/min",),
    "lb": ("lbs", "pound", "pounds"),
    "ft": ("foot", "feet"),
    "um": ("µm", "μm", "micron", "microns", "micras"),
    "lux": ("lx",),
    "gb": ("gigabytes",),
    "%": ("percent", "por ciento"),
    "l/min": ("lpm", "lt/min"),
    "ml/h": ("ml/hr", "cc/h"),
    "ml/min": (),
    "mmhg": (),
    "c": ("°c", "ºc", "deg c"),
}
_UNIT = {alias: canon for canon, aliases in UNITS.items() for alias in (canon, *aliases)}
_CONVERT = {"g": ("kg", 1e-3), "min": ("h", 1 / 60), "ml": ("l", 1e-3), "mm": ("cm", 0.1)}


def _plain(text: str) -> str:
    text = re.sub("[™®©]", " ", text)
    text = unicodedata.normalize("NFKD", text.replace("º", "°").replace("µ", "u").replace("μ", "u"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).lower().split())


def norm_text(text: str | None) -> str:
    return re.sub(r"[^a-z0-9%/+]+", " ", _plain(text or "")).strip()


def norm_value(text: str) -> tuple:
    """'4,8 kgs' and '4800 g' both become (4.8, 'kg'). Text without a number becomes its words."""
    t = re.sub(r"(?:°|\bdeg(?:rees)?\b)\s*c\b", "°c", _plain(text))
    t = re.sub(r"(?<=\d),(?=\d{1,2}(?!\d))", ".", t)
    t = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", t)
    t = re.sub(r"(?<=[\d%])\s*(?:-|–|—|\bto\b|\ba\b)\s*(?=\d)", " ~ ", t)
    out: list = []
    for tok in re.findall(r"\d+(?:\.\d+)?|~|[^\W\d_]+(?:/[^\W\d_]+)?|°c|°|%|\"|\+", t):
        if re.fullmatch(r"\d+(?:\.\d+)?", tok):
            out.append(float(tok))
        else:
            out.append(_UNIT.get(tok, tok))
    units = [x for x in out if isinstance(x, str) and x != "x"]
    if "x" in out and len(units) > 1 and len(set(units)) == 1:  # "60 cm x 45 cm" is "60 x 45 cm"
        out = [x for x in out if x != units[0]] + units[:1]
    if len(out) == 2 and isinstance(out[0], float) and out[1] in _CONVERT:
        unit, factor = _CONVERT[out[1]]
        out = [out[0] * factor, unit]
    return tuple(round(x, 4) if isinstance(x, float) else x for x in out)


def _spec_names(expected_name: str, accept: dict) -> set[str]:
    return {norm_text(n) for n in (expected_name, *accept.get(expected_name, {}).get("names", ()))}


def _spec_values(spec: dict, accept: dict) -> set[tuple]:
    return {norm_value(v) for v in (spec["value"], *accept.get(spec["name"], {}).get("values", ()))}


@dataclass
class Score:
    records: int = 0
    valid: int = 0
    correct: int = 0
    expected: int = 0
    returned: int = 0
    invented: int = 0
    summary_sum: float = 0.0
    summary_n: int = 0

    def add(self, other: "Score") -> None:
        for k, v in vars(other).items():
            setattr(self, k, getattr(self, k) + v)

    @staticmethod
    def _pct(a: float, b: float) -> float:
        return round(100 * a / b, 1) if b else 0.0

    def as_dict(self) -> dict:
        return {
            "records": self.records,
            "valid_json": self._pct(self.valid, self.records),
            "field_score": self._pct(self.correct, self.expected),
            "invented": self._pct(self.invented, self.returned),
            "summary_f1": self._pct(self.summary_sum, self.summary_n),
        }


def _overlap(a: str, b: str) -> float:
    x, y = Counter(norm_text(a).split()), Counter(norm_text(b).split())
    same = sum((x & y).values())
    return 2 * same / (sum(x.values()) + sum(y.values())) if same else 0.0


def score_one(got: ProductSheet | None, expected: dict, accept: dict | None = None) -> Score:
    """`accept` maps an expected spec name to other valid spellings: {"names": [...], "values": [...]}.

    The key of a fixed field ("name", "category") works the same. "optional" lists spec values that are in the
    sheet but not required: they are neither right nor invented. "any_summary": do not judge the summary."""
    accept = accept or {}
    s = Score(records=1, expected=len(SCALARS) + len(expected["specs"]))
    if expected.get("summary"):
        s.summary_n = 1
    if got is None:
        return s
    s.valid = 1
    for f in SCALARS:
        have, want = norm_text(getattr(got, f)), norm_text(expected[f])
        if f == "category":
            have, want = ("" if x == OTHER else x for x in (have, want))
        also = {norm_text(v) for v in accept.get(f, {}).get("values", ())}
        if f == "category":
            also = {"" if x == OTHER else x for x in also}
        s.correct += have == want or have in also
        s.returned += bool(have)
        s.invented += bool(have) and not want and have not in also
    if got.summary and not accept.get("any_summary"):
        s.returned += 1
        if expected.get("summary"):
            s.summary_sum = _overlap(got.summary, expected["summary"])
        else:
            s.invented += 1

    left = [x for x in got.specs if x.name.strip() and x.value.strip()]
    s.returned += len(left)
    missing = []
    for want in expected["specs"]:  # by name
        names = _spec_names(want["name"], accept)
        hits = [x for x in left if norm_text(x.name) in names]
        if not hits:
            missing.append(want)
            continue
        values = _spec_values(want, accept)
        hit = next((x for x in hits if norm_value(x.value) in values), hits[0])
        s.correct += norm_value(hit.value) in values
        left.remove(hit)
    for want in missing:  # a reasonable other name: shares a word and has the right value
        words = {w for n in _spec_names(want["name"], accept) for w in n.split()}
        values = _spec_values(want, accept)
        hit = next(
            (x for x in left if words & set(norm_text(x.name).split()) and norm_value(x.value) in values),
            None,
        )
        if hit:
            s.correct += 1
            left.remove(hit)
    optional = {norm_value(v) for v in accept.get("optional", ())}
    extra = [x for x in left if norm_value(x.value) in optional]
    s.returned -= len(extra)
    s.invented += len(left) - len(extra)
    return s
