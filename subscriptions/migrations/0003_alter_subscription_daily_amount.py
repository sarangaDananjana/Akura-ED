from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('subscriptions', '0002_subscription_last_provider_timestamp_and_more'),
    ]

    operations = [
        migrations.AlterField(
            model_name='subscription',
            name='daily_amount',
            field=models.DecimalField(decimal_places=2, default='8.00', max_digits=8),
        ),
    ]
