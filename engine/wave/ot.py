"""Canonical NFC Unicode-scalar TextOp and TP1 Operational Transformation.

Implements clean-room TP1 OT and inline anchor span shifting grounded in
Apache Wave (Apache-2.0) concepts for wave.v1 without external dependencies.
"""

from __future__ import annotations

from typing import Any, Iterable, List, Mapping, Sequence, Tuple, Union

from .contracts import (
    MAX_OP_CHARS,
    TextOpComponent,
    WaveInvalidOperation,
    assert_no_prototype_keys,
    normalize_nfc_text,
)

RawComponent = Union[TextOpComponent, Sequence[Any], Mapping[str, Any]]


def _reject_text_control_chars(value: str) -> None:
    if not isinstance(value, str):
        raise WaveInvalidOperation("Expected string document.")
    for ch in value:
        code = ord(ch)
        if code < 32 and ch not in ("\n", "\t"):
            raise WaveInvalidOperation("Control characters are forbidden.")
        if 0xD800 <= code <= 0xDFFF:
            raise WaveInvalidOperation("Lone UTF-16 surrogates are forbidden.")


def _coerce_component(raw: RawComponent) -> TextOpComponent:
    if isinstance(raw, TextOpComponent):
        if raw.kind == "insert":
            normalized = normalize_nfc_text(raw.value, max_len=MAX_OP_CHARS, allow_newlines=True)
            return raw if normalized == raw.value else TextOpComponent("insert", normalized)
        return raw
    if isinstance(raw, Mapping):
        assert_no_prototype_keys(raw)
        if "kind" not in raw or "value" not in raw:
            raise WaveInvalidOperation("TextOpComponent mapping must have 'kind' and 'value'.")
        kind = raw["kind"]
        value = raw["value"]
    elif isinstance(raw, (list, tuple)) and len(raw) == 2:
        kind, value = raw[0], raw[1]
    else:
        raise WaveInvalidOperation("Invalid TextOpComponent representation.")

    if kind == "insert":
        normalized = normalize_nfc_text(value, max_len=MAX_OP_CHARS, allow_newlines=True)
        return TextOpComponent("insert", normalized)
    return TextOpComponent(kind, value)


def normalize_components(components: Iterable[RawComponent]) -> List[TextOpComponent]:
    """Return canonical normalized sequence of TextOpComponent.

    Merges adjacent components of the same kind and enforces canonical
    insert-before-delete ordering at any shared cursor position.
    """
    if isinstance(components, (str, bytes, Mapping)):
        raise WaveInvalidOperation("TextOp components must be a sequence, not str/bytes/mapping.")

    out: List[TextOpComponent] = []
    for raw in components:
        comp = _coerce_component(raw)
        if comp.kind == "retain":
            if out and out[-1].kind == "retain":
                out[-1] = TextOpComponent("retain", out[-1].value + comp.value)
            else:
                out.append(comp)
        elif comp.kind == "insert":
            text = comp.value
            if out and out[-1].kind == "delete":
                deleted = out.pop()
                if out and out[-1].kind == "insert":
                    merged = normalize_nfc_text(
                        out[-1].value + text, max_len=MAX_OP_CHARS, allow_newlines=True
                    )
                    out[-1] = TextOpComponent("insert", merged)
                else:
                    out.append(TextOpComponent("insert", text))
                out.append(deleted)
            elif out and out[-1].kind == "insert":
                merged = normalize_nfc_text(
                    out[-1].value + text, max_len=MAX_OP_CHARS, allow_newlines=True
                )
                out[-1] = TextOpComponent("insert", merged)
            else:
                out.append(TextOpComponent("insert", text))
        elif comp.kind == "delete":
            if out and out[-1].kind == "delete":
                out[-1] = TextOpComponent("delete", out[-1].value + comp.value)
            else:
                out.append(comp)
    return out


