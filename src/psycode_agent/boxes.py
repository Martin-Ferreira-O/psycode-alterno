"""Identificadores de salas, compatibles con los boxes del despliegue inicial."""
import re


def is_box(value):
    return isinstance(value, str) and re.fullmatch(r"box-[1-9][0-9]{0,11}", value) is not None
