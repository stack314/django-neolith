from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

TITLES = [
    ("9780141439518", "Pride and Prejudice", 2),
    ("9780486284736", "Frankenstein", 1),
    ("9780143105428", "Moby-Dick", 3),
]


def add_titles(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    title = apps.get_model("catalog", "Title")
    for isbn, name, copies in TITLES:
        title.objects.using(schema_editor.connection.alias).create(
            isbn=isbn, name=name, copies_free=copies
        )


class Migration(migrations.Migration):
    dependencies = [("catalog", "0001_initial")]

    operations = [migrations.RunPython(add_titles, migrations.RunPython.noop)]