class TextOp(tuple):
    """Immutable canonical normalized sequence of TextOpComponent."""

    def __new__(cls, components: Iterable[RawComponent] = ()) -> "TextOp":
        return super().__new__(cls, normalize_components(components))

    @property
    def base_length(self) -> int:
        return text_op_base_length(self)

    @property
    def target_length(self) -> int:
        return text_op_target_length(self)

    def to_wire(self) -> List[List[Any]]:
        return [comp.to_wire() for comp in self]

    def apply(self, text: str) -> str:
        return apply_text_op(text, self)

    @classmethod
    def parse(cls, raw_ops: Iterable[RawComponent]) -> "TextOp":
        return cls(parse_text_op(raw_ops))


def parse_text_op(raw_ops: Any) -> List[TextOpComponent]:
    """Validate and normalize wire/raw operations into canonical TextOpComponent list."""
    if not isinstance(raw_ops, (list, tuple)):
        raise WaveInvalidOperation("text_op must be a list or tuple of components.")
    return normalize_components(raw_ops)


def serialize_text_op(ops: Iterable[RawComponent]) -> List[List[Any]]:
    """Serialize normalized TextOp components to JSON wire pairs [[kind, value], ...]."""
    return [comp.to_wire() for comp in normalize_components(ops)]


def text_op_base_length(ops: Iterable[RawComponent]) -> int:
    """Total base document scalar length consumed by ops."""
    total = 0
    for comp in normalize_components(ops):
        if comp.kind in ("retain", "delete"):
            total += comp.value
    return total


def text_op_target_length(ops: Iterable[RawComponent]) -> int:
    """Total target document scalar length produced by ops."""
    total = 0
    for comp in normalize_components(ops):
        if comp.kind == "retain":
            total += comp.value
        elif comp.kind == "insert":
            total += len(comp.value)
    return total


def apply_text_op(text: str, ops: Iterable[RawComponent]) -> str:
    """Apply ops to text, verifying exact base length and scalar safety."""
    _reject_text_control_chars(text)
    normalized_ops = normalize_components(ops)
    expected_len = text_op_base_length(normalized_ops)
    if len(text) != expected_len:
        raise WaveInvalidOperation(
            f"TextOp base length {expected_len} does not match document length {len(text)}."
        )

    parts: List[str] = []
    cursor = 0
    for comp in normalized_ops:
        if comp.kind == "retain":
            parts.append(text[cursor : cursor + comp.value])
            cursor += comp.value
        elif comp.kind == "insert":
            parts.append(comp.value)
        elif comp.kind == "delete":
            cursor += comp.value
    return "".join(parts)


def invert_text_op(text_before: str, ops: Iterable[RawComponent]) -> List[TextOpComponent]:
    """Compute canonical inverse TextOp such that apply(apply(doc, ops), inv) == doc."""
    _reject_text_control_chars(text_before)
    normalized_ops = normalize_components(ops)
    expected_len = text_op_base_length(normalized_ops)
    if len(text_before) != expected_len:
        raise WaveInvalidOperation(
            f"TextOp base length {expected_len} does not match document length {len(text_before)}."
        )

    inv: List[TextOpComponent] = []
    cursor = 0
    for comp in normalized_ops:
        if comp.kind == "retain":
            inv.append(TextOpComponent("retain", comp.value))
            cursor += comp.value
        elif comp.kind == "insert":
            inv.append(TextOpComponent("delete", len(comp.value)))
        elif comp.kind == "delete":
            inv.append(TextOpComponent("insert", text_before[cursor : cursor + comp.value]))
            cursor += comp.value
    return normalize_components(inv)


class _OpCursor:
    """Streaming cursor over a normalized list of TextOpComponent."""

    __slots__ = ("_ops", "_idx", "_offset")

    def __init__(self, ops: Sequence[TextOpComponent]) -> None:
        self._ops = ops
        self._idx = 0
        self._offset = 0

    def has_next(self) -> bool:
        return self._idx < len(self._ops)

    def peek_kind(self) -> str:
        return self._ops[self._idx].kind

    def remaining_len(self) -> int:
        comp = self._ops[self._idx]
        if comp.kind == "insert":
            return len(comp.value) - self._offset
        return comp.value - self._offset

    def take(self, count: int | None = None) -> Tuple[str, Any]:
        comp = self._ops[self._idx]
        total = len(comp.value) if comp.kind == "insert" else comp.value
        avail = total - self._offset
        step = avail if count is None or count >= avail else count
        if comp.kind == "insert":
            val: Any = comp.value[self._offset : self._offset + step]
        else:
            val = step
        self._offset += step
        if self._offset >= total:
            self._idx += 1
            self._offset = 0
        return comp.kind, val


