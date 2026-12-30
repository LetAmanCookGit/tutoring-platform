import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def split_shared_boards(apps, schema_editor):
    """Messages on the earlier shared boards move into the private chats.

    A teacher's or student's message goes to their own chat. The admin's messages were written to
    the whole board, so every person on that board gets a copy, already marked as read."""
    Message, User = apps.get_model("core", "Message"), apps.get_model("core", "User")
    for message in list(Message.objects.select_related("author").order_by("pk")):
        if message.author.role != "ADMIN":
            message.member_id = message.author_id
            message.save(update_fields=["member"])
            continue
        role = "TEACHER" if message.board == "TEACHERS" else "STUDENT"
        for person in User.objects.filter(role=role):
            copy = Message.objects.create(board=message.board, member=person, author=message.author,
                                          body=message.body, is_read=True)
            Message.objects.filter(pk=copy.pk).update(created_at=message.created_at)
        message.delete()


class Migration(migrations.Migration):

    dependencies = [("core", "0004_chat_boards")]

    operations = [
        migrations.AddField("message", "is_read", models.BooleanField(default=False)),
        migrations.AddField("message", "member", models.ForeignKey(
            null=True, on_delete=django.db.models.deletion.PROTECT, related_name="chat",
            to=settings.AUTH_USER_MODEL)),
        migrations.RunPython(split_shared_boards, migrations.RunPython.noop),
        migrations.AlterField("message", "member", models.ForeignKey(
            on_delete=django.db.models.deletion.PROTECT, related_name="chat",
            to=settings.AUTH_USER_MODEL)),
        migrations.RemoveField("message", "board"),
    ]
