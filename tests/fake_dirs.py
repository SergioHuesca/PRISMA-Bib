"""An in-memory directory tree: just what code that lists runs asks a ``Path`` for (no I/O)."""

from __future__ import annotations

from typing import Any


class FakeDir:
    """A directory with named text files and child directories."""

    def __init__(
        self, name: str, files: dict[str, str] | None = None, kids: list[FakeDir] | None = None
    ) -> None:
        self.name, self.files, self.kids = name, files or {}, kids or []

    def __truediv__(self, other: str) -> Any:
        found = next((k for k in self.kids if k.name == other), None)
        return found if found is not None else FakeFile(self, other)

    def is_dir(self) -> bool:
        return True

    def iterdir(self) -> list[FakeDir]:
        return self.kids

    def __lt__(self, other: FakeDir) -> bool:
        return self.name < other.name


class FakeFile:
    """A name under a ``FakeDir``; it exists when the directory holds text for it."""

    def __init__(self, parent: FakeDir, name: str) -> None:
        self.parent, self.name = parent, name

    def __str__(self) -> str:
        return f"{self.parent.name}/{self.name}"

    def is_file(self) -> bool:
        return self.name in self.parent.files

    def read_text(self, encoding: str = "utf-8") -> str:
        return self.parent.files[self.name]


class MissingDir:
    """A path that does not exist."""

    def __truediv__(self, other: str) -> MissingDir:
        return self

    def is_dir(self) -> bool:
        return False
