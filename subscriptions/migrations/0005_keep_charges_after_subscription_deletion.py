from django.conf import settings
from django.db import migrations, models
from django.db.models import OuterRef, Subquery


def backfill_charge_identity(apps, schema_editor):
    alias = schema_editor.connection.alias
    subscription = apps.get_model('subscriptions', 'Subscription').objects.using(alias).filter(
        pk=OuterRef('subscription_id'),
    )
    apps.get_model('subscriptions', 'Charge').objects.using(alias).update(
        subscriber_id=Subquery(subscription.values('subscriber_id')[:1]),
        billed_user_id=Subquery(subscription.values('user_id')[:1]),
    )


class Migration(migrations.Migration):
    dependencies = [
        ('subscriptions', '0004_alter_otpchallenge_mode'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='charge',
            name='billed_user',
            field=models.ForeignKey(
                settings.AUTH_USER_MODEL, related_name='subscription_charges', blank=True, null=True,
                on_delete=models.SET_NULL,
            ),
        ),
        migrations.AddField(
            model_name='charge',
            name='subscriber_id',
            field=models.CharField(max_length=255, blank=True, db_index=True, default=''),
            preserve_default=False,
        ),
        migrations.AlterField(
            model_name='charge',
            name='subscription',
            field=models.ForeignKey(
                'subscriptions.subscription', related_name='charges', blank=True, null=True,
                on_delete=models.SET_NULL,
            ),
        ),
        migrations.RunPython(backfill_charge_identity, migrations.RunPython.noop),
    ]
