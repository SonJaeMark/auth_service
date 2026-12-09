from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('auth_service', '0002_adminprofile_middlename_instructorprofile_middlename_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='studentprofile',
            name='block',
            field=models.IntegerField(blank=True, null=True),
        ),
    ]