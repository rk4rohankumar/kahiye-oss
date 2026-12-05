import hashlib
import json
from typing import Any

from pydantic import BaseModel
from pydantic_core import to_jsonable_python


def _dumps(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def canonical_json(model: BaseModel) -> bytes:
    return _dumps(model.model_dump(mode="json"))


def config_hash(model: BaseModel) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(model)).hexdigest()


def canonical_hash(obj: Any) -> str:
    return "sha256:" + hashlib.sha256(_dumps(to_jsonable_python(obj))).hexdigest()
