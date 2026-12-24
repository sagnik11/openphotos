"""Tiny made-up ONNX models, written byte by byte: no download, and no ``onnx`` package.

A model file is a protocol buffer (onnx/onnx.proto). This knows only the fields that a small graph
needs::

    model([node("ReduceMean", ["x"], ["m"], axes=[2, 3], keepdims=0)],
          inputs={"x": ("n", 3, 224, 224)}, outputs={"m": ("n", 3)})
"""

import hashlib
import struct
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from openphotos.ml.manifest import ModelFile

Shape = Sequence[int | str]
_TYPES = {"float32": 1, "uint8": 2, "int32": 6, "int64": 7}


def _varint(n: int) -> bytes:
    n &= (1 << 64) - 1
    out = bytearray()
    while n > 0x7F:
        out.append(n & 0x7F | 0x80)
        n >>= 7
    return bytes([*out, n])


def _int(field: int, value: int) -> bytes:
    return _varint(field << 3) + _varint(value)


def _bytes(field: int, value: bytes | str) -> bytes:
    data = value.encode() if isinstance(value, str) else value
    return _varint(field << 3 | 2) + _varint(len(data)) + data


def _attribute(name: str, value: Any) -> bytes:
    out = _bytes(1, name)
    if isinstance(value, int):
        return out + _int(3, value) + _int(20, 2)
    if isinstance(value, float):
        return out + _varint(2 << 3 | 5) + struct.pack("<f", value) + _int(20, 1)
    if isinstance(value, str):
        return out + _bytes(4, value) + _int(20, 3)
    return out + b"".join(_int(8, v) for v in value) + _int(20, 7)


def node(op: str, inputs: Sequence[str], outputs: Sequence[str], **attributes: Any) -> bytes:
    out = b"".join(_bytes(1, i) for i in inputs) + b"".join(_bytes(2, o) for o in outputs)
    out += _bytes(4, op)
    return out + b"".join(_bytes(5, _attribute(k, v)) for k, v in attributes.items())


def _tensor(name: str, value: Any) -> bytes:
    dims = b"".join(_int(1, d) for d in value.shape)
    return dims + _int(2, _TYPES[value.dtype.name]) + _bytes(8, name) + _bytes(9, value.tobytes())


def _value(name: str, shape: Shape, dtype: str) -> bytes:
    dims = b"".join(_bytes(1, _int(1, d) if isinstance(d, int) else _bytes(2, d)) for d in shape)
    tensor = _int(1, _TYPES[dtype]) + _bytes(2, dims)
    return _bytes(1, name) + _bytes(2, _bytes(1, tensor))


def model(
    nodes: Sequence[bytes],
    *,
    inputs: Mapping[str, Shape],
    outputs: Mapping[str, Shape],
    constants: Mapping[str, Any] | None = None,
    types: Mapping[str, str] | None = None,
    opset: int = 13,
) -> bytes:
    """``types``: of the inputs and outputs that are not float32."""
    types = types or {}
    graph = b"".join(_bytes(1, n) for n in nodes) + _bytes(2, "tiny")
    graph += b"".join(_bytes(5, _tensor(k, np.asarray(v))) for k, v in (constants or {}).items())
    for field, values in ((11, inputs), (12, outputs)):
        for name, shape in values.items():
            graph += _bytes(field, _value(name, shape, types.get(name, "float32")))
    return _int(1, 8) + _bytes(8, _int(2, opset)) + _bytes(7, graph)


def pinned(data: bytes, name: str = "tiny") -> ModelFile:
    """The manifest entry for made-up bytes."""
    return ModelFile(
        url=f"https://models.invalid/{name}",
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        licence="made up",
    )


def doubler() -> bytes:
    """y = 2x, for any number of floats."""
    return model([node("Add", ["x", "x"], ["y"])], inputs={"x": ("n",)}, outputs={"y": ("n",)})
