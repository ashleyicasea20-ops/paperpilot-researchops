"""Dependency-free protocol shared by the worker and parent."""
import unicodedata

PARSER_VERSION = "pypdf-7.2.0/text-v1"
ERROR_CODES = ("invalid_pdf", "page_limit", "page_text_limit", "total_text_limit",
               "output_limit", "timeout", "resource_limit", "storage_error",
               "environment_error", "internal_error")
EXIT_ERRORS = {10: "invalid_pdf", 11: "page_limit", 12: "page_text_limit",
               13: "total_text_limit", 14: "output_limit", 15: "resource_limit",
               2: "environment_error"}


def normalize_text(value):
    # PostgreSQL TEXT rejects NUL and unpaired UTF-16 surrogates.
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = "".join("\ufffd" if 0xD800 <= ord(c) <= 0xDFFF else c
                    for c in value if ord(c) >= 32 or c in "\n\t")
    return unicodedata.normalize("NFC", value)