def compose_text_ops(
    op_a: Iterable[RawComponent],
    op_b: Iterable[RawComponent],
) -> List[TextOpComponent]:
    """Compose sequential ops (op_a followed by op_b) into a single canonical TextOp."""
    a = normalize_components(op_a)
    b = normalize_components(op_b)
    if text_op_target_length(a) != text_op_base_length(b):
        raise WaveInvalidOperation(
            f"Cannot compose ops: op_a target length {text_op_target_length(a)} "
            f"!= op_b base length {text_op_base_length(b)}."
        )

    cur_a = _OpCursor(a)
    cur_b = _OpCursor(b)
    out: List[TextOpComponent] = []

    while cur_a.has_next() or cur_b.has_next():
        if cur_a.has_next() and cur_a.peek_kind() == "delete":
            _, count = cur_a.take()
            out.append(TextOpComponent("delete", count))
            continue
        if cur_b.has_next() and cur_b.peek_kind() == "insert":
            _, text = cur_b.take()
            out.append(TextOpComponent("insert", text))
            continue

        if not cur_a.has_next() or not cur_b.has_next():
            raise WaveInvalidOperation("Malformed operation lengths during compose.")

        step = min(cur_a.remaining_len(), cur_b.remaining_len())
        kind_a, val_a = cur_a.take(step)
        kind_b, val_b = cur_b.take(step)

        if kind_a == "retain" and kind_b == "retain":
            out.append(TextOpComponent("retain", val_a))
        elif kind_a == "insert" and kind_b == "delete":
            # Insertion in op_a is immediately cancelled by deletion in op_b.
            pass
        elif kind_a == "insert" and kind_b == "retain":
            out.append(TextOpComponent("insert", val_a))
        elif kind_a == "retain" and kind_b == "delete":
            out.append(TextOpComponent("delete", val_b))
        else:
            raise WaveInvalidOperation("Unexpected operation pair during compose.")

    return normalize_components(out)


def _normalize_tie(tie: Any, label: str) -> Tuple[str, str]:
    if not isinstance(tie, (tuple, list)) or len(tie) != 2:
        raise WaveInvalidOperation(f"{label} must be a 2-tuple (actor_id, client_op_id).")
    a, b = tie[0], tie[1]
    if not isinstance(a, str) or not isinstance(b, str):
        raise WaveInvalidOperation(f"{label} entries must be strings.")
    return (a, b)


