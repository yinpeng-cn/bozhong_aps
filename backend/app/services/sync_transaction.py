"""Reuse entity importers inside one full-load transaction."""


class DeferredCommitSession:
    def __init__(self, session):
        self._session = session

    def commit(self):
        # Entity importers may flush, but only the full-load owner may commit.
        self._session.flush()

    def __getattr__(self, name):
        return getattr(self._session, name)
