"""Fixed public errors; never retain filenames, paths or driver exceptions."""

class UploadError(Exception):
    status = 500
    detail = "Document upload failed"

class InvalidUpload(UploadError):
    status = 422
    detail = "Invalid upload input"

class UploadTooLarge(UploadError):
    status = 413
    detail = "Upload limit exceeded"

class InvalidPdf(UploadError):
    status = 415
    detail = "Invalid or unsupported PDF"

class DuplicateDocument(UploadError):
    status = 409
    detail = "Document already exists"

class StorageUnavailable(UploadError):
    status = 503
    detail = "Upload storage is unavailable"

class DocumentCommitUnknown(UploadError):
    status = 503
    detail = "Document commit outcome is unknown; reconcile before retrying"
