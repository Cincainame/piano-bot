class AppError(Exception):
    """Service-level error carrying a status_code and human-readable detail.

    Replaces fastapi's HTTPException now that the HTTP layer is gone — the
    bot (and any other direct caller of app.services) catches this and shows
    `detail` to the user. Kept minimal on purpose; add subclasses only if a
    caller ever needs to distinguish cases programmatically.
    """

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)
