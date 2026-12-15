"""Conservative Radioss block reader: original bytes remain the authority.

Only explicitly described fields are writable. Unrecognized cards, comments,
line endings, ordering, and unedited fields are never reformatted.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from copy import copy
import hashlib
from itertools import accumulate
import json
import math
import re
from uuid import UUID, uuid4, uuid5

from ..cae_core.errors import PrepError
from .modeling import (ELEMENT_ALIASES, JOHNSON_COOK_MATERIALS, LAW2_FIELDS, LAW2_FIELD_UNITS,
                       STRUCTURAL_MATERIALS, condition_scalar_default, material_family,
                       reject_default_zero, validate_law2_coupling)


def number(value: str) -> float:
    return float(value.replace("D", "E").replace("d", "e"))


def coordinate_text(value: float) -> str:
    """Shortest text, from 12 digits, that keeps the value in a 20-column field."""
    best = ""
    for digits in range(12, 18):
        text = format(value, f".{digits}g")
        if len(text) > 20:
            continue  # More digits can switch to a shorter, non-exponent spelling.
        best = text
        if float(text) == value:
            break
    return best


_INCLUDE = re.compile(r"^\s*#include\b(.*)$", re.I)
_FILE_DIRECTIVE = re.compile(r"^\s*#(?:include|enddata)\b", re.I)
_TEXT_LINES = re.compile(r"([^\n\r\v\f\x1c-\x1e\x85\u2028\u2029]*)(?:\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]|$)")


def _text_lines(text):
    """Iterate splitlines-compatible rows without retaining a second row list."""
    for match in _TEXT_LINES.finditer(text):
        if match.start() < len(text):
            yield match[1]


def _first_line(text):
    return next(_text_lines(text), "")


@dataclass(frozen=True)
class IncludeDirective:
    path: str
    header_row: int
    filename_row: int

    def replace_path(self, lines, path, *, preserve_quotes=True):
        row = self.filename_row
        line = lines[row]
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        start = _INCLUDE.match(body).start(1) if row == self.header_row else 0
        rest = body[start:]
        prefix = rest[:len(rest) - len(rest.lstrip())]
        token = rest.strip()
        if preserve_quotes and len(token) >= 2 and token[0] in ('"', "'") and token[-1] == token[0]:
            path = token[0] + path + token[0]
        if row == self.header_row and not prefix:
            prefix = " "
        lines[row] = body[:start] + prefix + path + ending


def _include_layout(lines, stop):
    references = []
    for index in range(stop):
        line = lines[index]
        if not line.lstrip().startswith("#") or not (match := _INCLUDE.match(line)):
            continue
        path = match[1].strip()
        filename_row = index
        if not path:
            for cursor in range(index + 1, stop):
                candidate = lines[cursor].strip()
                if candidate.startswith("/") or _FILE_DIRECTIVE.match(candidate):
                    break
                if candidate and not candidate.startswith("#"):
                    path = candidate
                    filename_row = cursor
                    break
        references.append(IncludeDirective(path.strip('"\''), index, filename_row))
    return tuple(references)


def _is_comment(line):
    return line.lstrip().startswith("#") and not _FILE_DIRECTIVE.match(line)


def _valid_retained_comments(text):
    if not isinstance(text, str):
        return False
    try:
        text.encode("latin1")
    except UnicodeError:
        return False
    return not text or (text.endswith(("\r", "\n")) and all(_is_comment(line) for line in text.splitlines()))


@dataclass(frozen=True)
class Card:
    id: str
    keyword: str
    start: int
    stop: int
    data: tuple[int, ...]
    title: str
    category: str


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    type: str
    line: int
    start: int
    stop: int
    minimum: float | None = None
    maximum: float | None = None
    strict_minimum: bool = False
    strict_maximum: bool = False
    blank_default: float | None = None
    zero_default: bool = False


class DeckResource:
    kind = "radioss-deck"

    def __init__(self, raw: bytes, *, resource_id: str | None = None, name: str = "model_0000.rad",
                 is_include: bool = False):
        self.id = resource_id or str(uuid4())
        UUID(self.id)
        self.raw = bytes(raw)
        self._raw_digest = hashlib.sha256(self.raw).digest()
        self.name = name
        self.is_include = is_include
        self._restored_state_version = 5
        self._patches: dict[str, dict[str, object]] = {}
        self._created: list[dict[str, str]] = []
        self._deleted: set[str] = set()
        self._replaced: dict[str, str] = {}
        self._retained_comments: dict[str, str] = {}
        self._node_positions: dict[str, list[float]] = {}
        self._state_token_cache = None
        self._structure_token_cache = None
        self._source_lines = self.raw.decode("latin1").splitlines(keepends=True)
        self._parse_layout(self._source_lines)
        self._source_cards = tuple(self.cards)
        self._source_active_stop = self.active_stop
        if not self.cards and not is_include:
            raise PrepError("invalid_deck", "Radioss 블록 카드가 없는 파일입니다.", {"name": name})

    def _parse_layout(self, lines, card_ids=None, *, comment_boundaries=()):
        """Build the editing projection; explicit identities survive structural edits."""
        self.lines = list(lines)
        self.active_stop = next((i for i, line in enumerate(self.lines)
                                 if self.is_include and re.match(r"^\s*#enddata\b", line, re.I)), len(self.lines))
        self.include_directives = _include_layout(self.lines, self.active_stop)
        include_starts = [item.header_row for item in self.include_directives]
        filename_rows = {item.filename_row for item in self.include_directives}
        starts = [i for i, line in enumerate(self.lines[:self.active_stop]) if line.startswith("/")]
        if card_ids is not None and len(card_ids) != len(starts):
            raise PrepError("invalid_project", "Card identity count does not match the deck layout.")
        self.cards, self.diagnostics = [], []
        for ordinal, start in enumerate(starts):
            stop = starts[ordinal + 1] if ordinal + 1 < len(starts) else self.active_stop
            if comment_boundaries:
                boundary = bisect_right(comment_boundaries, start)
                if boundary < len(comment_boundaries):
                    stop = min(stop, comment_boundaries[boundary])
            keyword = self.lines[start].strip()
            data = tuple(i for i in range(start + 1, stop)
                         if i not in filename_rows and self.lines[i].strip() and not self.lines[i].lstrip().startswith("#"))
            category = self._category(keyword)
            if category == "Materials":
                # File directives after a material must not enter a copied or deleted card.
                last_data = data[-1] if data else start
                stop = next((i for i in range(last_data + 1, stop) if _FILE_DIRECTIVE.match(self.lines[i])), stop)
            if include_starts and category in ("Nodes", "Elements"):
                # A directive following the last mesh row belongs to the file.
                boundary = bisect_right(include_starts, data[-1] if data else start)
                if boundary < len(include_starts):
                    stop = min(stop, include_starts[boundary])
            title = self.lines[data[0]].strip() if data and category not in ("Nodes", "Elements") else ""
            try:
                title = title.encode("latin1").decode("utf-8")
            except UnicodeError:
                pass
            identity = card_ids[ordinal] if card_ids is not None else str(uuid5(UUID(self.id), str(ordinal) + ":" + keyword))
            self.cards.append(Card(identity, keyword, start, stop, data, title, category))
        self._by_id = {card.id: card for card in self.cards}
        for card in self.cards:
            if card.keyword.upper().startswith("/TRANSFORM"):
                self.diagnostics.append({"severity": "warning", "code": "display_transform_not_applied",
                    "message": "변환 카드는 원문으로 보존합니다. 3D 표시는 변환 전 좌표일 수 있습니다.", "card_id": card.id})
            if card.keyword.upper().startswith("/BCS/") and not self._schema(card):
                self.diagnostics.append({"severity": "warning", "code": "bcs_layout_not_editable",
                    "message": "구속 카드의 고정 폭을 해석하지 못했습니다. 원문을 보존하며 편집하지 않습니다.", "card_id": card.id})

    @property
    def newline(self):
        for line in self._source_lines:
            if line.endswith("\r\n"): return "\r\n"
            if line.endswith("\n"): return "\n"
            if line.endswith("\r"): return "\r"
        return "\n"

    def _rebuild_layout(self):
        """Retain original spans, inserting new blocks before /END or #enddata."""
        first = self._source_cards[0].start if self._source_cards else self._source_active_stop
        chunks = ["".join(self._source_lines[:first])]
        detached_comments = []
        identities, inserted = [], False
        def retain(text):
            if text:
                detached_comments.append(len(chunks))
                chunks.append(text)

        def insert():
            nonlocal inserted
            if self._created and chunks and chunks[-1] and not chunks[-1].endswith(("\n", "\r")):
                chunks.append(self.newline)
            for item in self._created:
                if "comments" in item:
                    retain(item["comments"])
                else:
                    chunks.append(item["text"])
                    identities.append(item["id"])
            inserted = True
        for ordinal, card in enumerate(self._source_cards):
            if card.keyword.upper() == "/END" and not inserted:
                insert()
            if card.id not in self._deleted:
                chunks.append(self._replaced.get(card.id, "".join(self._source_lines[card.start:card.stop])))
                identities.append(card.id)
            elif card.id in self._retained_comments:
                retain(self._retained_comments[card.id])
            elif not self.is_include or card.category in ("Nodes", "Elements"):
                retain(self._comment_text(self._source_lines[card.start + 1:card.stop]))
            next_start = self._source_cards[ordinal + 1].start if ordinal + 1 < len(self._source_cards) else self._source_active_stop
            if card.stop < next_start:
                chunks.append("".join(self._source_lines[card.stop:next_start]))
        if not inserted: insert()
        chunks.append("".join(self._source_lines[self._source_active_stop:]))
        lines = "".join(chunks).splitlines(keepends=True)
        boundaries = ()
        if detached_comments:
            offsets = list(accumulate(map(len, chunks), initial=0))
            comment_offsets = {offsets[index] for index in detached_comments}
            # Retained comments belong to the file and must not enter adjacent card edits.
            boundaries = tuple(row for row, offset in enumerate(accumulate(map(len, lines), initial=0))
                               if offset in comment_offsets)
        self._parse_layout(lines, identities, comment_boundaries=boundaries)

    def _comment_text(self, lines):
        return "".join(line if line.endswith(("\r", "\n")) else line + self.newline
                       for line in lines if _is_comment(line))

    @staticmethod
    def _category(keyword: str) -> str:
        root = keyword.upper().split("/")[1]
        return {"NODE": "Nodes", "SHELL": "Elements", "SH3N": "Elements", "BRICK": "Elements",
                "QUAD": "Elements", "SH4N": "Elements", "SPHCEL": "Elements", "SPRING": "Elements", "PENTA6": "Elements", "PYRA5": "Elements",
                "TETRA4": "Elements", "TETRA": "Elements", "TETRA10": "Elements", "BEAM": "Elements", "TRUSS": "Elements",
                "MAT": "Materials", "PROP": "Properties", "PART": "Parts", "BCS": "Constraints",
                "INTER": "Contacts", "FUNCT": "Curves", "GRNOD": "Groups", "SURF": "Groups",
                "GRSH3N": "Groups", "GRSHEL": "Groups", "GRQUAD": "Groups", "GRBRIC": "Groups", "GRBEAM": "Groups", "GRTRUS": "Groups", "SKEW": "Coordinate systems",
                "PLOAD": "Loads", "CLOAD": "Loads", "INIVEL": "Initial conditions"}.get(root, "Other cards")

    def card(self, card_id: str) -> Card:
        try:
            return self._by_id[card_id]
        except KeyError:
            raise PrepError("card_not_found", "카드를 찾을 수 없습니다.", {"card_id": card_id}) from None

    def _schema(self, card: Card, *, strict=False) -> list[Field]:
        key = card.keyword.upper().split("/")
        data = card.data
        fields: list[Field] = []
        law = material_family(card.keyword) if key[1] == "MAT" else None
        if law in STRUCTURAL_MATERIALS and len(data) >= 3:
            fields = [Field("density", "밀도 (입력 덱 단위)", "float", data[1], 0, 20, 0, strict_minimum=True),
                      Field("young_modulus", "Young 계수 (입력 덱 단위)", "float", data[2], 0, 20, 0, strict_minimum=True),
                      Field("poisson_ratio", "Poisson 비", "float", data[2], 20, 40, -1, 0.5, True, True)]
            if law in JOHNSON_COOK_MATERIALS:
                iflag = self.lines[data[2]].rstrip("\r\n")[40:50].strip()
                for field in LAW2_FIELDS:
                    if field.row >= len(data) or (field.name in ("a", "b", "n") and iflag not in ("", "0")):
                        continue
                    fields.append(Field(field.name, field.label, "float", data[field.row], field.start,
                                        field.start + 20, 0, field.maximum, strict_minimum=field.name == "a",
                                        blank_default=None if field.name == "a" else 0.))
        elif (len(key) in (3, 4) and key[1] == "PART" and key[2].isdigit()
              and (len(key) == 3 or key[3].isdigit()) and len(data) >= 2):
            fields = [Field("property_id", "Property ID", "int", data[1], 0, 10, 1),
                      Field("material_id", "Material ID", "int", data[1], 10, 20, 1)]
        elif len(key) > 1 and key[1] == "BCS" and len(data) >= 2:
            line = self.lines[data[1]].rstrip("\r\n")
            # /BCS uses fields of width 6 (Tra), 4 (Rot), then two width-10 IDs.
            if len(line) >= 10 and re.fullmatch(r"[01]{3}", line[:6].strip()) and re.fullmatch(r"[01]{3}", line[6:10].strip()):
                t = line[:6].index(line[:6].strip())
                r = 6 + line[6:10].index(line[6:10].strip())
                fields = [Field(name, label, "bool", data[1], position, position + 1)
                          for name, label, position in [("tx", "병진 X 고정", t), ("ty", "병진 Y 고정", t + 1),
                          ("tz", "병진 Z 고정", t + 2), ("rx", "회전 X 고정", r),
                          ("ry", "회전 Y 고정", r + 1), ("rz", "회전 Z 고정", r + 2)]]
        elif len(key) > 2 and key[1] == "INTER" and key[2] in ("TYPE24", "TYPE7") and len(data) >= 5:
            row = 4
            if key[2] == "TYPE7":
                try: curvature = int(self.lines[data[1]][80:90].strip() or "0")
                except ValueError: curvature = None
                if curvature not in (0, 1, 2, 3): return []
                if curvature in (1, 2): row = 5
            if len(data) > row:
                try:
                    default, zero_default = condition_scalar_default(card.keyword, "friction", [self.lines[index] for index in data])
                except PrepError:
                    return []
                fields = [Field("friction", "마찰 함수 배율" if zero_default else "마찰계수", "float", data[row], 20, 40, 0,
                                blank_default=default, zero_default=zero_default)]
        elif len(key) > 1 and key[1] == "FUNCT" and len(data) >= 2:
            for row, line in enumerate(data[1:]):
                fields += [Field(f"point_{row}_x", f"곡선 {row + 1}: X (입력 덱 단위)", "float", line, 0, 20),
                           Field(f"point_{row}_y", f"곡선 {row + 1}: Y (입력 덱 단위)", "float", line, 20, 40)]
        elif len(key) > 2 and key[1:3] == ["INIVEL", "TRA"] and len(data) >= 2:
            fields = [Field(name, label, "float", data[1], offset, offset + 20, blank_default=0.0)
                      for name, label, offset in [("vx", "초기 속도 X (입력 덱 단위)", 0),
                                                 ("vy", "초기 속도 Y (입력 덱 단위)", 20),
                                                 ("vz", "초기 속도 Z (입력 덱 단위)", 40)]]
        elif len(key) > 2 and key[1] == "PROP" and key[2] in ("SHELL", "TYPE1") and len(data) >= 4:
            fields = [Field("thickness", "두께 (입력 덱 단위)", "float", data[3], 20, 40, 0, strict_minimum=True)]
        elif len(key) > 2 and key[1] == "PROP" and key[2] in ("BEAM", "TYPE3") and len(data) >= 5:
            fields = [Field(name, label, "float", data[3], start, start+20, 0, strict_minimum=True)
                      for name, label, start in (("area", "Beam area", 0), ("iyy", "Beam IYY", 20),
                                                 ("izz", "Beam IZZ", 40), ("ixx", "Beam IXX", 60))]
        elif len(key) > 2 and key[1] == "PROP" and key[2] in ("TRUSS", "TYPE2") and len(data) >= 2:
            fields = [Field("area", "Truss area", "float", data[1], 0, 20, 0, strict_minimum=True),
                      Field("initial_gap", "Initial truss gap", "float", data[1], 20, 40, 0, blank_default=0.)]
        if strict:
            return fields
        valid = []
        for field in fields:
            try:
                self._read_field(field)
                valid.append(field)
            except (ValueError, IndexError):
                continue
        return valid

    def validate_elastic_slots(self, card_id):
        """Require valid stored and effective values for every elastic slot."""
        card = self.card(card_id)
        fields = self._schema(card, strict=True)
        if len(fields) != 3:
            raise PrepError("invalid_target_card", "The material card needs complete density, modulus and Poisson ratio rows.")
        patches = self._patches.get(card_id, {})
        for field in fields:
            try:
                stored = self._read_field(field)
                self._validated_value(field, stored)
                if field.name in patches:
                    self._validated_value(field, patches[field.name])
            except (ValueError, IndexError, PrepError):
                raise PrepError("invalid_target_card", "An existing elastic material slot is invalid.",
                                {"card_id": card_id, "field": field.name}) from None

    def _read_field(self, field: Field) -> object:
        text = self.lines[field.line].rstrip("\r\n")[field.start:field.stop].strip()
        if field.type == "bool":
            if text not in ("0", "1"):
                raise ValueError(text)
            return text == "1"
        if field.type == "int":
            return int(text)
        result = field.blank_default if not text and field.blank_default is not None else number(text)
        if field.zero_default and result == 0: result = field.blank_default
        if not math.isfinite(result):
            raise ValueError(text)
        return result

    def unit_context(self, card: Card | None = None) -> dict:
        units = None
        for item in self.cards:
            if item.keyword.upper() == "/BEGIN" and len(item.data) >= 3:
                tokens = self.lines[item.data[2]].split()
                if len(tokens) == 3:
                    units = dict(zip(("mass", "length", "time"), tokens))
                break
        parts = card.keyword.split("/") if card else []
        return {"basis": "input_deck", "global": units,
                "unit_id": parts[4] if len(parts) > 4 and parts[1].upper() == "MAT" else None}

    def card_fields(self, card_id: str) -> list[dict]:
        card = self.card(card_id)
        patches = self._patches.get(card_id, {})
        def effective(field):
            value = patches.get(field.name, self._read_field(field))
            return field.blank_default if field.zero_default and value == 0 else value
        return [{"name": f.name, "label": f.label, "type": f.type,
                 "value": effective(f), "writable": True,
                 "units": self.unit_context(card), "minimum": f.minimum, "maximum": f.maximum}
                for f in self._schema(card)]

    def _validated_value(self, field, value, *, _restore_default_zero=False):
        if field.type == "bool":
            if not isinstance(value, bool):
                raise PrepError("invalid_value", "구속 값은 true 또는 false여야 합니다.")
            return value
        if field.type == "int":
            if type(value) is not int:
                raise PrepError("invalid_value", "An integer native ID is required.")
            normalized = value
        else:
            try:
                if isinstance(value, bool): raise ValueError()
                normalized = float(value)
                if not math.isfinite(normalized): raise ValueError()
            except (TypeError, ValueError, OverflowError):
                raise PrepError("invalid_value", "유한한 수치가 필요합니다.", {"field": field.name}) from None
        if field.zero_default and not _restore_default_zero: reject_default_zero(normalized, field.name)
        if field.minimum is not None and (normalized < field.minimum or (field.strict_minimum and normalized == field.minimum)):
            raise PrepError("invalid_value", "허용 범위보다 작습니다.", {"field": field.name, "minimum": field.minimum})
        if field.maximum is not None and (normalized > field.maximum or (field.strict_maximum and normalized == field.maximum)):
            raise PrepError("invalid_value", "허용 범위보다 큽니다.", {"field": field.name, "maximum": field.maximum})
        text = str(normalized) if field.type == "int" else repr(normalized)
        if normalized != self._read_field(field) and len(text) > field.stop - field.start:
            raise PrepError("field_overflow", "솔버 필드 폭에 값을 기록할 수 없습니다.")
        return normalized

    def patched_state(self, card_id: str, name: str, value: object) -> dict:
        return self.fields_state(card_id, {name: value})

    def fields_state(self, card_id: str, values: dict, *, _restore_default_zero=False) -> dict:
        schema = {field.name: field for field in self._schema(self.card(card_id))}
        result = self.snapshot()
        patches = result["patches"]
        for name, value in values.items():
            field = schema.get(name)
            if field is None:
                raise PrepError("field_not_writable", "이 필드는 원문 보존 전용입니다.", {"card_id": card_id, "field": name})
            normalized = self._validated_value(field, value, _restore_default_zero=_restore_default_zero)
            if (not _restore_default_zero and field.zero_default and patches.get(card_id, {}).get(name) == 0
                    and normalized == field.blank_default):
                continue  # Preserve a legacy raw-zero patch whose effective value already matches.
            if normalized != self._read_field(field):
                patches.setdefault(card_id, {})[name] = normalized
            else:
                patches.get(card_id, {}).pop(name, None)
                if card_id in patches and not patches[card_id]: patches.pop(card_id)
        if self.card(card_id).keyword.upper().startswith("/FUNCT/") and values:
            from .modeling import curve_points
            merged = {name: patches.get(card_id, {}).get(name, self._read_field(field)) for name, field in schema.items()}
            curve_points([(merged.get(f"point_{i}_x"), merged.get(f"point_{i}_y")) for i in range(len(self.card(card_id).data) - 1)])
        law2_changes = values.keys() & LAW2_FIELD_UNITS.keys()
        if law2_changes and material_family(self.card(card_id).keyword) in JOHNSON_COOK_MATERIALS:
            merged = {name: patches.get(card_id, {}).get(name, self._read_field(schema[name]))
                      for name in schema.keys() & LAW2_FIELD_UNITS.keys()}
            validate_law2_coupling(merged, law2_changes)
        return result

    def snapshot(self) -> dict:
        return {"state_version": 5, "patches": {key: dict(value) for key, value in self._patches.items()},
                "created": [dict(item) for item in self._created], "deleted": sorted(self._deleted),
                "replaced": dict(self._replaced), "retained_comments": dict(self._retained_comments),
                "node_positions": {key: list(value) for key, value in self._node_positions.items()}}

    def _position_rows(self, positions):
        if not isinstance(positions, dict):
            raise PrepError("invalid_project", "Node positions must be a sparse native-ID mapping.")
        if not positions:
            return {}
        rows = {}
        for card in self.cards:
            if card.keyword.upper() != "/NODE":
                continue
            for index in card.data:
                try:
                    identifier = str(int(self.lines[index][:10]))
                except ValueError:
                    continue
                if identifier in rows:
                    raise PrepError("ambiguous_reference", "Node coordinates require unique IDs in their resource.")
                rows[identifier] = index
        result = {}
        for identifier, xyz in positions.items():
            if (not isinstance(identifier, str) or not identifier.isascii() or not identifier.isdecimal()
                    or str(int(identifier)) != identifier or int(identifier) < 1 or identifier not in rows
                    or not isinstance(xyz, (list, tuple)) or len(xyz) != 3
                    or any(type(value) not in (int, float) or not math.isfinite(value) for value in xyz)):
                raise PrepError("invalid_project", "Invalid sparse node identity or coordinates.")
            index = rows[identifier]
            line = self.lines[index]
            body = line.rstrip("\r\n")
            fields = []
            for offset, value in zip((10, 30, 50), xyz):
                field = body[offset:offset + 20]
                # An axis that did not move keeps its native text.
                fields.append(field if len(field) == 20 and field.strip() and number(field) == value
                              else coordinate_text(value).rjust(20))
            if any(len(field) != 20 for field in fields):
                raise PrepError("invalid_project", "Coordinates exceed the native fixed-width field.")
            # Preserve ID bytes, trailing native fields, comments and line endings.
            result[index] = body[:10] + "".join(fields) + body[70:] + line[len(body):]
        return result

    def node_positions_state(self, positions):
        """Prepare sparse absolute coordinates; application validates physical effects."""
        self._position_rows(positions)
        state = self.snapshot()
        state["node_positions"].update({key: list(value) for key, value in positions.items()})
        self.prepare_state(state)
        return state

    def prepare_state(self, state):
        candidate = copy(self)
        candidate.restore(state)
        return candidate.snapshot()

    def restore(self, state: dict) -> None:
        """Validate a candidate before replacing live state; legacy patch dictionaries still read."""
        if not isinstance(state, dict):
            raise PrepError("invalid_project", "편집 패치 형식이 잘못됐습니다.")
        if "state_version" in state and type(state["state_version"]) is not int:
            raise PrepError("invalid_project", "Unsupported structural deck state.")
        original_version = state.get("state_version", 1)
        if "state_version" not in state:
            state = {"state_version": 2, "patches": state, "created": [], "deleted": []}
        if state.get("state_version") == 2 and set(state) == {"state_version", "patches", "created", "deleted"}:
            state = {**state, "state_version": 3, "replaced": {}}
        if state.get("state_version") == 3 and set(state) == {"state_version", "patches", "created", "deleted", "replaced"}:
            state = {**state, "state_version": 4, "node_positions": {}}
        fields_v4 = {"state_version", "patches", "created", "deleted", "replaced", "node_positions"}
        if state.get("state_version") == 4 and set(state) == fields_v4:
            state = {**state, "state_version": 5, "retained_comments": {}}
        if (type(state.get("state_version")) is not int or state["state_version"] != 5
                or set(state) != fields_v4 | {"retained_comments"}
                or not isinstance(state["patches"], dict) or not isinstance(state["created"], list)
                or not isinstance(state["deleted"], list) or not isinstance(state["replaced"], dict)
                or not isinstance(state["node_positions"], dict) or not isinstance(state["retained_comments"], dict)):
            raise PrepError("invalid_project", "Unsupported structural deck state.")
        source_ids = {card.id for card in self._source_cards}
        created, used = [], set(source_ids)
        allowed_created_keys = ({"id", "text"}, {"id", "comments"}) if original_version >= 5 else ({"id", "text"},)
        for item in state["created"]:
            if (not isinstance(item, dict) or set(item) not in allowed_created_keys
                    or not all(isinstance(value, str) for value in item.values())):
                raise PrepError("invalid_project", "Invalid created card block.")
            try:
                UUID(item["id"])
                if "text" in item:
                    item["text"].encode("latin1")
            except (ValueError, UnicodeError):
                raise PrepError("invalid_project", "Invalid created card identity or encoding.") from None
            if item["id"] in used:
                raise PrepError("invalid_project", "Duplicate created card identity.")
            if "comments" in item:
                if not item["comments"] or not _valid_retained_comments(item["comments"]):
                    raise PrepError("invalid_project", "Invalid retained comments for a deleted created card.")
                created.append(dict(item))
                used.add(item["id"])
                continue
            lines = item["text"].splitlines()
            if (not lines or not lines[0].startswith("/")
                    or len([line for line in lines if line.startswith("/")]) != 1
                    or lines[0].upper().strip() in ("/BEGIN", "/END")
                    or any(re.match(r"^\s*#(?:include|enddata)\b", line, re.I) for line in lines)
                    or not item["text"].endswith(("\n", "\r"))):
                raise PrepError("invalid_project", "Invalid created card block boundaries.")
            used.add(item["id"])
            created.append(dict(item))
        if (any(not isinstance(item, str) or item not in source_ids for item in state["deleted"])
                or len(state["deleted"]) != len(set(state["deleted"]))):
            raise PrepError("invalid_project", "Invalid deleted card identities.")
        deleted = set(state["deleted"])
        retained_comments = state["retained_comments"]
        if any(card_id not in deleted or not _valid_retained_comments(text) for card_id, text in retained_comments.items()):
            raise PrepError("invalid_project", "Invalid retained comments for a deleted source card.")
        for card in self._source_cards:
            if card.id in deleted:
                text = "".join(self._source_lines[card.start:card.stop])
                if card.keyword.upper() in ("/BEGIN", "/END") or re.search(r"^\s*#include\b", text, re.I | re.M):
                    raise PrepError("invalid_project", "Cannot remove a document boundary or INCLUDE directive.")
        replaced = {}
        original_by_id = {card.id: card for card in self._source_cards}
        for card_id, text in state["replaced"].items():
            if card_id not in original_by_id or card_id in deleted or not isinstance(text, str):
                raise PrepError("invalid_project", "Invalid replaced card identity.")
            self._validate_replacement(original_by_id[card_id].keyword, text)
            replaced[card_id] = text
        candidate = copy(self)
        candidate._created, candidate._deleted, candidate._patches, candidate._replaced = created, deleted, {}, replaced
        candidate._retained_comments = dict(retained_comments)
        candidate._state_token_cache = None
        structural_changed = (created != self._created or deleted != self._deleted or replaced != self._replaced
                              or state["node_positions"] != self._node_positions)
        if structural_changed:
            candidate._structure_token_cache = None
        if structural_changed or retained_comments != self._retained_comments:
            candidate._rebuild_layout()
        positions = candidate._position_rows(state["node_positions"])
        candidate.lines = list(candidate.lines)
        for index, line in positions.items():
            candidate.lines[index] = line
        candidate._node_positions = {key: list(value) for key, value in state["node_positions"].items()}
        for card_id, values in state["patches"].items():
            if not isinstance(values, dict):
                raise PrepError("invalid_project", "필드 패치 형식이 잘못됐습니다.")
            candidate._patches = candidate.fields_state(card_id, values, _restore_default_zero=True)["patches"]
        candidate._restored_state_version = original_version
        self.__dict__.update(candidate.__dict__)

    def inserted_states(self, texts, *, card_ids=None):
        """Prepare a batch in one resource; the dispatcher commits it once."""
        identities = list(card_ids) if card_ids is not None else [str(uuid4()) for _ in texts]
        if len(identities) != len(texts):
            raise PrepError("invalid_command", "Every inserted block needs one identity.")
        state = self.snapshot()
        state["created"].extend({"id": identity, "text": text} for identity, text in zip(identities, texts))
        candidate = copy(self)
        candidate.restore(state)
        return state, identities

    def inserted_state(self, text: str, *, card_id=None):
        state, identities = self.inserted_states([text], card_ids=[card_id or str(uuid4())])
        return state, identities[0]

    def deleted_state(self, card_id):
        card = self.card(card_id)
        state = self.snapshot()
        comments = self._comment_text(self.lines[card.start + 1:card.stop])
        if card.keyword.upper() == "/NODE":
            identifiers = {str(int(self.lines[row][:10])) for row in card.data}
            state["node_positions"] = {key: value for key, value in state["node_positions"].items() if key not in identifiers}
        created_index = next((index for index, item in enumerate(state["created"]) if item["id"] == card_id), None)
        if created_index is not None:
            if comments:
                state["created"][created_index] = {"id": card_id, "comments": comments}
            else:
                del state["created"][created_index]
        else:
            state["deleted"].append(card_id)
            state["retained_comments"][card_id] = comments
        state["patches"].pop(card_id, None)
        state["replaced"].pop(card_id, None)
        candidate = copy(self)
        candidate.restore(state)
        return state

    @staticmethod
    def _validate_replacement(keyword, text):
        try:
            lines = text.splitlines()
            text.encode("latin1")
        except (AttributeError, UnicodeError):
            raise PrepError("invalid_project", "Invalid replacement card encoding.") from None
        if (not lines or lines[0].strip() != keyword or not text.endswith(("\r", "\n"))
                or sum(line.startswith("/") for line in lines) != 1
                or any(re.match(r"^\s*#(?:include|enddata)\b", line, re.I) for line in lines)):
            raise PrepError("invalid_project", "Replacement must retain one native card identity and no file directives.")

    def replaced_state(self, card_id, text):
        card = self.card(card_id)
        self._validate_replacement(card.keyword, text)
        state = self.snapshot()
        if card.keyword.upper() == "/NODE":
            identifiers = {str(int(self.lines[row][:10])) for row in card.data}
            state["node_positions"] = {key: value for key, value in state["node_positions"].items() if key not in identifiers}
        created = next((item for item in state["created"] if item["id"] == card_id), None)
        if created is None:
            original = next(card for card in self._source_cards if card.id == card_id)
            original_text = "".join(self._source_lines[original.start:original.stop])
            if text == original_text: state["replaced"].pop(card_id, None)
            else: state["replaced"][card_id] = text
        else:
            created["text"] = text
        state["patches"].pop(card_id, None)
        candidate = copy(self)
        candidate.restore(state)
        return state

    def state_token(self) -> str:
        if self._state_token_cache is None:
            self._state_token_cache = hashlib.sha256(self._raw_digest + json.dumps(self.snapshot(), sort_keys=True).encode()).hexdigest()
        return self._state_token_cache

    def structure_token(self) -> str:
        if self._structure_token_cache is None:
            structure = {"created": self._created, "deleted": sorted(self._deleted),
                         "replaced": self._replaced, "node_positions": self._node_positions}
            self._structure_token_cache = hashlib.sha256(
                self._raw_digest + json.dumps(structure, sort_keys=True).encode()).hexdigest()
        return self._structure_token_cache

    def render(self) -> bytes:
        if not self._patches and not self._created and not self._deleted and not self._replaced and not self._node_positions:
            return self.raw
        lines = list(self.lines)
        for card_id, values in self._patches.items():
            schema = {f.name: f for f in self._schema(self.card(card_id))}
            for name, value in values.items():
                field = schema[name]
                line = lines[field.line]
                ending = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else "\r" if line.endswith("\r") else ""
                content = line[:-len(ending)] if ending else line
                text = (("1" if value else "0") if field.type == "bool" else
                        (str(value) if field.type == "int" else repr(float(value))).rjust(field.stop - field.start))
                lines[field.line] = content[:field.start] + text + content[field.stop:] + ending
        return "".join(lines).encode("latin1")

    def list_cards(self) -> list[dict]:
        return [{"id": c.id, "keyword": c.keyword, "title": c.title, "category": c.category,
                 "resource_id": self.id, "resource_name": self.name,
                 "writable": bool(self._schema(c)), "units": self.unit_context(c)} for c in self.cards]

    def includes(self) -> list[dict]:
        return [{"path": item.path, "line": item.header_row + 1} for item in self.include_directives]

    def mesh_projection(self) -> dict:
        # Sparse coordinate edits retain native node IDs and original raw bytes.
        nodes: dict[int, list[float]] = {}
        cells = []
        diagnostics = []
        part_element_kinds: dict[int, set[str]] = {}
        shapes = {"SHELL": ("quad", 4), "QUAD": ("quad", 4), "SH3N": ("triangle", 3), "BRICK": ("hexahedron", 8),
                  "TETRA4": ("tetra", 4), "TETRA10": ("tetra10", 10), "BEAM": ("line", 2), "TRUSS": ("line", 2),
                  "SPRING": ("line", 2), "SPHCEL": ("vertex", 1), "PENTA6": ("wedge", 6), "PYRA5": ("pyramid", 5)}
        for card in self.cards:
            key = card.keyword.upper().split("/")
            if key[1] == "NODE":
                for index in card.data:
                    line = self.lines[index].rstrip("\r\n")
                    try:
                        identifier = int(line[:10]); xyz = [number(line[p:p + 20].strip()) for p in (10, 30, 50)]
                        if not all(math.isfinite(v) for v in xyz):
                            raise ValueError()
                        if identifier in nodes:
                            diagnostics.append({"severity": "warning", "code": "duplicate_node_id", "message": f"중복 절점 ID {identifier}; 3D 표시가 부분적입니다."})
                        else:
                            nodes[identifier] = xyz
                    except ValueError:
                        diagnostics.append({"severity": "warning", "code": "node_display_parse", "message": "일부 절점 행을 표시하지 못했습니다.", "line": index + 1})
                continue
            formulation = ELEMENT_ALIASES.get(key[1], key[1])
            if formulation not in shapes:
                continue
            kind, count = shapes[formulation]
            token = key[2].strip() if len(key) > 2 else ""
            part = int(token) if token.isdecimal() else None
            if part is not None:
                # These formulations need distinct property checks despite
                # sharing their viewport shape with other elements.
                part_kind = formulation if formulation in ("QUAD", "BEAM", "TRUSS") else kind
                part_element_kinds.setdefault(part, set()).add(part_kind)
            if not card.data:
                continue
            if formulation == "TETRA10":
                from .tetra10 import records
                offset = 0
                while offset < len(card.data):
                    index = card.data[offset]
                    line = self.lines[index]
                    offset += 1
                    if line[10:].strip():
                        diagnostics.append({"severity": "warning", "code": "element_display_parse",
                                            "message": "TETRA10 connectivity row has no element ID.",
                                            "line": index + 1, "part_id": part, "card_id": card.id, "resource_id": self.id})
                        continue
                    pair = (index,)
                    if offset < len(card.data) and self.lines[card.data[offset]][10:].strip():
                        pair += (card.data[offset],)
                        offset += 1
                    try:
                        (identifier, connectivity, _, _), = records(self.lines, pair)
                        cells.append({"id": identifier, "type": kind, "formulation": formulation,
                                      "nodes": list(connectivity), "part_id": part,
                                      "card_id": card.id, "resource_id": self.id})
                    except PrepError as exc:
                        diagnostics.append({"severity": "warning", "code": "element_display_parse",
                                            "message": str(exc), "line": index + 1, "part_id": part,
                                            "card_id": card.id, "resource_id": self.id})
                        token = line[:10].strip()
                        if re.fullmatch(r"[+-]?\d+", token) and (identifier := int(token)) > 0:
                            cells.append({"id": identifier, "type": kind, "formulation": formulation, "nodes": [],
                                          "part_id": part, "card_id": card.id, "resource_id": self.id, "parse_error": True})
            else:
                for index in card.data:
                    line = self.lines[index].rstrip("\r\n")
                    identifier = 0
                    try:
                        field = line[:10]
                        if "_" in field:
                            raise ValueError("Element ID must be a positive integer.")
                        identifier = int(field)
                        if identifier <= 0:
                            raise ValueError("Element ID must be a positive integer.")
                        connectivity = ([identifier] if formulation == "SPHCEL" else
                                        [int(line[p:p + 10]) for p in range(10, (count + 1) * 10, 10)])
                        cells.append({"id": identifier, "type": kind, "formulation": key[1], "nodes": connectivity, "part_id": part,
                                      "card_id": card.id, "resource_id": self.id})
                    except ValueError:
                        diagnostics.append({"severity": "warning", "code": "element_display_parse",
                                            "message": "Invalid element connectivity." if identifier > 0 else "Invalid or missing element ID.",
                                            "line": index + 1, "part_id": part, "card_id": card.id, "resource_id": self.id})
                        if identifier > 0:
                            cells.append({"id": identifier, "type": kind, "formulation": key[1], "nodes": [],
                                          "part_id": part, "card_id": card.id, "resource_id": self.id, "parse_error": True})
        identifiers = sorted(nodes)
        # An element resource may refer to nodes in another INCLUDE resource.
        # Validate connectivity only after the document has assembled all resources.
        return {"points": [nodes[i] for i in identifiers], "node_ids": identifiers, "cells": cells,
                "diagnostics": diagnostics, "part_element_kinds": part_element_kinds}
