from secrets import token_hex

from django.db import migrations


def backfill_checkin_codes(apps, schema_editor):
    bookings = apps.get_model("shuttle", "ShuttleBooking").objects.using(schema_editor.connection.alias)
    confirmed_ids = list(bookings.filter(
        status="confirmed", trip__status="published", checkin_code__isnull=True,
    ).values_list("pk", flat=True))
    for booking_id in confirmed_ids:
        for _ in range(5):
            code = token_hex(8).upper()
            if not bookings.filter(checkin_code=code).exists():
                bookings.filter(pk=booking_id).update(checkin_code=code)
                break
        else:
            raise RuntimeError("Could not allocate a unique check-in code")


class Migration(migrations.Migration):
    dependencies = [("shuttle", "0001_initial")]
    operations = [migrations.RunPython(backfill_checkin_codes, migrations.RunPython.noop)]
