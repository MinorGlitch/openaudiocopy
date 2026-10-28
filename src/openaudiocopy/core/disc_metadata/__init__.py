"""Portable decoding of metadata recorded on a compact disc."""

from .cdtext import DiscTextBlock, DiscTextResult, TextField, parse_cd_text

__all__ = ["DiscTextBlock", "DiscTextResult", "TextField", "parse_cd_text"]
