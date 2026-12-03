"""Fixed public errors and internal non-sensitive failure codes."""
from app.uploads.errors import UploadError


class ParseBusy(UploadError):
    status = 409
    detail = "Document parsing is already in progress"


class ParseSuperseded(UploadError):
    status = 409
    detail = "Document parsing attempt was superseded"


class ParseCommitUnknown(UploadError):
    status = 503
    detail = "Document parse commit outcome is unknown; read status before retrying"


class ParseResultUnavailable(UploadError):
    status = 503
    detail = "Document parse result is unavailable; retry parsing"


class ExtractionFailed(Exception):
    def __init__(self, code):
        self.code = code