def transform_text_ops(
    op_a: Iterable[RawComponent],
    op_b: Iterable[RawComponent],
    tie_a: Tuple[str, str],
    tie_b: Tuple[str, str],
) -> Tuple[List[TextOpComponent], List[TextOpComponent]]:
    """TP1 transform of concurrent ops (op_a, op_b) sharing the same base document.

    Guarantees:
        apply_text_op(apply_text_op(doc, op_a), b_prime)
        == apply_text_op(apply_text_op(doc, op_b), a_prime)
    with deterministic lexicographic tie-breaking on (actor_id, client_op_id).
    """
    a = normalize_components(op_a)
    b = normalize_components(op_b)
    norm_tie_a = _normalize_tie(tie_a, "tie_a")
    norm_tie_b = _normalize_tie(tie_b, "tie_b")

    if text_op_base_length(a) != text_op_base_length(b):
        raise WaveInvalidOperation(
            f"Cannot transform ops with different base lengths: "
            f"{text_op_base_length(a)} != {text_op_base_length(b)}."
        )

    a_wins = norm_tie_a <= norm_tie_b
    cur_a = _OpCursor(a)
    cur_b = _OpCursor(b)
    a_prime: List[TextOpComponent] = []
    b_prime: List[TextOpComponent] = []

    while cur_a.has_next() or cur_b.has_next():
        a_is_ins = cur_a.has_next() and cur_a.peek_kind() == "insert"
        b_is_ins = cur_b.has_next() and cur_b.peek_kind() == "insert"

        if a_is_ins and (not b_is_ins or a_wins):
            _, text = cur_a.take()
            a_prime.append(TextOpComponent("insert", text))
            b_prime.append(TextOpComponent("retain", len(text)))
            continue
        if b_is_ins:
            _, text = cur_b.take()
            a_prime.append(TextOpComponent("retain", len(text)))
            b_prime.append(TextOpComponent("insert", text))
            continue

        if not cur_a.has_next() or not cur_b.has_next():
            raise WaveInvalidOperation("Malformed operation lengths during transform.")

        step = min(cur_a.remaining_len(), cur_b.remaining_len())
        kind_a, val_a = cur_a.take(step)
        kind_b, val_b = cur_b.take(step)

        if kind_a == "retain" and kind_b == "retain":
            a_prime.append(TextOpComponent("retain", step))
            b_prime.append(TextOpComponent("retain", step))
        elif kind_a == "delete" and kind_b == "delete":
            # Both deleted the identical range; neither transformed op deletes it again.
            pass
        elif kind_a == "delete" and kind_b == "retain":
            a_prime.append(TextOpComponent("delete", val_a))
        elif kind_a == "retain" and kind_b == "delete":
            b_prime.append(TextOpComponent("delete", val_b))
        else:
            raise WaveInvalidOperation("Unexpected operation pair during transform.")

    return normalize_components(a_prime), normalize_components(b_prime)


def transform_span(
    start: int,
    end: int,
    ops: Iterable[RawComponent],
    *,
    was_nonempty: bool | None = None,
) -> Tuple[int, int, bool]:
    """Shift an inline thread anchor [start, end] cleanly under ops.

    Returns (new_start, new_end, collapsed) where 0 <= new_start <= new_end <= doc_len,
    and collapsed is True when a nonempty anchored range is completely deleted.
    """
    if type(start) is not int or type(end) is not int:
        raise WaveInvalidOperation("Span bounds must be integers.")
    normalized_ops = normalize_components(ops)
    base_len = text_op_base_length(normalized_ops)
    target_len = text_op_target_length(normalized_ops)
    if start < 0 or end < start or end > base_len:
        raise WaveInvalidOperation(
            f"Span [{start}, {end}] out of range for base document length {base_len}."
        )

    nonempty = (end > start) if was_nonempty is None else bool(was_nonempty)
    if start == end and nonempty:
        # Already collapsed nonempty anchor; track point offset cleanly and keep collapsed=True.
        point_shift = 0
        cursor = 0
        for comp in normalized_ops:
            if comp.kind == "retain":
                cursor += comp.value
            elif comp.kind == "insert":
                if cursor <= start:
                    point_shift += len(comp.value)
            elif comp.kind == "delete":
                del_s = cursor
                del_e = cursor + comp.value
                if del_s < start:
                    point_shift -= min(del_e, start) - del_s
                cursor = del_e
        pos = max(0, min(target_len, start + point_shift))
        return pos, pos, True

    shift_start = 0
    shift_end = 0
    surviving_original = end - start
    cursor = 0

    for comp in normalized_ops:
        if comp.kind == "retain":
            cursor += comp.value
        elif comp.kind == "insert":
            ins_len = len(comp.value)
            if cursor <= start:
                shift_start += ins_len
                shift_end += ins_len
            elif cursor < end:
                shift_end += ins_len
        elif comp.kind == "delete":
            del_s = cursor
            del_e = cursor + comp.value
            if del_s < start:
                shift_start -= min(del_e, start) - del_s
            if del_s < end:
                shift_end -= min(del_e, end) - del_s
            overlap = max(0, min(del_e, end) - max(del_s, start))
            surviving_original -= overlap
            cursor = del_e

    new_start = max(0, min(target_len, start + shift_start))
    new_end = max(new_start, min(target_len, end + shift_end))

    collapsed = bool(nonempty and (surviving_original <= 0 or new_start == new_end))
    if collapsed:
        new_end = new_start
    return new_start, new_end, collapsed
