"""Use one exception identity for mesher and Prep failures."""

try:
    from caelab_mesher.errors import MesherError as PrepError
except ModuleNotFoundError as exc:
    if exc.name not in {"caelab_mesher", "caelab_mesher.errors"}:
        raise

    # The standalone document core also runs without the mesher installed.
    class PrepError(Exception):
        """An application error that can cross GUI, CLI, and tool boundaries."""

        def __init__(self, code: str, message: str, details: dict | None = None):
            super().__init__(message)
            self.code = code
            self.message = message
            self.details = details or {}

        def to_dict(self) -> dict:
            return {"code": self.code, "message": self.message, "details": self.details}
