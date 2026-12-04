"""Fixed public errors; never attach provider requests or response bodies."""
class EmbeddingError(Exception):
    def __init__(self, code, status=409):
        self.code, self.status = code, status
        super().__init__(code)
