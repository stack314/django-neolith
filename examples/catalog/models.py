"""Catalog's own records."""

from django.db import models


class Title(models.Model):
    """A title of the library."""

    isbn = models.CharField(max_length=13, unique=True)
    name = models.CharField(max_length=200)
    copies_free = models.PositiveIntegerField()

    def __str__(self) -> str:
        """Return the title's name."""
        return str(self.name)
