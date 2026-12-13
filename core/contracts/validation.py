"""JSON Schema for public dataclasses, shared by HTTP and stage boundaries."""
from dataclasses import fields, is_dataclass
from functools import lru_cache
import types
from collections.abc import Mapping
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints
from jsonschema import Draft202012Validator
from core.contracts import Contract, plain


def schema_for(annotation):
    origin, args = get_origin(annotation), get_args(annotation)
    if annotation is Any:
        return {}
    if annotation is type(None):
        return {'type': 'null'}
    if annotation in (str, int, float, bool):
        return {'type': {str:'string', int:'integer', float:'number', bool:'boolean'}[annotation]}
    if origin is Literal:
        return {'enum': list(args)}
    if origin in (Union, types.UnionType):
        return {'anyOf': [schema_for(a) for a in args]}
    if origin in (tuple, list):
        return {'type':'array', 'items': schema_for(args[0]) if args else {}}
    if origin in (dict, Mapping):
        return {'type':'object', 'additionalProperties':schema_for(args[1]) if args else {}}
    if is_dataclass(annotation):
        hints = get_type_hints(annotation)
        properties = {f.name:schema_for(hints[f.name]) for f in fields(annotation)}
        if 'schema_version' in properties:
            properties['schema_version'] = {'const':1}
        return {'type':'object', 'properties':properties, 'required':list(properties), 'additionalProperties':False}
    return {}


@lru_cache
def validator(cls):
    return Draft202012Validator(schema_for(cls))


def validate_contract(value):
    if isinstance(value, Contract):
        validator(type(value)).validate(plain(value))
