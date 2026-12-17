"""Operand validation: caller-supplied names must never be read as git options."""

__all__ = ["OperandRefused", "option_like", "refuse_option_like"]

_CONTROL = ("\x00", "\n", "\r")


class OperandRefused(ValueError):
    """A caller-supplied operand was refused before any git call."""


def option_like(value: str) -> bool:
    """True when *value* would be read as an option or carries control chars."""
    return value.strip().startswith("-") or any(c in value for c in _CONTROL)


def refuse_option_like(name: str, value: str | None) -> None:
    """Refuse an option-like or control-character *value* for operand *name*.

    Raises:
        OperandRefused: *value* starts with ``-`` (after whitespace) or holds
            NUL, newline or carriage return.
    """
    if value is not None and option_like(value):
        raise OperandRefused(
            f"Option-like or control-character {name} is refused: names must "
            "not start with '-'"
        )
