from django.db import migrations, models


def backfill_notification_aggregates(apps, schema_editor):
    NotificationEvent = apps.get_model("common", "NotificationEvent")
    for event in NotificationEvent.objects.all().iterator():
        event.aggregate_type = "ORDER"
        event.aggregate_id = event.order_id
        event.save(update_fields=["aggregate_type", "aggregate_id"])


def backfill_completed_idempotency_keys(apps, schema_editor):
    IdempotencyKey = apps.get_model("common", "IdempotencyKey")
    IdempotencyKey.objects.filter(response_status__isnull=False).update(status="COMPLETED")


class Migration(migrations.Migration):

    dependencies = [
        ("common", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="idempotencykey",
            name="status",
            field=models.CharField(
                choices=[("IN_PROGRESS", "In Progress"), ("COMPLETED", "Completed")],
                default="IN_PROGRESS",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="idempotencykey",
            name="updated_at",
            field=models.DateTimeField(auto_now=True),
        ),
        migrations.AlterField(
            model_name="idempotencykey",
            name="response_body",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="idempotencykey",
            name="response_status",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.RunPython(backfill_completed_idempotency_keys, migrations.RunPython.noop),
        migrations.AddField(
            model_name="notificationevent",
            name="aggregate_type",
            field=models.CharField(max_length=50, null=True),
        ),
        migrations.AddField(
            model_name="notificationevent",
            name="aggregate_id",
            field=models.UUIDField(null=True),
        ),
        migrations.RunPython(backfill_notification_aggregates, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="notificationevent",
            name="aggregate_type",
            field=models.CharField(max_length=50),
        ),
        migrations.AlterField(
            model_name="notificationevent",
            name="aggregate_id",
            field=models.UUIDField(),
        ),
        migrations.AlterField(
            model_name="notificationevent",
            name="event_type",
            field=models.CharField(
                choices=[
                    ("ORDER_CONFIRMED", "Order Confirmed"),
                    ("ORDER_CANCELLED", "Order Cancelled"),
                ],
                max_length=50,
            ),
        ),
        migrations.RemoveField(
            model_name="notificationevent",
            name="order",
        ),
        migrations.AddIndex(
            model_name="notificationevent",
            index=models.Index(
                fields=["aggregate_type", "aggregate_id"],
                name="idx_notif_aggregate",
            ),
        ),
    ]
